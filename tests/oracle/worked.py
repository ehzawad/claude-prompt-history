"""What one transcript did, gathered while it is read once: tools, failures, changed files, what git said, reports.

The facts of a page add these up, and nothing in its nodes does, so they need a count of their own.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from gitsaid import SHELLS, WORD, Said, said

EDITORS = {"Edit", "MultiEdit", "NotebookEdit", "Write"}
WORKTREE = re.compile(r"/\.claude/worktrees/[^/]+(?=/)")


@dataclass(slots=True)
class Change:
    path: str
    # Lines added and removed, each with its sign, by hunks, or None when the row does not say, as for one written over.
    hunks: list[Counter] | None
    fate: str = ""
    # By a shell command, which may bring what was changed in another worktree.
    by_command: bool = False


@dataclass
class Worked:
    names: dict[str, str] = field(default_factory=dict)
    inputs: dict[str, dict] = field(default_factory=dict)
    changes: dict[str, list[Change]] = field(default_factory=dict)
    # Shell commands with the word git or gh, and what git and Claude Code said in the results of all calls.
    commands: dict[str, str] = field(default_factory=dict)
    git: dict[str, Said] = field(default_factory=dict)
    bad: dict[str, str] = field(default_factory=dict)
    # Shell commands that may have changed files, though Claude Code could not tell which.
    unlisted: set[str] = field(default_factory=set)
    # Result rows that tell of an agent or a workflow.
    told: list[int] = field(default_factory=list)
    # (row, "handback" or "last text", text): of several last texts between two prompts only the last.
    reports: list[tuple[int, str, str]] = field(default_factory=list)
    prompted: int = -1

    def called(self, block: dict) -> None:
        name, given = block.get("name"), block.get("input")
        self.names[block.get("id")] = name or ""
        if name in EDITORS and isinstance(given, dict):
            self.inputs[block.get("id")] = given
        elif name in SHELLS and isinstance(given, dict) and WORD.search(str(given.get("command"))):
            self.commands[block.get("id")] = str(given["command"])

    def said(self, position: int, kind: str, text: str) -> None:
        if not text.strip():
            return
        if self.reports and self.reports[-1][1] == kind == "last text" and self.reports[-1][0] > self.prompted:
            self.reports.pop()
        self.reports.append((position, kind, text))

    def answered(self, position: int, block: dict, row: dict, text: str) -> None:
        call = block.get("tool_use_id")
        details = row.get("toolUseResult") if isinstance(row.get("toolUseResult"), dict) else {}
        decision = row.get("permissionDecision") if isinstance(row.get("permissionDecision"), dict) else {}
        if block.get("is_error") and self.names.get(call) == "SubagentHandback" and self.reports[-1:] \
                and self.reports[-1][1] == "handback":
            self.reports.pop()  # it was not delivered
        if row.get("toolDenialKind") or decision.get("decision") == "reject":
            self.bad[call] = "denied"
        elif block.get("is_error"):
            self.bad[call] = "failed"
        if any(details.get(key) for key in ("agentId", "resumedAgentId", "runId")):
            self.told.append(position)
        given = self.inputs.pop(call, {})
        if isinstance(details.get("bashEditDiff"), dict) and details["bashEditDiff"].get("unavailable"):
            self.unlisted.add(call)
        if (report := said(self.commands.get(call, ""), text, details)) != Said():
            self.git[call] = report
        if block.get("is_error"):
            return
        if found := [*edited(self.names.get(call, ""), given, details, text), *edited_by_command(details)]:
            self.changes[call] = found


def in_repository(path: str) -> str:
    """Where a file of a git worktree that Claude Code made stands in the repository itself."""
    return WORKTREE.sub("", path)


def edited(name: str, given: dict, details: dict, text: str) -> list[Change]:
    path = given.get("file_path") or given.get("notebook_path")
    if name not in EDITORS or not isinstance(path, str):
        return []
    made = details.get("type") == "create" or name == "Write" and text.startswith("File created successfully")
    if details.get("structuredPatch"):
        hunks = of_hunks(details["structuredPatch"])
    elif made:
        # What ended up in the file, which a hook may have formatted, else what was asked for.
        hunks = [Counter(f"+{line}" for line in str(details.get("content") or given.get("content") or "").splitlines())]
    else:
        hunks = of_input(given)
    return [Change(path, hunks, "created" if made else "")]


def of_input(given: dict) -> list[Counter] | None:
    """What an edit asked for: the lines of the new text that the old one lacks, and the other way round."""
    edits = [edit for edit in given.get("edits") or [given] if isinstance(edit, dict)]
    if any(edit.get("replace_all") or not {"old_string", "new_string"} <= edit.keys() for edit in edits):
        return None
    found: Counter = Counter()
    for edit in edits:
        old, new = (Counter(str(edit[key]).splitlines()) for key in ("old_string", "new_string"))
        found.update({**{f"+{line}": times for line, times in (new - old).items()},
                      **{f"-{line}": times for line, times in (old - new).items()}})
    return [found]


def edited_by_command(details: dict) -> list[Change]:
    """Files a shell command changed. Some are only named, so nobody can tell how many lines."""
    seen = details.get("bashEditDiff")
    if not isinstance(seen, dict):
        return []
    made, gone = seen.get("createdFiles") or [], seen.get("deletedFiles") or []
    found = [Change(item["filePath"], of_hunks(item.get("hunks") or []),
                    "created" if item.get("created") else "deleted" if item.get("deleted") else "", True)
             for item in seen.get("files") or [] if isinstance(item, dict) and item.get("filePath")]
    named = {change.path for change in found}
    return found + [Change(path, None, "created" if path in made else "deleted" if path in gone else "", True)
                    for path in dict.fromkeys([*(seen.get("changedFiles") or []), *made, *gone]) if path not in named]


def of_hunks(hunks: list) -> list[Counter]:
    return [Counter(line for line in map(str, hunk.get("lines") or []) if line.startswith(("+", "-")))
            for hunk in hunks if isinstance(hunk, dict)]


def in_all(changes: list[Change]) -> tuple[int, int, bool]:
    """(lines added, lines removed, whether it was no more) of the changes of one file, given in the order of time.

    A command that merges brings what was changed in another worktree, and that was one change. Where a hunk has other
    lines too, those it has in common may be a merge or its own.
    """
    whole, places, sure = Counter(), defaultdict(Counter), True
    for change in changes:
        sure = sure and change.hunks is not None
        for hunk in change.hunks or []:
            brought = Counter({line: times for line in hunk if change.by_command and (
                times := min(hunk[line], whole[line] - places[change.path][line])) > 0})
            sure = sure and brought.total() in (0, hunk.total())
            whole.update(hunk - brought)
            places[change.path].update(hunk)
    return *(sum(times for line, times in whole.items() if line.startswith(sign)) for sign in "+-"), sure
