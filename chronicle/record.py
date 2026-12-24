"""The record: one session's transcript files, lossless after redaction.

`capture` writes it, `load` and `read` read it. Each record contains
everything the one before it did, whatever happened to the sources since.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import re
import time
import zlib
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

from . import paths, redact, rows, sensitive, sources
from .pack import Packer, file_type
from .prompts import Prover
from .wording import many

SCHEMA = 1
TRIES = 3
SLOW_SECONDS = 2.0
_CUT = "only the first"
_COMPRESSION = 5
_CONTROLS = bytes({*range(32), 127} - set(b"\t\n\r\b\f\x1b"))  # characters that text rarely has
_PROVEN_KINDS = ("main", "agent", "workflow-agent", "orphaned", "superseded")
_REFERENCE = re.compile(r'\{"\$v":"([0-9a-f]{64})"\}')
_ASIDE = "damaged-"  # how the names of files begin that were set aside
_MADE = (paths.DETAIL_NAME, paths.SUMMARY_NAME, paths.SUMMARY_DATA_NAME)  # what is written only after a record
_MASKED = re.compile(r"\[redacted:([a-z-]+)\]")
_MASKED_STRING = re.compile(r'"(?:[^"\\]|\\.)*\[redacted:(?:[^"\\]|\\.)*"')  # in JSON

# How a transcript of one of 0.12.x's own summary calls begins.
_OLD_CALL = "You are writing a high-fidelity engineering chronicle"


class Damaged(Exception):
    """The record cannot be read to its end."""


# --- Reading ---

@dataclass(frozen=True)
class File:
    """An image, document or other binary kept beside the record."""
    name: str  # "files/<sha256>.<ext>"
    media: str
    bytes: int


@dataclass(frozen=True)
class Omitted:
    reason: str
    bytes: int


@dataclass(slots=True)
class Event:
    source: int
    n: int  # line in the source, from 1
    h: str
    row: dict | str  # text when the line is no JSON object, or the source is no JSON
    old: bool = False  # no longer in its source, though the source is still there or was then


@dataclass(frozen=True)
class Proof:
    """Whether a request was found to be what Claude Code sent."""
    request: str
    result: str  # "verified", "mismatch" or "unresolved"
    why: str
    sent: list[list[str] | None]  # for each message it added, the hashes of the rows that made it, or None


def tally(proofs: Iterable[Proof]) -> dict[str, int]:
    """How many requests have each result. One that several files of a session have counts once, as in the first."""
    first: dict[str, str] = {}
    for proof in proofs:
        first.setdefault(proof.request, proof.result)
    return dict(Counter(first.values()))


@dataclass
class Record:
    """A whole record in memory. Long strings are in place in the rows, each held once."""
    path: Path
    header: dict
    sources: list[dict]
    events: list[Event]
    proofs: dict[tuple[int, str], Proof]  # by the source and the hash of the row of the request
    redactions: dict[str, int]


_KEYS = {  # what each kind of line has at least
    "header": ({"schema", "capture", "open", "redaction"},),
    "source": ({"i", "path", "kind", "bytes", "sha256", "rows", "bad_rows", "state"},),
    "value": ({"id", "text"}, {"id", "file", "media", "bytes"}),
    "event": ({"s", "n", "h", "row"},),
    "proof": ({"request", "result", "why"},),
    "end": ({"events", "values", "redactions"},),
}


def read(path: Path) -> Iterator[dict]:
    """Each line of a record. Raises Damaged when it does not end as it should."""
    last = None
    try:
        with gzip.open(path, "rb") as lines:
            for line in lines:
                last = json.loads(line)
                if not isinstance(last, dict) or not any(keys <= last.keys() for keys in _KEYS[last.get("k")]):
                    raise ValueError("a line is not part of a record")
                yield last
    except (OSError, EOFError, ValueError, KeyError, TypeError, zlib.error) as error:
        if isinstance(error, FileNotFoundError):
            raise
        raise Damaged(f"{path}: {error}") from error
    if last is None or last["k"] != "end":
        raise Damaged(f"{path}: the end is missing")


def is_cut(source: dict) -> bool:
    """Whether the record holds only the start of a file."""
    return any(str(reason).startswith(_CUT) for _, reason in source["bad_rows"])


def load(path: Path) -> Record:
    """Read a record. Raises Damaged, or FileNotFoundError when there is none."""
    record = Record(Path(path), {}, [], [], {}, {})
    values: dict[str, str | File] = {}
    try:
        for item in read(record.path):
            kind = item["k"]
            if kind == "event":
                row = _filled(item["row"], values)
                old = "old" in item and "gone" not in item
                record.events.append(Event(item["s"], item["n"], item["h"], row, old))
            elif kind == "value":
                text = item.get("text")
                values[item["id"]] = File(item["file"], item["media"], item["bytes"]) if text is None else text
            elif kind == "proof" and "s" in item:  # without it nothing tells which row it is about
                record.proofs[item["s"], item["h"]] = Proof(item["request"], item["result"], item["why"], item["sent"])
            elif kind == "source":
                record.sources.append(item)
            elif kind == "header":
                record.header = item
            elif kind == "end":
                record.redactions = item["redactions"]
    except (KeyError, TypeError) as error:
        raise Damaged(f"{path}: unexpected line, {error!r}") from error
    if not record.header:
        raise Damaged(f"{path}: the header is missing")
    return record


def sha256(directory: Path) -> str:
    """The hash of a stored record, by which its page, its summary and the index know what they were made from."""
    with open(directory / paths.RECORD_NAME, "rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


@dataclass
class Damage:
    """What is wrong with a stored record: with itself, and with the files beside it."""
    record: list[str] = field(default_factory=list)
    # "files/..." -> what is wrong with it, and the rows with it that were in their source at the last capture
    files: dict[str, tuple[str, set[tuple[int, str]]]] = field(default_factory=dict)

    @property
    def said(self) -> list[str]:
        return self.record + [f"{name} is {state}" for name, (state, _) in self.files.items()]


def verify(directory: Path) -> list[str]:
    """What is wrong with a stored record and its files; empty when all is well."""
    return damage(directory).said


def damage(directory: Path) -> Damage:
    found, counts, rows_of = Damage(), Counter(), Counter()
    promised: dict[int, int] = {}
    broken: dict[str, str] = {}  # value id -> name of the file
    try:
        for item in read(directory / paths.RECORD_NAME):
            counts[item["k"]] += 1
            if item["k"] == "value" and "text" in item:
                if hashlib.sha256(item["text"].encode()).hexdigest() != item["id"]:
                    found.record.append(f"value {item['id'][:12]} does not match its id")
            elif item["k"] == "value":
                if state := _harm(directory / item["file"], item["id"]):
                    broken[item["id"]] = item["file"]
                    found.files[item["file"]] = state, set()
            elif item["k"] == "source" and item["state"] != "gone":
                promised[item["i"]] = item["rows"]
            elif item["k"] == "event" and not item.get("old"):
                rows_of[item["s"]] += 1
                for name in broken.keys() & set(_REFERENCE.findall(rows.encode(item["row"]).decode()) if broken else ()):
                    found.files[broken[name]][1].add((item["s"], item["h"]))
            elif item["k"] == "end" and (item["events"], item["values"]) != (counts["event"], counts["value"]):
                found.record.append("the end line counts other events or values")
        if not counts["header"]:
            found.record.append("the header is missing")
    except FileNotFoundError:
        found.record.append(f"{paths.RECORD_NAME} is missing")
    except Damaged as error:
        found.record.append(str(error))
    except (KeyError, TypeError) as error:
        found.record.append(f"unexpected line, {error!r}")
    found.record += [f"source {i} has {rows_of[i]} of {many(n, 'row')}" for i, n in promised.items() if rows_of[i] != n]
    return found


def _harm(file: Path, sha256: str) -> str:
    if not file.is_file():
        return "missing"
    return "" if hashlib.sha256(file.read_bytes()).hexdigest() == sha256 else "damaged"


def earlier_pages(directory: Path) -> list[Path]:
    """Pages of records that were damaged. They may show what the present record does not hold."""
    return sorted(directory.glob(f"{_ASIDE}*-{paths.DETAIL_NAME}"))


def _filled(value, values: dict):
    """Put values back in place of their references."""
    if type(value) is dict:
        if len(value) <= 2:
            if "$v" in value and len(value) == 1:
                return values[value["$v"]]
            if "$omitted" in value:
                return Omitted(value["$omitted"], value["bytes"])
            if any(key.startswith("$$") for key in value):
                value = {key[1:] if _ESCAPED.fullmatch(key) else key: item for key, item in value.items()}
        for key, item in value.items():
            if type(item) is dict or type(item) is list:
                value[key] = _filled(item, values)
        return value
    if type(value) is list:
        return [_filled(item, values) if type(item) is dict or type(item) is list else item for item in value]
    return value


_ESCAPED = re.compile(r"\$\$+(?:v|omitted)")


# --- Capturing ---

@dataclass(frozen=True)
class Result:
    # "written", "unchanged", "empty" (no files), "own" (made by a Chronicle call), "busy" (files were
    # rewritten while being read) or "damaged" (the last record is, and a new one would hold less than the
    # page that was made from it). After the last two what was stored before still stands.
    status: str
    sha256: str = ""  # of the record file
    capture: int = 0
    open: bool = False
    rows: int = 0  # lines read from the sources
    events: int = 0
    old: int = 0  # events that are no longer in their source
    values: int = 0
    redactions: dict[str, int] = field(default_factory=dict)
    proofs: dict[str, int] = field(default_factory=dict)
    sources: tuple[dict, ...] = ()
    problems: tuple[str, ...] = ()


Shown = Callable[[], "list[dict] | None"]


def capture(session: sources.Session, out_dir: Path, *, force: bool = False, shown: Shown = lambda: None) -> Result:
    """Bring the record in `out_dir` up to date with the session's files.

    With `force` it is written anew even if nothing changed. `shown` gives the sources of the record that the page
    was made from, or None when it does not say: a damaged record may not say any more what it held.
    The caller must hold the lock that keeps two captures of a session apart.
    """
    out_dir = Path(out_dir)
    session = sources.with_stash(session, out_dir)
    if not (out_dir / paths.RECORD_NAME).exists():
        if not session.files:
            return Result("empty")
        if _is_own(session):
            return Result("own")
    paths.make_dir(out_dir / paths.FILES_NAME)
    for directory in (out_dir, out_dir / paths.FILES_NAME):
        paths.remove_stale_temps(directory)
    previous = _Previous(out_dir / paths.RECORD_NAME, force, shown)
    for attempt in range(1, TRIES + 1):
        started = time.monotonic()
        work = _Capture(session, out_dir, previous)
        try:
            if not force and work.unchanged():
                sources.clear_stash(out_dir, session.files)
                return Result("unchanged", capture=previous.header["capture"], problems=tuple(previous.header.get("unread", ())))
            work.plan()
            if previous.problems and not work.has_news() and (
                    work.lost() and (out_dir / paths.DETAIL_NAME).exists() or work.is_empty()):
                return Result("damaged", problems=(*previous.problems, *work.unread, work.said_lost()))
            work.read_all()
            now = sources.with_stash(sources.refresh(session), out_dir)
            changed = sources.fingerprint(now) != sources.fingerprint(session)
            sound = not changed or _only_grew(session, now)
            # After a long read of files that only grew, reading again gains little.
            if not changed or attempt == TRIES or sound and time.monotonic() - started > SLOW_SECONDS:
                if not sound and previous.sources:
                    return Result("busy")
                result = work.commit(still_open=changed)
                sources.clear_stash(out_dir, [part.file for part in work.parts if part.file])
                return result
        except _Changed:
            now = sources.with_stash(sources.refresh(session), out_dir)
        finally:
            work.close()
        session = now
    return Result("busy")


def repair(session: sources.Session, out_dir: Path, done: Result, shown: Shown) -> Result:
    """Make good what is damaged in the record and its files, after the capture that ended as `done` says.

    What the session's files do not hold any more stays as it is, and `problems` names it.
    """
    harm = damage(out_dir)
    if harm.record:
        return capture(session, out_dir, force=True, shown=shown)
    if harm.files:
        work = _Capture(sources.with_stash(session, out_dir), out_dir, _Previous(out_dir / paths.RECORD_NAME, False, shown))
        try:
            work.plan()
            work.read_all()  # which puts back every file that a source holds
        except _Changed:
            pass  # another scan follows
        finally:
            work.close()
        harm = damage(out_dir)
    return replace(done, problems=(*done.problems, *(f"{name} is {state}, and no transcript in reach holds it"
                                                     for name, (state, _) in harm.files.items())))


@dataclass(frozen=True)
class Loss:
    """What `repair` cannot bring back."""
    # Sources of which only a damaged record has all rows, or damaged files. None when nothing says what the record held.
    names: list[str] | None
    is_total: bool = False  # not one row can be read any more, so `repair` leaves everything as it is


def beyond_repair(session: sources.Session, out_dir: Path, harm: Damage, shown: Shown) -> Loss:
    work = _Capture(sources.with_stash(session, out_dir), out_dir, _Previous(out_dir / paths.RECORD_NAME, True, shown))
    work.plan()
    if harm.record:
        if work.is_empty():
            return Loss(work.lost() or [f"{session.project}/{session.id}.jsonl"], is_total=True)
        return Loss(None if work.previous.is_unknown else work.lost())
    recorded = {(part.before["i"], item["h"]) for part in work.from_record for _, item in part.kept}
    return Loss([name for name, (_, holders) in harm.files.items() if holders <= recorded])


def holds_more(session: sources.Session, out_dir: Path) -> bool:
    """Whether the record has something that the session's files do not hold any more, or cannot say.

    A small file of Claude Code's that only tells a newer state now does not count.
    """
    work = _Capture(session, out_dir, _Previous(out_dir / paths.RECORD_NAME, False, lambda: None))
    work.plan()
    return bool(work.previous.problems) or any(
        part.kept and not (part.file and part.file.kind in sources.JSON_KINDS) for part in work.from_record)


class _Changed(Exception):
    """A file went away while it was being read."""


def _only_grew(before: sources.Session, after: sources.Session) -> bool:
    now = {file.rel: file for file in after.files}
    return all(file == now.get(file.rel) or file.rel in now and now[file.rel].inode == file.inode
               and now[file.rel].size > file.size for file in before.files)


def _is_own(session: sources.Session) -> bool:
    for file in session.mains:
        try:
            with sources.open_file(file) as handle:
                for number, (_, _, line) in enumerate(rows.lines(handle, 1 << 20)):
                    row = rows.parse(line)[0]
                    if isinstance(row, dict) and row.get("type") == "user":
                        message = row.get("message")
                        content = message.get("content") if isinstance(message, dict) else None
                        return (row.get("entrypoint") == "sdk-cli" and isinstance(content, str)
                                and content.startswith(_OLD_CALL))
                    if number > 50:
                        break
        except OSError:
            continue
    return False


@dataclass
class _Masked:
    """What is masked in the last record."""
    rows: dict[tuple[int, str], dict] = field(default_factory=dict)  # by the number of their source and the hash of the row
    strings: set[str] = field(default_factory=set)  # as they are stored in rows
    counts: dict[str, int] | None = None  # as the record gives them, unless it is damaged


class _Previous:
    """What the last capture stored. A damaged record gives what can still be read.

    Unless it is read `to_end`, damage is noticed only as far as rows and values are needed.
    """

    def __init__(self, path: Path, to_end: bool, shown: Shown):
        self.path = path
        self.header: dict = {}
        self.sources: dict[str, dict] = {}
        self.is_unknown = False  # whether nothing says what a damaged record held
        self.problems: list[str] = []
        known = False
        for item in self._items():
            if item["k"] == "header":
                self.header = item
            elif item["k"] == "source":
                self.sources[item["path"]] = item
            else:
                known = bool(self.header)  # the check of the header and the sources is done when anything follows them
                if not to_end:
                    break
        if known:
            return
        self.header = {}
        page_sources = shown()
        self.sources = {line["path"]: line for line in page_sources or ()}
        self.is_unknown = page_sources is None
        if not self.problems and (path.exists() or any(path.with_name(name).exists() for name in _MADE)):
            self.problems = [f"{path}: {'the header' if path.exists() else 'the record'} is missing"]

    def _items(self) -> Iterator[dict]:
        if not self.path.exists():
            return
        try:
            yield from read(self.path)
        except Damaged as error:
            self.problems = [str(error)]

    def rows(self, wanted: set[int]) -> dict[int, list[dict]]:
        """The stored events of some sources."""
        found: dict[int, list[dict]] = defaultdict(list)
        for item in self._items() if wanted else ():
            if item["k"] == "event" and item["s"] in wanted:
                found[item["s"]].append(item)
        return found

    def masked(self) -> _Masked:
        found = _Masked()
        values: set[str] = set()
        for item in self._items():
            if item["k"] == "value":
                if "[redacted:" in item.get("text", ""):
                    values.add(item["id"])
            elif item["k"] == "event":
                text = rows.encode(item["row"]).decode()
                strings = [match[0] for match in _REFERENCE.finditer(text) if match[1] in values]
                if "[redacted:" in text:
                    strings += _MASKED_STRING.findall(text)
                if strings:
                    found.rows[item["s"], item["h"]] = item
                    found.strings.update(strings)
            elif item["k"] == "end":
                found.counts = item["redactions"]
        return found

    def values(self, wanted: set[str]) -> Iterator[dict]:
        return (item for item in self._items() if item["k"] == "value" and item["id"] in wanted) if wanted else iter(())

    def proofs(self) -> Iterator[dict]:
        return (item for item in self._items() if item["k"] == "proof" and "s" in item)

    def set_aside(self, *made: str) -> list[str]:
        """Keep a damaged record beside the one that replaces it, and files `made` from it. Returns their new names."""
        names = []
        for file in map(self.path.with_name, (self.path.name, *made)):
            if file.exists():
                data = file.read_bytes()
                names.append(f"{_ASIDE}{_short_hash(data)[:8]}-{file.name}")
                paths.write_atomic(file.with_name(names[-1]), data)
        return names


@dataclass
class _Part:
    """One source of the new record: a file now, a source in the last record, or both."""
    file: sources.SourceFile | None
    before: dict | None
    # Rows kept from the last record: (rows of the file that come first, stored event)
    kept: list[tuple[int, dict]] = field(default_factory=list)


class _Capture:
    """One pass over a session's files into a temporary record."""

    def __init__(self, session: sources.Session, out_dir: Path, previous: _Previous):
        self.session = session
        self.target = out_dir / paths.RECORD_NAME
        self.previous = previous
        self.parts = _pair(session.files, previous.sources)
        self.from_record: list[_Part] = []  # those that have, or may have, rows only in the last record
        self.known: dict[str, int] = {}  # source -> how many of its bytes the last record has, masked by the same rules
        self.unread: list[str] = []  # files that are there but cannot be read, each with the reason
        self.problems: list[str] = []
        self.body = paths.temp_name(self.target)
        self.out: _Writer | None = None

    def unchanged(self) -> bool:
        if self.previous.header.get("redaction") != redact.VERSION or self.previous.header.get("open") is not False:
            return False
        if self.previous.header.get("schema") != SCHEMA or self.previous.problems:
            return False
        unread = set()
        for part in self.parts:
            if part.file and (error := sources.refused(part.file)):
                unread.add(_said(part.file, error))
            if not part.file or error:
                if part.before and part.before["state"] != "gone":
                    return False
            elif not _is_as_before(part) or part.before["path"] != part.file.rel:
                return False
        return unread == set(self.previous.header.get("unread", ()))

    def has_news(self) -> bool:
        """Whether a file holds anything that was not in the last record."""
        return any(part.file and not _is_as_before(part) for part in self.parts)

    def is_empty(self) -> bool:
        """Whether neither a file nor the last record gives a single row. Known after `plan`."""
        return not any(part.file or part.kept for part in self.parts)

    def lost(self) -> list[str]:
        """The sources whose rows only the last record held, if it is damaged. Known after `plan`."""
        return [part.before["path"] for part in self.from_record] if self.previous.problems else []

    def said_lost(self) -> str:
        lost = self.lost()
        if not lost:
            return "nothing says any more what it held"
        more = f" and {len(lost) - 1} more" if len(lost) > 1 else ""
        return f"it cannot be made again as long as Claude Code's files do not hold all of {lost[0]}{more}"

    def read_all(self) -> None:
        # What told that something is a secret can be gone only with a source, or a part of it.
        self.hidden = self.previous.header.get("hidden", {}) if self.from_record else {}
        self.sensitive = sensitive.collect(self.session.files, self.hidden, self.known, self.session.id)
        self.redactor = redact.Redactor(self.sensitive.values)
        self.out = _Writer(self.body)
        self.packer = Packer(self.target.parent / paths.FILES_NAME, self.redactor,
                             lambda item: self.out.write(rows.encode(item)))
        self.lines: list[dict] = []
        self.events = self.old = 0
        self.masked = self._masked_before()
        self.redactor.counts.update(self.masked.counts)
        self.packer.counted = self.masked.strings if self.masked.counts is not None else set()
        self.proofs: dict[tuple[int, str], dict] = {}
        places: dict[int, int] = {}  # of the sources in the last record -> in this one
        moved = self._move_values()
        for part in self.parts:
            line = self._read(part, len(self.lines), moved)
            if line:
                if part.before:
                    places[part.before["i"]] = len(self.lines)
                self.lines.append(line)
        if self.old:  # requests that are no longer in their source, or whose messages are not
            for item in self.previous.proofs():
                if item["s"] in places:
                    key = places[item["s"]], item["h"]
                    now = self.proofs.get(key)
                    if not now or now["result"] == "unresolved" != item["result"]:
                        self.proofs[key] = {**item, "s": key[0]}
        for proof in self.proofs.values():
            self.out.write(rows.encode(proof))

    def commit(self, still_open: bool) -> Result:
        capture_number = self.previous.header.get("capture", 0) + 1
        if self.lost() or self.previous.problems and self.previous.is_unknown:
            kept = self.previous.set_aside(*_MADE)
            self.problems += [*self.previous.problems, f"{self.said_lost()}. Beside the new one are {', '.join(kept)}"]
        elif self.previous.problems:
            self.previous.set_aside()
        earlier = [page.name for page in earlier_pages(self.target.parent)]
        hidden = sensitive.to_remember(self.sensitive, self.hidden, self.session.id)
        header = {
            "k": "header", "schema": SCHEMA, "session": self.session.id, "project": self.session.project,
            "capture": capture_number, "at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "open": still_open,
            "redaction": redact.VERSION, "fingerprint": sources.fingerprint(self.session),
            **({"earlier": earlier} if earlier else {}), **({"unread": self.unread} if self.unread else {}),
            **({"hidden": hidden} if hidden else {}),
        }
        counts = dict(sorted(self.redactor.counts.items()))
        self.out.write(rows.encode({"k": "end", "events": self.events, "values": len(self.packer.values),
                                    "redactions": counts}))
        self.out.close()
        head = b"".join(rows.encode(item) + b"\n" for item in (header, *self.lines))
        digest = hashlib.sha256()
        with open(self.body, "rb") as body:
            # The sources are known last but stand first: gzip files may be joined end to end.
            chunks = iter(lambda: body.read(1 << 20), b"")
            paths.write_atomic(self.target, _hashed([gzip.compress(head, _COMPRESSION, mtime=0)], chunks, digest))
        return Result(
            "written", digest.hexdigest(), capture_number, still_open, sum(line["rows"] for line in self.lines
                                                                          if line["state"] != "gone"),
            self.events, self.old, len(self.packer.values), counts,
            tally(Proof(item["request"], item["result"], item["why"], item["sent"]) for item in self.proofs.values()),
            tuple(self.lines), (*self.problems, *self.unread))

    def close(self) -> None:
        if self.out:
            self.out.abandon()
        self.body.unlink(missing_ok=True)

    # --- Rows of the last record that its sources no longer have ---

    def plan(self) -> None:
        """Find the rows that must come from the last record."""
        grown: set[int] = set()
        hashes: dict[int, list[str]] = {}
        for part in self.parts:
            if part.before is None:
                continue
            index = part.before["i"]
            try:
                if part.file and part.before["state"] != "gone" and _starts_with(part.file, part.before):
                    if self.previous.header.get("redaction") == redact.VERSION:
                        self.known[part.file.rel] = part.before["bytes"]
                    if part.before["state"] == "present":
                        continue
                    grown.add(index)
                hashes[index] = _hashes(part.file) if part.file else []
            except OSError as error:
                self._give_up(part, error)
                grown.discard(index)
            self.from_record.append(part)
        stored = self.previous.rows({part.before["i"] for part in self.from_record})
        for part in self.from_record:
            index = part.before["i"]
            part.kept = _kept(stored[index], hashes.get(index, []), index in grown)

    def _give_up(self, part: _Part, error: OSError) -> None:
        self.unread.append(_said(part.file, error))
        part.file = None

    def _masked_before(self) -> _Masked:
        """The rows of the last record in which something is masked stay as they are, and so do their numbers.

        What told that it is a secret may be gone: such rows are needed only when a source lost something.
        """
        if not self.from_record or self.previous.header.get("redaction") != redact.VERSION:
            return _Masked()
        return self.previous.masked()

    def _count(self, text: str) -> None:
        """Count what is masked in a text of the last record, unless that record gave the numbers."""
        if self.masked.counts is None:
            self.redactor.counts.update(_MASKED.findall(text))

    def _move_values(self) -> dict[str, dict | str]:
        """Store the values that rows of the last record refer to; returns old id -> new reference."""
        kept = [item for part in self.parts for _, item in part.kept]
        wanted = {name for item in (*kept, *self.masked.rows.values())
                  for name in _REFERENCE.findall(rows.encode(item["row"]).decode())}
        moved: dict[str, dict | str] = {}
        for item in self.previous.values(wanted):
            if "text" in item:
                self._count(item["text"])
                moved[item["id"]] = self.packer.text(self.redactor.text(item["text"]))
            else:
                self.packer.known_file(item)
                moved[item["id"]] = {"$v": item["id"]}
        return moved

    def _write_old(self, index: int, item: dict, moved: dict, gone: bool = False) -> None:
        """Store a row again. `gone` when its source went away with the row still in it."""
        self._write_event(index, item["n"], item["h"], self._as_before(item, moved),
                          b',"old":true,"gone":true' if gone else b',"old":true')

    def _as_before(self, item: dict, moved: dict) -> bytes:
        """The row of a stored event."""
        text = rows.encode(item["row"]).decode()
        self._count(text)
        lost = {"$omitted": "lost with a damaged record", "bytes": 0}
        text = _REFERENCE.sub(lambda match: rows.encode(moved.get(match[1], lost)).decode(), text)
        return self.packer.finish(json.loads(text))

    # --- Rows of the sources ---

    def _read(self, part: _Part, index: int, moved: dict) -> dict | None:
        if part.file is None:
            for _, item in part.kept:
                self._write_old(index, item, moved, gone="gone" in item or "old" not in item)
            return {**part.before, "i": index, "state": "gone"}
        try:
            handle = sources.open_file(part.file)
        except OSError as error:
            if part.before or isinstance(error, FileNotFoundError):
                raise _Changed from error
            self._give_up(part, error)
            return None
        kept: dict[int, list[dict]] = defaultdict(list)
        for after, item in part.kept:
            kept[after].append(item)
        for item in kept[0]:
            self._write_old(index, item, moved)
        with handle:
            digest = hashlib.sha256()
            bad, count, size = [], 0, 0
            found = self._transcript(part.file, handle, digest, index) if part.file.kind in sources.ROW_KINDS \
                else self._whole(part.file, handle, digest)
            for count, size, h, pack in found:
                if before := self.masked.rows.get((part.before["i"], h)) if part.before else None:
                    data, reason = self._as_before(before, moved), dict(part.before["bad_rows"]).get(before["n"])
                else:
                    data, reason = pack()
                self._write_event(index, count, h, data)
                if reason:
                    bad.append([count, reason])
                for item in kept.get(count, ()):
                    self._write_old(index, item, moved)
        return {"k": "source", "i": index, "path": part.file.rel, "kind": part.file.kind, "bytes": size,
                "sha256": digest.hexdigest(), "rows": count, "bad_rows": bad,
                "state": "rewritten" if part.kept else "present"}

    def _transcript(self, file: sources.SourceFile, handle, digest, index: int) -> Iterator[tuple]:
        """(number, end, hash, what packs it) of each row."""
        with sources.open_file(file) as again:
            def read_row(offset: int) -> dict:
                again.seek(offset)
                return rows.parse(again.readline().removesuffix(b"\n"))[0]

            prover = Prover(read_row) if file.kind in _PROVEN_KINDS else None
            hashes: dict[int, str] = {}  # of the rows, which hold for them also when the file is rewritten
            for number, (start, end, line) in enumerate(rows.lines(handle, file.size, digest), 1):
                (row, reason), h = rows.parse(line), _short_hash(line)
                if prover and isinstance(row, dict):
                    hashes[start] = h
                    if proof := prover.row(row, start, len(line)):
                        self.proofs[index, h] = {
                            "k": "proof", "s": index, "h": h, "request": proof[0], "result": proof[1], "why": proof[2],
                            "sent": [place and [hashes[offset] for offset in place] for place in prover.sent(row)]}
                yield number, end, h, partial(self._pack, row, line, reason, (file.rel, start))

    def _whole(self, file: sources.SourceFile, handle, digest) -> Iterator[tuple]:
        """The same of a file that is one row: a JSON document, a text or a binary."""
        content, size = bytearray(), 0
        while size < file.size and (chunk := handle.read(min(1 << 20, file.size - size))):
            digest.update(chunk)
            size += len(chunk)
            content += chunk[:sources.KEPT_BYTES - len(content)]
        content = bytes(content)
        reason = f"{_CUT} {len(content)} of {size} bytes are kept" if len(content) < size else None
        yield 1, size, _short_hash(content), partial(self._pack_file, file, content, reason)

    def _pack_file(self, file: sources.SourceFile, content: bytes, reason: str | None) -> tuple[bytes, str | None]:
        if file.kind in sources.JSON_KINDS:
            row, problem = rows.parse(content)
            return self._pack(row, content, reason or problem)
        shown = self.sensitive.files.get(file.rel)
        if not _is_text(content) and not shown:
            return rows.encode(self.packer.file(content)), reason
        text = content.decode("utf-8", "replace")
        if "\ufffd" in text and not _is_utf8(content):
            reason = reason or "invalid UTF-8"
        return self.packer.row(self._hidden(text, shown) if shown else text), reason

    def _hidden(self, value: dict | str, shown: str = "") -> dict | str:
        """A row or a text without what came from a sensitive file."""
        removed: list[str] = []
        value = self.sensitive.mask(value, removed, shown)
        if removed:
            self.redactor.counts["sensitive-file"] += len(removed)
        return value

    def _pack(self, row: dict | str, line: bytes, reason: str | None,
              place: tuple[str, int] | None = None) -> tuple[bytes, str | None]:
        """The stored form of a row, or of its text when JSON cannot hold it, and what is wrong with it."""
        text = line
        if place in self.sensitive.rows:
            self.sensitive.typed = self.sensitive.rows[place]
            row, text = self._hidden(row, "" if isinstance(row, dict) else sensitive.WHOLE), sensitive.MASK.encode()
        try:
            return self.packer.row(row), reason
        except UnicodeEncodeError:
            return self.packer.row(rows.without_surrogates(row)), reason or "half of a surrogate pair"
        except RecursionError:
            reason = reason or "nested too deeply"
        except ValueError:
            reason = reason or "a number is out of range"
        return self.packer.row(text.decode("utf-8", "replace")), reason

    def _write_event(self, index: int, number: int, h: str, data: bytes, mark: bytes = b"") -> None:
        self.out.write(b'{"k":"event","s":%d,"n":%d,"h":"%s"%s,"row":%s}' % (index, number, h.encode(), mark, data))
        self.events += 1
        self.old += bool(mark)


