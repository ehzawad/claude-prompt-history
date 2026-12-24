"""Which rows of a transcript the user went back from."""
from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
from collections.abc import Iterable
from typing import NamedTuple


class Link(NamedTuple):
    uuid: str
    parent: str | None  # parentUuid, or logicalParentUuid across a compaction
    prompt: bool  # whether the row starts a turn
    reply: str = ""  # the id of the reply that the row is part of


def rewound(links: list[Link], noted: tuple[int, str] | None = None) -> set[int]:
    """Positions of the rows on abandoned branches, for rows in file order.

    The path up from where the conversation goes on is live, but so are rows beside it,
    such as the results of parallel calls. A side branch was abandoned only if a later row
    took its place, and one of the two starts a turn or the branch has a reply of its own,
    which was then asked for again.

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
    tip = _last(links, parents, range(noted[0] if noted else len(links)), None)
    if noted:
        leaf = before(*noted)
        # The note may leave out remarks that follow the last message.
        if leaf is not None and noted[1] not in {links[position].uuid for position in _path(parents, tip)}:
            tip = leaf
        tip = _last(links, parents, range(noted[0], len(links)), tip)

    path = set()
    while tip is not None:
        path.add(tip)
        if parents[tip] is None and links[tip].parent and tip:
            parents[tip] = tip - 1  # the row it names is lost, but the session went on
        tip = parents[tip]
    live = {links[position].uuid for position in path}
    replies = {links[position].reply for position in path} | {""}
    children: dict[int | None, list[int]] = defaultdict(list)
    for position in path:
        children[parents[position]].append(position)

    answered: set[int | None] = set()  # rows with a reply of their own on their branch
    for position in reversed(range(len(links))):
        if links[position].reply not in replies or position in answered:
            answered |= {position, parents[position]}

    gone: set[int] = set()
    for position, link in enumerate(links):
        if link.uuid in live:
            continue
        parent = parents[position]
        if parent in gone:
            gone.add(position)
        elif parent is None or links[parent].uuid in live:
            later = [child for child in children[parent] if child > position]
            if later and (link.prompt or any(links[child].prompt for child in later)
                          or parent is not None and position in answered):
                gone.add(position)
    return gone


def _last(links: list[Link], parents: list[int | None], positions: Iterable[int], tip: int | None) -> int | None:
    """Where the conversation goes on after these rows. A late remark or result beside it does not move that place."""
    for position in positions:
        link, parent = links[position], parents[position]
        if link.prompt or link.reply or parent == tip or parent is None and link.parent:
            tip = position
    return tip


def _path(parents: list[int | None], position: int | None) -> Iterable[int]:
    while position is not None:
        yield position
        position = parents[position]
