"""The tables whose rows each name a call: commits, pushes, test runs and pull requests.

The call has to have done what its rows say, whatever they quote has to stand in it or in its result, and no call may
lack its rows. Of the page's own words ("not printed") the oracle finds out itself whether they are true.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict

from deeds import FAILED, SENT, SUMMARY, Deeds, outcome, printed_commits
from nodes import Nodes
from rawsession import Source, leaves, plain, result_blocks
from shell import UNKNOWN
from textmatch import MARK, hidden

# Heads of the tables whose rows each end in the id of a call, and the figure that counts them.
CALL_TABLES = {("Commit", "Subject", "Call"): "Commits", ("To", "Call"): "Pushes",
               ("Result", "Last line", "Call"): "Test runs"}
PULL_TABLE = ["Pull request", "Repository", "Calls"]
# What a shell would have replaced.
IN_A_SHELL = re.compile(r"\$[\w({@*]|`")
NO_BRANCH = {"", "branch not printed"}
JOINED = " \u00b7 "
# Said of a cell that leaves out lines which may be about other runs than those of the call.
NOBODY_KNOWS = "leaves out lines of unknown runs"


def one_line(text: str) -> str:
    return " ".join(text.split())


def places(quote: str, whole: str) -> list[tuple[int, int]]:
    """Where a quote stands in a text. One that stops inside a word or a number says something else, unless it ends
    in an ellipsis. A redaction mark stands for anything."""
    found = []
    for words, cut in (quote, False), (quote.rstrip("\u2026"), quote.endswith("\u2026")):
        pieces = [re.escape(piece) for piece in MARK.split(words)[::2]]
        before = r"(?<!\w)(?<!\d\.)" if words[:1].isalnum() else ""
        behind = r"(?!\w|\.\d)" if words[-1:].isalnum() and not cut else ""
        found = found or [match.span() for match in re.finditer(before + ".*?".join(pieces) + behind, whole)
                          if words.strip()]
    return found


def quotes(quote: str, whole: str) -> bool:
    return not quote or bool(places(quote, one_line(whole)))


def is_subject(shown: str, subject: str) -> bool:
    """The whole first line of a commit message, or its start when an ellipsis says so."""
    cut = shown.endswith("\u2026") and len(shown) > 1 and subject.startswith(shown[:-1])
    return cut or hidden(shown, one_line(subject)) is not None


def misquoted(cell: str, answer: str, runs: int | None) -> str | None:
    """What is wrong with a cell that quotes the last line with counts, or several of them joined, in their order.
    The same line twice need not be shown twice."""
    whole, counts = "", {}
    for line in map(one_line, answer.split("\n")):
        counts |= {len(whole): line} if SUMMARY.match(line) else {}
        whole += f"{line} " if line else ""
    spans = places(cell, whole)[-1:]
    for part in cell.split(JOINED) if not spans else ():
        found = places(part, whole)
        span = next((span for span in found if not spans or span[0] >= spans[-1][1]), None)
        if span is None:
            return "in another order" if found else "cut inside a word" if part in whole else "the call does not say so"
        spans.append(span)
    said = {at for at, line in counts.items() if places(line, one_line(cell)) or any(
        start < at + len(line) and at < end for start, end in spans)}
    failed = {at for at, line in counts.items() if FAILED.search(line)}
    # An ellipsis says that more of them follow, and of runs that failed it is enough to show those.
    left = {at for at in counts.keys() - said if not cell.endswith("\u2026") or at < spans[-1][1]}
    if not left or said and said == failed:
        return None
    return "leaves out a line with counts" if runs == len(counts) else NOBODY_KNOWS


class Called(Nodes):
    def read_whole_outputs(self) -> None:
        """A result may hold only the start of an output, or that a command goes on in the background."""
        self.whole: dict[tuple[str, str], str] = {}
        for source, call in self.live_calls:
            answered = self.results.get((source.name, call))
            if call not in source.worked.scripts or answered is None:
                continue
            row = self.session.row(source, answered)
            details = row.get("toolUseResult") if isinstance(row.get("toolUseResult"), dict) else {}
            *_, side = self.file_beside(plain(result_blocks(row)[call].get("content")), details)
            if side:
                self.whole[source.name, call] = side.whole().decode("utf-8", "replace")
                source.worked.printed(call, self.whole[source.name, call])

    def live_results(self) -> dict[str, Source]:
        return {call: source for source, call in self.live_calls}

    def check_call_table(self, label: str, rows: list) -> None:
        self.figure(label, {"": len(rows)})
        live = self.live_results()
        of_call: dict[str | None, list] = defaultdict(list)
        for *cells, node in rows:
            of_call[self.call_named.get(node)].append(cells)
        for source, call in self.live_calls:
            least, most = source.worked.did(call, label)
            # The table of test runs has one row for a call, however many it was.
            least, shown = min(least, 1) if label == "Test runs" else least, len(of_call.get(call, ()))
            where = (source, self.calls[source.name, call] + 1)
            if shown < least:
                self.fault("table-row-missing", where, table=label, source=least, page=shown)
            elif shown > most:
                self.fault("wrong-table", label, why="the call did not do that", source=most, page=shown)
            elif most and not shown:
                self.gaps[f"perhaps_one_of_the_{label.lower().replace(' ', '_')}"] += 1
            elif shown > least:
                self.gaps[f"row_not_proven_by_the_output:{label}"] += shown - least
        check = {"Commits": self.check_commits, "Pushes": self.check_pushes, "Test runs": self.check_test_runs}[label]
        for call, found in of_call.items():
            if call not in live:
                for _ in found:
                    self.fault("wrong-table", label, why="names no live call")
                continue
            self.gaps[f"nothing_quoted:{label}"] += sum(cells.count("") for cells in found)
            self.gaps[f"partly_masked:{label}"] += sum(bool(MARK.search(cell)) for cells in found for cell in cells)
            worked = live[call].worked
            for why in check(found, *self.call_and_result(live[call], call), worked.scripts.get(call, Deeds()),
                             worked.pushed.get(call)):
                self.fault("wrong-table", label, why=why)

    def call_and_result(self, source: Source, call: str) -> tuple[str, str]:
        content = self.session.row(source, self.calls[source.name, call])["message"]["content"]
        given = next(block for block in content if isinstance(block, dict) and block.get("id") == call).get("input")
        answered = self.results.get((source.name, call))
        blocks = result_blocks(self.session.row(source, answered)) if answered is not None else {}
        printed = plain(blocks[call].get("content")) if call in blocks else ""
        return "\n".join(leaves(given)), self.whole.get((source.name, call), printed)

    @staticmethod
    def check_commits(rows: list, given: str, answer: str, script: Deeds, _) -> list[str]:
        printed, wrong = printed_commits(answer, script.programs), []
        hashes = [name for name, _ in rows if name != "not printed"]
        if len(hashes) < min(len(printed), len(rows)):
            wrong.append("its hash was printed")
        if len(set(hashes)) < len(hashes):
            wrong.append("the same commit twice")
        known = [*printed.values(), *(words for words in script.subjects if UNKNOWN not in words)]
        for name, subject in rows:
            if name != "not printed" and not quotes(name, answer):
                wrong.append("the call does not say so")
            if name in printed:
                wrong += [] if is_subject(subject, printed[name]) else ["not the subject"]
            elif not subject:
                wrong += ["its subject is known"] if len(known) >= max(len(script.subjects), 1) else []
            elif not any(is_subject(subject, words) for words in known):
                # A shell put something in that the command does not say, and the page cannot know it either.
                if len(known) >= len(script.subjects) or IN_A_SHELL.search(subject):
                    wrong.append("not the subject")
                elif not quotes(subject, given):
                    wrong.append("the call does not say so")
        return wrong

    def check_pushes(self, rows: list, given: str, answer: str, script: Deeds, pushed: str | None) -> list[str]:
        printed = {(target or name).removeprefix("refs/heads/") for name, target in SENT.findall(answer)}
        printed |= {pushed} if pushed else set()
        named = printed | {name for names in script.branches for name in names if UNKNOWN not in name}
        # Whether one of the pushes left its branch to git, or named one that only the shell knew.
        open_, wrong = not script.branches or any(UNKNOWN in "".join(names) for names in script.branches), []
        silent = sum(to in NO_BRANCH for to, in rows)
        if silent and (not open_ or len(rows) - silent < min(len(printed), len(rows))):
            wrong.append("its branch is known")
        for to, in rows:
            if to in NO_BRANCH or all(name in named for name in re.split(r"[,\s]+", to)):
                continue
            if open_ and not printed and quotes(to, given + "\n" + answer):
                self.gaps["branch_of_a_push_is_a_reading"] += 1
            else:
                wrong.append("not the branch")
        return wrong

    def check_test_runs(self, rows: list, _: str, answer: str, script: Deeds, __) -> list[str]:
        least, most = script.counts.get("Test runs", (0, 0))
        runs, wrong = least if least == most and not script.away else None, []
        ended = outcome(answer, runs or 0)
        for result, line in rows:
            self.gaps["outcome_of_a_test_run_is_a_reading"] += ended is None
            if result not in ("passed", "failed", "result not known"):
                wrong.append("no outcome")
            elif ended not in (None, result):
                wrong.append("wrong outcome")
            why = misquoted(line, answer, runs) if line else "its last line is known" if ended else None
            if why == NOBODY_KNOWS:
                self.gaps["lines_with_counts_left_out"] += 1
            elif why:
                wrong.append(why)
        return wrong

    # Pull requests: those Claude Code linked to the session, and those it noted that a command opened or merged.

    def check_pull_requests(self, rows: list) -> None:
        links = [self.session.row(source, p) for source in self.session.sources.values()
                 for p, row in enumerate(source.rows) if row.type == "pr-link"]
        linked = {str(row.get("prUrl")): row.get("prRepository") or "" for row in links}
        numbers = Counter({str(row.get("prUrl")): str(row.get("prNumber")) for row in links}.values())
        done: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
        for source, call in self.live_calls:
            if call in source.worked.pulled:
                number, action = source.worked.pulled[call]
                done[str(number)][action].add(call)
        wanted = linked | {f"#{number}": "" for number in done if number not in numbers}
        shown = Counter()
        for name, repository, calls in rows:
            address, _, actions = name.partition(" (")
            shown[address] += 1
            number = re.split(r"\D", address)[-1]
            if wanted.get(address) != repository:
                self.fault("wrong-table", "Pull requests",
                           why="another repository" if address in wanted else "invented")
            elif numbers[number] > 1:
                self.gaps["pull_request_with_the_number_of_another"] += 1
            elif set(actions.removesuffix(")").split(", ")) - {""} != done[number].keys() - {""}:
                self.fault("wrong-table", "Pull requests", why="something else was done")
            elif not self.names_calls(calls, set().union(*done[number].values())):
                self.fault("wrong-table", "Pull requests", why="other calls")
        for address in wanted.keys() | shown.keys():
            if shown[address] != 1:
                self.fault("wrong-table", "Pull requests", why="twice" if shown[address] else "missing")
        self.figure("Pull requests", {"": len(wanted)})

    def names_calls(self, cell: str, wanted: set[str]) -> bool:
        """`c-one c-two and 3 more`."""
        nodes, _, more = cell.partition(" and ")
        named = {self.call_named.get(node) for node in nodes.split()}
        left = re.fullmatch(r"([\d,]+) more", more)
        return bool(named or not wanted) and named <= wanted and \
            len(named) + (int(left[1].replace(",", "")) if left else 0) == len(wanted)
