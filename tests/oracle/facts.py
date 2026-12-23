"""The sums the static part states: its figures by label and its tables, each counted again from the raw rows."""

from __future__ import annotations

import re
from collections import Counter, defaultdict

from deeds import PRINTED, Deeds, outcome
from nodes import COUNTERS, Nodes
from placing import instant
from rawsession import Source, leaves, plain, result_blocks
from shell import UNKNOWN
from textmatch import MARK, hidden
from worked import Change

OWN_WORDS = {"typed", "midturn", "command", "sdk"}
AMOUNT = re.compile(r"([+\u2212])?(\d{1,3}(?:,\d{3})+|\d+)(?![\d.])\s*([^\d\s,;+\u2212\u00b7][^\d\n,;+\u2212\u00b7]*)?")
TOKENS = dict(zip(COUNTERS, ("Tokens in", "Tokens out", "Cache written", "Cache read")))
# Heads of the tables whose rows each end in the id of a call, and the figure that counts them.
CALL_TABLES = {("Commit", "Subject", "Call"): "Commits", ("To", "Call"): "Pushes",
               ("Result", "Last line", "Call"): "Test runs"}
MODEL_TABLE = ["", "Steps", "In", "Out", "Cache written", "Cache read", "Thinking"]
TITLES = {"ai-title": "aiTitle", "custom-title": "customTitle", "agent-name": "agentName"}
# What a shell would have replaced.
IN_A_SHELL = re.compile(r"\$[\w({@*]|`")
MISSING = {"saved": "saved outputs", "queued": "queued texts", "calls": "calls without a result", "unreadable": "rows"}


def amounts(text: str) -> dict[str, int]:
    """{"": 12, "failed": 3} for "12 3 failed", with a sign in place of the words where there is one."""
    found: dict[str, int] = {}
    for sign, number, words in AMOUNT.findall(text):
        found.setdefault(sign or words.strip(), int(number.replace(",", "")))
    return found


