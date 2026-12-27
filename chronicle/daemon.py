"""The background process: captures what changed and, if the user wants them, writes summaries.

The daemon itself only looks at the times of Claude Code's files. Each scan and each summary
runs in a child process, which gives its memory back when it ends, and whose death stops
nothing else. At most one of each runs at a time.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import math
import os
import select
import signal
import sys
import time
import traceback
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

from . import claude_cli, db, gate, library, locks, paths, service, settings, sources
from .terminal import one_line

LOOK_SECONDS = 20         # between two looks at the directories
SCAN_SECONDS = 10 * 60    # between two scans at most: a look does not notice everything
RETRY_SECONDS = 5         # before the next scan when one could not do its work, and each time twice as long,
TROUBLE_SECONDS = 5 * 60  # up to this
STOP_SECONDS = 15         # for the children to end; the service manager kills after 20
LOG_BYTES, LOG_KEPT = 1_000_000, 250_000


def run() -> int:
    """Work until a signal comes. Returns 0 then, and when another daemon runs."""
    try:
        service.check_files(paths.daemon_pid())
        lock = locks.DaemonLock.acquire()
    except (service.ServiceError, OSError) as error:
        _say(f"Cannot start: {paths.told(error)}")
        return 1
    if lock is None:
        _say("Another daemon runs already.")
        return 0
    daemon = _Daemon(lock)
    # Patient, as a child gets the signal twice when a terminal sends it: from there and from the daemon.
    with claude_cli.stop_on_signals(patient=True), _alarm() as alarm:
        _own_log()
        _say(f"Started, process {os.getpid()}.")
        try:
            daemon.look_first()
            while not claude_cli.stopping():
                if not lock.still_valid():
                    _say(f"Stopped: {paths.daemon_pid()} was removed or replaced.")
                    return 1
                _trim_log()
                daemon.start_what_is_due(time.monotonic())
                daemon.wait(alarm)
        finally:
            daemon.stop_children()
    _say("Stopped.")
    return 0


@dataclass
class _Daemon:
    """What it will do next and when, by time.monotonic(), because the clock can be set while it runs."""
    lock: locks.DaemonLock
    scan: _Child | None = None
    summary: _Child | None = None
    look_at: float = 0.0
    scan_at: float = 0.0  # even if a look sees no change
    summary_at: float = 0.0
    seen: list | None = None  # by the last look
    active: list[str] = field(default_factory=list)  # as library.Scan has them
    busy: list[str] = field(default_factory=list)
    trouble: str = ""  # said last; it is not said again
    retry_in: float = RETRY_SECONDS

    def look_first(self) -> None:
        """Say at once whether sessions can be recorded: whoever starts the daemon waits for it, and a first scan can take minutes."""
        self.lock.tell(locks.LOOKING)
        self._note(_Child(_begin, self.lock).answer().get("trouble", ""))

    def start_what_is_due(self, now: float) -> None:
        if self.scan is None and now >= self.look_at:
            self.look_at = now + LOOK_SECONDS
            try:
                settings.load()
            except settings.SettingsError as error:
                self._note(_unusable(error))
                self.scan_at = 0
                return
            seen = _look(self.active)
            if seen != self.seen or now >= self.scan_at:
                self.seen = seen
                self.scan = _Child(_scan, self.lock)
        # A summary waits for the scan, which tells what is still being written.
        if self.scan is None and self.summary is None and now >= self.summary_at and _wants_summaries():
            self.summary = _Child(lambda: _summarize_one(self.busy), self.lock)

    def wait(self, alarm: int) -> None:
        """Sleep until a signal comes, a child ends or it is time to look again."""
        children = [child for child in (self.scan, self.summary) if child]
        until_look = self.look_at - time.monotonic()
        ready, _, _ = select.select([alarm, *children], [], [], until_look if until_look > 0 else LOOK_SECONDS)
        if self.scan in ready:
            answer, self.scan = self.scan.answer(), None
            self._scanned(answer, time.monotonic())
        if self.summary in ready:
            answer, self.summary = self.summary.answer(), None
            if "trouble" in answer:
                _say(answer["trouble"])
            self.summary_at = time.monotonic() + min(answer.get("next", math.inf) - time.time(), SCAN_SECONDS)

    def _scanned(self, answer: dict, now: float) -> None:
        self._note(answer.get("trouble", ""))
        if "trouble" in answer:
            self.look_at, self.scan_at = now + min(self.retry_in, TROUBLE_SECONDS), 0
            self.retry_in *= 2
            return
        self.retry_in = RETRY_SECONDS
        if answer["captured"] or answer["busy"] != self.busy:
            self.summary_at = 0
        self.scan_at = now + min(answer["look_again"] - time.time(), SCAN_SECONDS)
        self.active, self.busy = answer["active"], answer["busy"]

    def stop_children(self) -> None:
        children = [child for child in (self.scan, self.summary) if child]
        for child in children:
            child.signal(signal.SIGTERM)
        deadline = time.monotonic() + STOP_SECONDS
        for child in children:
            if not select.select([child], [], [], max(0, deadline - time.monotonic()))[0]:
                child.signal(signal.SIGKILL)
            child.answer()

    def _note(self, trouble: str) -> None:
        if trouble and trouble != self.trouble:
            _say(trouble)
        elif self.trouble and not trouble:
            _say("Working again.")
        self.trouble = trouble
        self.lock.tell(one_line(trouble) or locks.WORKING)


def _wants_summaries() -> bool:
    try:
        return settings.load()["summaries"]
    except settings.SettingsError:
        return False


def _look(active: list[str]) -> list:
    """The names, sizes and times of all transcripts, and of every file of the `active` sessions."""
    seen: list = [sources.fingerprint(session) for name in active for session in sources.discover(only=name)]
    for project in _entries(paths.claude_root() / "projects"):
        if project.is_dir(follow_symlinks=False):
            with contextlib.suppress(FileNotFoundError):
                seen.append((project.name, project.stat(follow_symlinks=False).st_mtime_ns))
            for entry in _entries(project.path):
                if entry.name.endswith(".jsonl"):
                    with contextlib.suppress(FileNotFoundError):
                        info = entry.stat(follow_symlinks=False)
                        seen.append((entry.name, info.st_size, info.st_mtime_ns))
    return seen


def _entries(directory: os.PathLike | str) -> list[os.DirEntry]:
    try:
        with os.scandir(directory) as entries:
            return sorted(entries, key=lambda entry: entry.name)
    except OSError:
        return []


def _unusable(error: settings.SettingsError) -> str:
    return f"Nothing is captured until this is repaired: {error}"


# --- What the children do ---

def first_look() -> dict:
    """Use everything that recording needs. Raises what is in the way."""
    settings.load()
    with contextlib.suppress(FileNotFoundError), os.scandir(paths.claude_root() / "projects") as projects:  # Claude Code makes it later
        next(projects, None)
    for directory in (paths.sessions_dir(), paths.deleted_dir()):
        if os.path.lexists(directory):
            paths.check_writable(directory)
    with contextlib.suppress(FileNotFoundError):
        os.close(os.open(paths.lock_file(), os.O_RDWR))
    with db.connect() as conn:
        db.check_writable(conn)
    return {}


def _begin() -> dict:
    first_look()
    gate.set_up_anew()
    return {}


def _scan() -> dict:
    def tell(result: library.Result) -> None:
        _say(f"{result.status}: {result.project}/{result.id}" + (f": {result.error}" if result.error else ""))

    first_look()  # a folder that cannot be opened looks to the scan like an empty one
    done = library.scan(wait_for_quiet=True, on_result=tell)
    return {"active": done.active, "busy": done.busy, "look_again": done.look_again, "captured": bool(done.results)}


def _summarize_one(busy: list[str]) -> dict:
    """Write the summary of the newest quiet session that lacks one. `next` is when to come again."""
    config = settings.load()
    library.find_moved()  # since the last scan
    lacking = [session for session in library.index(db.list_sessions, states=("none", "stale"))
               if (session.prompts or session.replies) and session.id not in busy and not library.is_left_out(session, config)]
    now = time.time()
    session = next((session for session in lacking if (at := session.summary.retry_at) <= now
                    or now + gate.RETRY_DELAYS[-1] < at < math.inf), None)  # so late only if the clock was ahead when it was noted
    if session is None:
        return {"next": min((session.summary.retry_at for session in lacking), default=math.inf)}
    if blocked := gate.blocked(automatic=True):
        return {"next": blocked.not_before or math.inf}
    outcome = library.summarize(paths.sessions_dir() / session.project / session.id, automatic=True)
    if outcome.calls or not outcome.not_before:  # else the gate only said that it is too early to ask again, or too late
        _say(f"summary {outcome.state}: {session.project}/{session.id}" + (f": {outcome.message}" if outcome.message else ""))
    return {"next": (outcome.not_before or math.inf) if outcome.stops_all else 0}


class _Child:
    """work() in a child process, which answers with a dict through a pipe."""

    def __init__(self, work: Callable[[], dict], lock: locks.DaemonLock):
        self._pipe, writer = os.pipe()
        sys.stdout.flush()
        sys.stderr.flush()
        self._pid = os.fork()
        if self._pid == 0:
            os.close(self._pipe)
            _be_child(work, lock, writer)
        os.close(writer)

    def fileno(self) -> int:
        """For select: readable once there is an answer."""
        return self._pipe

    def signal(self, number: int) -> None:
        os.kill(self._pid, number)  # not reaped before answer(), so the number is still its own

    def answer(self) -> dict:
        """Wait for the child to end. Without an answer of its own it was in trouble."""
        with os.fdopen(self._pipe, "rb") as pipe:
            said = pipe.read()
        status = os.waitstatus_to_exitcode(os.waitpid(self._pid, 0)[1])
        try:
            return json.loads(said)
        except ValueError:
            return {"trouble": f"A process of the daemon ended before it was done ({status})."}


def _be_child(work: Callable[[], dict], lock: locks.DaemonLock, writer: int) -> None:
    """Never returns: the child must not go on with what the daemon was doing."""
    try:
        signal.set_wakeup_fd(-1)
        lock.release()  # or a new daemon could not start while a child outlives this one
        try:
            answer = work()
        except settings.SettingsError as error:
            answer = {"trouble": _unusable(error)}
        except (KeyboardInterrupt, Exception) as error:
            answer = {"trouble": f"The daemon cannot work now: {library.said(error)}"}
        os.write(writer, json.dumps(answer).encode())
    except BaseException:
        for line in traceback.format_exc().splitlines():
            _say(line)
    finally:
        with contextlib.suppress(Exception):
            sys.stdout.flush()
            sys.stderr.flush()
        os._exit(0)


# --- Signals ---

@contextlib.contextmanager
def _alarm() -> Iterator[int]:
    """A descriptor that becomes readable when a signal arrives, so that select() ends."""
    reader, writer = os.pipe()
    os.set_blocking(writer, False)
    before = signal.set_wakeup_fd(writer, warn_on_full_buffer=False)
    try:
        yield reader
    finally:
        signal.set_wakeup_fd(before)
        os.close(reader)
        os.close(writer)


# --- The log ---

def _say(text: str) -> None:
    with contextlib.suppress(OSError):  # a full disk
        print(service.log_line(one_line(text)), end="", file=sys.stderr, flush=True)


def _is_logged() -> bool:
    """Whether what the daemon says goes to daemon.log, which the service manager opened for it."""
    try:
        return os.path.samestat(os.fstat(2), os.stat(paths.daemon_log()))
    except OSError:
        return False


def _own_log() -> None:
    if _is_logged():
        os.fchmod(2, 0o600)
        # Or the next line after _trim_log() would land where the old end was.
        fcntl.fcntl(2, fcntl.F_SETFL, fcntl.fcntl(2, fcntl.F_GETFL) | os.O_APPEND)


def _trim_log() -> None:
    """Keep the end of a long log, in the same file because it stays open elsewhere."""
    if not _is_logged() or os.fstat(2).st_size <= LOG_BYTES:
        return
    with contextlib.suppress(OSError), open(paths.daemon_log(), "r+b") as log:
        log.seek(-LOG_KEPT, os.SEEK_END)
        kept = log.read().partition(b"\n")[2]
        log.seek(0)
        log.write(kept)
        log.truncate()
