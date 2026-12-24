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
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from . import paths, redact, rows, sensitive, sources
from .pack import Packer, file_type
from .prompts import Prover

SCHEMA = 1
TRIES = 3
SLOW_SECONDS = 2.0
TEXT_LIMIT = 64 << 20
_CUT = "only the first"
_COMPRESSION = 5
_CONTROLS = bytes({*range(32), 127} - set(b"\t\n\r\b\f\x1b"))  # characters that text rarely has
_PROVEN_KINDS = ("main", "agent", "workflow-agent", "orphaned", "superseded")
_REFERENCE = re.compile(r'\{"\$v":"([0-9a-f]{64})"\}')
_MASKED = re.compile(r"\[redacted:([a-z-]+)\]")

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


@dataclass
class Record:
    """A whole record in memory. Long strings are in place in the rows, each held once."""
    path: Path
    header: dict
    sources: list[dict]
    events: list[Event]
    proofs: dict[str, tuple[str, str]]  # request id -> (result, why)
    # request id -> for each message it added, the rows of its source that made it, or None
    sent: dict[str, list[list[int] | None]]
    redactions: dict[str, int]


def read(path: Path) -> Iterator[dict]:
    """Each line of a record. Raises Damaged when it does not end as it should."""
    last = None
    try:
        with gzip.open(path, "rb") as lines:
            for line in lines:
                last = json.loads(line)
                if not isinstance(last, dict) or "k" not in last:
                    raise ValueError("a line is not part of a record")
                yield last
    except (OSError, EOFError, ValueError, zlib.error) as error:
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
    record = Record(Path(path), {}, [], [], {}, {}, {})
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
            elif kind == "proof":
                record.proofs[item["request"]] = item["result"], item["why"]
                record.sent[item["request"]] = item.get("sent", [])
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


def verify(directory: Path) -> list[str]:
    """What is wrong with a stored record and its files; empty when all is well."""
    problems, counts, rows_of = [], Counter(), Counter()
    promised: dict[int, int] = {}
    try:
        for item in read(directory / paths.RECORD_NAME):
            counts[item["k"]] += 1
            if item["k"] == "value" and "text" in item:
                if hashlib.sha256(item["text"].encode()).hexdigest() != item["id"]:
                    problems.append(f"value {item['id'][:12]} does not match its id")
            elif item["k"] == "value":
                file = directory / item["file"]
                if not file.is_file():
                    problems.append(f"{item['file']} is missing")
                elif hashlib.sha256(file.read_bytes()).hexdigest() != item["id"]:
                    problems.append(f"{item['file']} is damaged")
            elif item["k"] == "source" and item["state"] != "gone":
                promised[item["i"]] = item["rows"]
            elif item["k"] == "event" and not item.get("old"):
                rows_of[item["s"]] += 1
            elif item["k"] == "end" and (item["events"], item["values"]) != (counts["event"], counts["value"]):
                problems.append("the end line counts other events or values")
        if not counts["header"]:
            problems.append("the header is missing")
    except (Damaged, FileNotFoundError) as error:
        problems.append(str(error))
    except (KeyError, TypeError) as error:
        problems.append(f"unexpected line, {error!r}")
    problems += [f"source {i} has {rows_of[i]} of {n} rows" for i, n in promised.items() if rows_of[i] != n]
    return problems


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
    # "written", "unchanged", "empty" (no files), "own" (made by a Chronicle call) or
    # "busy" (files were rewritten while being read; the last record still stands)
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


