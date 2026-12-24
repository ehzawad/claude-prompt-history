"""The refs that a push changed, from the lines that git printed.

A fetch prints the same lines below "From <where>" as a push does below "To <where>". Where a pipe may have cut that line
off, the form tells: a fetch fills up its names to one width, of ten bytes or more, and puts two spaces before a remark,
and a push does neither. So only the line of a long name can be of either. For that one count the lines beside it and what
the command names outside of a fetch: a push has to be told of a tag, and a fetch also brings those that nobody named.
"""

from __future__ import annotations

import re

_HEAD = re.compile(r"(To|From) \S|Everything up-to-date$")
_REF = re.compile(r"[ \t*+!=-]*(\[[^]]+\]|[0-9a-f]+\.{2,3}[0-9a-f]+|branch|tag)\s+(\S+)(\s+)-> (\S+)( *)")
_PUSH = re.compile(r"\bpush\b")
_PULL = re.compile(r"\bpull\b(?!/)")  # a fetch may name "pull/12/head"
_FETCH = re.compile(rf"(?:\bfetch\b|\bremote update\b|{_PULL.pattern})")
_ITS_WORDS = r"[^;&|\n]*"
_PUSH_OF_TAGS = re.compile(rf"{_PUSH.pattern}{_ITS_WORDS} --(?:follow-)?tags\b")
_NOT_SENT = re.compile(rf"{_FETCH.pattern}{_ITS_WORDS}|\brefs/(?:heads|tags)/")
_CUTS = re.compile(r"(?<!\|)\|(?!\|)|\b(?:tail|grep)\b")


def refs(printed: str, command: str) -> list[str]:
    heads = [head[1] or "To" for head in map(_HEAD.match, printed.splitlines()) if head]
    pushes, fetches = ([word.start() for word in words.finditer(command)] for words in (_PUSH, _FETCH))
    push_is_cut, fetch_is_cut = (len(at) > heads.count(head) and _CUTS.search(command, at[0]) is not None
                                 for at, head in ((pushes, "To"), (fetches, "From")))
    push_is_later = bool(pushes and fetches) and fetches[0] < pushes[-1]
    fetch_is_later = bool(pushes and fetches) and pushes[0] < fetches[-1]
    # What a pull says of its merge stands between the lines of its fetch and those of a push.
    push_may_follow = push_is_later and not _PULL.search(command)
    # Whether a fetch printed a line below this head, or below none. None where only names and the lines beside it tell.
    rule = {"From": None if push_is_cut and push_may_follow else True,
            "To": None if fetch_is_cut and fetch_is_later else False,
            "": None if push_is_cut == fetch_is_cut else fetch_is_cut}
    named = set(re.split(r"[\s'\"=+;&|()]+", _NOT_SENT.sub("", command)))
    found: dict[str, None] = {}
    remotes: set[str] = set()  # "origin/" and the like, which fetches have written to so far
    blocks = _blocks(printed, push_is_cut or fetch_is_cut)
    for number, (head, lines) in enumerate(blocks, 1):
        said = [_by_form(*ref) for ref in lines]
        if head and said[0] is None:
            said[0] = head == "From"
        said = [rule[head] if one is None else one for one in said]
        said = [False if one is None and (name if name == target else f"{name}:{target}") in named else one
                for one, (_, name, _, target, _) in zip(said, lines)]
        tags_are_sent = not fetches or _PUSH_OF_TAGS.search(command) is not None and (
            not push_is_later or number == len(blocks))
        _by_lines_beside(lines, said, push_is_later, tags_are_sent, remotes)
        found |= {target: None for (what, _, _, target, _), fetched in zip(lines, said)
                  if not fetched and (".." in what or what.startswith("[new "))}
    return list(found)


def _blocks(printed: str, is_cut: bool) -> list[tuple[str, list[tuple[str, ...]]]]:
    """The lines about refs that stand together, each time with the head above them."""
    blocks: list[tuple[str, list[tuple[str, ...]]]] = []
    head, together = "", False
    for line in printed.splitlines():
        if ref := _REF.match(line):
            if not together:
                blocks.append((head, []))
            blocks[-1][1].append(ref.groups())
            together = True
        elif not line[:1].isspace():
            together = False
            if starts := _HEAD.match(line):
                head = starts[1] or ""
            elif is_cut:  # what follows may have lost its own
                head = ""
    return blocks


def _by_form(what: str, name: str, gap: str, target: str, space: str) -> bool | None:
    """Whether a fetch printed the line. None when a push may have printed it as well."""
    if len(gap) > 1 or len(space) > 1 or what == "[new ref]" or target == "FETCH_HEAD" or "*" in name + target:
        return True
    return False if len(name.encode()) < 10 or space else None


def _by_lines_beside(lines: list[tuple[str, ...]], said: list[bool | None], push_is_later: bool, tags_are_sent: bool,
                     remotes: set[str]) -> None:
    """Answers what is open in `said`, for the lines of one block."""
    names = [len(name.encode()) for _, name, *_ in lines]
    sizes = [size + len(gap) - 1 for size, (_, _, gap, *_) in zip(names, lines)]
    column = next((size for name, size in zip(names, sizes) if size > name), 0)  # the width that the fetch gives its names
    above = ""  # where the line before wrote to
    for at, (what, name, _, target, _) in enumerate(lines):
        into = ("tag" if what == "[new tag]" else target.removesuffix(name) if target.endswith(name)
                else target.partition("/")[0] + "/")
        tracks = target.endswith(f"/{name}") and into in (remotes or {into})
        if said[at] is None:
            before, after = said[at - 1] if at else None, next((one for one in said[at + 1:] if one is not None), None)
            if after if push_is_later else before:
                said[at] = True
            elif (before if push_is_later else after) is False:
                said[at] = False
            elif into == "tag":  # the first name as wide as the column is the one that made it so wide
                said[at] = not tags_are_sent or sizes[at] == column and column not in names[:at]
            elif before:
                # Out of the column sticks only what makes a line of 80 characters or more.
                fits = sizes[at] == column or not column or 21 + sizes[at] + 4 + len(target) >= 80
                said[at] = fits and (tracks or into == above)
            else:
                said[at] = tracks or sizes[at] == column
        if said[at] and tracks:
            remotes.add(into)
        above = into
