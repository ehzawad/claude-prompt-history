"""What code can say for certain about a session: times, tokens, files, commits, pull requests.

Everything is counted over live nodes. Rewound, old and inherited steps are counted apart,
because they were not part of the session as it ended or belong to another thread.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from difflib import SequenceMatcher

from . import noted, projects, pushed, sources
from .bodies import dig, fields, seconds, string
from .model import MAIN, Session, every_call
from .record import is_cut
from .speaker import as_typed
from .wording import short

TOKENS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
PROMPTS = ("typed", "midturn", "command", "sdk")

# The line that git itself prints: "[main 1a2b3c4] Plant beans".
_COMMITTED = re.compile(r"^\[([^][\n]+?) (?:\(root-commit\) )?([0-9a-f]{7,40})\] (.*)$", re.M)

# What a request holds. Most of it was sent before and comes from a cache, which the API counts apart.
INPUT = {"cache_read_input_tokens": "from the cache", "cache_creation_input_tokens": "written to the cache",
         "input_tokens": "not cached"}
_WORKTREE = re.compile(r"/\.claude/worktrees/[^/]+(?=/)")


def compute(session: Session) -> dict:
    """The facts as plain JSON values."""
    live = [node for node in session.nodes if node["branch"] == "live"]
    main = [node for node in live if node["thread"] == MAIN]
    # Threads run beside each other; what they did stands in the order in which it was done.
    steps = sorted((node for node in live if node["t"] == "step"), key=lambda step: seconds(step["at"]) or 0)
    turns = Counter(node["origin"] for node in main if node["t"] == "turn")
    calls = [call for step in steps for call in every_call(step)]
    states = Counter(map(trouble, calls))
    state = session.state
    agents, workflows = ([one for one in ones if not one.copied] for ones in (session.agents, session.workflows))
    shell = _in_shell(session, calls)
    return {
        "session": session.id, "project": session.project, "title": state.title, "name": _name(session), "other_titles": state.other_titles,
        "started": state.started, "ended": state.ended, "worked_ms": state.worked_ms, "open": session.open,
        "unread": session.unread,
        "captured": session.captured_at, "directories": state.directories, "been_in": _been_in(session),
        "git_branches": state.branches, "versions": state.versions, "permission_modes": state.permission_modes, "origins": state.origins,
        "prompts": sum(turns[origin] for origin in PROMPTS), "turns": dict(turns.most_common()),
        "steps": len(steps), "unanswered": sum(step["usage"] is None and not step["blocks"] for step in steps),
        "compactions": turns["compaction"], "api_errors": sum(node.get("kind") == "API error" for node in live),
        "usage": _usage(steps), "main_usage": _usage(step for step in steps if step["thread"] == MAIN),
        "agent_usage": _usage(step for step in steps if step["thread"] != MAIN), "models": _models(steps),
        "not_counted": _not_counted(session), "own_requests": _own_requests(state.model_calls),
        "recorded_cost_usd": state.cost.get("totalCostUSD"),
        "calls": len(calls), "failed_calls": states["failed"], "denied_calls": states["denied"], "tools": _tools(calls),
        "files": _files(session, calls), "commits": _commits(shell),
        "pushes": _pushes(shell), "pull_requests": _pull_requests(session, calls),
        "agents": {"count": len(agents), "in_workflows": sum(bool(one.workflow) for one in agents),
                   "outcomes": dict(Counter(one.outcome for one in agents).most_common())},
        "workflows": {"count": len(workflows), "outcomes": dict(Counter(one.status for one in workflows).most_common())},
        "requests": dict(Counter(step["request"]["status"] for step in steps).most_common()),
        "missing": _missing(session, steps, calls), "redactions": session.redactions,
    }


def _name(session: Session) -> str:
    """The title, or how the first prompt begins that is still part of the session, or else the first."""
    prompts = [node for node in session.threads[0].nodes if node["t"] == "turn" and node["origin"] in PROMPTS]
    first = min(prompts, key=lambda node: ("live", "rewound", "old", "inherited").index(node["branch"]), default=None)
    return session.state.title or (short(typed(first), 90) if first else "")


def typed(turn: dict) -> str:
    """A prompt as the user typed it: commands are recorded in tags."""
    text = "\n".join(string(part.get("text")) for part in turn["body"])
    return turn["origin"] == "command" and as_typed(text) or text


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

def folders(facts: dict) -> list[str]:
    """Where the session was, first the folder of its project: it may have been moved out of the one it began in."""
    home = projects.folder_of(facts["project"], facts["directories"])
    return sorted(facts["directories"], key=lambda place: place != home)


def _been_in(session: Session) -> list[str]:
    """Every place that something in the record comes from, as sources.been_in tells it of the transcripts."""
    names = session.project, *(sources.project_in(source["path"]) for source in session.sources)
    return list(dict.fromkeys(place for place, _ in projects.places(names, session.state.been_in)))


def output(call: dict) -> str:
    """The text of a call's result, as the model saw it."""
    return _said(dig(call, "result", "body"))


