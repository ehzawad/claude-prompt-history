"""The derived model: a record as threads of turns, steps and notices, with its agents and workflows.

`derive` is a pure function of the record. Nodes are plain JSON values:

    turn    t id thread origin at branch src body [sent]
    step    t id turn thread at model effort stop usage branch src request blocks
    notice  t id thread kind at branch src body [unsent]
    shape   t id system tools

`src` is a list of [source path, row], rows counted from 1. `branch` is live, rewound,
old (no longer in its source) or inherited (a copy of a row of another thread or session). A step
without usage, stop reason and blocks is a request that got no answer. `sent` is what Claude
was given for a turn when that was more than the words in its body, `unsent` what Claude Code
kept beside a notice and sent only in a shorter form.

    request  status shape params added removed reset [why]
    block    {"t": "text" | "note" | "reasoning", "text"} or a call
    call     t id tool_use_id tool input wire ms permission agent workflow result [calls]
    result   src error body saved [notes changes]
    saved    file bytes complete
    change   path state text

`saved.file` is "files/..." or the id of the notice that holds the text, `calls` are those
that the code of a REPL call made, and None stands for what the transcript does not say.
`notes` and `changes` are what Claude Code recorded beside a result (`noted`): its remarks by
name, and diffs of files that the call itself does not show.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field

from . import agents as links
from .agents import Agent, Workflow
from .bodies import blocks, body, dig, dump, fields, iso, plain, plain_id, seconds, string
from .record import Event, File, Record, tally
from .sources import OWN_KINDS
from .speaker import as_typed
from .transcript import Shared, Transcript, copied_from, copied_rows

MAIN, FILES, MODEL_CALLS = "main", "files", "model-calls"

_AGENT_FILE = re.compile(r"/agent-([^/]+?)(?:\.meta\.json|\.jsonl)$")
_RUN_FOLDER = re.compile(r"/(wf_[^/]+?)(?:/|\.json$)")
_SAVED_NAME = re.compile(r"/((?:tool-results|tasks)/.+)$")
_IN_THREAD = re.compile(r"-in-[\w-]*$")  # as `_name_nodes` tells copies apart
OTHER_VERSION = re.compile(r"-old(-\d+)?$")  # the id of a row whose newer version is there as well
_FILE_KINDS = {"tool-result": "saved output", "task-output": "background output",
               "workflow-script": "workflow script", "precompact": "prepared summary"}


@dataclass
class Thread:
    id: str  # "main", an agent's id, "model-calls" (Claude Code's own requests) or "files" (what nothing refers to)
    nodes: list[dict]


@dataclass
class State:
    """What Claude Code noted about the session as a whole."""
    title: str | None = None
    other_titles: list[str] = field(default_factory=list)  # that it had before, or that lost against this one
    permission_modes: list[str] = field(default_factory=list)
    started: str | None = None
    ended: str | None = None
    directories: list[str] = field(default_factory=list)  # each once, in the order in which the session came there
    been_in: list[str] = field(default_factory=list)  # the same with those of rows that /branch copied or that were set aside
    branches: list[str] = field(default_factory=list)
    versions: list[str] = field(default_factory=list)
    cost: dict = field(default_factory=dict)  # Claude Code's own estimate
    pull_requests: list[dict] = field(default_factory=list)
    origins: dict[str, str] = field(default_factory=dict)  # the sessions this one came from, "branch" where it began as a copy
    worked_ms: int = 0
    model_calls: list[dict] = field(default_factory=list)


@dataclass
class Session:
    id: str
    project: str
    capture: int
    captured_at: str | None
    open: bool  # its files were still changing
    threads: list[Thread]
    agents: list[Agent]
    workflows: list[Workflow]
    shapes: list[dict]
    state: State
    details: dict[str, dict]  # call id -> Claude Code's own structured result
    rows: dict[str, int]  # what became of the record's rows, one count for each
    proofs: dict[str, int]
    redactions: dict[str, int]
    sources: list[dict]
    earlier: list[str]  # names of pages of records that were damaged
    unread: list[str]  # files that were there but could not be read, each with the reason

    @property
    def nodes(self) -> Iterator[dict]:
        return (node for thread in self.threads for node in thread.nodes)

    @property
    def unlinked(self) -> list[str]:
        """Agents and workflows that no call is known to have started."""
        return [one.id for one in self.agents if not one.call] + [one.id for one in self.workflows if not one.calls]


def is_repeated(node: dict) -> bool:
    """Whether another thread of the session has the node too. A copy from another session may be the only one there is."""
    return node["branch"] == "inherited" and bool(_IN_THREAD.search(node["id"]))


def every_call(node: dict) -> Iterator[dict]:
    """The calls of a step (no other node has any), with those that the code of a REPL call made."""
    for block in node.get("blocks", ()):
        if block["t"] == "call":
            yield block
            yield from every_call({"blocks": block.get("calls", ())})


def derive(record: Record) -> Session:
    events: dict[int, list[Event]] = defaultdict(list)
    for event in record.events:
        events[event.source].append(event)
    kinds: dict[str, list[int]] = defaultdict(list)
    saved = {}
    for index, line in enumerate(record.sources):
        kinds[line["kind"]].append(index)
        name = _SAVED_NAME.search(line["path"])
        if name and events[index] and line["kind"] in ("tool-result", "task-output"):
            saved[name[1]] = index
    shared = Shared(record, events, _undelivered(record, events), saved)
    files = _files(record, events, kinds, shared.rows)
    transcripts = _transcripts(record, events, kinds, files, shared)
    _join_strays(transcripts)

    agents, workflows = links.link(transcripts, files)
    threads = [Thread(MAIN, _in_order(transcripts.pop(MAIN, [])))]
    own = transcripts.pop(MODEL_CALLS, [])
    threads += [Thread(agent.id, _in_order(transcripts[agent.id])) for agent in agents if agent.recorded]
    threads += [Thread(MODEL_CALLS, _in_order(own)), Thread(FILES, _other_files(record, events, kinds, shared))]
    _find_scripts(workflows, record, events, kinds, shared, threads[-1].nodes)
    _find_outputs(workflows, record, shared, threads[-1].nodes)
    threads[1:] = [thread for thread in threads[1:] if thread.nodes]
    header = record.header
    session = Session(
        string(header.get("session")), string(header.get("project")), header.get("capture", 0), header.get("at"),
        bool(header.get("open")), threads, agents, workflows,
        list(shared.shapes.values()), _state(record, events, kinds), {}, dict(sorted(shared.rows.items())),
        tally(record.proofs.values()), record.redactions, record.sources,
        [string(name) for name in header.get("earlier", ())], [string(file) for file in header.get("unread", ())])
    everything = [one for group in (*transcripts.values(), own) for one in group] + shared.mains
    session.state.worked_ms = sum(one.worked_ms for one in shared.mains)
    session.state.model_calls = [call for one in everything for call in one.model_calls]
    _name_nodes(session)
    _resolve(session, shared)
    session.details = {call.block["id"]: call.details for one in everything for calls in one.calls.values()
                       for call in calls if call.details}
    return session


# --- Reading the sources ---

def _named(pattern: re.Pattern, path: str) -> str:
    """The id of an agent or a workflow in the path of its file, or nothing."""
    return plain_id(match[1]) if (match := pattern.search(path)) else ""


def _files(record: Record, events: dict[int, list[Event]], kinds: dict[str, list[int]], rows: Counter) -> links.Files:
    files = links.Files(seconds(record.header.get("at")))
    for kind in ("agent", "workflow-agent", "agent-meta", "workflow-run", "journal"):
        for index in kinds[kind]:
            path = record.sources[index]["path"]
            agent, run = _named(_AGENT_FILE, path), _named(_RUN_FOLDER, path)
            if agent and run:
                files.run_of[agent] = run
            if kind in ("agent-meta", "workflow-run", "journal"):
                rows[kind] += len(events[index])
            if kind == "agent-meta" and agent and events[index]:
                files.metas[agent] = fields(events[index][-1].row)
            elif kind == "workflow-run" and run and events[index]:
                files.runs[run] = fields(events[index][-1].row)
            elif kind == "journal" and run:
                for row in (event.row for event in events[index] if isinstance(event.row, dict)):
                    if name := plain_id(row.get("agentId")):
                        files.run_of.setdefault(name, run)
                        files.journals.setdefault(name, {})[string(row.get("type"))] = row
    return files


def _transcripts(record: Record, events: dict[int, list[Event]], kinds: dict[str, list[int]], files: links.Files,
                 shared: Shared) -> dict[str, list[Transcript]]:
    """Every transcript by thread. One that others copied rows from is read before them."""
    made: dict[str, list[Transcript]] = {MAIN: []}
    for index in sorted(kinds["main"], key=lambda index: _last_time(events[index]), reverse=True):
        made[MAIN].append(Transcript(shared, index, MAIN))

    def depth(index: int) -> int:
        deep = files.metas.get(_named(_AGENT_FILE, record.sources[index]["path"]), {}).get("spawnDepth")
        return deep if isinstance(deep, int) else 1

    for index in sorted((*kinds["agent"], *kinds["workflow-agent"]), key=depth):
        thread = f"a-{_named(_AGENT_FILE, record.sources[index]['path'])}"
        made.setdefault(thread, []).append(Transcript(shared, index, thread))
    for index in kinds["model-calls"]:
        made.setdefault(MODEL_CALLS, []).append(Transcript(shared, index, MODEL_CALLS))
    for index in (*kinds["orphaned"], *kinds["superseded"]):
        made[MAIN].append(Transcript(shared, index, MAIN, set_aside=True))
    shared.mains = made[MAIN]
    return made


def _last_time(events: list[Event]) -> float:
    return max((seconds(dig(event.row, "timestamp")) or 0 for event in events), default=0)


def _in_order(transcripts: list[Transcript]) -> list[dict]:
    """The nodes of a thread; several files stand in the order they began to differ."""
    ordered = sorted(transcripts, key=lambda one: min(one.times, default=float("inf")))
    return [node for one in ordered for node in one.nodes]


def _join_strays(transcripts: dict[str, list[Transcript]]) -> None:
    """Give results to calls that another file holds: of the same thread, or named by the result's row."""
    for group in transcripts.values():
        for one in group:
            for notice, event, block in one.strays:
                maker = event.row.get("sourceToolAssistantUUID")
                near = [(other, call) for other in group if other is not one and (call := other.call_for(event, block))]
                far = [(other, call) for others in transcripts.values() for other in others
                       if (call := other.call_for(event, block)) and call.uuid == maker]
                if found := next(iter(near or far), None):
                    one.take(found[1], event, block, notice)


