"""What git and Claude Code themselves said about commits, pushes and pull requests.

What a command looks like proves nothing. One that prints nothing, such as `git commit -q`, is only among the calls.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

from unpack import one_line

SHELLS = {"Bash", "PowerShell"}
WORD = re.compile(r"\b(?:git|gh)\b")
COMMITTED = re.compile(r"\[[^\]\n]{1,250} ([0-9a-f]{7,40})\] (.*)")
# `   1234567..89abcde  main -> main`, with a sign in front for anything but a plain step forward.
REF = re.compile(r"\s*([+*!=-]?)\s*(\[[^\]\n]+\]|[0-9a-f]+\.{2,3}[0-9a-f]+)\s+(\S+)(?:(\s+)->\s+(\S+))?(?:( +)\(.*)?\s*")
# The line above those of a push, and that above those of a fetch, which look the same.
ABOVE = re.compile(r"(To|From) \S")
BRINGS, SENDS = re.compile(r"\b(?:fetch|pull|remote update)\b"), re.compile(r"\bpush\b")


@dataclass(slots=True)
class Said:
    # (hash, first line of its message, or None where only the hash is known)
    commits: list[tuple[str, str | None]] = field(default_factory=list)
    # How often each branch was sent, and what may or may not have been sent.
    pushes: Counter = field(default_factory=Counter)
    perhaps: set[str] = field(default_factory=set)
    # (number, address, what was done to it)
    pull: tuple[int, str, str] | None = None


def said(command: str, printed: str, details: dict) -> Said:
    """What the result of a call says. The words of git count only behind a command that names it."""
    words, found = set(WORD.findall(command)), Said()
    lines = printed.split("\n") if words else []
    if "git" in words:
        found.commits = [(line[1], one_line(line[2])) for line in map(COMMITTED.match, lines) if line]
    speaks = (bool(SENDS.search(command)), bool(BRINGS.search(command)))
    above, column = "", 0  # the line just above, and how wide the fetch it belongs to writes its names
    for text in lines:
        head, line = ABOVE.match(text), REF.fullmatch(text)
        if line:
            sign, what, name, gap, target, before_remark = line.groups()
            size = len(name.encode()) + len(gap or " ") - 1
            count_ref(found, sign, what, name, target, size == column > 10,
                      written_by(above, what, size, gap or " ", before_remark or "", speaks))
            column = size if len(gap or "") > 1 else column
        elif not text.startswith((" ", "\t")):
            column = 0
        above = head[1] if head else ""
    commit, push, pull = noted(details, "commit"), noted(details, "push"), noted(details, "pr")
    if commit.get("sha") and not any(name.startswith(commit["sha"]) for name, _ in found.commits):
        found.commits.append((str(commit["sha"]), None))
    if push.get("branch"):
        found.pushes[str(push["branch"])] = max(found.pushes[str(push["branch"])], 1)
    if pull.get("number"):
        found.pull = pull["number"], str(pull.get("url") or ""), str(pull.get("action") or "")
    return found


def noted(details: dict, what: str) -> dict:
    operation = details.get("gitOperation") if isinstance(details.get("gitOperation"), dict) else {}
    return operation[what] if isinstance(operation.get(what), dict) else {}


def written_by(above: str, what: str, size: int, gap: str, before_remark: str, speaks: tuple[bool, bool]) -> str:
    """"push" or "fetch", or nothing where both may have written the line.

    A fetch puts its names into a column, ten bytes wide or more, and two spaces before a remark; a push never does.
    """
    if len(gap) > 1 or len(before_remark) > 1 or what == "[new ref]":
        return "fetch"
    if size < 10 or before_remark:
        return "push"
    return {"To": "push", "From": "fetch"}.get(above) or {(True, False): "push", (False, True): "fetch"}.get(speaks, "")


def count_ref(found: Said, sign: str, what: str, name: str, target: str | None, fits: bool, writer: str) -> None:
    if sign in ("!", "=") or writer == "fetch":
        return
    branch = (target or name).removeprefix("refs/heads/")
    is_fetched_name = fits or branch.endswith(f"/{name}")
    if target and (what == "[new branch]" or what[0] != "[") and (writer or not is_fetched_name):
        found.pushes[branch] += 1
    else:
        # A tag, something deleted, or the line of a push or a fetch, which nothing tells apart.
        found.perhaps.add(branch)
