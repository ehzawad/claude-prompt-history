"""The parts of the reference page that state something about many nodes: the index, the figures and the tables.

Added up from the reference's own nodes and from plain readings of the raw files, not with the oracle's code.
"""

from __future__ import annotations

import html
import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from drawn import stamp

COUNTERS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
INPUT = {"cache_read_input_tokens": "from the cache", "cache_creation_input_tokens": "written to the cache",
         "input_tokens": "not cached"}


def iso(milliseconds: int) -> str:
    return datetime.fromtimestamp(milliseconds / 1000, timezone.utc).isoformat().replace("+00:00", "Z")


def between(text: str, tag: str) -> str:
    return text.partition(f"<{tag}>")[2].rpartition(f"</{tag}>")[0]


def filled(entry: dict) -> dict:
    return {key: value for key, value in entry.items() if value not in (None, "", [], {}, False)}


def places_of(nodes: list[dict]) -> dict[str, list[str]]:
    """Every node of every thread in order, a step with its calls."""
    found: dict[str, list[str]] = defaultdict(list)
    for node in nodes:
        calls = [str(block.get("id")) for block in node.get("blocks") or []
                 if isinstance(block, dict) and block.get("t") == "call"]
        found[str(node.get("thread") or f"{node.get('t')}s")].append(" ".join([str(node.get("id")), *calls]))
    return found


