"""How the rows of a transcript hang together, and which of them the user went back from."""
from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
from collections.abc import Iterable
from typing import NamedTuple


class Link(NamedTuple):
    uuid: str
    parent: str | None  # parentUuid, or logicalParentUuid across a compaction
    prompt: bool  # whether the row starts a turn and is no attachment, such as what was typed while Claude worked
    reply: str = ""  # the id of the reply that the row is part of
    turn: bool = False  # whether the row is a turn, even one that came while Claude worked on another
    old: bool = False  # whether the row is no longer in the file


def turns_above(links: dict[int, Link]) -> dict[int, int | None]:
    """For each row, by its place in the file, the nearest turn on the way up from it.

    A row that names none that is there goes on from the one before it. Rows that are no longer in the file
    may go on from those that are, but not the other way round. What was typed while Claude worked hangs on the
    result of one call, and the next reply maybe on that of another call of the same reply: it answers both.
    Once a reply hangs on it, one that does not comes from a branch without it.
    """
    above: dict[int, int | None] = {}
    after: dict[int, str] = {}  # the reply that a row is part of or follows from
    meanwhile: dict[tuple[str, bool], int] = {}  # what was typed last after a reply, by whether old rows count
    copies: dict[tuple[str, bool], int] = {}  # the last row with a uuid, by whether old ones count
    last: dict[bool, int] = {}
    for place, link in links.items():
        parent = copies.get((link.parent or "", link.old), last.get(link.old))
        above[place] = parent if parent is None or links[parent].turn else above[parent]
        before = "" if parent is None or links[parent].prompt else after[parent]
        after[place] = link.reply or before
        if link.reply and before != link.reply:
            typed = meanwhile.get((before, link.old), above[place])
            if typed == above[place]:
                for old in {True, link.old}:
                    meanwhile.pop((before, old), None)
            above[place] = typed
        for old in {True, link.old}:
            copies[link.uuid, old] = last[old] = place
            if before and link.turn and not link.prompt:
                meanwhile[before, old] = place
    return above


def rewound(links: list[Link], noted: tuple[int, str] | None = None) -> set[int]:
    """Positions of the rows on abandoned branches, for rows in file order.

    The path up from where the conversation goes on is live, but so are rows beside it,
    such as the results of parallel calls. A side branch was abandoned if it starts with a prompt,
    if a later prompt took its place, or if it has a reply of its own, which was then asked for again.
    Nobody knows that of a branch that begins below a row that is lost, so all of it is live.

    `noted` is what Claude Code itself wrote down as the last row of the conversation,
    after the number of rows that stood before that note.
    """
    places: dict[str, list[int]] = defaultdict(list)
    for position, link in enumerate(links):
        places[link.uuid].append(position)

    # Compaction writes rows again under the same uuid, so a parent is the copy just before its child.
    # Looking only backwards also keeps a cycle of parents from looping.
    def before(position: int, uuid: str | None) -> int | None:
        copies = places.get(uuid or "", [])
        index = bisect_left(copies, position)
        return copies[index - 1] if index else None

    parents = [before(position, link.parent) for position, link in enumerate(links)]
    # The session went on from the row before one that names a row which is not there.
    lost = {position for position, link in enumerate(links) if position and link.parent and parents[position] is None}
    above = [position - 1 if position in lost else parent for position, parent in enumerate(parents)]
    tip = _last(links, above, range(noted[0] if noted else len(links)), None)
    if noted:
        leaf = before(*noted)
        if leaf is not None and noted[1] not in {links[position].uuid for position in _path(above, tip)}:
            # The note is sometimes older than the rows before it, so what follows from the row it names counts.
            below = {leaf}
            below.update(position for position in range(leaf + 1, noted[0]) if above[position] in below)
            tip = _last(links, above, sorted(below - {leaf}), leaf)
        tip = _last(links, above, range(noted[0], len(links)), tip)

    path = set(_path(above, tip))
    live = {links[position].uuid for position in path}
    replies = {links[position].reply for position in path} | {""}
    children: dict[int | None, list[int]] = defaultdict(list)
    for position in path:
        children[above[position]].append(position)

    answered: set[int | None] = set()  # rows with a reply of their own on their branch
    for position in reversed(range(len(links))):
        if links[position].reply not in replies or position in answered:
            answered |= {position, parents[position]}

    gone: set[int] = set()
    loose: set[int] = set()  # on a branch whose beginning is lost
    for position, link in enumerate(links):
        parent = parents[position]
        if link.uuid in live:
            continue
        if parent in loose or position in lost:
            loose.add(position)
        elif parent in gone or link.prompt or parent is not None and position in answered \
                or any(child > position and links[child].prompt for child in children[parent]):
            gone.add(position)
    return gone


def _last(links: list[Link], above: list[int | None], positions: Iterable[int], tip: int | None) -> int | None:
    """Where the conversation goes on after these rows. A late remark or result beside it does not move that place."""
    for position in positions:
        if links[position].prompt or links[position].reply or above[position] == tip:
            tip = position
    return tip


def _path(above: list[int | None], position: int | None) -> Iterable[int]:
    while position is not None:
        yield position
        position = above[position]