class _Writer:
    """Lines into a gzip file, compressed on a second thread while the next lines are made."""

    def __init__(self, path: Path):
        self._file = open(path, "xb", opener=paths.private)
        self._zip = zlib.compressobj(_COMPRESSION, wbits=31)
        self._pool = ThreadPoolExecutor(1)
        self._job: Future | None = None
        self._lines: list[bytes] = []
        self._size = 0

    def write(self, line: bytes) -> None:
        self._lines += line, b"\n"
        self._size += len(line)
        if self._size > 1 << 20:
            self._flush()

    def _flush(self) -> None:
        self._wait()
        self._job = self._pool.submit(self._store, self._lines)
        self._lines, self._size = [], 0

    def _store(self, lines: list[bytes]) -> None:
        self._file.write(self._zip.compress(b"".join(lines)))

    def _wait(self) -> None:
        if self._job:
            self._job.result()

    def close(self) -> None:
        self._flush()
        self._wait()
        self._file.write(self._zip.flush())
        self.abandon()

    def abandon(self) -> None:
        self._pool.shutdown()
        self._file.close()


def _pair(files: tuple[sources.SourceFile, ...], before: dict[str, dict]) -> list[_Part]:
    """Match each file with the source it was in the last record; /cd moves files between projects."""
    left = dict(before)
    parts = [_Part(file, left.pop(file.rel, None)) for file in files]
    by_place = {(source["kind"], _place(path)): path for path, source in left.items()}
    for part in parts:
        if part.before is None:
            path = by_place.pop((part.file.kind, _place(part.file.rel)), None)
            part.before = left.pop(path, None) if path else None
    return parts + [_Part(None, source) for source in left.values()]