def capture(session: sources.Session, out_dir: Path, *, force: bool = False) -> Result:
    """Bring the record in `out_dir` up to date with the session's files.

    With `force` it is written anew even if nothing changed, and the last one is set aside if it is damaged.
    The caller must hold the lock that keeps two captures of a session apart.
    """
    out_dir = Path(out_dir)
    if not session.files and not (out_dir / paths.RECORD_NAME).exists():
        return Result("empty")
    if not (out_dir / paths.RECORD_NAME).exists() and _is_own(session):
        return Result("own")
    paths.make_dir(out_dir / paths.FILES_NAME)
    for directory in (out_dir, out_dir / paths.FILES_NAME):
        paths.remove_stale_temps(directory)
    session = sources.with_stash(session, out_dir)
    previous = _Previous(out_dir / paths.RECORD_NAME, to_end=force)
    for attempt in range(1, TRIES + 1):
        started = time.monotonic()
        work = _Capture(session, out_dir, previous)
        try:
            if not force and work.unchanged():
                sources.clear_stash(out_dir, session.files)
                return Result("unchanged", capture=previous.header["capture"])
            work.read_all()
            now = sources.with_stash(sources.refresh(session), out_dir)
            changed = sources.fingerprint(now) != sources.fingerprint(session)
            sound = not changed or _only_grew(session, now)
            # After a long read of files that only grew, reading again gains little.
            if not changed or attempt == TRIES or sound and time.monotonic() - started > SLOW_SECONDS:
                if not sound and previous.sources:
                    return Result("busy")
                result = work.commit(still_open=changed)
                sources.clear_stash(out_dir, session.files)
                return result
        except _Changed:
            now = sources.with_stash(sources.refresh(session), out_dir)
        finally:
            work.close()
        session = now
    return Result("busy")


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


_HEADER_KEYS = {"schema", "capture", "open", "redaction"}
_SOURCE_KEYS = {"i", "path", "kind", "bytes", "sha256", "rows", "state"}


