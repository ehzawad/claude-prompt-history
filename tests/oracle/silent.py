"""Rows and files that need no node of their own. Any sentence in them must still stand somewhere on the page."""

from __future__ import annotations

from nodes import Nodes
from rawsession import leaves
from textmatch import LONG_TEXT_WORDS, hidden

# Titles that a later one replaced, and the first characters of a prompt or result that has its own row.
LABELS = {"aiTitle", "promptPreview", "resultPreview"}


def sentences(value) -> list[str]:
    """Texts of several words, with single spaces. Names, ids, paths and settings are shorter."""
    found = [" ".join(text.split()) for text in leaves(value, skip=LABELS)]
    return [text for text in found if len(text.split()) >= LONG_TEXT_WORDS]


class Silent(Nodes):
    def check_silent(self) -> None:
        self.unsaid: dict[str, tuple] = {}
        for source in self.session.sources.values():
            if source.kind == "side":
                for key, item in self.fields(source).items():
                    self.expect(sentences({key: item}), (source, 1), f"{self.kind_of(source)}.{key}")
                continue
            for position, row in enumerate(source.rows):
                if row.want == "quiet" and (source.name, position, "") not in self.claims:
                    self.expect(sentences(self.session.row(source, position)), (source, row.n + 1), row.type)
        self.look_in([*self.shapes.values(), self.page.static.text()])
        if self.unsaid:
            self.look_in(node for _, node in self.page.nodes())
        for text, (where, kind) in self.unsaid.items():
            self.fault("text-nowhere", where, type=kind, characters=len(text))

    @staticmethod
    def kind_of(source) -> str:
        return "agent meta file" if source.name.endswith(".meta.json") else "workflow run file" if source.run \
            else source.path.name

    def expect(self, texts: list[str], where: tuple, kind: str) -> None:
        for text in texts:
            self.unsaid.setdefault(text.rstrip("\u2026"), (where, kind))

    def look_in(self, values) -> None:
        for value in values:
            shown = [leaf for text in leaves(value) for leaf in (text, *self.inner(text))]
            whole = "\n".join(" ".join(text.split()) for text in shown)
            marked = [" ".join(text.split()) for text in shown if "[redacted:" in text]
            for text in [text for text in self.unsaid if text in whole or any(self.masks_a_part(part, text)
                                                                              for part in marked)]:
                del self.unsaid[text]

    @staticmethod
    def masks_a_part(shown: str, text: str) -> bool:
        spans = hidden(shown, text)
        return spans is not None and 2 * sum(len(masked) for _, masked in spans) < len(text)

    def inner(self, text: str) -> list[str]:
        """The same text read as JSON, or with the escapes of JSON undone when it only quotes some."""
        value = self.as_value(text) if text.startswith(("{", "[")) else None
        if isinstance(value, (dict, list)):
            return leaves(value)
        return [text.replace("\\n", " ").replace('\\"', '"')] if "\\" in text else []
