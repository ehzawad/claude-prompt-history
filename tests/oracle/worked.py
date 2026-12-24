"""What one transcript did, gathered while it is read once: tools, failures, changed files, what git said, reports.

The facts of a page add these up, and nothing in its nodes does, so they need a count of their own.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from gitsaid import SHELLS, WORD, Said, said

EDITORS = {"Edit", "MultiEdit", "NotebookEdit", "Write"}
WORKTREE = re.compile(r"/\.claude/worktrees/[^/]+(?=/)")


@dataclass(slots=True)
class Change:
    path: str
    # Lines added and removed, or None when the row does not say, as for a file that was written over.
    lines: tuple[int, int] | None
    fate: str = ""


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
    lines = None
    if details.get("structuredPatch"):
        lines = of_hunks(details["structuredPatch"])
    elif made:
        # What ended up in the file, which a hook may have formatted, else what was asked for.
        lines = len(str(details.get("content") or given.get("content") or "").splitlines()), 0
    return [Change(path, lines, "created" if made else "")]


def edited_by_command(details: dict) -> list[Change]:
    """Files a shell command changed. Some are only named, so nobody can tell how many lines."""
    seen = details.get("bashEditDiff")
    if not isinstance(seen, dict):
        return []
    made, gone = seen.get("createdFiles") or [], seen.get("deletedFiles") or []
    found = [Change(item["filePath"], of_hunks(item.get("hunks") or []),
                    "created" if item.get("created") else "deleted" if item.get("deleted") else "")
             for item in seen.get("files") or [] if isinstance(item, dict) and item.get("filePath")]
    named = {change.path for change in found}
    return found + [Change(path, None, "created" if path in made else "deleted" if path in gone else "")
                    for path in dict.fromkeys([*(seen.get("changedFiles") or []), *made, *gone]) if path not in named]


def of_hunks(hunks: list) -> tuple[int, int]:
    lines = [str(line) for hunk in hunks if isinstance(hunk, dict) for line in hunk.get("lines") or []]
    return sum(line.startswith("+") for line in lines), sum(line.startswith("-") for line in lines)
