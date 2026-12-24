"""What the page's index says about each agent, against its own file, its .meta.json and what its parent was told."""

from __future__ import annotations

import html
import json
import re
from collections import defaultdict
from dataclasses import dataclass

from facts import Facts
from placing import instant
from rawsession import Row, Source, body_parts, plain, prompt_of, result_blocks
from textmatch import hidden, hidden_in

# Field of an agent's entry: field of its .meta.json.
FROM_META = {"type": "agentType", "description": "description", "phase": "workflowPhase", "depth": "spawnDepth",
             "fork": "isFork"}
UNFINISHED = {"running", "interrupted"}
NOTHING = (None, "", [], {}, False)


@dataclass(frozen=True)
class Told:
    """A tool result that tells of an agent or a workflow."""
    details: dict
    source: Source
    position: int
    call: str


@dataclass(frozen=True)
class News:
    """A notification about a background task."""
    text: str
    source: Source
    position: int

    @property
    def time(self) -> float:
        return instant(self.source.rows[self.position].when) or 0


def tag(text: str, name: str) -> str | None:
    """What stands in a tag of a notification. A result may itself hold tags, so it ends at the last one."""
    found = re.search(rf"<{name}>({'.*' if name == 'result' else '.*?'})</{name}>", text, re.S)
    return found[1] if found else None