def _place(rel: str) -> str:
    """A source path without the project folder."""
    if rel.startswith("tmp/"):
        rel = rel[4:]
    return rel.split("/", 1)[-1]


def _said(file: sources.SourceFile, error: OSError) -> str:
    return f"{file.rel}: {error.strerror or error}"


def _is_as_before(part: _Part) -> bool:
    """Whether a file holds exactly what it did at the last capture."""
    before = part.before
    try:
        return before is not None and before["state"] != "gone" and part.file.size == before["bytes"] \
            and _starts_with(part.file, before)
    except OSError:
        return False


def _starts_with(file: sources.SourceFile, before: dict) -> bool:
    """Whether the file still begins with exactly the bytes captured last time."""
    left = before["bytes"]
    if file.size < left:
        return False
    digest = hashlib.sha256()
    with sources.open_file(file) as handle:
        while left and (chunk := handle.read(min(1 << 20, left))):
            digest.update(chunk)
            left -= len(chunk)
    return digest.hexdigest() == before["sha256"]


def _hashes(file: sources.SourceFile) -> list[str]:
    with sources.open_file(file) as handle:
        if file.kind in sources.ROW_KINDS:
            return [_short_hash(line) for _, _, line in rows.lines(handle, file.size)]
        return [_short_hash(handle.read(min(file.size, sources.KEPT_BYTES)))]


