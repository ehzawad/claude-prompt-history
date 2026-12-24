"""Agents and workflows: who started them, how each run ended and what it returned.

Calls and notices are held as nodes until `model` has given every node its id.
"""
from __future__ import annotations

import html
import re
from collections import defaultdict
from dataclasses import dataclass, field
from itertools import zip_longest

from .bodies import body, clean, dig, dump, fields, iso, plain, plain_id, seconds, string
from .transcript import Call, Transcript

IDLE_SECONDS = 30 * 60  # an open run counts as interrupted when nothing was written for so long

NOTIFICATION = re.compile(r"<task-notification>(.*?)</task-notification>", re.S)
_TAG = re.compile(r"<(task-id|tool-use-id|status)>(.*?)</\1>", re.S)
RESULT = re.compile(r"<result>(.*)</result>", re.S)
_RUN_ID = re.compile(r"\bRun ID: (wf_[\w-]+)")
_STATES = {"done": "completed", "error": "failed"}  # of agents in a workflow's run file

type Ref = dict | str | None  # a node, later its id
type Placed = tuple[str, Call]  # a call and its thread


@dataclass
class Run:
    """One run of an agent; a message that wakes a finished agent starts another."""
    call: Ref = None  # the call that started it
    started: str | None = None
    ended: str | None = None
    outcome: str = "running"  # completed, failed, killed ... as recorded; else running, interrupted or unknown
    report: list[dict] = field(default_factory=list)  # what it returned, as body parts
    reported: str | None = None  # result, notification, journal, handback or last text: where that was found
    notice: Ref = None  # the turn that brought it back


@dataclass
class Agent:
    id: str  # "a-<agent id>", which is also its thread
    type: str | None = None
    description: str | None = None
    model: str | None = None  # the one that ran; as asked for when no step of it is recorded
    task: list[dict] = field(default_factory=list)  # body parts
    parent: str | None = None  # the thread that started it
    call: Ref = None
    workflow: str | None = None
    phase: str | None = None
    depth: int = 1
    fork: bool = False
    recorded: bool = True  # whether its transcript is in the record
    copied: bool = False  # started in the session that this one is a branch of, and nothing of it happened here
    runs: list[Run] = field(default_factory=list)

    @property
    def outcome(self) -> str:
        return self.runs[-1].outcome


@dataclass
class Workflow:
    id: str  # "w-<run id>"
    name: str | None = None
    summary: str | None = None
    status: str = "running"  # completed, killed ... as recorded; else running or interrupted
    copied: bool = False  # as of an agent
    parent: str | None = None  # the thread that started it
    calls: list = field(default_factory=list)  # the first one started it
    task_id: str | None = None
    started: str | None = None
    ended: str | None = None
    ms: float | None = None
    phases: list[dict] = field(default_factory=list)
    agents: list[str] = field(default_factory=list)
    script: Ref = None  # the notice that holds it
    script_path: str | None = None
    output: Ref = None  # the notice that holds the output file of its task
    arguments: object = None
    result: object = None
    error: str | None = None
    logs: list = field(default_factory=list)
    tokens: int | None = None
    tool_calls: int | None = None


@dataclass
class Files:
    """What the files beside the transcripts say."""
    captured: float | None
    metas: dict[str, dict] = field(default_factory=dict)  # by agent id
    run_of: dict[str, str] = field(default_factory=dict)  # agent id -> workflow run id
    journals: dict[str, dict[str, dict]] = field(default_factory=dict)  # agent id -> type -> row
    runs: dict[str, dict] = field(default_factory=dict)  # run id -> run file

    def idle(self, last: float | None) -> str:
        """The state of something whose end nobody recorded."""
        if self.captured is None or last is None or self.captured - last >= IDLE_SECONDS:
            return "interrupted"
        return "running"


@dataclass
class _Told:
    """A task notification."""
    at: float
    call: str  # the id of the call that began the run it is about, or nothing
    status: str
    report: list[dict]
    node: dict


@dataclass
class _Calls:
    """The calls that start, wake or stop something, by what they name."""
    by_id: dict[str, list[Placed]] = field(default_factory=lambda: defaultdict(list))
    agents: dict[str, list[Placed]] = field(default_factory=lambda: defaultdict(list))
    woken: dict[str, list[Placed]] = field(default_factory=lambda: defaultdict(list))
    workflows: dict[str, list[Placed]] = field(default_factory=lambda: defaultdict(list))
    stopped: dict[str, Call] = field(default_factory=dict)


