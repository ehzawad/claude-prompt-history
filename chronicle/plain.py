"""Text in the form in which it is searched for secrets.

JSON, HTML and the shell write some characters in other ways than they are meant, which would hide a secret.

A backslash before a quote, a tab or a line break stays: it tells which text a quote belongs to.
"""
from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Callable, Iterator

_MARKS = ("\\/", "\\u00", "\\\n", "\\\r", "\\\\\\n", "\\\\\\r", " `", " ^", "&quot;", "&amp;", "&lt;", "&#")
_HTML = {"amp": "&", "quot": '"', "lt": "<", "gt": ">", "apos": "'", "#39": "'", "#x27": "'", "#34": '"'}
# Each alternative begins with a plain character, which makes the search fast.
_ESCAPED = re.compile(
    r"\\(?<!\\\\)(?:"
    r"\\*(?:(?P<slash>/)|u00(?P<code>[2-7][0-9a-fA-F]))"
    # A command that goes on in the next line. Inside JSON each backslash is doubled, once or more often.
    r"|\r?\n|(?:\\{2}|\\{5}|\\{11})(?:r\\+)?n)"
    r"|&(?P<html>" + "|".join(_HTML) + r");"
    r"|`(?<=[ \t]`)(?:\r?\n|\\+n)|\^(?<=[ \t]\^)(?:\r?\n|\\+n)")


def plain(text: str) -> tuple[str, Callable[[int], int]]:
    """The text without such escapes, and what tells where a place in it stands in the text as it was."""
    if not any(mark in text for mark in _MARKS):
        return text, int
    out, at, size, places, shifts = [], 0, 0, [0], [0]
    for escaped in _ESCAPED.finditer(text):
        out += text[at:escaped.start()], _meant(escaped)
        size += escaped.start() - at + 1
        at = escaped.end()
        places.append(size)
        shifts.append(at - size)
    out.append(text[at:])
    return "".join(out), lambda place: place + shifts[bisect_right(places, place) - 1]


def _meant(escaped: re.Match) -> str:
    if escaped["code"]:
        return chr(int(escaped["code"], 16))
    return escaped["slash"] or _HTML.get(escaped["html"], " ")


def flat(text: str) -> bytes:
    """One byte for each character: bytes are much faster to search than text."""
    return text.encode("latin-1", "replace")


def places(data: bytes, mark: bytes) -> Iterator[int]:
    at = data.find(mark)
    while at >= 0:
        yield at
        at = data.find(mark, at + len(mark))
