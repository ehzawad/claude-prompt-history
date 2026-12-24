"""Unpacks a detail.html and a record.jsonl.gz as the specification describes them."""

from __future__ import annotations

import base64
import gzip
import json
import mmap
import re
from html.parser import HTMLParser
from pathlib import Path

SCRIPT = re.compile(rb"<script\b[^>]*>", re.I)
SCRIPT_END = re.compile(rb"</script\s*>", re.I)
INERT = re.compile(rb"type\s*=\s*[\"']?application/x-chronicle", re.I)
INDEX = re.compile(rb"\bid\s*=\s*[\"']?index\b", re.I)
READ = {"title", "dt", "dd", "summary", "small", "td", "th"}
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}


class Static(HTMLParser):
    """The part of the page that needs no script: its text, its attributes, and which id sits inside which."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.pieces: list[str] = []
        self.attributes: list[str] = []
        self.inside: dict[str, list[str]] = {}
        self.stack: list[tuple[str, str | None]] = []
        # Text of an element with an id, without that of the elements with an id inside it.
        self.own: dict[str, list[str]] = {}
        # (label, value) of every definition, and of every heading "Label <small>number</small>" that can be opened.
        self.figures: list[tuple[str, str]] = []
        # Rows of cells for each table, the head first.
        self.tables: list[list[list[str]]] = []
        # Text that stands in no element with an id.
        self.loose: list[str] = []
        self.title = ""
        self.reading: list[tuple[str, list[str]]] = []
        self.label = self.number = ""

    def handle_starttag(self, tag, attrs) -> None:
        self.attributes += [value for _, value in attrs if value]
        name = dict(attrs).get("id")
        if name:
            self.inside.setdefault(name, [outer for _, outer in self.stack if outer])
        if tag not in VOID:
            self.stack.append((tag, name))
        if tag == "table":
            self.tables.append([])
        elif tag == "tr" and self.tables:
            self.tables[-1].append([])
        elif tag == "br":
            self.keep("\n")
        elif tag == "a" and self.reading and self.reading[-1][0] == "td":
            href = dict(attrs).get("href") or ""
            self.keep(f"{href[1:]} " if href.startswith("#") else "")  # a cell says what its links lead to
        elif tag in READ:
            self.reading.append((tag, []))

    def handle_startendtag(self, tag, attrs) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.stack.pop()

    def handle_endtag(self, tag) -> None:
        if tag in READ and any(open_tag == tag for open_tag, _ in self.reading):
            while self.reading:
                ended, pieces = self.reading.pop()
                self.read(ended, "\n".join(" ".join(line.split()) for line in "".join(pieces).split("\n")).strip())
                if ended == tag:
                    break
        for position in range(len(self.stack) - 1, -1, -1):
            if self.stack[position][0] == tag:
                del self.stack[position:]
                return

    def handle_data(self, data) -> None:
        if any(tag == "style" for tag, _ in self.stack[-1:]):
            return
        data = data.replace("\u2400", "\0")  # HTML has no NUL, so the page shows the sign for it
        self.pieces.append(data)
        self.keep(data)
        name = next((name for _, name in reversed(self.stack) if name), None)
        (self.own.setdefault(name, []) if name else self.loose).append(data)

    def keep(self, data: str) -> None:
        for _, pieces in self.reading:
            pieces.append(data)

    def read(self, tag: str, text: str) -> None:
        if tag == "title":
            self.title = text
        elif tag == "dt":
            self.label = text
        elif tag == "dd":
            self.figures.append((self.label, text))
        elif tag == "small":
            self.number = text
        elif tag == "summary" and self.number and text.endswith(self.number):
            self.figures.append((text.removesuffix(self.number).strip(), self.number))
        elif tag in ("td", "th") and self.tables and self.tables[-1]:
            self.tables[-1][-1].append(text)
        self.number = text if tag == "small" else ""

    def text(self) -> str:
        return " ".join("".join(self.pieces).split())


class Page:
    def __init__(self, path: Path):
        self.broken: list[tuple[str, str]] = []
        self.spans: list[tuple[int, int]] = []
        self.index: dict | None = None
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
            elif INDEX.search(match[0]):
                self.index = self.read_index(match.end(), stop)
            at = end.end() if end else len(self.data)
        self.static.feed(self.data[at:].decode("utf-8", "replace"))
        self.static.close()

    def contains(self, text: str) -> bool:
        return self.data.find(text.encode()) >= 0

    def read_index(self, start: int, stop: int) -> dict:
        """What the page knows about agents and workflows beside their nodes. A damaged one says nothing."""
        try:
            value = json.loads(gzip.decompress(base64.b64decode(self.data[start:stop], validate=False)))
        except (ValueError, OSError, EOFError):
            value = None
        return value if isinstance(value, dict) else {}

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
        self.old: dict[int, dict[int, object]] = {}
        self.header: dict = {}
        self.ended = False
        self.redactions: dict[str, int] = {}
        for item in self.lines(path):
            kind = item.get("k")
            if kind == "header":
                self.header = item
            elif kind == "source":
                self.sources[item["i"]] = item
            elif kind == "event" and item.get("old"):
                self.old.setdefault(item["s"], {})[item["n"]] = item.get("row")
            elif kind == "event":
                self.digests.setdefault(item["s"], []).append(item.get("h"))
            elif kind == "end":
                self.ended = True
                self.redactions = item.get("redactions") or {}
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
