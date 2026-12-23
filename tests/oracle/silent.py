"""Rows and files that need no node of their own. Any sentence in them must still stand somewhere on the page."""

from __future__ import annotations

import json
from collections import Counter

from about import About
from quiet import SILENT, not_judged
from rawsession import leaves, plain, prompt_of
from textmatch import LONG_TEXT_WORDS, hidden


def sentences(value) -> list[str]:
    """Texts of several words, with single spaces. Names, ids, paths and settings are shorter."""
    found = [" ".join(text.split()) for text in leaves(value)]
    return [text for text in found if len(text.split()) >= LONG_TEXT_WORDS]


class Silent(About):
    def check_silent(self) -> None:
        self.unsaid: dict[str, tuple] = {}
        self.known = {call for _, call in self.calls}
        self.called = {name for source in self.session.sources.values() for name in source.worked.names.values()}
        for source in self.session.sources.values():
            if source.kind == "side":
                pieces = self.pieces_of_rows(source.run)
                for key, item in self.fields(source).items():
                    texts = [text for text in sentences({key: item}) if text not in pieces]
                    self.expect(texts, (source, 1), f"{self.kind_of(source)}.{key}")
                continue
            judged: Counter = Counter()
            for position, row in enumerate(source.rows):
                if row.want == "quiet" and (source.name, position, "") not in self.claims:
                    value = self.session.row(source, position)
                    self.expect(sentences(value), (source, row.n + 1), row.type)
                    if row.type in SILENT and isinstance(value, dict):
                        judged.update((row.type, name) for name in not_judged(row.type, value))
                        if SILENT[row.type][0] == "ledger":
                            self.check_ledger(value, (source, row.n + 1))
            for (kind, name), times in judged.items():
                self.gaps[f"field_not_judged:{kind}.{name}"] += times
        self.look_in([*self.shapes.values(), self.page.static.text(), (self.page.index or {}).get("about")])
        if self.unsaid:
            self.look_in(node for _, node in self.page.nodes())
        for text, (where, kind) in self.unsaid.items():
            self.fault("text-nowhere", where, type=kind, characters=len(text))

    def check_ledger(self, value: dict, where: tuple) -> None:
        """Only an id proves that something was called: a list of tools has names of others in it too."""
        entries = [entry for entry in value.get("records") or [] if isinstance(entry, dict)]
        if any(entry["tool_use_id"] not in self.known for entry in entries if entry.get("tool_use_id")):
            self.fault("ledger-names-an-unknown-call", where)
        self.allowed["tool_named_in_a_ledger_but_never_called"] += sum(
            name not in self.called for name in value.get("tools") or [])

    def pieces_of_rows(self, run: str | None) -> set[str]:
        """Previews in a run file that really are a piece of a prompt or result, whose own row has to be shown."""
        found = set()
        for entry in self.progress(run):
            agent = str(entry.get("agentId"))
            source, returned = self.session.agents.get(agent), self.journal.get((run, agent), [])
            whole = [text if isinstance(text, str) else json.dumps(text, ensure_ascii=False, separators=(",", ":"))
                     for text in returned]
            if source:
                turns = [p for p, row in enumerate(source.rows[:9]) if row.want == "turn" and row.first == p]
                whole += [plain(prompt_of(self.session.row(source, p))) for p in turns]
            whole = [" ".join(text.split()) for text in whole]
            for preview in (entry.get("promptPreview"), entry.get("resultPreview")):
                piece = " ".join(str(preview or "").split())
                if any(piece.removesuffix("\u2026") in text for text in whole):
                    found.add(piece)
        return found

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