def _undelivered(record: Record, events: dict[int, list[Event]]) -> set[tuple[int, int]]:
    """Queue rows whose text never became a turn. Their number is known, not which of equal texts they are."""
    waiting: dict[str, dict[str, dict[str, tuple[bool, int, int]]]] = defaultdict(lambda: defaultdict(dict))
    delivered: Counter = Counter()
    said: list[str] = []
    seen: set[tuple[str, str]] = set()
    for source, rows in events.items():
        for position, event in enumerate(rows):
            row = event.row
            kind = dig(row, "type")
            if kind == "queue-operation":
                content = row.get("content")
            elif kind == "user":
                content = dig(row, "message", "content")
            elif dig(row, "attachment", "type") == "queued_command":
                content = row["attachment"].get("prompt")
            else:
                continue
            text = plain(content).strip()
            if not text or any(block.get("type") == "tool_result" for block in blocks(content)):
                continue
            if kind == "queue-operation":
                places = waiting[text][string(row.get("operation"))]
                place, at = (event.old, source, position), string(row.get("timestamp")) or event.h
                places[at] = min(place, places.get(at, place))  # one row may be here in several versions
                continue
            version = string(row.get("uuid")) or event.h, text  # a row may stand here again, also with another text
            if version in seen:
                continue
            seen.add(version)
            for said_so in {text, as_typed(content)} - {None}:
                delivered[said_so] += 1
                said.append(f"\n{said_so}\n")
    lost = set()
    for text, places in waiting.items():
        entries, line = max(places.values(), key=len), f"\n{text}\n"
        if len(entries) > delivered[text] and not any(line in longer and line != longer for longer in said):
            lost.update((source, position) for _, source, position in list(entries.values())[delivered[text]:])
    return lost


