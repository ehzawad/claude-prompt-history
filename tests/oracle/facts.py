"""The sums the static part states: its figures by label and its tables, each counted again from the raw rows."""

from __future__ import annotations

import re
from collections import Counter, defaultdict

from nodes import COUNTERS
from placing import instant
from rawsession import Source
from reported import COMMITS, PULLS, PUSHES, Reported
from textmatch import hidden
from unpack import drawable, one_line
from worked import Change, in_all, in_repository

OWN_WORDS = {"typed", "midturn", "command", "sdk"}
AMOUNT = re.compile(r"([+\u2212])?(\d{1,3}(?:,\d{3})+|\d+)(?![\d.])\s*([^\d\s,;+\u2212\u00b7][^\d\n,;+\u2212\u00b7]*)?")
INPUT = {"cache_read_input_tokens": "from the cache", "cache_creation_input_tokens": "written to the cache",
         "input_tokens": "not cached"}
MODEL_TABLE = ["", "Steps", *(f"Input {how}" for how in INPUT.values()), "Output", "of which thinking"]
SHA = re.compile(r"[0-9a-f]{64}")
TITLES = {"ai-title": "aiTitle", "custom-title": "customTitle", "agent-name": "agentName"}
MISSING = {"saved": "saved outputs", "queued": "queued texts", "calls": "calls without a result", "unreadable": "rows",
           "requests": "requests not recorded", "agents": "agents without a transcript",
           "cut": "files of which only the start was kept",
           "unlisted": "commands whose changes to files are not known"}


def amounts(text: str) -> dict[str, int]:
    """{"": 12, "failed": 3} for "12 3 failed", with a sign in place of the words where there is one."""
    found: dict[str, int] = {}
    for sign, number, words in AMOUNT.findall(text):
        found.setdefault(sign or words.strip(), int(number.replace(",", "")))
    return found


