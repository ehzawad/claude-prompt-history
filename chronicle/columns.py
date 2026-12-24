"""Find secrets that stand below their name: in a column of a table, of CSV, or of INSERT INTO users (...) VALUES (...)."""
from __future__ import annotations

import re
from collections.abc import Iterator
from itertools import chain

from .judge import ANY, MIXED, PASSWORD, RANDOM, kind_of
from .syntax import BREAK, CLOSE, LINE_BREAK, QUOTED, SPACE

_INSERTED = re.compile(rf"(?i){CLOSE}(?:,[^()]{{0,400}})?\){SPACE}{{0,20}}values(?={SPACE}{{0,20}}\()")
_STRING = r"'(?:[^'\\]|\\.)*'"
_CELL = re.compile(rf"(?:{_STRING}|\((?:{_STRING}|[^()'])*\)|[^,'()])+")
_ROW = re.compile(rf",?{SPACE}{{0,20}}\(((?:{_CELL.pattern}|,)*)\)")
_HEAD = re.compile(rf"[ \"'`*\\]*(?:[|\u2502,\t]| {{2}}|(?<=\\)[tnr]|{BREAK})")
_RULE = re.compile(r"(?:[\s|+:=\u2500-\u257f-]|\\{1,16}u25[0-7][0-9a-f])+")
_TITLE = re.compile(r"[ \"'`*\\]*[A-Za-z_][\w -]*[ \"'`*\\]*$")
_WIDE = re.compile(r" {2,}")
_CELL_ALONE = re.compile(r" *([^\s\"'`\\]+)(?=  | ?$|[\"\\])")
_TEXT_END = re.compile(r"\\*\"")  # of the text in JSON that holds the table
_AROUND = " \t\"'`*\\"

Value = tuple[int, int, int]  # start, end, and how much it must look like a secret


def is_inserted(text: str, end: int) -> bool:
    return bool(_INSERTED.match(text, end))


def inserted(text: str, start: int, end: int) -> Iterator[Value]:
    """The values of INSERT INTO users (name, password) VALUES ('dana', '...'). The name stands from start to end."""
    head = _INSERTED.match(text, end)
    if not head:
        return
    before = text[max(0, start - 500):start]
    place, at = before[before.rfind("(") + 1:].count(","), head.end()
    while row := _ROW.match(text, at):
        cells = list(_CELL.finditer(text, *row.span(1)))
        if place < len(cells):
            yield from ((*quoted.span(2 if quoted[1] else 4), ANY) for quoted in QUOTED.finditer(text, *cells[place].span()))
        at = row.end()


def in_column(text: str, start: int, end: int) -> Iterator[Value]:
    """The values in the lines under a name that is the head of a column."""
    line_end = LINE_BREAK.search(text, end, end + 500) if _HEAD.match(text, end) else None
    if not line_end:
        return
    breaks = [found.span() for found in LINE_BREAK.finditer(text, max(0, start - 500), start)]
    line_start = breaks[-1][1] if breaks else 0
    head = text[line_start:line_end.start()]
    separator = next((mark for mark in ("|", "\u2502", "\t", "\\t", ",") if mark in head), "")
    if separator:
        yield from _separated(text, start - line_start, end - start, head, separator, line_end)
    else:
        yield from _aligned(text, start - line_start, end - start, head, line_end)


def _separated(text: str, start: int, size: int, head: str, separator: str, end: re.Match) -> Iterator[Value]:
    cells, name = head.split(separator), head[start:start + size]
    place = head.count(separator, 0, start)
    if cells[place].strip(_AROUND) != name and (place or not cells[0].strip(_AROUND).endswith(f'"{name}')):
        return
    if separator not in "|\u2502" and not (_TITLE.search(cells[0]) and all(map(_TITLE.match, cells[1:]))):
        return
    ruled, least = False, MIXED if kind_of(name) == PASSWORD else RANDOM
    for at, line in _lines(text, end):
        row = line.split(separator)
        if _RULE.fullmatch(line):
            ruled = True
        elif len(row) != len(cells) or not ruled and separator in "|\u2502" and " " in line or kind_of(row[place]):
            return  # the end of the table, or the name is no head
        elif value := _TEXT_END.split(row[place].strip(_AROUND))[0]:
            at += sum(map(len, row[:place])) + place * len(separator) + row[place].index(value)
            yield at, at + len(value), least


def _aligned(text: str, start: int, size: int, head: str, end: re.Match) -> Iterator[Value]:
    """A table without lines between its columns, as psql and sqlite3 print one: its values begin below the heads."""
    margin = head.rfind('"', 0, start) + 1  # the table is a text in JSON
    heads = _WIDE.split(head[margin:].strip())
    if head[start:start + size] not in heads:
        return
    lines = _lines(text, end)
    first = next(lines)
    ruled = len(first[1].strip()) > 3 and bool(_RULE.fullmatch(first[1]))
    if not ruled and (len(heads) < 2 or not all(map(_TITLE.match, heads))):
        return
    left = 0 if len(heads) == 1 else start - margin
    for at, line in lines if ruled else chain([first], lines):
        cell = _CELL_ALONE.match(line, left)
        if not cell or left and line[left - 1] != " " or len(_WIDE.split(line.strip())) != len(heads):
            return
        yield at + cell.start(1), at + cell.end(1), MIXED if ruled and kind_of(head[start:start + size]) == PASSWORD else RANDOM


def _lines(text: str, end: re.Match | None) -> Iterator[tuple[int, str]]:
    """(start, line) of each line behind a line break."""
    while end:
        at = end.end()
        end = LINE_BREAK.search(text, at)
        yield at, text[at:end.start() if end else len(text)]