def link(threads: dict[str, list[Transcript]], files: Files) -> tuple[list[Agent], list[Workflow]]:
    """Every agent and workflow of a session, in the order they started."""
    calls, told = _find_calls(threads), _find_notifications(threads)
    runs = dict.fromkeys((*calls.workflows, *files.runs, *files.run_of.values()))
    flows = {f"w-{run}": _workflow(run, threads, files, calls, told) for run in runs}
    recorded = [thread[2:] for thread in threads if thread.startswith("a-")]
    agents = []
    for name in dict.fromkeys((*recorded, *files.metas, *files.journals, *calls.agents)):
        agents.append(_agent(name, threads, files, calls, told, flows))
    agents.sort(key=lambda agent: agent.runs[0].started or "~")
    for agent in agents:
        if agent.workflow in flows:
            flows[agent.workflow].agents.append(agent.id)
    return agents, sorted(flows.values(), key=lambda flow: flow.started or "~")


# --- What the transcripts say about them ---

def _find_calls(threads: dict[str, list[Transcript]]) -> _Calls:
    found = _Calls()
    for thread, transcripts in threads.items():
        for call in (call for one in transcripts for calls in one.calls.values() for call in calls):
            block, details = call.block, call.details
            found.by_id[block["tool_use_id"]].append((thread, call))
            if woken := plain_id(details.get("resumedAgentId")):
                block["agent"] = f"a-{woken}"
                found.woken[woken].append((thread, call))
            elif block["tool"] in ("Agent", "Task") and (name := plain_id(details.get("agentId") or details.get("taskId"))):
                found.agents[name].append((thread, call))
            elif block["tool"] == "TaskStop" and call.answered and not block["result"]["error"]:
                found.stopped[string(dig(block["input"], "task_id"))] = call
            run = plain_id(details.get("runId"))
            if not run and block["tool"] == "Workflow" and call.answered:
                run = next(iter(_RUN_ID.findall(plain(call.given))), "")
            if run:
                block["workflow"] = f"w-{run}"
                found.workflows[run].append((thread, call))
    for placed in (*found.by_id.values(), *found.agents.values(), *found.workflows.values(), *found.woken.values()):
        placed.sort(key=lambda one: standing(one[1].step))
    return found


def standing(node: dict) -> int:
    """Which version of a row counts, the lowest first: one still in its transcript, one that was there, a copy of another's."""
    return {"old": 1, "inherited": 2}.get(node["branch"], 0)


def _that_count(nodes: list[dict]) -> list[dict]:
    """The nodes without those of whose row a version that counts more is there too."""
    best: dict[str, int] = {}
    for node in nodes:
        best[node["id"]] = min(standing(node), best.get(node["id"], standing(node)))
    return [node for node in nodes if standing(node) == best[node["id"]]]


def _is_copy(node: dict) -> bool:
    return node["branch"] == "inherited"


def _each_once(placed: list[Placed]) -> list[Call]:
    """The calls without the copies that other threads have of them. One copied from another session has only that copy."""
    calls: dict[str, Call] = {}
    for _, call in placed:
        calls.setdefault(call.block["tool_use_id"], call)
    return list(calls.values())


def _find_notifications(threads: dict[str, list[Transcript]]) -> dict[str, list[_Told]]:
    """Task notifications by task id, oldest first. Two that say the same may be about two runs."""
    found: dict[str, list[_Told]] = defaultdict(list)
    turns: dict[str, dict] = {}
    for node in _that_count([node for transcripts in threads.values() for one in transcripts for node in one.nodes
                             if node.get("origin") == "notification"]):
        turns.setdefault(node["id"], node)
    for node in turns.values():
        for text in NOTIFICATION.findall("\n".join(string(part.get("text")) for part in node["body"])):
            tags, result = dict(_TAG.findall(text.split("<result>")[0])), RESULT.search(text)
            found[tags.get("task-id", "")].append(_Told(
                seconds(node["at"]) or 0, tags.get("tool-use-id", ""), tags.get("status", "completed"),
                body(result and html.unescape(result[1])), node))
    for known in found.values():
        known.sort(key=lambda one: one.at)
    return found


# --- Workflows ---

