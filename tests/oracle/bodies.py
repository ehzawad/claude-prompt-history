"""Text, images and references inside a node, compared with what the source rows hold."""

from __future__ import annotations

import hashlib
import json
import re

from lossless import Lossless
from rawsession import Source, body_parts, leaves, text_key
from textmatch import Known, hidden, hidden_in, unwrapped

FILE_REFERENCE = re.compile(r"files/([0-9a-f]{64})\.\w+")
MAGIC = {b"\x89PNG\r\n\x1a\n": "image/png", b"\xff\xd8\xff": "image/jpeg", b"GIF8": "image/gif",
         b"%PDF": "application/pdf"}


class Bodies(Lossless):
    @staticmethod
    def as_value(value):
        if isinstance(value, str):
            try:
                return json.loads(value)
            except ValueError:
                return value
        return value

    def check_file(self, part: dict, where: str, expect: tuple | None = None) -> bool:
        name = str(part.get("file"))
        match = FILE_REFERENCE.fullmatch(name)
        if not match:
            self.fault("file-reference", where, why="not files/<sha256>.<ext>")
            return False
        if name not in self.files:
            path = self.output / name
            self.files[name] = path.is_file() and not path.is_symlink()
            if not self.files[name]:
                self.fault("file-missing", where, file=name)
            elif hashlib.sha256(path.read_bytes()).hexdigest() != match[1]:
                self.fault("file-changed", where, file=name)
        if not self.files[name]:
            return match[1] == expect[1] if expect else False
        path = self.output / name
        if part.get("bytes", path.stat().st_size) != path.stat().st_size:
            self.fault("file-size", where, file=name)
        with open(path, "rb") as handle:
            start = handle.read(12)
        sniffed = next((media for magic, media in MAGIC.items() if start.startswith(magic)), None)
        if start[:4] == b"RIFF" and start[8:] == b"WEBP":
            sniffed = "image/webp"
        known = {sniffed, expect[2] if expect else None} - {None}
        if "media" in part and known and part["media"] not in known:
            self.fault("file-type", where, file=name)
        return match[1] == expect[1] if expect else True

    def referenced(self, name) -> list | None:
        """Source rows behind a {"ref"} to another node."""
        node = self.nodes.get(str(name))
        if node is None:
            return None
        return [(source, p) for source, p in self.places([list(pair) for pair in node[1]], node[2], str(name), False)]

    def reference_holds(self, name, wanted: str) -> bool:
        for source, position in self.referenced(name) or []:
            row = self.source_text(source) if source.kind == "side" else self.session.row(source, position)
            if any(text_key(option) == wanted for leaf in leaves(row) for option in (leaf, unwrapped(leaf))):
                return True
        return False

    @staticmethod
    def source_text(source: Source) -> str:
        return source.whole().decode("utf-8", "replace")

    def matches(self, part: dict, expected: tuple, where: str) -> bool:
        kind = expected[0]
        if "ref" in part:
            return kind != "loose" and self.reference_holds(part["ref"], text_key(expected[1]) if kind == "text"
                                                            else expected[4])
        if kind == "file":
            return "file" in part and self.check_file(part, where, expected)
        if not isinstance(part.get("text"), str):
            return False
        if kind == "text":
            spans = hidden(part["text"], expected[1])
            if spans is None:
                return False
            self.hide(spans, where)
            return True
        if part["text"].startswith("{") and isinstance(expected[1], dict):
            value = self.as_value(part["text"])
            if hidden_in(value, {key: field for key, field in expected[1].items() if key in value}) is None:
                return False
        return all(leaf in part["text"] or json.dumps(leaf)[1:-1] in part["text"]
                   for leaf in leaves(expected[1], skip=("type",)))

    def check_body(self, body, expected: list[tuple], rows: list, where: str, what: str) -> list[str]:
        """Every expected part once and in order; anything else must be a value of the rows. Returns the extras."""
        parts = [part for part in body or [] if isinstance(part, dict) and part.get("text") != ""]
        if isinstance(body, str) or len([p for p in body or [] if not isinstance(p, dict)]):
            self.fault(f"{what}-unreadable", where)
            return []
        for part in parts:
            self.check_part(part, where)
        at, extras = 0, []
        for number, item in enumerate(expected):
            found = next((i for i in range(at, len(parts)) if self.matches(parts[i], item, where)), None)
            if found is None:
                self.explain_missing(parts[at:], item, number, where, what)
                parts_left = len(parts) - at
                at += 1 if parts_left > 0 and parts_left >= len(expected) - number else 0
                continue
            extras += parts[at:found]
            at = found + 1
        extras += parts[at:]
        known_values = Known(rows)
        texts, matched = [], [part for part in parts if not any(part is extra for extra in extras)]
        for part in extras:
            text = part.get("text")
            if part in matched:
                self.fault("counted-twice", where, kind=what)
                continue
            spans = known_values.explains(text) if isinstance(text, str) else None
            if "file" in part:
                self.check_file(part, where)
                encoded = [leaf for row in rows for leaf in leaves(row) if len(leaf) > 100]
                known = {e[1] for row in rows for e in body_parts([{"type": "image", "source": {
                    "type": "base64", "data": leaf}} for leaf in encoded if re.fullmatch(r"[\w+/]+=*", leaf)])}
                if not any(digest in str(part["file"]) for digest in known):
                    self.fault(f"{what}-invented", where, part="file")
            elif spans is None:
                self.fault(f"{what}-invented", where, part=next(iter(part), "empty"), characters=len(text or ""))
            else:
                self.hide(spans, where)
                texts.append(text)
        return texts

    def explain_missing(self, parts: list[dict], item: tuple, number: int, where: str, what: str) -> None:
        if item[0] == "file":
            self.fault("image-missing", where, item=what, part=number)
            return
        wanted = item[1] if item[0] == "text" else json.dumps(item[1])
        shown = next((part["text"] for part in parts if isinstance(part.get("text"), str)), None)
        why = "missing" if shown is None else "cut" if shown.strip(".\u2026 \n") in wanted else "changed"
        self.fault(f"{what}-text", where, why=why, part=number, source_characters=len(wanted),
                   shown_characters=len(shown or ""))
