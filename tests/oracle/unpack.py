"""Unpacks a detail.html and a record.jsonl.gz as the specification describes them."""

from __future__ import annotations

import base64
import gzip
import json
import mmap
import re
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path

SCRIPT = re.compile(rb"<script\b[^>]*>", re.I)
SCRIPT_END = re.compile(rb"</script\s*>", re.I)
INERT = re.compile(rb"type\s*=\s*[\"']?application/x-chronicle", re.I)
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
NUMBER = re.compile("\\d(?:[\\d,_' \u00a0\u2009\u202f]*\\d)?")


class Static(HTMLParser):
    """The part of the page that needs no script: its text, its attributes, and which id sits inside which."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.pieces: list[str] = []
        self.attributes: list[str] = []
        self.inside: dict[str, list[str]] = {}
        self.stack: list[tuple[str, str | None]] = []

    def handle_starttag(self, tag, attrs) -> None:
        self.attributes += [value for _, value in attrs if value]
        name = dict(attrs).get("id")
        if name:
            self.inside.setdefault(name, [outer for _, outer in self.stack if outer])
        if tag not in VOID:
            self.stack.append((tag, name))

    def handle_startendtag(self, tag, attrs) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.stack.pop()

    def handle_endtag(self, tag) -> None:
        for position in range(len(self.stack) - 1, -1, -1):
            if self.stack[position][0] == tag:
                del self.stack[position:]
                return

    def handle_data(self, data) -> None:
        if not any(tag == "style" for tag, _ in self.stack[-1:]):
            self.pieces.append(data)

    def text(self) -> str:
        return " ".join("".join(self.pieces).split())

    def numbers(self) -> set[int]:
        found = NUMBER.findall("\n".join(self.pieces + self.attributes))
        return {int(re.sub(r"\D", "", number)) for number in found if len(number) < 40}


class Page:
    def __init__(self, path: Path):
        self.broken: list[tuple[str, str]] = []
        self.spans: list[tuple[int, int]] = []
        self.static = Static()
        with open(path, "rb") as handle:
            self.data = mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ)
        at = 0
        while match := SCRIPT.search(self.data, at):
            self.static.feed(self.data[at:match.start()].decode("utf-8", "replace"))
            end = SCRIPT_END.search(self.data, match.end())
            stop = end.start() if end else len(self.data)
            if INERT.search(match[0]):
                self.spans.append((match.end(), stop))
            at = end.end() if end else len(self.data)
        self.static.feed(self.data[at:].decode("utf-8", "replace"))
        self.static.close()

    def contains(self, text: str) -> bool:
        return self.data.find(text.encode()) >= 0

    def nodes(self):
        """(segment number, node), one segment in memory at a time."""
        self.broken.clear()
        for number, (start, stop) in enumerate(self.spans):
            try:
                body = gzip.decompress(base64.b64decode(self.data[start:stop], validate=False))
            except (ValueError, OSError, EOFError) as error:
                self.broken.append((f"segment {number}", type(error).__name__))
                continue
            for line_number, line in enumerate(body.split(b"\n")):
                if not line.strip():
                    continue
                try:
                    node = json.loads(line)
                except ValueError:
                    node = None
                if isinstance(node, dict):
                    yield number, node
                else:
                    self.broken.append((f"segment {number} line {line_number}", "not a JSON object"))


class Record:
    """What the oracle needs from the record: which bytes were captured, and rows that have since gone."""

    def __init__(self, path: Path):
        self.sources: dict[int, dict] = {}
        self.digests: dict[int, list[str]] = {}
        self.starts: dict[int, int] = {}
        self.old: dict[int, dict[int, object]] = {}
        self.ended = False
        for item in self.lines(path):
            kind = item.get("k")
            if kind == "source":
                self.sources[item["i"]] = item
            elif kind == "event" and item.get("old"):
                self.old.setdefault(item["s"], {})[item["n"]] = item.get("row")
            elif kind == "event":
                self.digests.setdefault(item["s"], []).append(item.get("h"))
                self.starts[item["s"]] = min(item["n"], self.starts.get(item["s"], item["n"]))
            elif kind == "end":
                self.ended = True
        # The specification does not say whether the first row is 0 or 1, so the record's own numbers decide.
        self.first_row = Counter(self.starts.values()).most_common(1)[0][0] if self.starts else 0
        if self.old:
            self.resolve(path)

    @staticmethod
    def lines(path: Path):
        with gzip.open(path, "rb") as handle:
            for line in handle:
                yield json.loads(line)

    def resolve(self, path: Path) -> None:
        wanted: set[str] = set()

        def find(value) -> None:
            if isinstance(value, dict):
                if isinstance(value.get("$v"), str):
                    wanted.add(value["$v"])
                for item in value.values():
                    find(item)
            elif isinstance(value, list):
                for item in value:
                    find(item)

        find(list(self.old.values()))
        values = {}
        for item in self.lines(path) if wanted else ():
            if item.get("k") == "value" and item.get("id") in wanted:
                values[item["id"]] = item["text"] if "text" in item else self.encoded(path.parent / item["file"])

        def fill(value):
            if isinstance(value, dict):
                return values.get(value["$v"], value) if "$v" in value else {k: fill(v) for k, v in value.items()}
            return [fill(item) for item in value] if isinstance(value, list) else value

        self.old = {source: {n: fill(row) for n, row in rows.items()} for source, rows in self.old.items()}

    @staticmethod
    def encoded(path: Path) -> str:
        return base64.b64encode(path.read_bytes()).decode() if path.is_file() else ""