def _other_files(record: Record, events: dict[int, list[Event]], kinds: dict[str, list[int]],
                 shared: Shared) -> list[dict]:
    """Files that no node shows yet."""
    known = {"main", "agent", "workflow-agent", "model-calls", "orphaned", "superseded", "agent-meta", "workflow-run",
             "journal", "title"}
    shared.rows["title"] += sum(len(events[index]) for index in kinds["title"])
    nodes = []
    for kind, indexes in kinds.items():
        for index in indexes if kind not in known else ():
            shared.rows["file"] += len(events[index])
            # The newest version of a file stands last; a linked output is already shown beside its call.
            for event in events[index][:-1] if index in shared.outputs else events[index]:
                row = event.row
                parts = [{"text": dump(row)}] if isinstance(row, dict) else body(row) if isinstance(row, str) \
                    else [{"file": row.name, "media": row.media, "bytes": row.bytes}]
                nodes.append(_file_node(record, shared, index, event, kind, parts))
    return nodes


def _find_scripts(workflows: list[Workflow], record: Record, events: dict[int, list[Event]],
                  kinds: dict[str, list[int]], shared: Shared, nodes: list[dict]) -> None:
    """Link each workflow with the script it ran.

    A run file repeats the script, and the script's own file may have been rewritten for a later run.
    When no version of that file is the one that ran, the one in the run file becomes a notice of its own.
    """
    versions: dict[str, list[dict]] = defaultdict(list)
    for node in nodes:
        if node["kind"] == _FILE_KINDS["workflow-script"]:
            versions[node["src"][0][0].rsplit("/", 1)[-1]].append(node)
    runs = {f"w-{run}": index for index in kinds["workflow-run"]
            if events[index] and (run := _named(_RUN_FOLDER, record.sources[index]["path"]))}
    for flow in workflows:
        known = versions[string(flow.script_path).rsplit("/", 1)[-1]]
        flow.script = known[-1] if known else None
        if flow.id not in runs:
            continue
        index = runs[flow.id]
        event = events[index][-1]
        if ran := body(string(dig(event.row, "script"))):
            flow.script = next((node for node in reversed(known) if node["body"] == ran), None)
            if not flow.script:
                flow.script = _file_node(record, shared, index, event, "workflow-script", ran)
                nodes.append(flow.script)