class Stated:
    """Mixed into the builder, after its nodes are made."""

    def raw(self, source) -> list[dict]:
        rows = [self.session.row(source, p) for p in range(len(source.rows))]
        return [row for p, row in enumerate(rows) if isinstance(row, dict) and source.rows[p].first == p]

    def index(self) -> dict:
        main = [row for source in self.session.sources.values() if source.kind == "main" and not source.old
                for row in self.raw(source)]
        self.main_rows = main
        about = {f"a-{agent}": self.agent_entry(agent, source) for agent, source in self.session.agents.items()}
        for run in self.session.runs:
            about[f"w-{run}"] = self.workflow_entry(run)
        return {"about": about, "places": places_of(self.nodes),
                "directories": self.values(main, "cwd"), "sources": self.listed}

    @staticmethod
    def values(rows: list[dict], key: str) -> list[str]:
        return list(dict.fromkeys(row[key] for row in rows if row.get(key)))

    def shown_calls(self, live: bool = True) -> list[tuple[dict, dict]]:
        return [(node, block) for node in self.nodes if node["t"] == "step" and (node["branch"] == "live" or not live)
                for block in node["blocks"] if block["t"] == "call"]

    def agent_entry(self, agent: str, source) -> dict:
        meta = self.session.meta.get(agent, {})
        rows = [row for row in self.raw(source) if row.get("timestamp") and row.get("type") in ("user", "assistant")]
        copied = {name for row in self.main_rows for name in (row.get("uuid"), (row.get("message") or {}).get("id"))}
        steps = [node for node in self.nodes if node["t"] == "step" and node["thread"] == f"a-{agent}"]
        told = [(node, node["body"][0]["text"]) for node in self.nodes if node.get("origin") == "notification"
                and node["branch"] == "live" and f"<task-id>{agent}<" in node["body"][0]["text"]]
        rows = [row for row in rows if row["uuid"] not in copied and row["message"].get("id", "") not in copied]
        starts = [0] + [n for n, row in enumerate(rows) if (row.get("origin") or {}).get("kind") == "coordinator"]
        calls = [self.call_of(meta["toolUseId"])] if meta.get("toolUseId") else [None]
        calls += [block["id"] for _, block in self.shown_calls() if block["tool"] == "SendMessage"]
        runs = []
        for number, start in enumerate(starts):
            own = rows[start:starts[number + 1] if number + 1 < len(starts) else None]
            began = [entry["startedAt"] for entry in self.run_file(source.run).get("workflowProgress", [])
                     if entry["agentId"] == agent and entry.get("startedAt")]
            run = {"call": calls[number], "started": iso(began[0]) if began else own[0]["timestamp"],
                   "ended": max(row["timestamp"] for row in own), "notice": None}
            if number < len(told):
                node, text = told[number]
                run.update(outcome=between(text, "status"), report=[{"text": between(text, "result")}],
                           reported="notification", notice=node["id"])
            else:
                run.update(self.returned(agent, source))
            runs.append(run)
        parent = f"a-{meta['parentAgentId']}" if meta.get("parentAgentId") else "main"
        flow = next((block["id"] for _, block in self.shown_calls() if block["workflow"] == f"w-{source.run}"), None)
        return filled({
            "type": meta.get("agentType"), "description": meta.get("description"),
            "model": steps[-1]["model"] if steps else None, "parent": parent, "call": calls[0] or flow,
            "workflow": source.run and f"w-{source.run}", "phase": meta.get("workflowPhase"),
            "depth": meta.get("spawnDepth"), "fork": meta.get("isFork"), "recorded": True, "runs": runs})

    def call_of(self, wanted: str) -> str:
        return next(block["id"] for _, block in self.shown_calls() if block["tool_use_id"] == wanted)

    def returned(self, agent: str, source) -> dict:
        """What the parent's result or the journal says, for an agent without a notification."""
        for parent in self.session.transcripts:
            for row in self.raw(parent):
                details = row.get("toolUseResult")
                if isinstance(details, dict) and details.get("agentId") == agent and details.get("content"):
                    return {"outcome": details["status"], "report": self.body(details["content"]), "reported": "result"}
        for journal in self.session.sources.values():
            for row in self.raw(journal) if journal.kind == "journal" and journal.run == source.run else ():
                if row["type"] == "result" and row["agentId"] == agent:
                    return {"outcome": "completed", "reported": "journal",
                            "report": [{"text": json.dumps(self.clean(row["result"]), indent=1)}]}
        return {"outcome": "running", "report": [], "reported": None}

    def run_file(self, run: str | None) -> dict:
        source = next((source for source in self.session.sources.values()
                       if run and source.name.endswith(f"/workflows/{run}.json")), None)
        return json.loads(source.whole()) if source else {}

    def workflow_entry(self, run: str) -> dict:
        value = self.clean(self.run_file(run))
        script = next((node["id"] for node in self.nodes if node.get("kind") == "workflow script"
                       and run in node["src"][0][0]), None)
        return filled({
            "name": value["workflowName"], "summary": value["summary"], "status": value["status"], "parent": "main",
            "calls": [block["id"] for _, block in self.shown_calls() if block["workflow"] == f"w-{run}"],
            "task_id": value["taskId"], "started": iso(value["startTime"]), "ended": value["timestamp"],
            "ms": value["durationMs"], "phases": value["phases"], "script": script, "script_path": value["scriptPath"],
            "arguments": value["args"], "result": value["result"], "error": value["error"], "logs": value["logs"],
            "tokens": value["totalTokens"], "tool_calls": value["totalToolCalls"]})

    # Figures and tables

    def figures(self) -> list[tuple[str, str]]:
        live = [node for node in self.nodes if node.get("branch") == "live"]
        steps = [node for node in live if node["t"] == "step" and node["model"] != "<synthetic>"]
        calls = [block for _, block in self.shown_calls()]
        denied = sum((block["permission"] or {}).get("decision") == "reject" for block in calls)
        failed = sum(bool(block["result"] and block["result"]["error"]) for block in calls) - denied
        own = [n for n in live if n["t"] == "turn" and n["thread"] == "main"
               and n["origin"] in ("typed", "midturn", "command", "sdk")]
        status = Counter(node["request"]["status"] for node in steps)
        lost = sum(bool(b["result"] and b["result"]["saved"] and not b["result"]["saved"]["complete"]) for b in calls)
        self.unlisted = sum("bashEditDiff" in (block["result"] or {}).get("notes", {}) for block in calls)
        gone = [(lost, "saved outputs that are gone"),
                (sum(node.get("kind", "").startswith("queued") for node in live), "queued texts of unknown fate"),
                (sum(block["result"] is None for block in calls), "calls without a result"),
                (self.unlisted, "commands whose changes to files are not known"),
                (sum(node.get("kind") == "unreadable row" for node in live), "unreadable rows")]
        self.changes = self.changed(calls)
        lines = [sum(change[side] or 0 for changes in self.changes.values() for change in changes) for side in (0, 1)]
        last = {row["type"]: row for row in self.main_rows}
        titles = [row.get("aiTitle") or row["customTitle"] for row in self.main_rows if row["type"].endswith("-title")]
        digest = Path(self.out / "record.jsonl.gz").read_bytes()
        found = [
            ("Prompts", f"{len(own)}"),
            ("Steps", f"{len(steps):,}"),
            ("Tool calls", f"{len(calls)}" + f" {failed} failed" * bool(failed) + f" {denied} denied" * bool(denied)),
            ("Agents", f"{len(self.session.agents)}"), ("Workflows", f"{len(self.session.runs)}"),
            ("Files changed", f"{len(self.changes)} +{lines[0]} \u2212{lines[1]}"),
            ("Input tokens", f"{sum(self.totals[key] for key in INPUT):,} "
             + ", ".join(f"{self.totals[key]:,} {how}" for key, how in INPUT.items())),
            ("Output tokens", f"{self.totals['output_tokens']:,}"),
            ("Session", Path(self.session.folders[0]).name), ("Project folder", self.session.folders[0].split("/")[0]),
            ("Captured", "2030-01-03 09:00, capture 1"), ("Record", self.sha(digest)),
            ("Claude Code", ", ".join(self.values(self.main_rows, "version"))),
            ("Directories", "\n".join(self.values(self.main_rows, "cwd"))),
            ("Permission modes", ", ".join(self.values(self.main_rows, "permissionMode"))),
            ("Other titles", "\n".join(dict.fromkeys(name for name in titles if name != titles[-1]))),
            ("Git branches", ", ".join(self.values(self.main_rows, "gitBranch"))),
            ("Cost", f"${last['cost-state']['totalCostUSD']:,.2f}"),
            ("Source files", ", ".join(f"{n} {state}" for state, n in self.states.items())),
            ("Prompts sent", ", ".join(f"{n} {name}" for name, n in status.items())),
            ("Not there", "\n".join(f"{n} {words}" for n, words in gone if n)), ("Masked", "3 key")]
        return [*found, *((name, f"{len(table) - 1}") for name, table in self.tables().items())]

    def details(self, call: dict) -> dict:
        for source in self.session.transcripts:
            for row in self.raw(source):
                if any(block.get("tool_use_id") == call["tool_use_id"] for block in self.blocks(row)):
                    return row["toolUseResult"] if isinstance(row.get("toolUseResult"), dict) else {}
        return {}

    def changed(self, calls: list[dict]) -> dict[str, list[tuple]]:
        """{path: [(lines added, lines removed, what happened to it, call)]}, with None for lines nobody recorded."""
        found: dict[str, list[tuple]] = defaultdict(list)
        for call in calls:
            details = self.details(call) if call["tool"] in ("Edit", "Write", "Bash") else {}
            patch = [line for hunk in details.get("structuredPatch") or [] for line in hunk["lines"]]
            count = (sum(line[0] == "+" for line in patch), sum(line[0] == "-" for line in patch))
            if call["tool"] == "Write":
                written = details.get("content") or call["input"]["content"]
                found[call["input"]["file_path"]].append((len(written.splitlines()), 0, "created", call["id"]))
            elif call["tool"] == "Edit":
                given = [Counter(call["input"][key].splitlines()) for key in ("new_string", "old_string")]
                asked = ((given[0] - given[1]).total(), (given[1] - given[0]).total())
                found[call["input"]["file_path"]].append((*(count if patch else asked), "", call["id"]))
            for item in details.get("bashEditDiff", {}).get("files", []):
                patch = [line for hunk in item["hunks"] for line in hunk["lines"]]
                found[item["filePath"]].append((sum(line[0] == "+" for line in patch),
                                                sum(line[0] == "-" for line in patch), "", call["id"]))
            for path in details.get("bashEditDiff", {}).get("deletedFiles", []):
                found[path].append((None, None, "deleted", call["id"]))
        merged: dict[str, list[tuple]] = defaultdict(list)
        self.beside: dict[str, list[str]] = defaultdict(list)
        for path, changes in found.items():
            repository, _, rest = path.partition("/.claude/worktrees/")
            merged[whole := f"{repository}/{rest.partition('/')[2]}" if rest else path] += changes
            self.beside[whole] += [f"\nin a worktree: {path}"] * bool(rest)
        return merged

    def tables(self) -> dict[str, list[list[str]]]:
        calls = self.shown_calls()
        files = [["File", "Lines", "When"]]
        for path, changes in self.changes.items():
            fate = "".join(f" ({change[2]})" for change in changes if change[2])
            more = " or more" if any(change[0] is None for change in changes) else ""
            added, removed = (sum(change[side] or 0 for change in changes) for side in (0, 1))
            lines = f"+{added} \u2212{removed}{more}" if added or removed or not more else "not recorded"
            files.append([path + fate + "".join(self.beside[path]), lines,
                          ", ".join(dict.fromkeys(change[3] for change in changes))])
        tools = defaultdict(lambda: [0, 0])
        for _, call in calls:
            tools[call["tool"]][0] += 1
            tools[call["tool"]][1] += bool(call["result"] and call["result"]["error"])

        def of(command: str, whole: bool = False) -> str:
            return next(call["id"] for _, call in calls if command == call["input"].get("command")
                        or not whole and command in str(call["input"].get("command")))

        links = [row for row in self.main_rows if row["type"] == "pr-link"]
        return {
            "Files changed": files,
            "Commits": [["Commit", "Subject", "When"], ["abc1234", "Say two as a number", of("git add")],
                        ["def5678", "Count in fives", of("--amend")], ["9abcdef", "Count in sixes", of("--amend")],
                        ["0f1e2d", "not reported", of("./release")]],
            "Pushes": [["To", "When"], ["main", of("git push origin")], ["topic", of("git push", whole=True)],
                       ["topic", of("--force")], ["release", of("./release")], ["trunk", of("gh repo create")]],
            "Pull requests": [["Pull request", "Repository", "When"],
                              *([f"{r['prUrl']} (merged)", r["prRepository"], of("pr merge")] for r in links),
                              ["#6 (created)", "", of("pr create")],
                              ["https://example.invalid/pull/7 (commented)", "", of("pr comment")]],
            "Tools": [["Tool", "Calls", "Failed or denied"], *([name, str(n), str(bad or "")]
                                                              for name, (n, bad) in tools.items())]}

    def models(self) -> list[list[str]]:
        rows: dict[str, Counter] = defaultdict(Counter)
        for node in self.nodes:
            if node["t"] != "step" or node["branch"] == "old" and node["usage"] is None:
                continue
            usage = Counter(node["usage"] or {})
            usage["steps"] = 1
            synthetic = node["model"] == "<synthetic>"
            if node["branch"] == "live" and not synthetic:
                rows[node["model"] or node["request"]["params"]["model"]].update(usage)
                if node["thread"] != "main":
                    rows["All agents"].update(usage)
            elif node["branch"] != "live":
                rows[f"Not counted: {node['branch']}"].update(usage)
        for source in self.session.sources.values():
            for row in self.raw(source) if source.kind == "calls" else ():
                if row["type"] == "attachment":
                    usage = row["attachment"]["came"]["usage"]
                    rows["Claude Code's own requests"].update({key: usage[key] for key in COUNTERS})
                    rows["Claude Code's own requests"]["thinking"] += usage["output_tokens_details"]["thinking_tokens"]
        head = ["", "Steps", *(f"Input {how}" for how in INPUT.values()), "Output", "of which thinking"]
        return [head, *([name, "" if name == "All agents" or "own" in name else f"{row['steps']:,}",
                         *(f"{row[key]:,}" for key in (*INPUT, "output_tokens", "thinking"))] for name, row in rows.items())]

    def title(self) -> str:
        return next(row["customTitle"] for row in reversed(self.main_rows) if row["type"] == "custom-title")

    def head_part(self) -> str:
        figures, models = self.figures(), self.models()
        figures.append(("Models and tokens", str(sum(name.startswith("model") for name, *_ in models))))
        lines = "".join(f"<div><dt>{label}</dt><dd>{html.escape(value).replace(chr(10), '<br>')}</dd></div>"
                        for label, value in figures)
        cells = "".join("<table>" + "".join("<tr>" + "".join(f"<td>{self.cell(cell)}</td>" for cell in row) + "</tr>"
                                            for row in table) + "</table>" for table in [*self.tables().values(), models])
        return f"<title>{html.escape(self.title())}</title><style>p{{}}</style><section id='record'><h2>About this record</h2><dl>{lines}</dl></section>{cells}" \
               "<p>Quiet commits and pushes, which report nothing, are only in the calls.</p>" \
               f"<p>Nobody knows what {self.unlisted} commands changed.</p>\n"

    def cell(self, text: str) -> str:
        """Calls and addresses in a table are links, a call by its time."""
        times = {call["id"]: step["at"] for step, call in self.shown_calls()}
        shown = re.sub(r"(?<!\S)c-[\w-]+", lambda call: f'<a href="#{call[0]}">{stamp(times[call[0]])}</a>',
                       html.escape(text).replace("\n", "<br>"))
        return re.sub(r"(?<!\S)https:\S+", lambda address: f'<a href="{address[0]}">{address[0]}</a>', shown)
