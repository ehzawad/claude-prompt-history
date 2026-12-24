"""Recognise values that may not be kept: by a keyed hash, and by where their longest word stands, to find them in a text."""
from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from collections.abc import Iterable, Iterator

from .plain import on_one_line

type Print = tuple[int, int, int, str]  # characters before the longest word, in it and after it, and the hash

_WORD = re.compile(r"[0-9A-Za-z]+")
_NEAR = 64  # characters on each side of the word that the hash covers


def prints_of(values: Iterable[str], key: str) -> set[Print]:
    found = set()
    for value in map(on_one_line, values):
        if word := max(_WORD.finditer(value), key=lambda word: len(word[0]), default=None):
            before, after = word.start(), len(value) - word.end()
            found.add((before, len(word[0]), after, _hash(value, *word.span(), before, after, key)))
    return found


class Finder:
    """Finds the values again that some prints were made of."""

    def __init__(self, prints: Iterable[Print], key: str):
        self._key = key
        self._prints: dict[int, list[Print]] = defaultdict(list)  # by the length of the word
        for one in prints:
            self._prints[one[1]].append(one)
        self._words = re.compile(rf"[0-9A-Za-z]{{{min(self._prints)},}}+") if self._prints else None

    def values_in(self, text: str) -> Iterator[str]:
        """The values that stand in a text, also in JSON and in colour."""
        text = on_one_line(text) if self._words else ""
        for word in self._words.finditer(text) if text else ():
            start, end = word.span()
            for before, _, after, digest in self._prints.get(end - start, ()):
                if start >= before and _hash(text, start, end, before, after, self._key) == digest:
                    yield text[start - before:end + after]


def _hash(text: str, start: int, end: int, before: int, after: int, key: str) -> str:
    near = text[start - min(before, _NEAR):end + min(after, _NEAR)]
    return hashlib.blake2b(near.encode("utf-8", "surrogatepass"), digest_size=8, key=key.encode()[:64]).hexdigest()
