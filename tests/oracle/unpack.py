"""Unpacks a detail.html and a record.jsonl.gz as the specification describes them."""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
import mmap
import re
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path

from unmasked import forms_in

SCRIPT = re.compile(rb"<script\b[^>]*>", re.I)
# A page may end with the hash of all that is above, so that anybody can tell whether it is whole.
SEAL = b"<!-- SHA-256 of all above: "
SCRIPT_END = re.compile(rb"</script\s*>", re.I)
INERT = re.compile(rb"type\s*=\s*[\"']?application/x-chronicle", re.I)
INDEX = re.compile(rb"\bid\s*=\s*[\"']?index\b", re.I)
DATA = re.compile(r"data-(seg|thread|first)\s*=\s*[\"']?([^\"'\s>]*)")
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}


def one_line(text: str) -> str:
    return " ".join(text.split())


def drawable(text: str) -> str:
    """HTML has no NUL, so the page shows the sign for it."""
    return text.replace("\0", "\u2400")


def in_lines(text: str) -> list[str]:
    """The lines a reader sees, without empty ones."""
    return [line for line in map(one_line, text.split("\n")) if line]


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

    def raw(self, targets: bool = False) -> str:
        """The text. With `targets` a link inside the page is what it leads to."""
        if targets and self.tag == "a" and self.attrs.get("href", "").startswith("#"):
            return self.attrs["href"][1:]
        return "\n" if self.tag == "br" else "".join(
            part if isinstance(part, str) else part.raw(targets) for part in self.parts)

    def lines(self, targets: bool = False) -> str:
        return "\n".join(map(one_line, self.raw(targets).split("\n"))).strip()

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
        self.tables = [[[cell.lines(targets=True) for cell in row.all() if cell.tag in ("td", "th")]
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
        # Secrets that show themselves by their form, by the part of the page they stand in.
        self.unmasked: dict[str, Counter] = {}
        self.static = Static()
        with open(path, "rb") as handle:
            self.data = mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ)
        at = 0
        while match := SCRIPT.search(self.data, at):
            self.read_static(at, match.start())
            end = SCRIPT_END.search(self.data, match.end())
            stop = end.start() if end else len(self.data)
            if INERT.search(match[0]):
                self.spans.append((match.end(), stop))
                self.labels.append(dict(DATA.findall(match[0].decode("utf-8", "replace"))))
            elif INDEX.search(match[0]):
                self.index = self.read_index(match.end(), stop)
            at = end.end() if end else len(self.data)
        self.read_static(at, len(self.data))
        self.static.finish()

    def read_static(self, start: int, stop: int) -> None:
        self.unmasked[f"byte {start}"] = forms_in(self.data[start:stop])
        self.static.feed(self.data[start:stop].decode("utf-8", "replace"))

    def is_whole(self) -> bool:
        end = self.data.rfind(SEAL)
        return end < 0 or self.data[end + len(SEAL):][:64] == hashlib.sha256(self.data[:end]).hexdigest().encode()

    def contains(self, text: str) -> bool:
        return self.data.find(text.encode()) >= 0

    def read_index(self, start: int, stop: int) -> dict:
        """What the page knows about agents and workflows beside their nodes. A damaged one says nothing."""
        try:
            body = gzip.decompress(base64.b64decode(self.data[start:stop], validate=False))
            self.unmasked["index"] = forms_in(body)
            value = json.loads(body)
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
            if f"segment {number}" not in self.unmasked:
                self.unmasked[f"segment {number}"] = forms_in(body)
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