def _said(body: object) -> str:
    return "\n".join(string(part.get("text")) for part in body or ())


def failed(call: dict) -> bool:
    """Whether a call did not do what it was for, also because it was denied."""
    return bool(dig(call, "result", "error") or dig(call, "permission", "denial"))


def trouble(call: dict) -> str:
    """"denied", "failed" or "". Claude Code also gives a denied call an error as its result, but it did not run."""
    return "denied" if dig(call, "permission", "denial") else "failed" if failed(call) else ""


def _tools(calls: list[dict]) -> list[dict]:
    """How often each was called. Here `failed` holds the denied calls as well."""
    names = Counter(call["tool"] or "without a name" for call in calls)
    bad = Counter(call["tool"] or "without a name" for call in calls if failed(call))
    return [{"tool": name, "calls": count, "failed": bad[name]} for name, count in names.most_common()]


def input_tokens(usage: dict) -> tuple[int, str]:
    """How many tokens went in, and in words how the cache took part."""
    counts = {how: usage[name] for name, how in INPUT.items() if usage[name]}
    return sum(counts.values()), ", ".join(f"{count:,} {how}" for how, count in counts.items())


def in_repository(path: str) -> str:
    """The path without the git worktree in it: an agent may work on a copy of the repository, in a folder inside it."""
    return _WORKTREE.sub("", path)


def short_path(path: str, directories: Iterable[str]) -> str:
    """The path as seen from the outermost folder of the session that holds it, or all of it when none does."""
    places = {in_repository(f"{place}/") for place in directories}
    return path[len(min((place for place in places if path.startswith(place)), key=len, default="")):]


def lines(files: list[dict], number: Callable[[int], str] = "{:,}".format) -> str:
    """How many lines were added to files and removed from them, or "" when that is not known of any, or there are none."""
    added, removed = (sum(file[name] for file in files) for name in ("added", "removed"))
    is_exact = bool(files) and all(file["exact"] for file in files)
    return f"+{number(added)} −{number(removed)}{'' if is_exact else ' or more'}" if added or removed or is_exact else ""


def _files(session: Session, calls: list[dict]) -> list[dict]:
    """Files that Claude's tools changed, in the order they were first changed.

    `added` and `removed` are lines; `exact` is false when a change was recorded without them. A file in a git worktree
    is the same file, and `copies` holds the paths it was changed under there. A command that merges changes its lines
    once more: what it changes in one place as it was changed in another before counts no second time.
    """
    files: dict[str, dict] = {}
    changed: dict[str, Counter] = defaultdict(Counter)  # path -> its lines behind their sign
    here: dict[str, Counter] = defaultdict(Counter)  # the same of each place alone

    def change(place: object, call: dict, hunks: list[list[str]] | None, state: str = "changed", merges: bool = False) -> None:
        if not string(place):
            return
        path = in_repository(place)
        entry = files.setdefault(path, {"path": path, "state": state, "added": 0, "removed": 0, "exact": True,
                                        "calls": [], "copies": []})
        if state != "changed" and not (state == "created" and entry["calls"]):
            entry["state"] = state
        if call["id"] not in entry["calls"]:
            entry["calls"].append(call["id"])
        if place not in (path, *entry["copies"]):
            entry["copies"].append(place)
        entry["exact"] &= hunks is not None
        elsewhere = changed[path] - here[place] if merges else Counter()
        for lines in map(Counter, hunks or ()):
            known = lines & elsewhere
            # Different changes also have equal lines, such as "}". So a merge is certain only where it has no other lines.
            entry["exact"] &= known in (Counter(), lines)
            changed[path].update(lines - known)
            here[place].update(lines)
            elsewhere.subtract(known)

    for call in calls:
        details, given = session.details.get(call["id"], {}), call["input"]
        if call["tool"] in ("Edit", "MultiEdit", "Write", "NotebookEdit") and call["result"] and not failed(call):
            created = details.get("type") == "create" or call["tool"] == "Write" and "created" in output(call)[:200]
            change(details.get("filePath") or dig(given, "file_path") or dig(given, "notebook_path"), call,
                   _changed_lines(call, details, created), "created" if created else "changed")
        for path, state, hunks in noted.shell_files(details):
            change(path, call, None if hunks is None else _hunk_lines(hunks), state, merges=True)
    for path, lines in changed.items():
        for line, count in lines.items():
            files[path]["added" if line[0] == "+" else "removed"] += count
    return list(files.values())