def _workflow(run_id: str, threads: dict[str, list[Transcript]], files: Files, calls: _Calls,
              told: dict[str, list[_Told]]) -> Workflow:
    run, launches = files.runs.get(run_id, {}), calls.workflows.get(run_id, [])
    details = launches[0][1].details if launches else {}
    flow = Workflow(
        f"w-{run_id}", run.get("workflowName") or details.get("workflowName"),
        run.get("summary") or details.get("summary"), parent=launches[0][0] if launches else None,
        calls=[call.block for call in _each_once(launches)],
        task_id=run.get("taskId") or details.get("taskId"), ms=run.get("durationMs"),
        phases=clean(run.get("phases")) or [],
        script_path=run.get("scriptPath") or details.get("scriptPath"), arguments=clean(run.get("args")),
        result=clean(run.get("result")), error=run.get("error"), logs=clean(run.get("logs")) or [],
        tokens=run.get("totalTokens"), tool_calls=run.get("totalToolCalls"), ended=run.get("timestamp"))
    begun, known = launches[0][1].at if launches else None, told.get(string(flow.task_id), [])
    times = [at for agent, name in files.run_of.items() if name == run_id
             for one in threads.get(f"a-{agent}", ()) for at in one.times]
    flow.copied = bool(launches) and _is_copy(launches[0][1].step) and not times and all(_is_copy(one.node) for one in known)
    flow.started = iso(seconds(run.get("startTime")) or begun)
    if run:
        flow.status = string(run.get("status")) or "unknown"
    elif known:
        flow.status, flow.ended = known[-1].status, known[-1].node["at"]
        flow.result = "\n".join(string(part.get("text")) for part in known[-1].report) or None
    elif stop := calls.stopped.get(string(flow.task_id)):
        flow.status, flow.ended = "killed", iso(stop.at)
    else:
        flow.status = "unknown" if flow.copied else files.idle(max(times, default=begun))
    return flow


def _progress(run: dict, agent: str) -> dict:
    entries = run.get("workflowProgress")
    return next((entry for entry in (entries if isinstance(entries, list) else ())
                 if dig(entry, "agentId") == agent), {})


# --- Agents ---

def _agent(name: str, threads: dict[str, list[Transcript]], files: Files, calls: _Calls, told: dict[str, list[_Told]],
           flows: dict[str, Workflow]) -> Agent:
    meta, journal, run_id = files.metas.get(name, {}), files.journals.get(name, {}), files.run_of.get(name)
    progress, begun = _progress(files.runs.get(run_id, {}), name), journal.get("started", {})
    agent = Agent(
        f"a-{name}", meta.get("agentType") or progress.get("agentType"),
        meta.get("description") or progress.get("label") or begun.get("label"),
        progress.get("model") or meta.get("model"), workflow=f"w-{run_id}" if run_id else None,
        phase=meta.get("workflowPhase") or progress.get("phaseTitle") or begun.get("phase"),
        depth=meta["spawnDepth"] if isinstance(meta.get("spawnDepth"), int) else 1, fork=bool(meta.get("isFork")),
        recorded=f"a-{name}" in threads)
    own = threads.get(agent.id, [])

    parent = f"a-{plain_id(meta['parentAgentId'])}" if meta.get("parentAgentId") else "main"
    launches = calls.by_id.get(string(meta.get("toolUseId"))) or calls.agents.get(name, [])
    for _, call in launches:
        call.block["agent"] = agent.id
    # A fork repeats the call that started it, so the parent its own file names comes first.
    agent.parent, launch = min(launches, key=lambda one: one[0] != parent, default=(None, None))
    if launch:
        agent.call, agent.description = launch.block, agent.description or dig(launch.block["input"], "description")
    elif agent.workflow in flows:
        flow = flows[agent.workflow]
        agent.parent, agent.call = flow.parent, next(iter(flow.calls), None)

    copied = {node["id"] for one in own for node in one.nodes if _is_copy(node)}
    nodes = _that_count([node for one in own for node in one.nodes if node["id"] not in copied])
    agent.task = body(dig(launch.block["input"], "prompt")) if launch else _task(nodes)
    ran = dict.fromkeys(node["model"] for node in nodes if node["t"] == "step" and node["blocks"] and node["model"])
    agent.model = ", ".join(ran) or string(launch and launch.details.get("resolvedModel")) or agent.model
    times = sorted({at for one in own for at in one.times})
    if agent.workflow and not launch:
        # The first row may repeat the user's own prompt, with the time of that.
        first = seconds(progress.get("startedAt")) or next(iter(times[1:2] or times), None)
    else:
        first = next(iter(times), launch.at if launch else None)
    woken = sorted(_each_once(calls.woken.get(name, [])), key=lambda call: call.at or 0)
    copies = [None for call in woken if _is_copy(call.step)]
    wakes = [*copies, *(at for one in own for at in one.wakes.values())]
    agent.runs = [Run(launch.block if launch else None, iso(first))]
    agent.runs += [Run(call.block if call else None, iso(at or (call.at if call else None)))
                   for call, at in zip_longest(woken, wakes)]

    reports = _share(told.get(name, []), agent.runs)
    for index, (run, notice) in enumerate(zip(agent.runs, reports)):
        later = seconds(agent.runs[index + 1].started) if index + 1 < len(agent.runs) else None
        begin = seconds(run.started) or 0
        mine = [at for at in times if at >= begin - 1 and (later is None or at < later)]
        run.ended = iso(max(mine, default=None))
        _finish(run, None if index else launch, notice, journal.get("result", {}).get("result"))
        if run.outcome == "running" and agent.workflow:
            state, flow = string(progress.get("state")), flows[agent.workflow]
            over = flow.status if flow.status not in ("completed", "running") else "interrupted"
            run.outcome = _STATES.get(state, over if flow.status != "running" else "running")
        if run.outcome == "running":
            run.outcome = "killed" if name in calls.stopped else files.idle(max(mine)) if mine else "unknown"
        words, found = _last_words([node for node in nodes if node["t"] == "step"
                                    and begin - 1 <= (seconds(node["at"]) or 0) < (later or 1e12)])
        # To the parent Claude Code then only says that the report was handed back.
        if not run.report or found == "handback" and run.outcome == "completed":
            run.report, run.reported = words, found
    flow = flows.get(agent.workflow)
    is_from_before = all(_is_copy(call.step) for _, call in launches) if launches else bool(flow and flow.copied)
    agent.copied = is_from_before and not times and len(copies) == len(woken) \
        and all(_is_copy(run.notice) for run in agent.runs if run.notice)
    return agent


