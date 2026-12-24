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
REF = re.compile(r"\s*([+*!=-]?)\s*(\[[^\]\n]+\]|[0-9a-f]+\.{2,3}[0-9a-f]+)\s+(\S+)(?:(\s+)->\s+(\S+))?")
# The line above those of a push, and that above those of a fetch, which look the same.
ABOVE = re.compile(r"(To|From) \S")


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
    above = ""
    for text in lines:
        if head := ABOVE.match(text):
            above = head[1]
        elif line := REF.fullmatch(text.partition(" (")[0].rstrip()):
            count_ref(found, above, *line.groups())
        elif text[:1] not in " \t":
            above = ""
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


def count_ref(found: Said, above: str, sign: str, what: str, name: str, gap: str | None, target: str | None) -> None:
    branch = (target or name).removeprefix("refs/heads/")
    fetched = branch in (f"origin/{name}", f"upstream/{name}") or above == "From" and branch.endswith(f"/{name}") \
        or not above and len(gap or "") > 1  # only a fetch puts its names in columns
    if sign in ("!", "=") or above != "To" and fetched:
        return
    if above != "From" and target and (what == "[new branch]" or what[0] != "["):
        found.pushes[branch] += 1
    else:
        # A tag, something deleted, or a fetch into a branch of the same name.
        found.perhaps.add(branch)