class _Previous:
    """What the last capture stored. A damaged record gives what can still be read.

    Unless it is read `to_end`, damage is noticed only as far as rows and values are needed.
    """

    def __init__(self, path: Path, to_end: bool):
        self.path = path
        self.header: dict = {}
        self.sources: dict[str, dict] = {}
        self.problems: list[str] = []
        for item in self._items():
            if item["k"] == "header" and _HEADER_KEYS <= item.keys():
                self.header = item
            elif item["k"] == "source" and self.header and _SOURCE_KEYS <= item.keys():
                self.sources[item["path"]] = item
            elif not to_end:
                break
        if path.exists() and not self.header and not self.problems:
            self.problems = [f"{path}: the header is missing"]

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

    def values(self, wanted: set[str]) -> Iterator[dict]:
        return (item for item in self._items() if item["k"] == "value" and item["id"] in wanted) if wanted else iter(())

    def proofs(self) -> Iterator[dict]:
        return (item for item in self._items() if item["k"] == "proof")

    def keep_damaged(self) -> None:
        """Set a damaged record aside before it is replaced."""
        if self.problems:
            data = self.path.read_bytes()
            paths.write_atomic(self.path.with_name(f"damaged-{_short_hash(data)[:8]}-{self.path.name}"), data)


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
        self.problems: list[str] = []
        self.body = paths.temp_name(self.target)
        self.out: _Writer | None = None

    def unchanged(self) -> bool:
        if self.previous.header.get("redaction") != redact.VERSION or self.previous.header.get("open") is not False:
            return False
        if self.previous.header.get("schema") != SCHEMA or self.previous.problems:
            return False
        for part in self.parts:
            if part.file is None:
                if part.before["state"] != "gone":
                    return False
            elif part.before is None or part.before["state"] == "gone" or part.before["path"] != part.file.rel:
                return False
            elif part.file.size != part.before["bytes"] or not _starts_with(part.file, part.before):
                return False
        return True

    def read_all(self) -> None:
        self._plan()
        self.redactor = redact.Redactor(sensitive.collect(self.session.files))
        self.out = _Writer(self.body)
        self.packer = Packer(self.target.parent / paths.FILES_NAME, self.redactor,
                             lambda item: self.out.write(rows.encode(item)))
        self.lines: list[dict] = []
        self.events = self.old = 0
        self.proofs: dict[str, dict] = {}
        self.gone: set[str] = set()  # requests of sources that are no longer there
        moved = self._move_values()
        for part in self.parts:
            line = self._read(part, len(self.lines), moved)
            if line:
                self.lines.append(line)
        if self.old:
            for item in self.previous.proofs():
                if item["request"] not in self.gone:
                    # Its row numbers are those of an earlier state of the source.
                    item.pop("sent", None)
                self.proofs.setdefault(item["request"], item)
        for proof in self.proofs.values():
            self.out.write(rows.encode(proof))

    def commit(self, still_open: bool) -> Result:
        capture_number = self.previous.header.get("capture", 0) + 1
        header = {
            "k": "header", "schema": SCHEMA, "session": self.session.id, "project": self.session.project,
            "capture": capture_number, "at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "open": still_open,
            "redaction": redact.VERSION, "fingerprint": sources.fingerprint(self.session),
        }
        counts = dict(sorted(self.redactor.counts.items()))
        self.out.write(rows.encode({"k": "end", "events": self.events, "values": len(self.packer.values),
                                    "redactions": counts}))
        self.out.close()
        head = b"".join(rows.encode(item) + b"\n" for item in (header, *self.lines))
        self.previous.keep_damaged()
        digest = hashlib.sha256()
        with open(self.body, "rb") as body:
            # The sources are known last but stand first: gzip files may be joined end to end.
            chunks = iter(lambda: body.read(1 << 20), b"")
            paths.write_atomic(self.target, _hashed([gzip.compress(head, _COMPRESSION, mtime=0)], chunks, digest))
        return Result(
            "written", digest.hexdigest(), capture_number, still_open, sum(line["rows"] for line in self.lines
                                                                          if line["state"] != "gone"),
            self.events, self.old, len(self.packer.values), counts,
            dict(Counter(proof["result"] for proof in self.proofs.values())), tuple(self.lines),
            (*self.previous.problems, *self.problems))

    def close(self) -> None:
        if self.out:
            self.out.abandon()
        self.body.unlink(missing_ok=True)

    # --- Rows of the last record that its sources no longer have ---

    def _plan(self) -> None:
        grown, changed = set(), {}
        for part in self.parts:
            if part.before is None:
                continue
            try:
                if part.file and part.before["state"] != "gone" and _starts_with(part.file, part.before):
                    grown.add(part.before["i"])
            except OSError as error:
                self._give_up(part, error)
            if part.before["i"] not in grown or part.before["state"] != "present":
                changed[part.before["i"]] = part
        stored = self.previous.rows(set(changed))
        for index, part in changed.items():
            part.kept = _kept(stored[index], _hashes(part.file) if part.file else [], index in grown)

    def _give_up(self, part: _Part, error: OSError) -> None:
        self.problems.append(f"{part.file.rel}: {error.strerror or error}")
        part.file = None

    def _move_values(self) -> dict[str, dict | str]:
        """Store the values that kept rows refer to; returns old id -> new reference."""
        wanted = {name for part in self.parts for _, item in part.kept
                  for name in _REFERENCE.findall(rows.encode(item["row"]).decode())}
        moved: dict[str, dict | str] = {}
        for item in self.previous.values(wanted):
            if "text" in item:
                self.redactor.counts.update(_MASKED.findall(item["text"]))
                moved[item["id"]] = self.packer.text(self.redactor.text(item["text"]))
            else:
                self.packer.known_file(item)
                moved[item["id"]] = {"$v": item["id"]}
        return moved

    def _write_old(self, index: int, item: dict, moved: dict, gone: bool = False) -> None:
        """Store a row again. `gone` when its source went away with the row still in it."""
        text = rows.encode(item["row"]).decode()
        self.redactor.counts.update(_MASKED.findall(text))
        lost = {"$omitted": "lost with a damaged record", "bytes": 0}
        text = _REFERENCE.sub(lambda match: rows.encode(moved.get(match[1], lost)).decode(), text)
        self._write_event(index, item["n"], item["h"], self.packer.finish(json.loads(text)),
                          b',"old":true,"gone":true' if gone else b',"old":true')

    # --- Rows of the sources ---

    def _read(self, part: _Part, index: int, moved: dict) -> dict | None:
        if part.file is None:
            for _, item in part.kept:
                self._write_old(index, item, moved, gone="gone" in item or "old" not in item)
                if isinstance(item["row"], dict) and item["row"].get("type") == "api-request":
                    self.gone.add(str(item["row"].get("id")))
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
            read_rows = self._transcript if part.file.kind in sources.ROW_KINDS else self._whole
            digest = hashlib.sha256()
            bad, count, size = [], 0, 0
            for count, size, h, data, reason in read_rows(part.file, handle, digest):
                self._write_event(index, count, h, data)
                if reason:
                    bad.append([count, reason])
                for item in kept.get(count, ()):
                    self._write_old(index, item, moved)
        return {"k": "source", "i": index, "path": part.file.rel, "kind": part.file.kind, "bytes": size,
                "sha256": digest.hexdigest(), "rows": count, "bad_rows": bad,
                "state": "rewritten" if part.kept else "present"}

    def _transcript(self, file: sources.SourceFile, handle, digest) -> Iterator[tuple]:
        with sources.open_file(file) as again:
            def read_row(offset: int) -> dict:
                again.seek(offset)
                return rows.parse(again.readline().removesuffix(b"\n"))[0]

            prover = Prover(read_row) if file.kind in _PROVEN_KINDS else None
            numbers: dict[int, int] = {}
            for number, (start, end, line) in enumerate(rows.lines(handle, file.size, digest), 1):
                row, reason = rows.parse(line)
                if prover and isinstance(row, dict):
                    numbers[start] = number
                    proof = prover.row(row, start, len(line))
                    if proof:
                        sent = [place and [numbers[offset] for offset in place] for place in prover.sent(row)]
                        self.proofs[proof[0]] = {"k": "proof", "request": proof[0], "result": proof[1],
                                                 "why": proof[2], "sent": sent}
                data, reason = self._pack(row, line, reason)
                yield number, end, _short_hash(line), data, reason

    def _whole(self, file: sources.SourceFile, handle, digest) -> Iterator[tuple]:
        """A file that is one row: a JSON document, a text or a binary."""
        content, size = bytearray(), 0
        while size < file.size and (chunk := handle.read(min(1 << 20, file.size - size))):
            digest.update(chunk)
            size += len(chunk)
            if len(content) < TEXT_LIMIT:
                content += chunk
        content = bytes(content)
        reason = f"{_CUT} {len(content)} of {size} bytes are kept" if len(content) < size else None
        if file.kind in sources.JSON_KINDS:
            row, problem = rows.parse(content)
            data, reason = self._pack(row, content, reason or problem)
        elif not _is_text(content):
            data = rows.encode(self.packer.file(content))
        else:
            text = content.decode("utf-8", "replace")
            if "\ufffd" in text and not _is_utf8(content):
                reason = reason or "invalid UTF-8"
            data = self.packer.row(text)
        yield 1, size, digest.hexdigest()[:32], data, reason

    def _pack(self, row: dict | str, line: bytes, reason: str | None) -> tuple[bytes, str | None]:
        try:
            return self.packer.row(row), reason
        except UnicodeEncodeError:
            return self.packer.row(rows.without_surrogates(row)), reason or "half of a surrogate pair"
        except RecursionError:
            reason = reason or "nested too deeply"
        except ValueError:
            reason = reason or "a number is out of range"
        return self.packer.row(line.decode("utf-8", "replace")), reason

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
        return [hashlib.file_digest(handle, "sha256").hexdigest()[:32]]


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