def _task(nodes: list[dict]) -> list[dict]:
    """What a workflow agent was told: the last message before its first step."""
    task: list[dict] = []
    for node in nodes:
        if node["t"] == "step":
            break
        if node["t"] == "turn":
            task = node["body"]
    return task


def _share(told: list[_Told], runs: list[Run]) -> list[_Told | None]:
    """The notification of each run, and the first of those that say the same of it.

    One may arrive only after the next run has begun: it names the call that began its own, or there is one for each run left.
    """
    shares: list[_Told | None] = []
    left = list(told)
    for index in range(len(runs)):
        limit = seconds(runs[index + 1].started) if index + 1 < len(runs) else None
        mine = [one for one in left if limit is None or one.at < limit]
        began = [dig(run.call, "tool_use_id") for run in runs[index:]]
        if not mine and left and (left[0].call == began[0] or left[0].call not in began and len(left) >= len(began)):
            mine = left[:1]
        shares.append(next((one for one in mine if (one.status, one.report) == (mine[-1].status, mine[-1].report)), None))
        left = left[len(mine):]
    return shares


def _finish(run: Run, launch: Call | None, told: _Told | None, returned: object) -> None:
    """Take the outcome from the parent's side, then from the workflow's journal."""
    if launch and launch.answered and launch.block["result"]["error"]:
        run.outcome, run.report, run.reported = "failed", launch.block["result"]["body"], "result"
    elif launch and launch.details.get("status") == "completed":
        report = dig(launch.details, "handbackReport", "text") or launch.details.get("content")
        run.outcome, run.report, run.reported = "completed", body(report), "result"
    elif told:
        run.outcome, run.report, run.notice = told.status, told.report, told.node
        run.reported, run.ended = "notification" if told.report else None, run.ended or told.node["at"]
    elif returned is not None:
        run.outcome, run.reported = "completed", "journal"
        run.report = body(returned) if isinstance(returned, str) else [{"text": dump(returned)}]


def _last_words(steps: list[dict]) -> tuple[list[dict], str | None]:
    """What an agent handed back in these steps, or else the last text it wrote; first in those still in its transcript."""
    steps = sorted(steps, key=lambda step: step["branch"] != "old")
    for step in reversed(steps):
        for block in reversed(step["blocks"]):
            if block["t"] == "call" and block["tool"] == "SubagentHandback" and not dig(block, "result", "error"):
                return body(dig(block["input"], "message")), "handback"
    for step in reversed(steps):
        for block in reversed(step["blocks"]):
            if block["t"] == "text":
                return [{"text": block["text"]}], "last text"
    return [], None
