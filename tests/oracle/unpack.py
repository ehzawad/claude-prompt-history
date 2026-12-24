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
DATA = re.compile(r"data-(seg|thread|first)\s*=\s*[\"']?([^\"'\s>]*)")
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}


def one_line(text: str) -> str:
    return " ".join(text.split())


class Element:
    """An element of the static part, with its strings and the elements inside it in order."""
    __slots__ = ("tag", "attrs", "outer", "parts")

    def __init__(self, tag: str, attrs: dict[str, str], outer: Element | None):
        self.tag, self.attrs, self.outer = tag, attrs, outer
        self.parts: list[str | Element] = []

    @property
    def id(self) -> str:
        return self.attrs.get("id", "")

    def around(self):
        """Every element this one stands in, the nearest first."""
        outer = self.outer
        while outer:
            yield outer
            outer = outer.outer

    def owner(self) -> str:
        """The nearest id, under which a reader finds this element."""
        return self.id or next((outer.id for outer in self.around() if outer.id), "")

    def all(self, own: bool = False):
        """The elements inside, in document order. With `own` those with an id are left out, and what is in them."""
        for part in self.parts:
            if isinstance(part, Element) and not (own and part.id):
                yield part
                yield from part.all(own)

    def raw(self) -> str:
        return "\n" if self.tag == "br" else "".join(
            part if isinstance(part, str) else part.raw() for part in self.parts)

    def lines(self) -> str:
        return "\n".join(map(one_line, self.raw().split("\n"))).strip()

    def words(self) -> str:
        """The strings that stand directly in this element."""
        return one_line(" ".join(part for part in self.parts if isinstance(part, str)))


class Static(HTMLParser):
    """The part of the page that needs no script."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = self.at = Element("", {}, None)

    def handle_starttag(self, tag, attrs) -> None:
        element = Element(tag, {name: value or "" for name, value in attrs}, self.at)
        self.at.parts.append(element)
        if tag not in VOID:
            self.at = element

    def handle_endtag(self, tag) -> None:
        for element in (self.at, *self.at.around()):
            if element.tag == tag:
                self.at = element.outer
                return

    def handle_data(self, data) -> None:
        if self.at.tag != "style":
            self.at.parts.append(data)

    def finish(self) -> None:
        self.close()
        self.elements = list(self.root.all())
        self.by_id = {element.id: element for element in reversed(self.elements) if element.id}
        self.title = next((element.lines() for element in self.elements if element.tag == "title"), "")
        # Rows of cells for each table, the head first.
        self.tables = [[[cell.lines() for cell in row.all() if cell.tag in ("td", "th")]
                        for row in table.all() if row.tag == "tr"] for table in self.elements if table.tag == "table"]
        # (label, value) of every definition, and of every heading "Label <small>number</small>" that can be opened.
        self.figures, label = [], ""
        for element in self.elements:
            if element.tag == "dt":
                label = element.lines()
            elif element.tag == "dd":
                self.figures.append((label, element.lines()))
            elif element.tag == "summary" and (small := [part for part in element.all() if part.tag == "small"]):
                self.figures.append((element.words(), small[-1].lines()))

    def own(self, name: str) -> str:
        """What stands under an id, without what stands under the ids inside it. Without a name, what stands under none."""
        top = self.by_id[name] if name else self.root
        return one_line(" ".join([top.words(), *(element.words() for element in top.all(own=True))]))


class Page:
    def __init__(self, path: Path):
        self.broken: list[tuple[str, str]] = []
        self.spans: list[tuple[int, int]] = []
        # What the tag of each segment says it holds: its number, its thread and the place of its first node there.
        self.labels: list[dict[str, str]] = []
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
                self.labels.append(dict(DATA.findall(match[0].decode("utf-8", "replace"))))
            elif INDEX.search(match[0]):
                self.index = self.read_index(match.end(), stop)
            at = end.end() if end else len(self.data)
        self.static.feed(self.data[at:].decode("utf-8", "replace"))
        self.static.finish()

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

