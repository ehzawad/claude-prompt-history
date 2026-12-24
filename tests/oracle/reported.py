"""The tables of commits, pushes and pull requests: every one that git or Claude Code reported, and no other."""

from __future__ import annotations

import re
from collections import Counter, defaultdict

from gitsaid import Said, said
from nodes import Nodes
from rawsession import Source, plain, result_blocks
from textmatch import hidden

# Heads of the tables whose rows name a call, and the figure that counts them.
COMMITS, PUSHES, PULLS = ["Commit", "Subject", "When"], ["To", "When"], ["Pull request", "Repository", "When"]
# What the page has to say where it lists commits and pushes: that one which prints nothing is not among them.
QUIET = re.compile(r"[^.]*\bquiet\b[^.]*\bcalls?\b", re.I)
UNKNOWN = re.compile(r"([\d,]+) commands? changed")


def is_subject(shown: str, subject: str) -> bool:
    """The whole first line of a commit message, or its start when an ellipsis says so."""
    cut = shown.endswith("\u2026") and len(shown) > 1 and subject.startswith(shown[:-1])
    return cut or hidden(shown, subject) is not None


def same_commit(one: str, other: str) -> bool:
    """Claude Code notes fewer digits of a hash than git prints."""
    return one.startswith(other) or other.startswith(one)