def _changed_lines(call: dict, details: dict, created: bool) -> list[list[str]] | None:
    """The added and removed lines behind their sign, by hunks, or None when they are not known."""
    given = call["input"]
    if patch := details.get("structuredPatch"):
        return _hunk_lines(patch)
    if call["tool"] == "Write":
        # Claude Code may add lines of its own while it writes a file.
        written = string(details.get("content")) or string(dig(given, "content"))
        return [[f"+{line}" for line in written.splitlines()]] if created else None
    edits = dig(given, "edits") if call["tool"] == "MultiEdit" else [given]
    if call["tool"] == "NotebookEdit" or dig(given, "replace_all") or not isinstance(edits, list):
        return None
    lines = []
    for edit in edits:
        before, after = (string(dig(edit, name)).splitlines() for name in ("old_string", "new_string"))
        for kind, a, b, c, d in SequenceMatcher(None, before, after, autojunk=False).get_opcodes():
            if kind != "equal":
                lines += [f"-{line}" for line in before[a:b]] + [f"+{line}" for line in after[c:d]]
    return [lines]


def _hunk_lines(hunks: object) -> list[list[str]]:
    return [[line for line in dig(hunk, "lines") or () if string(line)[:1] in ("+", "-")]
            for hunk in (hunks if isinstance(hunks, list) else ())]


# --- Commits, pushes and pull requests, as git or Claude Code reported them ---

def _in_shell(session: Session, calls: list[dict]) -> list[tuple[dict, str, dict]]:
    """Shell calls that got a result: (call, what it printed, what Claude Code noted that git did)."""
    whole = {node["id"]: node["body"] for node in session.nodes if node["t"] == "notice"}
    return [(call, _said(whole.get(dig(call, "result", "saved", "file"))) or output(call),
             fields(dig(session.details.get(call["id"]), "gitOperation")))
            for call in calls if call["result"] and string(dig(call["input"], "command"))]


def _commits(shell: list[tuple[dict, str, dict]]) -> list[dict]:
    """Each commit once. The subject is None when only Claude Code noted the commit."""
    found: dict[str, dict] = {}
    for call, printed, git in shell:
        made = _COMMITTED.findall(printed) if re.search(r"\bgit\b", call["input"]["command"]) else []
        commit = fields(git.get("commit"))
        for branch, name, subject in (*made, (string(commit.get("branch")) or None, string(commit.get("sha")), None)):
            if name and not any(name.startswith(known) or known.startswith(name) for known in found):
                found[name] = {"hash": name, "branch": branch, "subject": subject, "call": call["id"]}
    return list(found.values())


def _pushes(shell: list[tuple[dict, str, dict]]) -> list[dict]:
    found = []
    for call, printed, git in shell:
        command = call["input"]["command"]
        refs = pushed.refs(printed, command) if re.search(r"\b(?:git|gh)\b", command) else []
        noted_branch = string(dig(git, "push", "branch"))
        found += [{"ref": ref, "call": call["id"]} for ref in refs or filter(None, [noted_branch])]
    return found


def _pull_requests(session: Session, calls: list[dict]) -> list[dict]:
    """Those that Claude Code linked to the session, and those it noted beside a call, sometimes by number alone."""
    found = [{**linked, "action": None, "calls": []} for linked in session.state.pull_requests]
    for call in calls:
        pull = fields(dig(session.details.get(call["id"]), "gitOperation", "pr"))
        number, url = pull.get("number"), string(pull.get("url"))
        if not isinstance(number, int):
            continue
        entry = next((one for one in found if one["number"] == number and (not url or one["url"] in (url, f"#{number}"))), None)
        if not entry:
            entry = {"url": f"#{number}", "number": number, "repository": None, "at": None, "action": None, "calls": []}
            found.append(entry)
        entry["url"] = url or entry["url"]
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
        "files of which only the start was kept": sum(map(is_cut, session.sources)),
        "queued texts of unknown fate": sum(node.get("kind") == "queued, delivery unknown" and node["branch"] != "inherited"
                                            for node in session.nodes),
        "agents without a transcript": sum(not agent.recorded and not agent.copied for agent in session.agents),
        "commands whose changes to files are not known": sum(
            dig(call, "result", "notes", "bashEditDiff") == "unavailable" for call in calls),
        "unreadable rows": sum(len(source["bad_rows"]) for source in session.sources if not is_cut(source)),
    }
    return {name: count for name, count in counts.items() if count}
