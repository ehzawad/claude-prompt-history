"""Where a node says it comes from: source rows, thread, branch, order and time."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from findings import Findings
from rawsession import Row, Session, Source
from unpack import Page, Record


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
        self.record = self.read_record(output / "record.jsonl.gz")
        self.base = self.record.first_row if self.record else 0
        captured = {item["path"]: item.get("bytes") for item in self.record.sources.values()} if self.record else {}
        self.session = Session(transcripts, captured, jobs, extra_files)
        self.secrets = self.session.secrets
        self.names = self.name_index()
        self.check_record()
        self.index_source()
        self.page = Page(output / "detail.html")
        self.index_page()

    def read_record(self, path: Path) -> Record | None:
        try:
            record = Record(path)
        except (OSError, EOFError, ValueError, KeyError) as error:
            self.fault("record-unreadable", path.name, why=type(error).__name__)
            return None
        if not record.ended:
            self.fault("record-unreadable", path.name, why="no end line")
        return record

    def name_index(self) -> dict[str, Source | None]:
        """Every unambiguous way to write a source path, from the file name up to the full path."""
        index: dict[str, Source | None] = {}
        for source in self.session.sources.values():
            parts = source.path.parts
            for start in range(1, len(parts)):
                name = "/".join(parts[start:])
                index[name] = None if name in index and index[name] is not source else source
            index[str(source.path)] = source
        for source in self.session.sources.values():
            index[source.name] = source
        return index

    def source_named(self, name) -> Source | None:
        return self.names.get(name) if isinstance(name, str) else None

    def check_record(self) -> None:
        if not self.record:
            return
        listed = set()
        for number, item in self.record.sources.items():
            source = self.source_named(item["path"])
            if self.record.old.get(number):
                self.session.add_old(source.name if source else item["path"], self.record.old[number])
            if source is None:
                if item["path"].endswith(".output"):
                    self.gaps["background_file_only_the_capture_saw"] += 1
                elif item.get("state") != "gone" or self.record.digests.get(number):
                    self.fault("record-source-unknown", Path(item["path"]).name, state=item.get("state"))
                continue
            listed.add(source.name)
            if source.kind == "side":
                continue
            if source.sha256 != item.get("sha256"):
                self.fault("source-changed-since-capture", source.name)
                continue
            have, want = Counter(self.record.digests.get(number, [])), Counter(row.digest for row in source.rows)
            if missing := sum((want - have).values()):
                self.fault("record-row-missing", source.name, rows=missing)
            if invented := sum((have - want).values()):
                self.fault("record-row-invented", source.name, rows=invented)
        for name, source in self.session.sources.items():
            if source.old is None and name not in listed:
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

    def index_page(self) -> None:
        """First pass: ids, threads and where each node says it comes from, so that references can be followed."""
        self.nodes: dict[str, list] = {}
        self.turns: dict[str, list[tuple[str, str, int]]] = defaultdict(list)
        self.shapes: dict[str, dict] = {}
        threads_in: dict[int, set] = defaultdict(set)
        for segment, node in self.page.nodes():
            name, kind = str(node.get("id")), node.get("t")
            self.shown[f"node:{kind}"] += 1
            if kind in ("turn", "step"):
                self.shown[f"{kind}:{node.get('branch')}"] += 1
            pairs = self.pairs(node.get("src"))
            if name in self.nodes:
                self.fault("id-used-twice", name)
            self.nodes[name] = [kind, pairs, node.get("branch"), node.get("thread")]
            if node.get("thread") is not None:
                threads_in[segment].add(node["thread"])
            if kind == "shape":
                self.shapes[name] = node
            for block in node.get("blocks") or [] if kind == "step" else []:
                if isinstance(block, dict) and block.get("t") == "call":
                    call_id = str(block.get("id"))
                    if call_id in self.nodes:
                        self.fault("id-used-twice", call_id)
                    result = block.get("result") if isinstance(block.get("result"), dict) else {}
                    self.nodes[call_id] = ["call", pairs + self.pairs(result.get("src")), node.get("branch"),
                                           node.get("thread")]
        for segment, threads in threads_in.items():
            if len(threads) > 1:
                self.fault("segment-mixes-threads", f"segment {segment}", threads=len(threads))
        self.thread_of: dict[str, str] = {}
        self.last_place: dict[tuple[str, str], tuple[int, str]] = {}
        self.totals: Counter = Counter()
        self.counted: set[str] = set()
        self.shape_match: dict[tuple[str, str, str], bool] = {}
        self.files: dict[str, bool] = {}
        self.said: list[tuple[str, str, str]] = []
        self.saved_shown: set[str] = set()
        self.expected_side: dict[str, str] = {}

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
            old = self.session.sources.get(f"{source.name if source else path}#old")
            if old and (branch == "old" or source is None):
                position = next((p for p, row in enumerate(old.rows) if row.n == number), None)
                if position is not None:
                    found.append((old, position))
                    continue
            if source and source.kind == "side":
                found.append((source, 0))
            elif source and 0 <= number - self.base < len(source.rows):
                found.append((source, number - self.base))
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