def _kept(stored: list[dict], hashes: list[str], grown: bool) -> list[tuple[int, dict]]:
    """Stored rows the file no longer has, each with the number of file rows before it.

    `hashes` are those of the file's rows. A file that only grew still has every row that
    is not old, and its last row may be the rest of a torn one.
    """
    had = sum(not item.get("old") for item in stored) if grown else 0
    places: dict[str, list[int]] = defaultdict(list)
    for number in range(len(hashes), had, -1):
        places[hashes[number - 1]].append(number)
    kept, after = [], 0
    for item in stored:
        if grown and not item.get("old"):
            after = item["n"]
        elif places.get(item["h"]):
            after = places[item["h"]].pop()
        else:
            kept.append((after, item))
    return kept


def _short_hash(line: bytes) -> str:
    return hashlib.sha256(line).hexdigest()[:32]


def _hashed(first: list[bytes], rest: Iterator[bytes], digest) -> Iterator[bytes]:
    for part in (*first, *rest):
        digest.update(part)
        yield part


def _is_text(data: bytes) -> bool:
    """Whether a file is to be read. What a command printed may hold some NUL characters; in a binary they abound."""
    if file_type(data)[0] != "bin":
        return False
    if b"\0" not in data:
        return True
    start = data[:1 << 20]
    odd = len(start) - len(start.translate(None, _CONTROLS)) + start.decode("utf-8", "replace").count("\ufffd")
    return odd <= len(start) / 5


def _is_utf8(data: bytes) -> bool:
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True
