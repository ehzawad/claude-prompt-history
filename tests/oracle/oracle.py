"""Independent check that a detail.html lost, invented or misplaced nothing from its Claude Code session.

    python tests/oracle/oracle.py SESSION.jsonl [MORE.jsonl ...] OUTPUT_DIR [--json REPORT] [--tasks DIR] [--jobs N]

It reads the raw transcript with its own reader, works out what the page must hold, and then reads every node of
the page against the rows that node names. The answer is a list of faults (any fault fails the check), exceptions
(differences the rules allow, each with its own name and count) and gaps (claims the page gives no way to check).
Reports hold counts, node ids and row numbers, never session text.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from bodies import FILE_REFERENCE  # noqa: E402
from findings import as_text  # noqa: E402
from nodes import COUNTERS  # noqa: E402
from outline import Outline  # noqa: E402
from quiet import rule_of  # noqa: E402
from rawsession import Row, Source, as_blocks, plain, prompt_of  # noqa: E402


class Oracle(Outline):
    def __init__(self, transcripts: list[Path], output: Path, jobs: int = 1, extra_files: list[Path] = ()):
        super().__init__(transcripts, output, jobs, extra_files)
        self.check_rows_of_record()
        self.check_what_stands_there()
        for _, node in self.page.nodes():
            self.check_node(node)
        for where, why in self.page.broken:
            self.fault("page-unreadable", where, why=why)
        self.finish()

    def finish(self) -> None:
        for given in self.lists:
            self.check_added(*given)
        self.expected: Counter = Counter()
        self.count_source()
        self.check_about()
        live: dict[str, dict] = {}
        for source in list(self.session.sources.values()):
            if source.kind == "side":
                self.finish_side(source)
                continue
            for position, row in enumerate(source.rows):
                if row.first != position:
                    self.allowed["row_written_again"] += 1
                    continue
                self.finish_row(source, position, row)
                if row.want == "step" and row.branch == "live" and source.kind in ("main", "agent"):
                    live[row.message] = (source, position)
        totals: Counter = Counter()
        for source, position in live.values():
            usage = self.session.row(source, position)["message"].get("usage") or {}
            totals.update({key: usage.get(key) or 0 for key in COUNTERS})
        for key in COUNTERS:
            if totals[key] != self.totals[key]:
                self.fault("wrong-total", "live steps", counter=key, source=totals[key], page=self.totals[key])
        for name, calls in self.expected_side.items():
            if (name, 0, "") not in self.claims:
                self.fault("saved-output", next(iter(calls.values())), why="no node holds the text it points to")
        for (name, _, _), node in self.claims.items():
            if self.session.sources[name].kind in ("side", "calls", "journal"):
                # An output of its own stands beside a call that names it, and any other file apart from what was said.
                thread, calls = str(self.nodes[node][3]), self.expected_side.get(name)
                if thread not in calls if calls else thread in self.thread_of.values():
                    self.fault("wrong-thread", node, thread=thread, source=name)
        for name in self.shapes.keys() - {shape for shape, _, _ in self.shape_match}:
            self.fault("shape-of-no-request", name)
        self.finish_queue()
        self.check_silent()
        self.check_fields_of_files()
        self.finish_static()
        self.check_facts(totals)

    def missing(self, source: Source, position: int, code: str) -> None:
        self.fault(code, (source, source.rows[position].n + 1),
                   type=source.rows[position].type, branch=source.rows[position].branch)

    def finish_row(self, source: Source, position: int, row: Row) -> None:
        claimed = (source.name, position, "") in self.claims
        self.expected[f"{row.want}:{row.type}" if row.want in ("quiet", "notice") else row.want] += 1
        if row.want == "turn" and not claimed:
            self.missing(source, position, "notice-missing" if row.may_be_notice else "prompt-missing")
        elif row.want == "step" and not claimed:
            self.missing(source, position, "reply-row-missing")
        elif row.want == "notice" and not claimed:
            self.missing(source, position, "notice-missing")
        elif row.want == "result":
            value = self.session.row(source, position)
            for call in row.ids:
                if (source.name, position, call) not in self.claims:
                    self.missing(source, position, "result-missing")
            if len(as_blocks(value["message"]["content"])) > len(row.ids) \
                    and (source.name, position, "beside") not in self.claims:
                self.missing(source, position, "text-beside-result-missing")
        elif row.want == "request" and not claimed and not source.requests[row.text].answered:
            self.missing(source, position, "unanswered-request-missing")
        elif row.want == "started" and not claimed and (source.name, row.ids[0]) not in self.calls:
            self.missing(source, position, "started-call-missing")
        elif row.want == "answer" and not claimed:
            at = self.calls.get((source.name, row.ids[0]))
            if at is not None and row.text in source.outputs:
                self.allowed["structured_output_repeats_its_call"] += 1
            else:
                self.missing(source, position, "notice-missing")
        elif row.want == "journal" and not claimed:
            agent = self.session.agents.get(row.ids[0])
            if agent and row.text in agent.outputs:
                self.allowed["journal_result_repeats_its_agent"] += 1
            else:
                self.missing(source, position, "journal-result-missing")
        elif row.want == "blob" and not claimed:
            self.allowed["sent_message_checked_through_its_request"] += 1
        elif row.want == "quiet" and not claimed:
            self.allowed[row.reason] += 1

    def finish_side(self, source: Source) -> None:
        kind = self.kind_of(source)
        if (source.name, 0, "") in self.claims or source.name in self.saved_shown:
            return
        if "/tool-results/" in source.name or source.name.startswith("tmp/"):
            self.fault("saved-file-missing", source.name)
        elif rule_of(kind) and (kind != "file/workflow" or source.name in self.stated):
            self.allowed[rule_of(kind)] += 1
        else:
            self.fault("file-not-shown", source.name)

    def finish_queue(self) -> None:
        """Text that waited in the queue is shown where it was delivered; what never arrived needs its own notice."""
        for source in self.session.transcripts:
            waiting: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
            for position, row in enumerate(source.rows):
                if row.want == "queue":
                    waiting[row.text][row.type].append(position)
            for text, rows in waiting.items():
                entries = max(rows.values(), key=len)
                lost = len(entries) - self.session.delivered[text]
                self.queued_lost += max(lost, 0) * (source.rows[entries[0]].branch != "inherited")
                everything = [p for positions in rows.values() for p in positions]
                shown = {self.claims[key] for p in everything if (key := (source.name, p, "")) in self.claims}
                if lost > len(shown) and self.is_inside_a_turn(source, entries[0]):
                    self.queued_lost -= lost - len(shown)
                    self.allowed["queued_text_inside_a_longer_prompt"] += 1
                elif lost > len(shown):
                    self.missing(source, entries[0], "queued-prompt-missing")
                elif lost < len(shown) and lost >= 0:
                    self.fault("counted-twice", next(iter(shown)), why="queued text that was delivered")
                self.allowed["queue_row_repeats_a_shown_prompt"] += len(everything)

    def is_inside_a_turn(self, source: Source, position: int) -> bool:
        """A queued slash command is delivered in tags and a queued message in a wrapper."""
        words = self.session.row(source, position)["content"].strip()
        for place, row in enumerate(source.rows):
            if row.want == "turn" and "compaction" not in row.origins:
                value = self.session.row(source, place)
                if words == self.as_typed(value) or words in plain(prompt_of(value)):
                    return True
        return False

    # The part of the page that needs no script

    def finish_static(self) -> None:
        static = self.page.static
        for code, names in (("static-agent-missing", [f"a-{agent}" for agent in self.session.agents]),
                            ("static-workflow-missing", [f"w-{run}" for run in self.session.runs])):
            for name in names:
                if name not in static.by_id:
                    self.fault(code, name)
        self.check_outline()
        for element in static.elements:
            for value in element.attrs.values():
                if found := FILE_REFERENCE.search(value):
                    self.check_file({"file": found[0]}, "static part")
        for path in sorted((self.output / "files").glob("*")):
            if f"files/{path.name}" not in self.files and hashlib.sha256(path.read_bytes()).hexdigest() != path.stem:
                self.fault("file-changed", "a file that nothing on the page names", file=path.name)
        if self.record and not self.page.contains(self.record_digest()):
            self.fault("page-of-another-record", "detail.html")

    def record_digest(self) -> str:
        with open(self.output / "record.jsonl.gz", "rb") as handle:
            return hashlib.file_digest(handle, "sha256").hexdigest()

    def report(self) -> dict:
        codes = Counter(fault["code"] for fault in self.faults)
        return {
            "ok": not self.faults,
            "source": {"files": Counter(s.kind for s in self.session.sources.values()),
                       "rows": sum(len(s.rows) for s in self.session.sources.values()),
                       "items": dict(sorted(self.expected.items()))},
            "page": dict(sorted((key, value) for key, value in self.shown.items() if value)),
            "usage": dict(self.totals),
            "faults_by_code": dict(codes.most_common()),
            "faults": self.faults,
            "exceptions": {key: value for key, value in sorted(self.allowed.items()) if value},
            "gaps": {key: value for key, value in sorted(self.gaps.items()) if value},
            "redaction": {rule: dict(tally) for rule, tally in sorted(self.masks.items())},
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("sources", nargs="+", type=Path, metavar="SESSION.jsonl")
    parser.add_argument("output", type=Path, metavar="OUTPUT_DIR")
    parser.add_argument("--json", type=Path, help="write the full report here")
    parser.add_argument("--tasks", type=Path, help="folder with background *.output files")
    parser.add_argument("--jobs", type=int, default=4)
    options = parser.parse_args(argv)
    tasks = sorted(options.tasks.glob("*.output")) if options.tasks else []
    report = Oracle(options.sources, options.output, options.jobs, tasks).report()
    if options.json:
        options.json.write_text(json.dumps(report, indent=1))
    print(as_text(report))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