def _find_outputs(workflows: list[Workflow], record: Record, shared: Shared, nodes: list[dict]) -> None:
    """Link each workflow with the output file of its task."""
    newest = {node["src"][0][0]: node for node in nodes}
    for flow in workflows:
        index = shared.saved.get(f"tasks/{flow.task_id}.output")
        flow.output = None if index is None else newest.get(record.sources[index]["path"])


def _file_node(record: Record, shared: Shared, index: int, event: Event, kind: str, parts: list[dict]) -> dict:
    return {"t": "notice", "id": shared.file_id(index), "thread": FILES, "kind": _FILE_KINDS.get(kind, "file"),
            "at": None, "branch": "old" if event.old else "live", "src": [[record.sources[index]["path"], event.n]],
            "body": parts}


def _state(record: Record, events: dict[int, list[Event]], kinds: dict[str, list[int]]) -> State:
    state, last, titles = State(), {}, {}
    seen: dict[str, dict[str, None]] = {"cwd": {}, "gitBranch": {}, "version": {}, "permissionMode": {}}
    pulls: dict[str, dict] = {}
    copied = {index: copied_rows(events[index], record) for index in kinds["main"]}
    places = [(event.row, position in copied[index]) for index in copied for position, event in enumerate(events[index])
              if isinstance(event.row, dict)]
    rows = [row for row, _ in places]
    state.origins = {other: "branch" for row in rows if (other := copied_from(row, record))}
    own = [row for row, is_copied in places if not is_copied or not row.get("uuid")]  # a branch keeps the titles and settings
    work = [row for row, is_copied in places if not is_copied]
    times = [at for row in work if (at := seconds(row.get("timestamp")))]
    if not times:
        own, times = rows, [at for row in rows if (at := seconds(row.get("timestamp")))]
    for row in own:
        for name, values in seen.items():
            if string(row.get(name)):
                values[row[name]] = None
        kind = row.get("type")
        if kind in ("custom-title", "ai-title"):
            last[kind] = row
            titles[string(row.get("customTitle") or row.get("aiTitle"))] = None
        elif kind == "derived-from" and isinstance(row.get("sessions"), list):
            for other in map(fields, row["sessions"]):
                if string(other.get("id")) not in ("", record.header.get("session")):
                    state.origins.setdefault(other["id"], string(other.get("via")))
    for row in work:
        if row.get("type") == "cost-state":
            state.cost = row
        elif row.get("type") == "pr-link" and string(row.get("prUrl")):
            pulls[row["prUrl"]] = {"url": row["prUrl"], "number": row.get("prNumber"),
                                   "repository": row.get("prRepository"), "at": row.get("timestamp")}
    for source in (index for kind in ("agent", "workflow-agent") for index in kinds[kind]):
        times += [at for event in events[source] if (at := seconds(dig(event.row, "timestamp")))
                  and not copied_from(event.row, record, of_agent=True)]
    named = [string(dig(event.row, "customTitle")) for index in kinds["title"] for event in events[index]]
    state.title = next(filter(None, (*reversed(named), string(dig(last.get("custom-title"), "customTitle")),
                                     string(dig(last.get("ai-title"), "aiTitle")))), None)
    titles.update(dict.fromkeys(named))
    state.other_titles = [title for title in titles if title not in ("", state.title)]
    state.started, state.ended = iso(min(times, default=None)), iso(max(times, default=None))
    seen["gitBranch"].pop("HEAD", None)  # which only says that there was no branch, or no repository
    state.been_in = [place for place in dict.fromkeys(
        string(dig(event.row, "cwd")) for kind in OWN_KINDS for index in kinds[kind] for event in events[index]) if place]
    state.directories, state.branches, state.versions, state.permission_modes = map(list, seen.values())
    state.pull_requests = list(pulls.values())
    return state


