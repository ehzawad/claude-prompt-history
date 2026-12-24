r"""Text in the form in which it is searched for secrets.

JSON, HTML, addresses, the shell and terminals write some characters in other ways than they are meant, which would hide
a secret: "\n" and "\t" become a break and a tab, a command that goes on in the next line becomes one line, "&amp;" and
"%26" become "&", and colours go away.

A backslash before a quote stays: it tells which text the quote belongs to.
"""
from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterator

type Place = Callable[[int, int], tuple[int, int]]

# Breaks and tabs, which become as many characters as they were. "\token" in a path begins with no tab.
_WHITE = re.compile(
    r"\\(?<!\\\\)(?P<more>\\*+)(?:(?:r\\++)?(?P<n>n)|r|(?P<t>t)(?!oken)|\r?\n)"
    r"|\r\n?|\xa0|`(?<=[ \t]`)(?:\r?\n|\\+n)|\^(?<=[ \t]\^)(?:\r?\n|\\+n)")

# By its first character, what every text has that is written in another way than it is meant.
_MARKS = {"\x1b": ("\x1b",), "\\": ("\\/", "\\u", "\\x1", "\\033", "\\e[", "\\&", "\\?", "\\="),
          "&": ("&quot;", "&amp;", "&lt;", "&gt;", "&apos;", "&#"), "%": ("%26", "%3", "%25"), "^": ("^[[",)}
_HTML = {"amp": "&", "quot": '"', "lt": "<", "gt": ">", "apos": "'", "#39": "'", "#x27": "'", "#34": '"'}
_STYLE = r"\[[\d;?]{0,20}[A-Za-z]"
_ESCAPED = re.compile(
    rf"\x1b(?:{_STYLE}|\][^\x07\x1b]{{0,2000}}(?:\x07|\x1b\\)|\([0AB])|\^\[{_STYLE}"
    rf"|\\(?<!\\\\)\\*(?:(?P<sign>[/&?=])|(?:u001b|x1b|033|e){_STYLE}|u(?P<code>(?!00[89]|d[89a-f])[0-9a-f]{{4}}))"
    r"|&(?P<html>" + "|".join(_HTML) + r");"
    r"|(?P<address>%(?:25)*3a%(?:25)*2f%(?:25)*2f[^\s\"'<>&\\]*)"
    r"|%(?:25)*(?P<percent>26|3[df])(?=[\w%/.-])", re.I)
_BEFORE_QUOTE = re.compile(r"(?<!\\)\\++(?=[\"'])")
_BACKSLASHES = re.compile(r"\\{2,}")
_LOOSE = {" ": r"\s+", "\\": r"(?<!\\)\\++", '"': r'(?<!\\)\\*+"', "'": r"(?<!\\)\\*+'"}
_PERCENT = re.compile(r"%(?:25)*([2-7][0-9a-fA-F])")
_OF_ADDRESS = ":/?#[]@&=+"


def plain(text: str) -> tuple[str, Place]:
    """The text as it is meant, and what tells where a part of it stands in the text as it was."""
    if "\\" in text or "\r" in text or "\xa0" in text or "`\n" in text or "^\n" in text:
        text = _WHITE.sub(_white, text)
    if not any(first in text and any(mark in text for mark in marks) for first, marks in _MARKS.items()):
        return text, lambda start, end: (start, end)
    out, at, size, before, after, shifts = [], 0, 0, [], [], [0]
    for start, end, meant in _escapes(text):
        out += text[at:start], meant
        before.append(size + start - at)
        size = before[-1] + len(meant)
        after.append(size)
        shifts.append(end - size)
        at = end
    out.append(text[at:])
    return "".join(out), lambda start, end: (
        start + shifts[bisect_right(after, start)], end + shifts[bisect_left(before, end)])


def _white(found: re.Match) -> str:
    if found["more"] is None:
        goes_on = found[0][0] in "`^\xa0"
    else:
        # JSON doubles a backslash each time: 1, 2, 4 or 8 before an "n" are a break. Any more end the line of a command.
        slashes = 1 + len(found["more"])
        goes_on = found[0][-1] == "\n" or bool(found["n"]) and slashes & (slashes - 1) > 0
    return (" " if goes_on else "\t" if found["t"] else "\n").rjust(len(found[0]))


def _escapes(text: str) -> Iterator[tuple[int, int, str]]:
    """(start, end, what is meant) of each."""
    for found in _ESCAPED.finditer(text):
        if found["address"]:
            for code in _PERCENT.finditer(text, *found.span()):
                if (char := chr(int(code[1], 16))) in _OF_ADDRESS:
                    yield *code.span(), char
        elif code := found["code"] or found["percent"]:
            yield *found.span(), chr(int(code, 16)).replace("\xa0", " ")
        else:
            yield *found.span(), found["sign"] or _HTML.get((found["html"] or "").lower(), "")


def on_one_line(text: str) -> str:
    """The text as it is meant, to compare it with others.

    It has no breaks, which stand elsewhere wherever it is quoted or wrapped, and one backslash for many, but none before
    a quote: how many there are tells how often the text was put into JSON.
    """
    text = " ".join(plain(text)[0].split())
    return _BACKSLASHES.sub("\\\\", _BEFORE_QUOTE.sub("", text)) if "\\" in text else text


def anywhere(text: str) -> str:
    """A pattern that finds what `on_one_line` gave, however often it is put into JSON and wrapped."""
    return "".join(_LOOSE.get(char) or re.escape(char) for char in text)


def flat(text: str) -> bytes:
    """One byte for each character: bytes are much faster to search than text."""
    return text.encode("latin-1", "replace")


def places[T: (str, bytes)](data: T, mark: T) -> Iterator[int]:
    at = data.find(mark)
    while at >= 0:
        yield at
        at = data.find(mark, at + len(mark))
