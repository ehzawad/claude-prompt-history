"""The refs that a push changed, from the lines that git printed.

A fetch prints the same lines below "From <where>" as a push does below "To <where>". Where a pipe may have cut that line
off, the form tells: a fetch fills up its names to one width, of ten bytes or more, and puts two spaces before a remark,
and a push does neither. The line of a long name can be of either. Such a line is left out unless something else settles
it: a list of pushes may lack one, but may not name what was fetched.
"""

from __future__ import annotations

import re

_HEAD = re.compile(r"(To|From) \S|Everything up-to-date$")
_REF = re.compile(r"[ \t*+!=-]*(\[[^]]+\]|[0-9a-f]+\.{2,3}[0-9a-f]+|branch|tag)\s+(\S+)(\s+)-> (\S+)( *)")
_CUTS = re.compile(r"(?<!\|)\|(?!\|)|\b(?:tail|grep)\b")
_PUSH = re.compile(r"\bpush\b")
_ITS_WORDS = r"[^;&|\n]*"
# A fetch may name "pull/12/head", and a quiet one prints nothing.
_FETCH = re.compile(rf"\b(?:fetch|pull(?!/)|remote update|submodule|pr checkout|repo sync)\b(?!{_ITS_WORDS}\s(?:-q|--quiet)\b)")
_FETCH_INTO_A_BRANCH = re.compile(rf"{_FETCH.pattern}{_ITS_WORDS}:")


def refs(printed: str, command: str) -> list[str]:
    fetches, pushes = ([word.start() for word in words.finditer(command)] for words in (_FETCH, _PUSH))
    is_cut = _CUTS.search(command) is not None
    only_pushes = bool(pushes) and not fetches
    pushes_come_last = bool(pushes) and (not fetches or fetches[-1] < pushes[0])
    found: dict[str, None] = {}
    head, is_first = "", False
    for line in printed.splitlines():
        if starts := _HEAD.match(line):
            head, is_first = starts[1] or "To", True
        elif ref := _REF.match(line):
            what, name, gap, target, space = ref.groups()
            is_push = _by_form(what, name, gap, target, space)
            if is_push is None and head and (not is_cut or head == "To" and (is_first or pushes_come_last)):
                is_push = head == "To"
            if is_push is None:  # without a refspec, a fetch writes a branch only to one of another name, "origin/main"
                is_push = only_pushes or what != "[new tag]" and name == target and not _FETCH_INTO_A_BRANCH.search(command)
            if is_push and (".." in what or what.startswith("[new ")):
                found[target] = None
            is_first = False
        elif is_cut and not line[:1].isspace():  # what follows may have lost its own
            head = ""
    return list(found)


def _by_form(what: str, name: str, gap: str, target: str, space: str) -> bool | None:
    """Whether a push printed the line. None when a fetch may have printed it as well."""
    if len(gap) > 1 or len(space) > 1 or what == "[new ref]" or target == "FETCH_HEAD" or "*" in name + target:
        return False
    return True if len(name.encode()) < 10 or space else None