# --- Ids ---

def _name_nodes(session: Session) -> None:
    """Short ids that stay the same when the session grows: the oldest of two that collide keeps the short one."""
    entries = []
    for node in session.nodes:
        entries.append((node, node))
        entries += [(call, node) for call in every_call(node)]
    entries.sort(key=lambda one: (links.standing(one[1]), one[1]["at"] or "~"))
    taken: dict[str, str] = {}
    for item, node in entries + [(shape, {}) for shape in session.shapes]:
        full, kind = plain_id(item["id"]) or "x", item["t"]
        prefix = {"turn": "t-", "step": "s-", "call": "c-", "notice": "n-", "shape": "p-"}[kind]
        for length in range(8, max(len(full), 8) + 4, 4):
            name = prefix + (full[-length:] if kind in ("step", "call") else full[:length])
            if name not in taken or taken[name] == full:
                break
        if name in taken:
            place = "old" if node.get("branch") == "old" else f"in-{node.get('thread', '').removeprefix('a-')[:8]}"
            name, number = (copy := f"{name}-{place}"), 1
            while name in taken:
                number += 1
                name = f"{copy}-{number}"
        taken[name] = full
        item["id"] = name


def _resolve(session: Session, shared: Shared) -> None:
    """Replace every node that stands for a reference by its id."""
    def name(value):
        if isinstance(value, dict):
            return shared.moved.get(id(value), (None, value))[1]["id"]
        return value

    for node in session.nodes:
        if node["t"] != "step":
            continue
        node["turn"] = name(node["turn"])
        request = node["request"]
        if "shape" in request:
            request["shape"] = name(request["shape"])
        for part in request.get("added", ()):
            for key in part.keys() & {"ref", "answers"}:
                part[key] = name(part[key])
        for call in every_call(node):
            if saved := dig(call, "result", "saved"):
                saved["file"] = name(saved["file"])
    for agent in session.agents:
        agent.call = name(agent.call)
        for run in agent.runs:
            run.call, run.notice = name(run.call), name(run.notice)
    for flow in session.workflows:
        flow.calls = [name(call) for call in flow.calls]
        flow.script, flow.output = name(flow.script), name(flow.output)