class Agents(Facts):
    def gather(self) -> None:
        """Results that tell of agents and workflows, and notifications by the task they are about."""
        self.told: list[Told] = []
        self.launches: dict[str, list[Told]] = defaultdict(list)
        self.news: dict[str, list[News]] = defaultdict(list)
        for source in self.session.transcripts:
            for position in source.worked.told:
                if not self.tells(source.rows[position]) or source.rows[position].first != position:
                    continue
                row = self.session.row(source, position)
                for call in result_blocks(row):
                    self.told.append(Told(row["toolUseResult"], source, position, call))
                    if run := row["toolUseResult"].get("runId"):
                        self.launches[str(run)].append(self.told[-1])
            for position, row in enumerate(source.rows):
                if row.want == "turn" and "notification" in row.origins and self.tells(row) and row.first == position:
                    text = plain(prompt_of(self.session.row(source, position)))
                    if task := tag(text, "task-id"):
                        self.news[task.strip()].append(News(text, source, position))

    @staticmethod
    def tells(row: Row) -> bool:
        """Whether a row is the only one that says something. What a fork repeats stands in its parent too."""
        return row.branch != "inherited" or row.copied

    def is_from_before(self, name: str) -> bool:
        """Whether an agent or a workflow started before /branch made this session, and no row says anything of it since."""
        tells = [told for told in self.told if name[2:] in map(told.details.get, ("agentId", "resumedAgentId", "runId"))]
        news = [item for task in {name[2:], *(told.details.get("taskId") for told in tells)} for item in self.news.get(task, ())]
        return bool(tells) and all(one.source.rows[one.position].copied for one in (*tells, *news))

    def agents_of_calls(self) -> set[str]:
        """Those of which only the call that started them, and what came back, is there."""
        return {told.details["agentId"] for told in self.told if told.details.get("agentId")} - self.session.agents.keys()

    def thread_from(self, source: Source) -> str | None:
        """The page's name for the thread of a file."""
        return self.thread_of.get(source.name.removesuffix("#old") if source.agent else "main")

    # Small comparisons

    def same_field(self, name: str, key: str, shown, wanted, code: str) -> None:
        if wanted in NOTHING and shown in NOTHING:
            return
        spans = hidden_in(shown, wanted, key)
        if spans is None:
            why = "missing" if shown in NOTHING else "invented" if wanted in NOTHING else "changed"
            self.fault(code, name, field=key, why=why)
        else:
            self.hide(spans, name)

    def same_time(self, name: str, key: str, shown, wanted: list, code: str) -> None:
        known = [time for time in map(instant, wanted) if time is not None]
        time = instant(shown) if shown is not None else None
        if not any(time is not None and abs(time - one) < 0.002 for one in known) and (known or time is not None):
            self.fault(code, name, field=key, why="missing" if time is None else "changed")

    def is_call(self, node: str, call: str | None, source: Source | None) -> bool:
        """Whether a node of this id shows this very call in the thread of this file."""
        return self.call_named.get(node) == call and (
            source is None or node in self.nodes and self.nodes[node][3] == self.thread_from(source))

    # Agents

    def check_agent(self, name: str, entry: dict, agent: str, source: Source) -> None:
        meta = self.session.meta.get(agent)
        if meta is None:
            self.unknown("agent_without_a_meta_file", name)
        else:
            for key, field in FROM_META.items():
                wanted = meta.get(field) if field in meta or key != "depth" else self.depth_of(source)
                self.same_field(name, key, entry.get(key), wanted, "wrong-agent-fact")
            self.check_model(name, entry.get("model"), meta, source)
            self.check_start(name, entry, meta, source)
        self.same_field(name, "workflow", entry.get("workflow"), source.run and f"w-{source.run}", "wrong-agent-fact")
        self.same_field(name, "recorded", entry.get("recorded"), True, "wrong-agent-fact")
        self.check_runs(name, entry.get("runs"), agent, source, meta or {})

    def depth_of(self, source: Source) -> int:
        """How many agents deep one was started, for an older file that does not say so."""
        above = self.session.parents.get(source.name, [])
        return 1 + (self.depth_of(above[0]) if above and above[0].agent else 0)

    def check_model(self, name: str, shown, meta: dict, source: Source) -> None:
        ran = {model for (thread, _), model in self.models.items() if thread == source.name}
        if shown in ran:
            return
        if shown is not None and shown == meta.get("model"):
            self.allowed["agent_model_as_asked_for_not_as_run"] += bool(ran)
        elif shown is not None or ran:
            self.fault("wrong-agent-fact", name, field="model", why="missing" if shown is None else "changed")

    def check_start(self, name: str, entry: dict, meta: dict, source: Source) -> None:
        """The call and the thread an agent was started from."""
        if source.run:
            starts = [(launch.call, launch.source) for launch in self.launches.get(source.run, [])]
        else:
            starts = [(meta.get("toolUseId"), parent) for parent in self.session.parents.get(source.name, [])
                      if meta.get("toolUseId")]
        if not starts:
            self.unknown("start_of_an_agent_not_known", name)
        elif not any(self.is_call(str(entry.get("call")), *start) for start in starts):
            self.fault("wrong-agent-fact", name, field="call", why="missing" if not entry.get("call") else "changed")
        if starts and entry.get("parent") not in {self.thread_from(place) for _, place in starts}:
            self.fault("wrong-agent-fact", name, field="parent", why="changed")

    def check_runs(self, name: str, runs, agent: str, source: Source, meta: dict) -> None:
        if not isinstance(runs, list) or not all(isinstance(run, dict) for run in runs):
            self.fault("wrong-agent-fact", name, field="runs", why="not a list of runs")
            return
        again = sorted((told for told in self.told if told.details.get("resumedAgentId") == agent),
                       key=lambda told: told.position)
        if len(runs) != 1 + len(again):
            self.fault("wrong-agent-fact", name, field="runs", source=1 + len(again), page=len(runs))
            return
        cuts = [*self.starts_of_runs(source, again), len(source.rows)]
        calls = [meta.get("toolUseId"), *(told.call for told in again)]
        for number, (run, call) in enumerate(zip(runs, calls)):
            span = range(*cuts[number:number + 2])
            times = [source.rows[p].when for p in span if self.is_own(source.rows[p])]
            where = name if len(runs) == 1 else f"{name} run {number + 1}"
            self.check_fields("run", run, where)
            if call and not source.run and not self.is_call(str(run.get("call")), call, None) \
                    or source.run and run.get("call") is not None:
                self.fault("wrong-agent-fact", where, field="call of the run")
            begun = [entry.get("startedAt") for entry in self.progress(source.run) if entry.get("agentId") == agent]
            self.same_time(where, "started", run.get("started"),
                           [time for time in begun if time] or times[:2 if source.run else 1], "wrong-agent-fact")
            self.same_time(where, "ended", run.get("ended"), [max(times, key=instant, default=None)],
                           "wrong-agent-fact")
            self.check_outcome(where, run, agent, source, span)

    @staticmethod
    def is_own(row) -> bool:
        return bool(row.when) and row.want != "quiet" and row.branch not in ("inherited", "forked here")

    def starts_of_runs(self, source: Source, again: list[Told]) -> list[int]:
        """An agent that is called again goes on in the same file, with a prompt written just before the result."""
        prompts = [p for p, row in enumerate(source.rows)
                   if self.is_own(row) and row.want == "turn" and "coordinator" in row.origins]
        starts = [0]
        for told in again:
            asked = instant(told.source.rows[told.position].when) or 0
            before = [p for p in prompts if p > starts[-1] and instant(source.rows[p].when) <= asked + 1]
            starts.append(before[-1] if before else starts[-1])
        return starts

    def check_outcome(self, where: str, run: dict, agent: str, source: Source, span: range) -> None:
        """How a run ended and what it returned: told to its parent, else in the journal, else in its own words."""
        begun = instant(run.get("started")) or 0
        until = instant(source.rows[span.stop].when) if span.stop < len(source.rows) else None
        news = [item for item in self.news.get(agent, ()) if item.time >= begun - 1
                and (until is None or item.time <= until)]
        done = [item.details for item in self.told if item.details.get("agentId") == agent
                and item.details.get("status") not in (None, "async_launched")
                and self.is_call(str(run.get("call")), item.call, None)]
        returned = self.journal.get((source.run, agent), [])
        words = [(kind, text) for p, kind, text in source.worked.reports
                 if p in span and source.rows[p].branch != "inherited"]
        told = {"notification": [text for item in news[-1:] if (text := tag(item.text, "result"))],
                "result": [(details.get("handbackReport") or {}).get("text") or details["content"]
                           for details in done if details.get("content")],
                "journal": returned,
                "handback": [text for kind, text in words if kind == "handback"],
                "last text": [text for kind, text in words if kind == "last text"]}
        state = tag(news[-1].text, "status") if news else done[-1]["status"] if done else None
        # What was handed back came as a message: result and notification then only say so.
        by_itself = told["handback"] and state in (None, "completed")
        first = "handback" if by_itself else next((kind for kind, texts in told.items() if texts), None)
        shown = run.get("reported")
        if shown is not None and shown not in told:
            self.fault("wrong-agent-fact", where, field="reported", page="not in the list")
        elif shown != first:
            self.fault("wrong-agent-fact", where, field="reported", source=first, page=shown)
        self.check_report(where, run.get("report"), told[first][-1] if first else None)
        if state is None:
            killed = self.run_file(source.run).get("status") if source.run else None
            state = "completed" if returned or news or done else killed if killed not in (None, "completed") else None
        if run.get("outcome") != state if state else run.get("outcome") not in UNFINISHED:
            self.fault("wrong-outcome", where, source=state or "not finished", page=str(run.get("outcome"))[:20])
        self.check_news_node(where, run.get("notice"), news)

    def check_news_node(self, where: str, notice, news: list[News]) -> None:
        places = {(source.name, p) for source, p in self.referenced(notice) or []}
        if (notice or news) and not any((item.source.name, item.position) in places for item in news):
            self.fault("wrong-agent-fact", where, field="notice", why="missing" if not notice else "changed")

    def check_report(self, where: str, shown, wanted) -> None:
        parts = [part for part in shown if isinstance(part, dict)] if isinstance(shown, list) else []
        if not isinstance(shown, list) or len(parts) != len(shown):
            self.fault("report-unreadable", where)
        for part in parts:
            self.check_part(part, where)
        if wanted is None:
            if parts:
                self.fault("report-invented", where)
            return
        text = "\n".join(str(part.get("text")) for part in parts if "text" in part)
        # A notification writes "<" as "&lt;", and the journal writes "<\\" for "<" before a tag name.
        forms = [wanted, html.unescape(wanted), wanted.replace("<\\", "<")] if isinstance(wanted, str) else \
            [wanted, json.loads(json.dumps(wanted).replace("<\\\\", "<"))]
        for form in forms:
            spans = hidden(text.strip(), form.strip()) if isinstance(form, str) else None
            spans = hidden_in(self.as_value(text), form) if spans is None and not isinstance(form, str) else spans
            if spans is not None:
                self.hide(spans, where)
                return
        self.check_body(parts, body_parts(wanted) if isinstance(wanted, (str, list)) else [("loose", wanted)], [wanted],
                        where, "report")

    # Run files of workflows

    def run_source(self, run: str) -> Source | None:
        return next((source for source in self.session.sources.values() if source.run == run
                     and source.name.removesuffix("#old").endswith(f"/workflows/{run}.json")), None)

    def run_file(self, run: str) -> dict:
        source = self.run_source(run)
        return self.fields(source) if source else {}

    def progress(self, run: str | None) -> list[dict]:
        entries = self.run_file(run).get("workflowProgress") if run else None
        return [entry for entry in entries or [] if isinstance(entry, dict)]
