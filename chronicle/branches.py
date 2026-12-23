"""Which rows of a transcript the user went back from."""
from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
from typing import NamedTuple


class Link(NamedTuple):
    uuid: str
    parent: str | None  # parentUuid, or logicalParentUuid across a compaction
    prompt: bool  # whether the row starts a turn


def rewound(links: list[Link]) -> set[int]:
    """Positions of the rows on abandoned branches, for rows in file order.

    The path from the last row up is live, but so are rows beside it, such as the
    results of parallel calls. A side branch was abandoned only if a later row took
    its place and one of the two starts a turn.
    """
    places: dict[str, list[int]] = defaultdict(list)
    for position, link in enumerate(links):
        places[link.uuid].append(position)

    # Compaction writes rows again under the same uuid, so a parent is the copy just before its child.
    # Looking only backwards also keeps a cycle of parents from looping.
    def above(position: int) -> int | None:
        copies = places.get(links[position].parent or "", [])
        index = bisect_left(copies, position)
        return copies[index - 1] if index else None

    parents = [above(position) for position in range(len(links))]
    path, position = set(), len(links) - 1 if links else None
    while position is not None:
        path.add(position)
        if parents[position] is None and links[position].parent and position:
            parents[position] = position - 1  # the row it names is lost, but the session went on
        position = parents[position]
    live = {links[position].uuid for position in path}
    children: dict[int | None, list[int]] = defaultdict(list)
    for position in path:
        children[parents[position]].append(position)

    gone: set[int] = set()
    for position, link in enumerate(links):
        if link.uuid in live:
            continue
        parent = parents[position]
        if parent in gone:
            gone.add(position)
        elif parent is None or links[parent].uuid in live:
            later = [child for child in children[parent] if child > position]
            if later and (link.prompt or any(links[child].prompt for child in later)):
                gone.add(position)
    return gone