class Facts(Reported):
    def count_source(self) -> None:
        """Everything the facts add up, over the live rows and each reply and call once."""
        self.models: dict[tuple[str, str], str] = {}
        self.usage: dict[str, Counter] = defaultdict(Counter)
        self.live_calls: list[tuple[Source, str]] = []
        self.journal: dict[tuple, list] = defaultdict(list)
        self.stated: set[str] = set()
        self.prompts = self.live_steps = 0
        counted: set[str] = set()
        for source in self.session.sources.values():
            for position, row in enumerate(source.rows):
                if row.first != position:
                    continue
                if row.type == "attachment/model_call":
                    self.count_own_request(self.session.row(source, position)["attachment"])
                if row.want == "journal":
                    self.journal[source.run, row.ids[0]].append(self.session.row(source, position)["result"])
                if source.kind not in ("main", "agent"):
                    continue
                if row.want == "turn" and row.branch == "live" and source.kind == "main":
                    self.prompts += bool(row.origins & OWN_WORDS) and not row.may_be_notice
                elif row.want == "step" and row.inside and row.branch == "live":
                    self.live_calls += [(source, call) for call in row.ids]
                elif row.want == "step" and not row.inside and self.parts_of(source, position)[0] == position:
                    self.count_step(source, self.parts_of(source, position), counted)
                elif row.want == "request" and row.branch == "rewound" and not source.requests[row.text].answered:
                    self.usage["Not counted: rewound"]["steps"] += 1
                elif row.want == "request" and row.branch == "live" and not source.requests[row.text].answered:
                    self.live_steps += 1
                    model = (self.session.row(source, position).get("params") or {}).get("model")
                    for name in (str(model), "All agents") if source.agent else (str(model),):
                        self.usage[name]["steps"] += 1

    def count_step(self, source: Source, places: list[int], counted: set[str]) -> None:
        message = source.rows[places[0]].message
        answer = self.session.row(source, places[-1])["message"]
        if source.rows[places[0]].may_be_notice:
            return
        branch = source.rows[places[0]].branch
        self.models[source.name, message] = answer.get("model")
        if branch == "live" and message in counted:
            return
        if branch == "live":
            counted.add(message)
            self.live_steps += 1
            self.live_calls += [(source, call) for place in places for call in source.rows[place].ids]
        usage = answer.get("usage") or {}
        amount = self.amount(usage) + Counter(steps=1)
        if branch == "live":
            self.usage[str(answer.get("model"))].update(amount)
            if source.agent:
                self.usage["All agents"].update(amount)
        elif usage:
            self.usage["Not counted: " + {"forked here": "inherited"}.get(branch, branch)].update(amount)

    def count_own_request(self, record: dict) -> None:
        """Requests Claude Code makes for itself, such as the summary of a long session."""
        usage = (record.get("came") or {}).get("usage") if isinstance(record.get("came"), dict) else None
        if usage:
            self.usage["Claude Code's own requests"].update(self.amount(usage))

    @staticmethod
    def amount(usage: dict) -> Counter:
        amount = Counter({key: usage.get(key) or 0 for key in COUNTERS})
        amount["thinking"] = (usage.get("output_tokens_details") or {}).get("thinking_tokens") or 0
        return amount

    def values_of(self, field: str) -> list[str]:
        """The values a field of the main transcript took on, in the order they came up."""
        found = []
        for source in self.session.mains:
            rows = [self.session.row(source, p) for p, row in enumerate(source.rows) if row.uuid and row.first == p]
            found += [row[field] for row in rows if row.get(field)]
        return list(dict.fromkeys(found))

    def origins(self) -> dict[str, str]:
        """The sessions this one came from, each with the way it did: copied by /branch, or started by a program."""
        found: dict[str, str] = {}
        own = {folder.split("/", 1)[1] for folder in self.session.folders}
        for source in self.session.sources.values():
            for position, row in enumerate(source.rows if source.kind == "main" else ()):
                if row.type == "derived-from":
                    found |= {one["id"]: one["via"] for one in self.session.row(source, position)["sessions"]}
                elif row.branch == "inherited" and (fork := self.session.row(source, position).get("forkedFrom")):
                    found.setdefault(fork["sessionId"], "branch")
        return {session: way for session, way in found.items() if session not in own}

    def last_of(self, kind: str, copied: bool = True) -> dict | None:
        old = [source for source in self.session.transcripts if source.old and source.kind == "main"]
        rows = [(source, p) for source in [*old, *self.session.mains] for p, row in enumerate(source.rows)
                if row.type == kind and (copied or not row.copied)]
        return self.session.row(*rows[-1]) if rows else None

    def bad_calls(self) -> Counter:
        return Counter(source.worked.bad[call] for source, call in self.live_calls if call in source.worked.bad)

    def changed_files(self) -> dict[str, list[tuple[str, Change]]]:
        """Every change of each file with its call, in the order of time."""
        found: dict[str, list[tuple[str, Change]]] = defaultdict(list)
        for source, call in sorted((one for one in self.live_calls if one[1] in one[0].worked.changes), key=self.answered_at):
            for change in source.worked.changes[call]:
                found[in_repository(change.path)].append((call, change))
        return found

    def answered_at(self, place: tuple[Source, str]) -> str:
        source, call = place
        return source.rows[self.results[source.name, call]].when or ""

    # The figures

    def check_facts(self, totals: Counter) -> None:
        self.page_figures: dict[str, str] = {}
        for label, value in self.page.static.figures:
            if label in self.page_figures and amounts(value).get("") != amounts(self.page_figures[label]).get(""):
                self.fault("wrong-fact", label, why="two different numbers")
            self.page_figures.setdefault(label, value)
        files, bad = self.changed_files(), self.bad_calls()
        self.figure("Prompts", {"": self.prompts})
        self.figure("Steps", {"": self.live_steps})
        self.figure("Tool calls", {"": len(self.live_calls), **bad})
        lost = [agent for agent in self.agents_of_calls() if not self.is_from_before(f"a-{agent}")]
        runs = [run for run in self.session.runs | self.launches.keys() if not self.is_from_before(f"w-{run}")]
        self.figure("Agents", {"": sum(not self.is_from_before(f"a-{agent}") for agent in self.session.agents) + len(lost)})
        self.figure("Workflows", {"": len(runs)})
        self.figure("Files changed", {"": len(files)}, leave=("+", "\u2212"))
        self.figure("Tools", {"": len({source.worked.names[call] for source, call in self.live_calls})}, needed=False)
        self.figure("Input tokens", {"": sum(totals[key] for key in INPUT), **{how: totals[key] for key, how in INPUT.items()}})
        self.figure("Output tokens", {"": totals["output_tokens"]})
        self.figure("Models and tokens", {"": sum(not name.startswith(("All agents", "Not counted", "Claude Code's"))
                                                  for name in self.usage) or len(self.usage)})
        self.figure("Prompts sent", dict(self.sent_status))
        self.unlisted = sum(call in source.worked.unlisted for source, call in self.live_calls)
        self.figure("Not there", {MISSING["saved"]: self.lost_outputs, MISSING["queued"]: self.queued_lost,
                                  MISSING["calls"]: sum((source.name, call) not in self.results
                                                        for source, call in self.live_calls),
                                  MISSING["requests"]: self.sent_status["not recorded"],
                                  MISSING["unlisted"]: self.unlisted, MISSING["agents"]: len(lost),
                                  MISSING["cut"]: sum(source.is_cut for source in self.session.sources.values()),
                                  MISSING["unreadable"]: sum(
                                      row.type == "unparsed" for source in self.session.sources.values()
                                      if source.kind != "side" for row in source.rows)})
        if self.record:
            self.figure("Source files", Counter(item.get("state") for item in self.record.sources.values()))
            self.figure("Masked", self.record.end.get("redactions") or {})
        self.check_words()
        self.check_tables(files)
        for label in self.page_figures.keys() - self.compared:
            self.unknown("fact_not_compared", label if len(label) < 30 else "a long label")

    def figure(self, label: str, wanted: dict, needed: bool = True, leave: tuple = ()) -> None:
        self.compared.add(label)
        wanted = {key: number for key, number in wanted.items() if number}
        if label not in self.page_figures:
            if wanted and needed:
                self.fault("fact-missing", label)
            return
        shown = {self.phrase(label, key): number for key, number in amounts(self.page_figures[label]).items()
                 if number and key not in leave}
        for key in wanted.keys() | shown.keys():
            if wanted.get(key) != shown.get(key):
                self.fault("wrong-fact", label, item=key if key in wanted else "other words" if key else "",
                           source=wanted.get(key, 0), page=shown.get(key, 0))

    @staticmethod
    def phrase(label: str, words: str) -> str:
        if label != "Not there":
            return words
        def one(text: str) -> str:
            return re.sub(r"s\b", "", text)

        return next((phrase for phrase in MISSING.values()
                     if one(words).startswith(one(phrase)) or one(words).endswith(one(phrase))), words)

    def check_words(self) -> None:
        """Facts that are words: names, versions, folders, the cost."""
        # A session that has moved has more than one folder, and any of them is right, also the one that it was first stored in.
        projects, session = zip(*(folder.split("/", 1) for folder in self.session.folders))
        project = max((*projects, self.output.parent.name), key=lambda name: name == self.page_figures.get("Project folder"))
        title = (self.last_of("custom-title") or {}).get("customTitle") or \
            (self.last_of("ai-title") or {}).get("aiTitle")
        title = title and drawable(one_line(title))
        rows = [self.session.row(main, p) for main in self.session.mains for p, row in enumerate(main.rows)
                if row.type in (*TITLES, "permission-mode") or row.want == "turn" and row.type == "user"]
        titles = {drawable(one_line(str(row[TITLES[row["type"]]]))) for row in rows if row["type"] in TITLES}
        modes = {row["permissionMode"] for row in rows if row.get("permissionMode")}
        if title and hidden(self.page.static.title, title) is None:
            self.fault("wrong-fact", "title")
        versions = {value for source in self.session.transcripts if source.kind == "main" or source.agent
                    for value in self.versions(source)}
        cost = (self.last_of("cost-state", copied=False) or {}).get("totalCostUSD")
        branches = [name for name in self.values_of("gitBranch") if name != "HEAD"]  # what git says when there is none
        for label, wanted in {"Session": [session[0]], "Project folder": [project], "Claude Code": sorted(versions),
                              "Git branches": branches, "Directories": self.values_of("cwd"),
                              "Permission modes": sorted(modes),
                              "Came from": [f"{one} ({way})" for one, way in self.origins().items()],
                              "Other titles": sorted(titles - {self.page.static.title}),
                              "Cost": [] if cost is None else [f"${cost:,.2f}"]}.items():
            self.compared.add(label)
            shown = self.page_figures.get(label)
            if shown is None and wanted:
                self.fault("fact-missing", label)
                continue
            missing, rest = 0, shown or ""
            for value in sorted((drawable(one_line(value)) for value in wanted), key=len, reverse=True):
                missing += value not in rest
                rest = rest.replace(value, "", 1)
            if missing or label != "Cost" and rest.strip(", \n"):
                self.fault("wrong-fact", label, source=len(wanted), why="missing" if missing else "more than there is")
        if self.record:
            self.check_capture(self.page_figures.get("Captured", ""), self.page_figures.get("Record", ""))

    def check_capture(self, when: str, digest: str) -> None:
        """The time on the page is local, and time zones differ by quarters of an hour."""
        self.compared |= {"Captured", "Record"}
        at, stated = instant(self.record.header.get("at")), re.match(r"(\d{4}-\d\d-\d\d) (\d\d:\d\d)", when)
        shift = (instant(f"{stated[1]}T{stated[2]}:00Z") - at // 60 * 60) if stated and at else None
        if shift is None or shift % 900 or abs(shift) > 14 * 3600 or \
                amounts(when.partition(",")[2].replace("capture", "")).get("") != self.record.header.get("capture"):
            self.fault("wrong-fact", "Captured")
        stated = [element.attrs.get("content", "") for element in self.page.static.elements if element.tag == "meta"]
        if {digest, *filter(SHA.fullmatch, stated)} != {self.record_digest()}:
            self.fault("wrong-fact", "Record")

    def versions(self, source: Source) -> set[str]:
        rows = [self.session.row(source, p) for p, row in enumerate(source.rows) if row.uuid]
        return {row["version"] for row in rows if row.get("version")}

    # The tables

    def check_tables(self, files: dict) -> None:
        checks = {"Files changed": (["File", "Lines", "When"], lambda rows: self.check_file_table(rows, files)),
                  "Tools": (["Tool", "Calls", "Failed or denied"], self.check_tool_table),
                  "Models and tokens": (MODEL_TABLE, self.check_model_table), "Commits": (COMMITS, self.check_commits),
                  "Pushes": (PUSHES, self.check_pushes), "Pull requests": (PULLS, self.check_pull_requests)}
        found = {name: [] for name in checks}
        for table in self.page.static.tables:
            head, rows = (table[0], table[1:]) if table else ([], [])
            name = next((name for name, (wanted, _) in checks.items() if wanted == head), None)
            if name is None or found[name] or any(len(row) != len(head) for row in rows):
                self.fault("wrong-table", name or "no table of the specification", why="its columns")
            else:
                found[name] = rows
        for name, (_, check) in checks.items():
            check(found[name])
        self.check_what_a_list_lacks(found)

    def same_rows(self, table: str, shown: dict, wanted: dict) -> None:
        for name in shown.keys() | wanted.keys():
            if shown.get(name) != wanted.get(name):
                self.fault("wrong-table", table, source=str(wanted.get(name)), page=str(shown.get(name))[:60],
                           why="missing" if name not in shown else "changed" if name in wanted else "invented")

    def check_tool_table(self, rows: list) -> None:
        wanted: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        for source, call in self.live_calls:
            wanted[source.worked.names[call]][0] += 1
            wanted[source.worked.names[call]][1] += call in source.worked.bad
        self.same_rows("Tools", {name: [amounts(cell).get("", 0) for cell in cells] for name, *cells in rows},
                       dict(wanted))

    def check_model_table(self, rows: list) -> None:
        keys = ("steps", *INPUT, "output_tokens", "thinking")
        wanted = {name: [amount[key] for key in keys] for name, amount in self.usage.items()}
        shown = {name: [amounts(cell).get("") for cell in cells] for name, *cells in rows}
        for name in ("All agents", "Claude Code's own requests"):
            # These are no steps of their own: the models above count them, or nothing does.
            if name in wanted:
                wanted[name][0] = None
        self.same_rows("Models and tokens", shown, wanted)

    def check_file_table(self, rows: list, files: dict) -> None:
        plus = minus = 0
        left = dict(files)
        for cell, lines, calls in rows:
            name, *beside = cell.split("\n")
            fate = next((word for word in ("created", "deleted") if name.endswith(f"({word})")), "")
            path = name.removesuffix(f"({fate})").strip()
            shown = amounts(lines)
            plus, minus = plus + shown.get("+", 0), minus + shown.get("\u2212", 0)
            known = path if path in left else next((one for one in left if hidden(path, " ".join(one.split()))
                                                    is not None), None)
            if known is None:
                self.fault("wrong-table", "Files changed", why="invented")
                continue
            if not self.names_calls(calls, {call for call, _ in left[known]}):
                self.fault("wrong-table", "Files changed", why="other calls")
            changes = [change for _, change in left.pop(known)]
            if fate not in ({change.fate for change in changes if change.fate} or {""}):
                self.fault("wrong-table", "Files changed", why=f"not {fate or 'said that it was created or deleted'}")
            places = {f"in a worktree: {change.path}" for change in changes} - {f"in a worktree: {known}"}
            if len(beside) != len(places) or any(
                    all(hidden(line, place) is None for place in places) for line in beside):
                self.fault("wrong-table", "Files changed", why="other worktrees")
            *total, sure = in_all(changes)
            stated = [shown.get("+", 0), shown.get("\u2212", 0)]
            self.unknown("changed_lines_not_known", "Files changed", not sure)
            told = lines == "not recorded" if not sure and not any(total) else (
                {"+", "\u2212"} <= shown.keys() and lines.endswith(" or more") != sure)
            if not told or stated != total:
                self.fault("wrong-table", "Files changed", why="changed", source=str(total), page=lines[:30])
        if left:
            self.fault("wrong-table", "Files changed", why="missing", files=len(left))
        stated = amounts(self.page_figures.get("Files changed", ""))
        if (stated.get("+", 0), stated.get("\u2212", 0)) != (plus, minus):
            self.fault("wrong-fact", "Files changed", why="not the sum of its table")