class Facts(Nodes):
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
                elif row.want == "step" and self.steps[source.name, row.message][0] == position:
                    self.count_step(source, row.message, counted)
                elif row.want == "request" and row.branch == "live" and not source.requests[row.text].answered:
                    self.live_steps += 1
                    model = (self.session.row(source, position).get("params") or {}).get("model")
                    for name in (str(model), "All agents") if source.agent else (str(model),):
                        self.usage[name]["steps"] += 1

    def count_step(self, source: Source, message: str, counted: set[str]) -> None:
        places = self.steps[source.name, message]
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
        for source in self.session.sources.values():
            if source.kind == "main" and source.old is None:
                rows = [self.session.row(source, p) for p, row in enumerate(source.rows) if row.uuid and row.first == p]
                found += [row[field] for row in rows if row.get(field)]
        return list(dict.fromkeys(found))

    def last_of(self, kind: str) -> dict | None:
        rows = [(source, p) for source in self.session.sources.values() if source.kind == "main"
                for p, row in enumerate(source.rows) if row.type == kind]
        return self.session.row(*rows[-1]) if rows else None

    def bad_calls(self) -> Counter:
        return Counter(source.worked.bad[call] for source, call in self.live_calls if call in source.worked.bad)

    def changed_files(self) -> dict[str, list[tuple[str, Change]]]:
        found: dict[str, list[tuple[str, Change]]] = defaultdict(list)
        for source, call in self.live_calls:
            for change in source.worked.changes.get(call, ()):
                found[change.path].append((call, change))
        return found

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
        self.figure("Agents", {"": len(self.session.agents)})
        self.figure("Workflows", {"": len(self.session.runs | self.launches.keys())})
        self.figure("Files changed", {"": len(files)}, leave=("+", "\u2212"))
        self.figure("Tools", {"": len({source.worked.names[call] for source, call in self.live_calls})}, needed=False)
        for key, label in TOKENS.items():
            self.figure(label, {"": totals[key]})
        self.figure("Models and tokens", {"": sum(not name.startswith(("All agents", "Not counted", "Claude Code's"))
                                                  for name in self.usage)})
        self.figure("Prompts sent", dict(self.sent_status))
        self.figure("Not there", {MISSING["saved"]: self.lost_outputs, MISSING["queued"]: self.queued_lost,
                                  MISSING["calls"]: sum((source.name, call) not in self.results
                                                        for source, call in self.live_calls),
                                  MISSING["unreadable"]: sum(
                                      row.type == "unparsed" for source in self.session.sources.values()
                                      if source.kind != "side" for row in source.rows)})
        if self.record:
            self.figure("Source files", Counter(item.get("state") for item in self.record.sources.values()))
            self.figure("Masked", self.record.redactions)
        self.check_words()
        self.check_tables(files)
        known = {*TOKENS.values(), *self.compared}
        for label in self.page_figures.keys() - known:
            self.gaps[f"fact_not_compared:{label if len(label) < 30 else 'a long label'}"] += 1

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
        return next((phrase for phrase in MISSING.values() if words.startswith(phrase) or words.endswith(phrase)),
                    words)

    def check_words(self) -> None:
        """Facts that are words: names, versions, folders, the cost."""
        main = next(source for source in self.session.sources.values() if source.kind == "main")
        project, session = self.session.folders[0].split("/", 1)
        title = (self.last_of("custom-title") or {}).get("customTitle") or \
            (self.last_of("ai-title") or {}).get("aiTitle")
        rows = [self.session.row(main, p) for p, row in enumerate(main.rows)
                if row.type in (*TITLES, "permission-mode") or row.want == "turn" and row.type == "user"]
        titles = {" ".join(str(row[TITLES[row["type"]]]).split()) for row in rows if row["type"] in TITLES}
        modes = {row["permissionMode"] for row in rows if row.get("permissionMode")}
        if title and hidden(self.page.static.title, " ".join(title.split())) is None:
            self.fault("wrong-fact", "title")
        elif not title:
            self.gaps["title_not_from_the_session"] += 1
        versions = {value for source in self.session.transcripts if source.kind == main.kind or source.agent
                    for value in self.versions(source)}
        cost = (self.last_of("cost-state") or {}).get("totalCostUSD")
        for label, wanted in {"Session": [session], "Project folder": [project], "Claude Code": sorted(versions),
                              "Git branches": self.values_of("gitBranch"), "Directories": self.values_of("cwd"),
                              "Permission modes": sorted(modes),
                              "Other titles": sorted(titles - {self.page.static.title}),
                              "Cost": [] if cost is None else [f"${cost:,.2f}"]}.items():
            self.compared.add(label)
            shown = self.page_figures.get(label)
            if shown is None and wanted:
                self.fault("fact-missing", label)
                continue
            missing, rest = 0, shown or ""
            for value in sorted(map(" ".join, map(str.split, wanted)), key=len, reverse=True):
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
        if digest != self.record_digest():
            self.fault("wrong-fact", "Record")

    def versions(self, source: Source) -> set[str]:
        rows = [self.session.row(source, p) for p, row in enumerate(source.rows) if row.uuid]
        return {row["version"] for row in rows if row.get("version")}

    # The tables

    def check_tables(self, files: dict) -> None:
        unseen = set(CALL_TABLES.values())
        for table in self.page.static.tables:
            head, rows = (table[0], table[1:]) if table else ([], [])
            if any(len(row) != len(head) for row in rows):
                self.fault("wrong-table", " ".join(head)[:40], why="rows of another length")
            elif head == ["File", "Lines", "Calls"]:
                self.check_file_table(rows, files)
            elif head == ["Tool", "Calls", "Failed or denied"]:
                self.check_tool_table(rows)
            elif head == MODEL_TABLE:
                self.check_model_table(rows)
            elif head == ["Pull request", "Repository"]:
                links = [self.session.row(source, p) for source in self.session.sources.values()
                         for p, row in enumerate(source.rows) if row.type == "pr-link"]
                self.same_rows("Pull requests", {link: name for link, name in rows},
                               {row.get("prUrl"): row.get("prRepository") for row in links})
                self.figure("Pull requests", {"": len({row.get("prUrl") for row in links})})
            elif tuple(head) in CALL_TABLES:
                unseen.discard(CALL_TABLES[tuple(head)])
                self.check_call_table(CALL_TABLES[tuple(head)], rows)
            else:
                self.gaps["table_not_compared"] += 1
        for label in sorted(unseen):
            self.check_call_table(label, [])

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
        keys = ("steps", *COUNTERS, "thinking")
        wanted = {name: [amount[key] for key in keys] for name, amount in self.usage.items()}
        shown = {name: [amounts(cell).get("") for cell in cells] for name, *cells in rows}
        for name in ("All agents", "Claude Code's own requests"):
            # These are no steps of their own: the models above count them, or nothing does.
            if name in wanted:
                wanted[name][0] = None
        self.same_rows("Models and tokens", shown, wanted)

    def check_call_table(self, label: str, rows: list) -> None:
        """Rows that each name a call. The call must have done what its rows say, and no call may lack its rows."""
        self.figure(label, {"": len(rows)})
        live = {call: source for source, call in self.live_calls}
        of_call: dict[str | None, list] = defaultdict(list)
        for *cells, node in rows:
            of_call[self.call_named.get(node)].append(cells)
        for source, call in self.live_calls:
            least, most = source.worked.did(call, label)
            # The table of test runs has one row for a call, however many it was.
            least, shown = min(least, 1) if label == "Test runs" else least, len(of_call[call])
            where = (source, self.calls[source.name, call] + 1)
            if shown < least:
                self.fault("table-row-missing", where, table=label, source=least, page=shown)
            elif shown > most:
                self.fault("wrong-table", label, why="the call does not say so", source=most, page=shown)
            elif most and not shown:
                self.gaps[f"perhaps_one_of_the_{label.lower().replace(' ', '_')}"] += 1
            elif shown > least:
                self.gaps[f"row_not_proven_by_the_output:{label}"] += shown - least
        for call, found in of_call.items():
            if call not in live:
                for _ in found:
                    self.fault("wrong-table", label, why="names no live call")
            else:
                self.check_quoted(label, found, *self.call_and_result(live[call], call),
                                  live[call].worked.scripts.get(call, Deeds()))

    def check_quoted(self, label: str, rows: list, given: str, answer: str, script: Deeds) -> None:
        """What the rows of one call quote has to stand in that call or in its result."""
        printed = [" ".join(words.split()) for words in PRINTED.findall(answer)] if label == "Commits" else []
        if label == "Commits" and sum(first != "not printed" for first, *_ in rows) < min(len(printed), len(rows)):
            self.fault("wrong-table", label, why="its hash was printed")
        for first, *middle in rows:
            quoted = [(text, answer) for text in middle]
            blank = [first, *middle].count("")
            if label == "Commits":
                quoted = [(first, answer)] if first != "not printed" else []
                known = printed + [words for words in script.subjects if UNKNOWN not in words]
                subject = middle[0]
                if subject and not any(self.quotes(subject, words) for words in known):
                    # A shell put something in that the command does not say, and the page cannot know it either.
                    if len(known) >= len(script.subjects) or IN_A_SHELL.search(subject):
                        self.fault("wrong-table", label, why="not the subject")
                    quoted.append((subject, given))
                elif not subject and len(known) >= max(len(script.subjects), 1):
                    self.fault("wrong-table", label, why="its subject is known")
            elif label == "Pushes":
                quoted += [(first, given + answer)]
            elif label == "Test runs":
                ended = outcome(answer) if script.counts.get(label) == (1, 1) else None
                self.gaps["outcome_of_a_test_run_is_a_reading"] += ended is None
                if first not in ("passed", "failed", "result not known"):
                    self.fault("wrong-table", label, why="no outcome")
                elif ended not in (None, first):
                    self.fault("wrong-table", label, why="wrong outcome", source=ended, page=first)
            self.gaps[f"nothing_quoted:{label}"] += blank
            if not all(self.quotes(text, whole) for text, whole in quoted):
                self.fault("wrong-table", label, why="the call does not say so")

    @staticmethod
    def quotes(text: str, whole: str) -> bool:
        whole = " ".join(whole.split())
        return text in whole or hidden(text, whole) is not None or bool(MARK.search(text))

    def call_and_result(self, source: Source, call: str) -> tuple[str, str]:
        content = self.session.row(source, self.calls[source.name, call])["message"]["content"]
        given = next(block for block in content if isinstance(block, dict) and block.get("id") == call).get("input")
        answered = self.results.get((source.name, call))
        blocks = result_blocks(self.session.row(source, answered)) if answered is not None else {}
        return "\n".join(leaves(given)), plain(blocks[call].get("content")) if call in blocks else ""

    def check_file_table(self, rows: list, files: dict) -> None:
        plus = minus = 0
        left = dict(files)
        for name, lines, calls in rows:
            fate = next((word for word in ("created", "deleted") if name.endswith(f"({word})")), "")
            path = name.removesuffix(f"({fate})").strip()
            shown = amounts(lines)
            plus, minus = plus + shown.get("+", 0), minus + shown.get("\u2212", 0)
            known = path if path in left else next((one for one in left if hidden(path, " ".join(one.split()))
                                                    is not None), None)
            if known is None:
                self.fault("wrong-table", "Files changed", why="invented")
                continue
            nodes, _, more = calls.partition(" and ")
            named, calls_of_file = {self.call_named.get(node) for node in nodes.split()}, {c for c, _ in left[known]}
            if not named or named - calls_of_file or len(named) + amounts(more).get("more", 0) != len(calls_of_file):
                self.fault("wrong-table", "Files changed", why="other calls")
            changes = [change for _, change in left.pop(known)]
            if fate and fate not in {change.fate for change in changes}:
                self.fault("wrong-table", "Files changed", why=f"not {fate}")
            total = [sum(change.lines[side] for change in changes if change.lines) for side in (0, 1)]
            stated = [shown.get("+", 0), shown.get("\u2212", 0)]
            if not {"+", "\u2212"} <= shown.keys():
                right = False
            elif any(change.lines is None for change in changes):
                self.gaps["changed_lines_not_known"] += 1
                right = stated[0] >= total[0] and stated[1] >= total[1]
            else:
                right = stated == total and "more" not in lines
            if not right:
                self.fault("wrong-table", "Files changed", why="changed", source=str(total), page=lines[:30])
        if left:
            self.fault("wrong-table", "Files changed", why="missing", files=len(left))
        stated = amounts(self.page_figures.get("Files changed", ""))
        if (stated.get("+", 0), stated.get("\u2212", 0)) != (plus, minus):
            self.fault("wrong-fact", "Files changed", why="not the sum of its table")
