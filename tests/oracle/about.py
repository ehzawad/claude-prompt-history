"""What the page's index says about agents and workflows, against the files Claude Code wrote about them.

The index is a block of its own beside the nodes: {"about": {"a-<agent>": .., "w-<run>": ..}, "places": {thread: [ids]},
"directories": [..], "sources": [..]}. A reader sees it on the card of each agent and workflow, so it can lie like any node can.
"""

from __future__ import annotations

from agents import UNFINISHED, Agents
from quiet import SILENT, not_judged
from textmatch import hidden, hidden_in

# Field of a workflow's entry: field of its run file, and of the result of the call that started it.
FROM_RUN = {"name": ("workflowName", "workflowName"), "summary": ("summary", "summary"),
            "task_id": ("taskId", "taskId"), "script_path": ("scriptPath", "scriptPath"), "arguments": ("args", None),
            "phases": ("phases", None), "logs": ("logs", None), "result": ("result", None), "error": ("error", None),
            "tokens": ("totalTokens", None), "tool_calls": ("totalToolCalls", None), "ms": ("durationMs", None)}


class About(Agents):
    def check_about(self) -> None:
        self.gather()
        index = self.page.index
        if index is None:
            if self.session.agents or self.session.runs:
                self.fault("index-missing", "detail.html")
            return
        if not index:
            self.fault("page-unreadable", "index", why="not a JSON object")
            return
        self.check_fields("index", index, "index")
        entries = index.get("about") if isinstance(index.get("about"), dict) else {}
        for agent, source in self.session.agents.items():
            self.check_entry(entries, f"a-{agent}", self.check_agent, agent, source)
        for run in self.session.runs | self.launches.keys():
            self.check_entry(entries, f"w-{run}", self.check_workflow, run)
        known = {f"a-{agent}" for agent in self.session.agents} | {f"w-{run}" for run in {
            *self.session.runs, *self.launches}}
        for name in entries.keys() - known:
            self.check_unknown(name, entries[name])
        self.check_places(index.get("places"))
        folders = list(dict.fromkeys(self.values_of("cwd")))
        if hidden_in(index.get("directories"), folders) is None:
            self.fault("wrong-directories", "index", source=len(folders), page=len(index.get("directories") or []))
        if self.record and index.get("sources") != list(self.record.sources.values()):
            self.fault("wrong-sources", "index")

    def check_entry(self, entries: dict, name: str, check, *known) -> None:
        if isinstance(entries.get(name), dict):
            self.check_fields("agent" if name.startswith("a-") else "workflow", entries[name], name)
            check(name, entries[name], *known)
        else:
            self.fault("index-entry-missing", name)

    def check_unknown(self, name: str, entry) -> None:
        """An agent whose transcript is not there can only be known from the call that started it."""
        started = {told.details["agentId"] for told in self.told if told.details.get("agentId")}
        if name.removeprefix("a-") in started and isinstance(entry, dict) and not entry.get("recorded"):
            self.unknown("agent_without_a_transcript", name)
        else:
            self.fault("index-entry-invented", name if len(name) < 40 else "a long name")

    # Workflows

    def check_workflow(self, name: str, entry: dict, run: str) -> None:
        source, value, starts = self.run_source(run), self.run_file(run), self.launches.get(run, [])
        started = starts[0].details if starts else {}
        for key, (field, other) in FROM_RUN.items():
            wanted = value[field] if field in value else started.get(other) if other else None
            self.same_field(name, key, entry.get(key), wanted, "wrong-workflow-fact")
        if source:
            self.stated.add(source.name)
        status = entry.get("status")
        if status != value["status"] if value.get("status") else status not in UNFINISHED:
            self.fault("wrong-outcome", name, source=value.get("status") or "not finished", page=str(status)[:20])
        begun = [told.source.rows[self.calls[told.source.name, told.call]].when for told in starts
                 if (told.source.name, told.call) in self.calls]
        self.same_time(name, "started", entry.get("started"), [value["startTime"]] if value.get("startTime") else begun,
                       "wrong-workflow-fact")
        self.same_time(name, "ended", entry.get("ended"), [value.get("timestamp")], "wrong-workflow-fact")
        calls = [str(call) for call in entry.get("calls") or []]
        if len(calls) != len(starts) or not all(any(self.is_call(node, told.call, told.source) for node in calls)
                                                for told in starts):
            self.fault("wrong-workflow-fact", name, field="calls", source=len(starts), page=len(calls))
        if starts and entry.get("parent") not in {self.thread_from(told.source) for told in starts}:
            self.fault("wrong-workflow-fact", name, field="parent")
        self.check_script(name, entry.get("script"), run, value)
        self.check_output(name, entry.get("output"), str(value.get("taskId") or started.get("taskId")))

    def check_script(self, name: str, shown, run: str, value: dict) -> None:
        """The run file holds the script that ran. The file of the same name may have been edited since."""
        kept = value.get("script")
        files = [source for source in self.session.sources.values() if source.name.endswith(f"-{run}.js")]
        behind = [source for source, _ in self.referenced(shown) or []]
        if not kept and not files:
            if shown:
                self.fault("wrong-workflow-fact", name, field="script", why="invented")
        elif not kept and not any(source in files for source in behind) or kept and not any(
                hidden(text, kept) is not None for text in self.bodies.get(str(shown), [])):
            self.fault("wrong-workflow-fact", name, field="script", why="changed" if shown else "missing")

    def check_output(self, name: str, shown, task: str) -> None:
        """What the workflow printed, when its file was still there."""
        there = {source.name for source in self.session.sources.values()
                 if source.name.removesuffix("#old").endswith(f"/tasks/{task}.output")}
        if there and not there & {source.name for source, _ in self.referenced(shown) or []} or shown and not there:
            self.fault("wrong-workflow-fact", name, field="output", why="changed" if shown else "missing")

    # Everything else in the index

    def check_places(self, places) -> None:
        """The order the page opens nodes in: every node of a thread, a step together with its calls."""
        places = places if isinstance(places, dict) else {}
        for thread in {**self.order, **places}:
            names = places.get(thread, [])
            shown = [str(name).split() for name in names] if isinstance(names, list) else None
            if shown != self.order.get(thread, []):
                self.fault("wrong-places", str(thread)[:40], page=len(shown or []))

    def check_fields_of_files(self) -> None:
        for source in self.session.sources.values():
            kind = "file/agent" if source.name.endswith(".meta.json") else "file/workflow" \
                if source.name in self.stated else f"file/{source.path.name}"
            for field in not_judged(kind, self.fields(source)) if kind in SILENT else ():
                self.unknown(f"field_not_judged:{kind}.{field}", source.name)
