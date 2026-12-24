"""Where a node says it comes from: source rows, thread, branch, order and time."""

from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from findings import Findings
from rawsession import Row, Session, Source, files_of
from recorded import Record
from unpack import Page


def instant(value) -> float | None:
    if isinstance(value, (int, float)):
        return value / 1000 if value > 1e11 else float(value)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


class Placing(Findings):
    def __init__(self, transcripts: list[Path], output: Path, jobs: int = 1, extra_files: list[Path] = ()):
        super().__init__()
        self.output = output
        files = files_of(transcripts, extra_files)
        self.record = self.read_record(output / "record.jsonl.gz", {source.name for source in files})
        listed = self.record.sources if self.record else {}
        self.session = Session(files, {item["path"]: item.get("bytes") for item in listed.values()}, jobs,
                               {listed[number]["path"]: rows for number, rows in self.record.kept.items()}
                               if self.record else {}, self.record and self.record.proofs)
        self.secrets = self.session.secrets
        self.check_record()
        self.index_source()
        self.page = Page(output / "detail.html")
        self.index_page()

    def read_record(self, path: Path, present: set[str]) -> Record | None:
        try:
            record = Record(path, present)
        except (OSError, EOFError, ValueError, KeyError) as error:
            self.fault("record-unreadable", path.name, why=type(error).__name__)
            return None
        if not record.end:
            self.fault("record-unreadable", path.name, why="no end line")
        return record

    def source_named(self, name) -> Source | None:
        """A present file by its name in the record: the path from the project folder on."""
        source = self.session.sources.get(name)
        return source if source and not source.old else None

    def check_record(self) -> None:
        if not self.record:
            return
        listed = set()
        # The files that are as they were when they were captured.
        self.compared_files: set[str] = set()
        for number, item in self.record.sources.items():
            source = self.source_named(item["path"])
            if self.record.old.get(number):
                self.session.add_old(item["path"], self.record.old[number])
            if source is None:
                self.fault("record-source-unknown", Path(item["path"]).name, state=item.get("state"))
                continue
            listed.add(source.name)
            if source.held is not None:
                continue
            if source.kind == "side":
                source.sha256 = hashlib.sha256(source.whole()).hexdigest()
            if source.sha256 != item.get("sha256"):
                self.fault("source-changed-since-capture", source.name)
                continue
            self.compared_files.add(source.name)
            if source.kind == "side":
                continue
            have, want = Counter(self.record.digests.get(number, [])), Counter(row.digest for row in source.rows)
            if missing := sum((want - have).values()):
                self.fault("record-row-missing", source.name, rows=missing)
            if invented := sum((have - want).values()):
                self.fault("record-row-invented", source.name, rows=invented)
        for name, source in self.session.sources.items():
            if not source.old and name not in listed:
                self.fault("source-not-captured", name)

    def index_source(self) -> None:
        self.results: dict[tuple[str, str], int] = {}
        self.calls: dict[tuple[str, str], int] = {}
        self.steps: dict[tuple[str, str], list[int]] = defaultdict(list)
        self.started: dict[tuple[str, str], float | None] = {}
        self.asked: dict[tuple[str, int], object] = {}
        for source in self.session.sources.values():
            for position, row in enumerate(source.rows):
                if row.first != position:
                    continue
                if row.want == "result":
                    for call in row.ids:
                        self.results.setdefault((source.name, call), position)
                elif row.want == "step":
                    self.steps[source.name, row.message].append(position)
                    for call in row.ids:
                        self.calls.setdefault((source.name, call), position)
                elif row.want == "started":
                    self.started[source.name, row.ids[0]] = instant(row.when)
            for request in source.requests.values():
                self.asked[source.name, request.n] = request

    def parts_of(self, source: Source, position: int) -> list[int]:
        """The rows of the reply that this row belongs to. A part of it that the user went back from is by itself."""
        rows = source.rows
        return [place for place in self.steps[source.name, rows[position].message]
                if (rows[place].branch == "rewound") == (rows[position].branch == "rewound")]

    def index_page(self) -> None:
        """First pass: ids, threads and where each node says it comes from, so that references can be followed."""
        self.nodes: dict[str, list] = {}
        self.turns: dict[str, list[tuple[str, str, int]]] = defaultdict(list)
        self.shapes: dict[str, dict] = {}
        self.bodies: dict[str, list[str]] = {}
        self.copies: dict[tuple, list[tuple[int, str]]] = defaultdict(list)
        # Ids in the order the page holds them, a step together with its calls.
        self.order: dict[str, list[list[str]]] = defaultdict(list)
        self.call_named: dict[str, str] = {}
        threads_in: dict[int, set] = defaultdict(set)
        # The thread and the place of the first node of each segment, by which the page finds a node.
        begins: list[tuple[str, int] | None] = [None] * len(self.page.spans)
        for segment, node in self.page.nodes():
            name, kind = str(node.get("id")), node.get("t")
            self.shown[f"node:{kind}"] += 1
            if kind in ("turn", "step"):
                self.shown[f"{kind}:{node.get('branch')}"] += 1
            pairs = self.pairs(node.get("src"))
            if name in self.nodes:
                self.fault("id-used-twice", name)
            self.nodes[name] = [kind, pairs, node.get("branch"), node.get("thread")]
            if kind in ("turn", "notice"):
                self.bodies[name] = [part["text"] for part in [*(node.get("body") or []), *(node.get("sent") or [])]
                                     if isinstance(part, dict) and isinstance(part.get("text"), str)]
            if node.get("thread") is not None:
                threads_in[segment].add(node["thread"])
            if kind == "shape":
                self.shapes[name] = node
            order = self.order[thread := str(node.get("thread") or f"{kind}s")]
            begins[segment] = begins[segment] or (thread, len(order))
            order.append([name])
            for block in node.get("blocks") or [] if kind == "step" else []:
                if isinstance(block, dict) and block.get("t") == "call":
                    for shown in (block, *(block.get("calls") or [])):
                        order[-1].append(str(shown.get("id")))
                        self.call_named[str(shown.get("id"))] = shown.get("tool_use_id")
                    call_id = str(block.get("id"))
                    if call_id in self.nodes:
                        self.fault("id-used-twice", call_id)
                    result = block.get("result") if isinstance(block.get("result"), dict) else {}
                    self.nodes[call_id] = ["call", pairs + self.pairs(result.get("src")), node.get("branch"),
                                           node.get("thread")]
        for segment, threads in threads_in.items():
            if len(threads) > 1:
                self.fault("segment-mixes-threads", f"segment {segment}", threads=len(threads))
        for segment, (label, first) in enumerate(zip(self.page.labels, begins)):
            if first and label != {"seg": str(segment), "thread": first[0], "first": str(first[1])}:
                self.fault("wrong-segment", f"segment {segment}")
        self.thread_of: dict[str, str] = {}
        self.last_place: dict[tuple[str, str], tuple[int, str]] = {}
        self.totals: Counter = Counter()
        self.counted: set[str] = set()
        self.lists: list[tuple] = []
        self.shape_match: dict[tuple[str, str, str], bool] = {}
        self.files: dict[str, bool] = {}
        # Lines that rows store beside what was sent, by where they were not shown.
        self.stored: dict[str, tuple] = {}
        self.saved_shown: set[str] = set()
        # The files with an output that has a node of its own, by thread the calls that name them.
        self.expected_side: dict[str, dict[str, str]] = defaultdict(dict)
        self.sent_status: Counter = Counter()
        self.lost_outputs = self.queued_lost = 0
        self.compared: set[str] = set()

    @staticmethod
    def pairs(src) -> list[tuple]:
        if isinstance(src, list) and len(src) == 2 and isinstance(src[0], str):
            src = [src]
        return [tuple(pair) for pair in src or [] if isinstance(pair, list) and len(pair) == 2
                and isinstance(pair[0], str) and isinstance(pair[1], int)]

    def places(self, src, branch, where: str, report: bool = True) -> list[tuple[Source, int]]:
        """The rows a node names. Old rows are looked up in the record, all others in the present files."""
        found = []
        pairs = self.pairs(src)
        if report and (not pairs or len(pairs) != (1 if src and isinstance(src[0], str) else len(src or []))):
            self.fault("source-row-missing", where, why="no usable src")
        for path, number in pairs:
            source = self.source_named(path)
            old = self.session.sources.get(f"{path}#old")
            if old and (branch == "old" or source is None):
                position = next((p for p, row in enumerate(old.rows) if row.n + 1 == number), None)
                if position is not None:
                    found.append((old, position))
                    continue
            if source and 1 <= number <= (len(source.rows) if source.kind != "side" else 1):
                found.append((source, number - 1))
            elif report:
                self.fault("source-row-missing", where, why="no such row", src=f"{path}:{number}")
        return found

    def in_thread(self, node: dict, source: Source) -> None:
        """Each file is one thread, and an agent's thread carries that agent's id."""
        if source.kind not in ("main", "agent", "extra"):
            return
        thread, name = str(node.get("thread")), source.name.removesuffix("#old")
        key = name if source.kind == "agent" else "main"
        expected = self.thread_of.get(key)
        if expected is None:
            taken = thread in self.thread_of.values()
            others = self.session.agents
            right = source.agent in thread if source.agent else not any(agent in thread for agent in others)
            if taken or not right:
                self.fault("wrong-thread", node.get("id"), thread=thread, source=name)
                return
            self.thread_of[key] = thread
        elif thread != expected:
            self.fault("wrong-thread", node.get("id"), thread=thread, source=name)

    def right_branch(self, node: dict, row: Row) -> None:
        allowed = {"aside": {"old", "rewound", "inherited"},
                   "forked here": {"live", "inherited"}}.get(row.branch, {row.branch})
        if node.get("branch") not in allowed:
            self.fault("wrong-branch", node.get("id"), shown=node.get("branch"), source=row.branch)

    def in_order(self, node: dict, source: Source, position: int, asked: int | None = None) -> None:
        """Turns and steps follow the file. A step may stand where its request or where its answer was written."""
        if node.get("branch") == "old":
            return
        key = (str(node.get("thread")), source.name)
        before = self.last_place.get(key)
        if before and before[0] > position:
            self.fault("wrong-order", node.get("id"), after=before[1])
        self.last_place[key] = (position if asked is None else asked, str(node.get("id")))

    def at_right_time(self, node: dict, rows: list[tuple[Source, int]]) -> None:
        shown = instant(node.get("at"))
        times = [instant(source.rows[p].when) for source, p in rows if source.kind != "side"]
        for source, position in rows[:1]:
            request = source.requests.get(source.rows[position].request) if source.rows else None
            times.append(instant(source.rows[request.n].when) if request else None)
        for source, position in rows:
            if source.kind != "side" and source.rows[position].type == "attachment/queued_command":
                times.append(instant(self.session.row(source, position)["attachment"].get("timestamp")))
        known = [time for time in times if time is not None]
        if known and (shown is None or not any(abs(shown - time) < 0.002 for time in known)):
            self.fault("wrong-time", node.get("id"))
        elif not known and node.get("at") is not None:
            self.fault("invented-time", node.get("id"))
