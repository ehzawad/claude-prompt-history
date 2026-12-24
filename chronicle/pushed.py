"""The refs that a push changed, from the lines that git printed.

A fetch prints the same lines below "From <where>" as a push does below "To <where>". Where a pipe may have cut that line
off, the form tells: a fetch fills up its names to one width, of ten bytes or more, and puts two spaces before a remark,
and a push does neither. So only the line of a long name can be of either, and for that one the lines beside it count.
"""

from __future__ import annotations

import re

_HEAD = re.compile(r"(To|From) \S|Everything up-to-date$")
_REF = re.compile(r"[ \t*+!=-]*(\[[^]]+\]|[0-9a-f]+\.{2,3}[0-9a-f]+|branch|tag)\s+(\S+)(\s+)-> (\S+)( *)")
_PUSH, _FETCH = re.compile(r"\bpush\b"), re.compile(r"\b(?:fetch|pull|remote update)\b")
_CUTS = re.compile(r"(?<!\|)\|(?!\|)|\b(?:tail|grep)\b")



def refs(printed: str, command: str) -> list[str]:
    heads = [head[1] or "To" for head in map(_HEAD.match, printed.splitlines()) if head]
    pushes, fetches = ([word.start() for word in words.finditer(command)] for words in (_PUSH, _FETCH))
    push_is_cut, fetch_is_cut = (len(at) > heads.count(head) and _CUTS.search(command, at[0]) is not None
                                 for at, head in ((pushes, "To"), (fetches, "From")))
    push_is_later = bool(pushes and fetches) and fetches[0] < pushes[-1]
    fetch_is_later = bool(pushes and fetches) and pushes[0] < fetches[-1]
    # Whether a fetch printed a line below this head, or below none. None where only the lines beside it tell.
    rule = {"From": None if push_is_cut and push_is_later else True,
            "To": None if fetch_is_cut and fetch_is_later else False,
            "": None if push_is_cut == fetch_is_cut else fetch_is_cut}
    found: dict[str, None] = {}
    remotes: set[str] = set()  # "origin/" and the like, which fetches have written to so far
    head, lines = "", []
    for line in [*printed.splitlines(), ""]:
        if ref := _REF.match(line):
            lines.append(ref.groups())
        elif not line[:1].isspace():
            said = [_by_form(*ref) for ref in lines]
            if head and said and said[0] is None:
                said[0] = head == "From"
            said = [rule[head] if one is None else one for one in said]
            for (what, _, _, target, _), fetched in zip(lines, _by_lines_beside(lines, said, push_is_later, remotes)):
                if not fetched and (".." in what or what.startswith("[new ")):
                    found[target] = None
            if starts := _HEAD.match(line):
                head = starts[1] or ""
            elif push_is_cut or fetch_is_cut:  # what follows may have lost its own
                head = ""
            lines = []
    return list(found)


def _by_form(what: str, name: str, gap: str, target: str, space: str) -> bool | None:
    """Whether a fetch printed the line. None when a push may have printed it as well."""
    if len(gap) > 1 or len(space) > 1 or what == "[new ref]" or target == "FETCH_HEAD" or "*" in name + target:
        return True
    return False if len(name.encode()) < 10 or space else None


def _by_lines_beside(lines: list[tuple[str, ...]], said: list[bool | None], push_is_later: bool, remotes: set[str]) -> list[bool]:
    """The same with an answer for every line of a block."""
    column, above = 0, ""  # the width that the fetch gives its names, and where the line before wrote to
    for at, (what, name, gap, target, _) in enumerate(lines):
        size = len((name + gap).encode()) - 1
        into = ("tag" if what == "[new tag]" else target.removesuffix(name) if target.endswith(name)
                else target.partition("/")[0] + "/")
        tracks = target.endswith(f"/{name}") and into in (remotes or {into})
        if said[at] is None:
            below = at > 0 and said[at - 1]
            if (below or push_is_later) and next((one for one in said[at + 1:] if one is not None), False):
                said[at] = True
            elif below:
                # Out of the column sticks only what makes a line of 80 characters or more.
                fits = size == column or not column or 21 + size + 4 + len(target) >= 80
                said[at] = fits and (tracks or into == above) or size == column and into == "tag"
            else:
                said[at] = tracks
        if said[at]:
            column = size if len(gap) > 1 else column
            remotes |= {into} if tracks else set()
        above = into
    return said
