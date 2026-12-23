"""What code can say for certain about a session: times, tokens, files, commits, tests.

Everything is counted over live nodes. Rewound, old and inherited steps are counted apart,
because they were not part of the session as it ended or belong to another thread.
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from difflib import SequenceMatcher

from . import noted, ran
from .bodies import dig, fields, string
from .model import MAIN, Session, every_call
from .ran import failed, output

TOKENS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
PROMPTS = ("typed", "midturn", "command", "sdk")

_PULL = r"https?://[^\s\"'<>]+/([\w.-]+/[\w.-]+)/pull/{0}\b|\b([\w.-]+/[\w.-]+)#{0}\b"


def compute(session: Session) -> dict:
    """The facts as plain JSON values."""
    live = [node for node in session.nodes if node["branch"] == "live"]
    main = [node for node in live if node["thread"] == MAIN]
    steps = [node for node in live if node["t"] == "step"]
    turns = Counter(node["origin"] for node in main if node["t"] == "turn")
    calls = [call for step in steps for call in every_call(step)]
    state = session.state
    return {
        "session": session.id, "project": session.project, "title": state.title, "other_titles": state.other_titles,
        "started": state.started, "ended": state.ended, "worked_ms": state.worked_ms, "open": session.open,
        "captured": session.captured_at, "directories": state.directories, "git_branches": state.branches,
        "versions": state.versions, "permission_modes": state.permission_modes,
        "prompts": sum(turns[origin] for origin in PROMPTS), "turns": dict(turns.most_common()),
        "steps": len(steps), "unanswered": sum(step["usage"] is None and not step["blocks"] for step in steps),
        "compactions": turns["compaction"], "api_errors": sum(node.get("kind") == "API error" for node in live),
        "usage": _usage(steps), "main_usage": _usage(step for step in steps if step["thread"] == MAIN),
        "agent_usage": _usage(step for step in steps if step["thread"] != MAIN), "models": _models(steps),
        "not_counted": _not_counted(session), "own_requests": _own_requests(state.model_calls),
        "recorded_cost_usd": state.cost.get("totalCostUSD"),
        "calls": len(calls), "failed_calls": sum(map(failed, calls)),
        "denied_calls": sum(bool(dig(call, "permission", "denial")) for call in calls), "tools": _tools(calls),
        "files": _files(session, calls), "commits": ran.commits(calls),
        "pushes": ran.pushes(calls, session.details), "pull_requests": _pull_requests(session, calls),
        "tests": ran.tests(calls, session.details),
        "agents": {"count": len(session.agents), "in_workflows": sum(bool(one.workflow) for one in session.agents),
                   "outcomes": dict(Counter(one.outcome for one in session.agents).most_common())},
        "workflows": {"count": len(session.workflows),
                      "outcomes": dict(Counter(one.status for one in session.workflows).most_common())},
        "requests": dict(Counter(step["request"]["status"] for step in steps).most_common()),
        "missing": _missing(session, steps, calls), "redactions": session.redactions,
    }


# --- Tokens ---

def _usage(steps: Iterable[dict]) -> dict:
    total = Counter(dict.fromkeys((*TOKENS, "thinking_tokens"), 0))
    for step in steps:
        _add(total, step["usage"])
    return dict(total)


def _add(total: Counter, usage: object) -> None:
    values = {name: dig(usage, name) for name in TOKENS}
    values["thinking_tokens"] = dig(usage, "output_tokens_details", "thinking_tokens")
    total.update({name: value for name, value in values.items() if isinstance(value, int)})


def _models(steps: list[dict]) -> list[dict]:
    names = Counter(step["model"] for step in steps)
    return [{"model": name or "not recorded", "steps": count, **_usage(step for step in steps if step["model"] == name)}
            for name, count in names.most_common()]


def _not_counted(session: Session) -> dict:
    found = {}
    for branch in ("rewound", "old", "inherited"):
        steps = [node for node in session.nodes if node["t"] == "step" and node["branch"] == branch]
        if steps:
            found[branch] = {"steps": len(steps), **_usage(steps)}
    return found


def _own_requests(calls: list[dict]) -> dict:
    """Requests that Claude Code made for itself, such as for a compaction. They are in no thread."""
    answers = [fields(call["came"]) for call in calls if call.get("came")]
    total = Counter()
    for answer in answers:
        _add(total, answer.get("usage"))
    return {"count": len(answers), **total}


# --- Tools and what they changed ---

def _tools(calls: list[dict]) -> list[dict]:
    names = Counter(call["tool"] or "without a name" for call in calls)
    bad = Counter(call["tool"] or "without a name" for call in calls if failed(call))
    return [{"tool": name, "calls": count, "failed": bad[name]} for name, count in names.most_common()]


def _files(session: Session, calls: list[dict]) -> list[dict]:
    """Files that Claude's tools changed, in the order they were first changed.

    `added` and `removed` are lines; `exact` is false when a change was recorded without them.
    """
    files: dict[str, dict] = {}

    def change(path: object, call: dict, lines: tuple[int, int] | None, state: str = "changed") -> None:
        if not string(path):
            return
        entry = files.setdefault(path, {"path": path, "state": state, "added": 0, "removed": 0, "exact": True,
                                        "calls": []})
        if state != "changed" and not (state == "created" and entry["calls"]):
            entry["state"] = state
        if call["id"] not in entry["calls"]:
            entry["calls"].append(call["id"])
        entry["added"] += lines[0] if lines else 0
        entry["removed"] += lines[1] if lines else 0
        entry["exact"] &= lines is not None

    for call in calls:
        details, given = session.details.get(call["id"], {}), call["input"]
        if call["tool"] in ("Edit", "MultiEdit", "Write", "NotebookEdit") and call["result"] and not failed(call):
            created = details.get("type") == "create" or call["tool"] == "Write" and "created" in output(call)[:200]
            change(details.get("filePath") or dig(given, "file_path") or dig(given, "notebook_path"), call,
                   _changed_lines(call, details, created), "created" if created else "changed")
        for path, state, hunks in noted.shell_files(details):
            change(path, call, None if hunks is None else _hunk_lines(hunks), state)
    return list(files.values())


def _changed_lines(call: dict, details: dict, created: bool) -> tuple[int, int] | None:
    given = call["input"]
    if patch := details.get("structuredPatch"):
        return _hunk_lines(patch)
    if call["tool"] == "Write":
        # Claude Code may add lines of its own while it writes a file.
        written = string(details.get("content")) or string(dig(given, "content"))
        return (len(written.splitlines()), 0) if created else None
    edits = dig(given, "edits") if call["tool"] == "MultiEdit" else [given]
    if call["tool"] == "NotebookEdit" or dig(given, "replace_all") or not isinstance(edits, list):
        return None
    added = removed = 0
    for edit in edits:
        before, after = (string(dig(edit, name)).splitlines() for name in ("old_string", "new_string"))
        for kind, a, b, c, d in SequenceMatcher(None, before, after, autojunk=False).get_opcodes():
            if kind != "equal":
                added, removed = added + d - c, removed + b - a
    return added, removed


def _hunk_lines(hunks: object) -> tuple[int, int]:
    signs = Counter(string(line)[:1] for hunk in (hunks if isinstance(hunks, list) else ())
                    for line in dig(hunk, "lines") or ())
    return signs["+"], signs["-"]


def _pull_requests(session: Session, calls: list[dict]) -> list[dict]:
    """Those that Claude Code linked to the session, and those it noted beside a call by their number alone."""
    found = [{**linked, "action": None, "calls": []} for linked in session.state.pull_requests]
    for call in calls:
        pull = dig(session.details.get(call["id"]), "gitOperation", "pr")
        number = dig(pull, "number")
        if not isinstance(number, int):
            continue
        entry = next((one for one in found if one["number"] == number), None)
        if not entry:
            named = re.search(_PULL.format(number), f"{dig(call['input'], 'command')}\n{output(call)}")
            entry = {"url": named[0] if named else f"#{number}", "number": number,
                     "repository": (named[1] or named[2]) if named else None, "at": None, "action": None, "calls": []}
            found.append(entry)
        entry["action"] = string(pull.get("action")) or entry["action"]
        entry["calls"].append(call["id"])
    return found


# --- What is not there ---

def _missing(session: Session, steps: list[dict], calls: list[dict]) -> dict:
    """What the page cannot show, by kind; only kinds that occur."""
    saved = [dig(call, "result", "saved") for call in calls if dig(call, "result", "saved")]
    counts = {
        "requests not recorded": sum(step["request"]["status"] == "not recorded" for step in steps),
        "calls without a result": sum(call["result"] is None for call in calls),
        "saved outputs that are gone": sum(one["file"] is None for one in saved),
        "saved outputs that were cut": sum(one["file"] is not None and not one["complete"] for one in saved),
        "queued texts of unknown fate": sum(node.get("kind") == "queued, delivery unknown" for node in session.nodes),
        "agents without a transcript": sum(not agent.recorded for agent in session.agents),
        "source files that are gone": sum(source["state"] == "gone" for source in session.sources),
        "commands whose changes to files are not known": sum(
            dig(call, "result", "notes", "bashEditDiff") == "unavailable" for call in calls),
        "unreadable rows": sum(len(source["bad_rows"]) for source in session.sources),
    }
    return {name: count for name, count in counts.items() if count}
