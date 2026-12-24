"""Recognise values that may not be kept: by a keyed hash, and by where their longest word stands, to find them in a text."""
from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from collections.abc import Iterable, Iterator

type Print = tuple[int, int, int, str]  # characters before the longest word, in it and after it, and the hash

_WORD = re.compile(r"[0-9A-Za-z]+")
_NEAR = 64  # characters on each side of the word that the hash covers


def prints_of(values: Iterable[str], key: str) -> set[Print]:
    found = set()
    for value in values:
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
        """The values that stand in a text or, after an escape such as \\n, in JSON."""
        for word in self._words.finditer(text) if self._words else ():
            start, end = word.span()
            escape = 0 if text[start - 1:start] != "\\" else 5 if text[start] == "u" else 1
            for at in {start, start + escape}:
                for before, _, after, digest in self._prints.get(end - at, ()):
                    if at >= before and _hash(text, at, end, before, after, self._key) == digest:
                        yield text[at - before:end + after]


def _hash(text: str, start: int, end: int, before: int, after: int, key: str) -> str:
    near = text[start - min(before, _NEAR):end + min(after, _NEAR)]
    return hashlib.blake2b(near.encode("utf-8", "surrogatepass"), digest_size=8, key=key.encode()[:64]).hexdigest()
