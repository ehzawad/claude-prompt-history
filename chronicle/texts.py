"""Finds the rows whose text a request sent in a message of its own.

Reminders and prompts often travel joined, or as a copy that names no row, and the same text may
have been written many times. So the messages of a request are read from the last to the first:
each text belongs to the latest row that is still free and that stands before the reply which
follows the text in the request.
"""
from __future__ import annotations

from collections import defaultdict

from .bodies import unwrapped

_KEY = 8  # characters that sort the known texts, so that few have to be compared

type Place = tuple[int, dict]  # the position of a row in its transcript, and the node it became


class Texts:
    """What the rows of a transcript gave to the prompt. Rows are added in their order."""

    def __init__(self) -> None:
        self._places: dict[str, dict[str, list[Place]]] = defaultdict(dict)

    def add(self, text: str, position: int, node: dict) -> None:
        if text := unwrapped(text).strip():
            self._places[text[:_KEY]].setdefault(text, []).append((position, node))

    def places(self, text: str, end: int) -> list[Place]:
        return [place for place in self._places[text[:_KEY]][text] if place[0] < end]

    def split(self, text: str, end: int) -> list[str] | None:
        """`text` as the texts of rows before `end`, one after the other; None when that is not all of it."""
        found, rest = [], text.strip()
        while rest:
            known = [one for one, places in self._places.get(rest[:_KEY], {}).items()
                     if rest.startswith(one) and places[0][0] < end]
            if not known:
                return None
            found.append(max(known, key=len))
            rest = rest[len(found[-1]):].lstrip()
        return found


class Search:
    """The texts of one request, asked for from the last to the first."""

    def __init__(self, texts: Texts, end: int, branch: str):
        self._texts, self._end = texts, end
        self._branches = {"live", "inherited", branch}
        self._taken: dict[int, set[str]] = {}
        self.before = end  # where the reply stands that follows the next text to be asked for

    def find(self, text: str) -> list[dict]:
        """The text as references to nodes, or as itself when no rows hold exactly this."""
        known = self._texts.split(text, self._end)
        if known is None:
            return [{"text": text}]
        parts = []
        for one in reversed(known):
            position, node = max(self._texts.places(one, self._end), key=lambda place: (
                one not in self._taken.get(place[0], ()), place[1]["branch"] in self._branches,
                place[0] < self.before, place[0]))
            taken = self._taken.setdefault(position, set())
            if not taken or one in taken:  # else it is another text of a row that is listed already
                parts.append({"ref": node})
            taken.add(one)
        return parts[::-1]