class Reported(Nodes):
    def live_reports(self) -> list[tuple[Source, str, Said]]:
        return [(source, call, source.worked.git[call]) for source, call in self.live_calls if call in source.worked.git]

    def only_in_files(self) -> dict[str, Said]:
        """What git said in an output of which the result holds only the start, or nothing: the lists may have it."""
        found = {}
        for source, call in self.live_calls:
            answered = self.results.get((source.name, call))
            if call not in source.worked.commands or answered is None:
                continue
            row = self.session.row(source, answered)
            details = row.get("toolUseResult") if isinstance(row.get("toolUseResult"), dict) else {}
            *_, side = self.file_beside(plain(result_blocks(row)[call].get("content")), details, source.worked.names[call])
            if side:
                found[call] = said(source.worked.commands[call], self.source_text(side), {})
        return found

    def row_missing(self, table: str, source: Source, call: str) -> None:
        self.fault("table-row-missing", (source, self.calls[source.name, call] + 1), table=table)

    def check_commits(self, rows: list) -> None:
        self.figure("Commits", {"": len(rows)})
        # {hash: {call: subjects}}, under the first form of each hash that came up.
        known: dict[str, dict[str, set]] = {}
        forms: dict[str, set[str]] = defaultdict(set)
        required: dict[str, tuple[Source, str]] = {}
        reports = [(call, report, (source, call)) for source, call, report in self.live_reports()]
        reports += [(call, report, None) for call, report in self.only_in_files().items()]
        for call, report, place in reports:
            for name, subject in report.commits:
                key = next((key for key in known if same_commit(key, name)), name)
                forms[key].add(name)
                known.setdefault(key, defaultdict(set))[call] |= {subject} - {None}
                if place:
                    required.setdefault(key, place)
        shown: Counter = Counter()
        for name, subject, node in rows:
            key = next((key for key in known if name in forms[key]), None)
            shown[key] += key is not None
            subjects = set().union(*known[key].values()) if key else set()
            if key is None:
                self.fault("wrong-table", "Commits", why="nobody reported it")
            elif len(linked := self.linked_from(node)) != 1 or linked[0] not in known[key]:
                self.fault("wrong-table", "Commits", why="another call")
            elif shown[key] > 1:
                self.fault("wrong-table", "Commits", why="the same commit twice")
            elif not any(is_subject(subject, words) for words in subjects or {"not reported"}):
                self.fault("wrong-table", "Commits", why="not the subject")
            self.unknown("commit_only_in_a_saved_output", "Commits", key is not None and key not in required)
        for key in required.keys() - shown.keys():
            self.row_missing("Commits", *required[key])

    def check_pushes(self, rows: list) -> None:
        self.figure("Pushes", {"": len(rows)})
        shown = Counter((*self.linked_from(node), to) for to, node in rows)
        for source, call, report in self.live_reports():
            for branch, times in report.pushes.items():
                listed = shown.pop((call, branch), 0)
                if not listed:
                    self.row_missing("Pushes", source, call)
                elif listed > times:
                    self.fault("wrong-table", "Pushes", why="the same push twice")
                self.unknown("several_pushes_to_a_branch_in_one_row", "Pushes", 0 < listed < times)
            for branch in report.perhaps:
                self.unknown("tag_or_deletion_listed_as_a_push", "Pushes", shown.pop((call, branch), 0))
        for call, report in self.only_in_files().items():
            for branch in {*report.pushes, *report.perhaps}:
                self.unknown("push_only_in_a_saved_output", "Pushes", shown.pop((call, branch), 0))
        for _ in shown:
            self.fault("wrong-table", "Pushes", why="nobody reported it")

    def check_what_a_list_lacks(self, lists: dict[str, list]) -> None:
        """What cannot be in a list, which the page has to say beside it."""
        notes = self.page.static.own("")
        for name, thing in {"Commits": "commit", "Pushes": "push"}.items():
            if lists[name] and not any(thing in note for note in QUIET.findall(notes)):
                self.fault("fact-missing", f"that a quiet {thing} is not listed")
        if lists["Files changed"] and (UNKNOWN.findall(notes) or ["0"]) != [f"{self.unlisted:,}"]:
            self.fault("wrong-fact", "how many commands changed files that nobody named")

    # Pull requests: those Claude Code linked to the session, and those it noted that a command opened or merged.

    def check_pull_requests(self, rows: list) -> None:
        links = [self.session.row(source, p) for source in self.session.sources.values()
                 for p, row in enumerate(source.rows) if row.type == "pr-link" and not row.copied]
        linked = {str(row.get("prUrl")): str(row.get("prRepository") or "") for row in links}
        numbers = {str(row.get("prUrl")): row.get("prNumber") for row in links}
        # {address: {what was done to it: calls}}; one without an address is known by its number.
        done: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
        for _, call, report in self.live_reports():
            if report.pull:
                number, address, action = report.pull
                homes = [address] if address else [url for url in linked if numbers[url] == number]
                self.unknown("pull_request_with_the_number_of_another", "Pull requests", len(homes) > 1)
                done[homes[0] if homes else f"#{number}"][action].add(call)
        wanted, shown = linked.keys() | done.keys(), Counter()
        for name, repository, calls in rows:
            address, _, actions = name.partition(" (")
            shown[address] += 1
            if address not in wanted or not (repository == linked[address] if address in linked else
                                             not repository or f"/{repository}/" in address):
                self.fault("wrong-table", "Pull requests",
                           why="another repository" if address in wanted else "nobody reported it")
            elif set(actions.removesuffix(")").split(", ")) - {""} != done[address].keys() - {""}:
                self.fault("wrong-table", "Pull requests", why="something else was done")
            elif not self.names_calls(calls, set().union(*done[address].values())):
                self.fault("wrong-table", "Pull requests", why="other calls")
        for address in wanted | shown.keys():
            if shown[address] != 1:
                self.fault("wrong-table", "Pull requests", why="twice" if shown[address] else "missing")
        self.figure("Pull requests", {"": len(wanted)})

    def linked_from(self, cell: str) -> list[str | None]:
        """The calls that the links in a cell lead to."""
        return [self.call_named.get(node) for node in re.findall(r"\bc-[\w-]+", cell)]

    def names_calls(self, cell: str, wanted: set[str]) -> bool:
        """`c-one, c-two and 3 more`."""
        nodes, _, more = cell.partition(" and ")
        named = set(self.linked_from(nodes))
        left = re.fullmatch(r"([\d,]+) more", more)
        return bool(named or not wanted) and named <= wanted and \
            len(named) + (int(left[1].replace(",", "")) if left else 0) == len(wanted)
