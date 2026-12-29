"""Find sessions among Claude Code's files. Reads only; follows no symlink."""
from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import re
import stat
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import BinaryIO

from . import paths, projects, rows

STASH_NAME = "pending"
KEPT_BYTES = 64 << 20  # of a file that is no transcript
_COMPARED = 1 << 16

_UUID = paths.SESSION_ID.pattern
_MAIN = re.compile(rf"({_UUID})\.jsonl", re.I)
_SET_ASIDE = re.compile(rf"({_UUID})(?:\.jsonl)?\.(orphaned|superseded)-.+", re.I)
_BESIDE = re.compile(rf"({_UUID})\..+", re.I)

# What a file under <project>/<session>/ is, by its path there. First match wins.
_KINDS = [(re.compile(pattern), kind) for pattern, kind in (
    (r"subagents/(?:.*/)?wf_[^/]+/(?:.*/)?agent-[^/]+\.jsonl", "workflow-agent"),
    (r"subagents/(?:.*/)?agent-[^/]+\.jsonl", "agent"),
    (r"subagents/(?:.*/)?agent-[^/]+\.meta\.json", "agent-meta"),
    (r"subagents/(?:.*/)?wf_[^/]+/journal\.jsonl", "journal"),
    (r"subagents/model-calls/calls\.jsonl\.record", "model-calls"),
    (r"workflows/wf_[^/]+\.json", "workflow-run"),
    (r"workflows/scripts/.+", "workflow-script"),
    (r"tool-results/.+", "tool-result"),
    (r"custom-title\.json", "title"),
    (r"precompact\.json", "precompact"),
)]

ROW_KINDS = frozenset(("main", "orphaned", "superseded", "agent", "workflow-agent", "journal", "model-calls"))
OWN_KINDS = ("main", "orphaned", "superseded")  # what was said in the session itself, also as it was before it was set aside
JSON_KINDS = frozenset(("agent-meta", "workflow-run", "title", "precompact"))


@dataclass(frozen=True)
class SourceFile:
    path: Path
    rel: str  # "<project>/<session>.jsonl", "<project>/<session>/..." or "tmp/<project>/<session>/tasks/..."
    kind: str
    size: int
    mtime_ns: int
    inode: int


@dataclass(frozen=True)
class Session:
    id: str
    project: str
    files: tuple[SourceFile, ...]
    root: Path
    tasks: Path

    @property
    def mains(self) -> list[SourceFile]:
        return [file for file in self.files if file.kind == "main"]

    @property
    def last_write_ns(self) -> int:
        return max((file.mtime_ns for file in self.files), default=0)


def out_of_reach() -> Path | None:
    """The folder with all sessions of Claude Code, if it is not there or cannot be read. They are not deleted then."""
    folder = paths.claude_root() / "projects"
    return None if folder.is_dir() and os.access(folder, os.R_OK | os.X_OK) else folder


def discover(root: Path | None = None, tasks: Path | None = None, only: str | None = None, within: str | None = None) -> list[Session]:
    """Every session under a Claude Code directory, with all files that belong to it.

    `tasks` is where background commands write; `only` limits the result to one session id, `within` to one project.
    """
    root, tasks = Path(root or paths.claude_root()), Path(tasks or paths.task_output_root())
    found: dict[str, list[SourceFile]] = defaultdict(list)
    beside: dict[str, list[SourceFile]] = defaultdict(list)
    for project in _entries(root / "projects"):
        if within not in (None, project.name) or not project.is_dir(follow_symlinks=False) or paths.CALL_PROJECT.fullmatch(project.name):
            continue
        for entry in _entries(project.path):
            if only is None or entry.name.lower().startswith(only.lower()):
                _place(entry, project.name, found, beside)
    # A command keeps writing where it was started, even after /cd moved the transcript.
    for project in _entries(tasks) if found else ():
        for entry in _entries(project.path) if project.is_dir(follow_symlinks=False) else ():
            if entry.name.lower() in found:
                beside[entry.name.lower()] += _task_outputs(entry, project.name)
    sessions = []
    for session_id, files in sorted(found.items()):
        files += beside.get(session_id, ())
        files.sort(key=_order)
        newest = max(files, key=lambda file: (file.kind == "main", file.mtime_ns))
        sessions.append(Session(session_id, project_in(newest.rel), tuple(files), root, tasks))
    return sessions


def refresh(session: Session) -> Session:
    """The same session with its files as they are on disk now."""
    now = discover(session.root, session.tasks, only=session.id)
    return replace(session, files=now[0].files if now else ())


def fingerprint(session: Session) -> str:
    """Changes whenever any file of the session does."""
    state = sorted((f.rel, f.size, f.mtime_ns, f.inode) for f in session.files)
    return hashlib.sha256(json.dumps(state).encode()).hexdigest()


def been_in(session: Session) -> Iterator[tuple[str, bool]]:
    """The places that the session was in, see projects.places. `/cd` takes along what was said in one before."""
    return projects.places((session.project, *(project_in(file.rel) for file in session.files)), folders(session))


def folder(session: Session) -> str:
    """The folder that the session's project is named after, or else the first that it ran in."""
    return projects.folder_or_first(session.project, folders(session))


def folder_of_project(project: str) -> str:
    """What `folder` says of the sessions of a project, for one of them that ran nowhere. "" when none of them tells."""
    return projects.folder_or_first(project, filter(None, map(folder, discover(within=project))))


def folders(session: Session) -> Iterator[str]:
    """The folders that the session ran in, in their order. Reads no more of the transcript than is asked for."""
    for file in (file for file in session.files if file.kind in OWN_KINDS):
        same = b""
        with contextlib.suppress(OSError), open_file(file) as transcript:
            for line in transcript:
                if b'"cwd"' not in line or same and same in line:
                    continue
                row, _ = rows.parse(line)
                place = row.get("cwd") if isinstance(row, dict) else None
                if isinstance(place, str) and place:
                    same = b'"cwd":' + json.dumps(place, ensure_ascii=False).encode("utf-8", "replace")
                    yield place


def project_in(rel: str) -> str:
    """The project that a file belongs to, by its path in a record. One can be called `tmp` too."""
    return rel.split("/")[1 if re.match("tmp/[^/]+/[^/]+/tasks/", rel) else 0]


def open_file(file: SourceFile):
    """Open an inventoried file for reading, refusing anything that took its place or that of a folder it is in."""
    inside = file.rel.removeprefix("tmp/").count("/")
    if any(folder.is_symlink() for folder in file.path.parents[:inside]):
        raise OSError(errno.ELOOP, os.strerror(errno.ELOOP), str(file.path))
    fd = os.open(file.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError(f"not a regular file: {file.path}")
    return os.fdopen(fd, "rb", buffering=1 << 20)


def refused(file: SourceFile) -> OSError | None:
    """Why the file cannot be opened, if it cannot."""
    try:
        open_file(file).close()
    except OSError as error:
        return error


# --- Background command output, which Claude Code deletes soon ---

def stash(session: Session, out_dir: Path) -> int:
    """Copy background command output into the session's directory; returns files copied.

    Cheap enough for every scan of an active session: of output that only grew the rest is copied. The next
    capture takes the copies into the record and `clear_stash` removes them.
    """
    copied = 0
    for file in session.files:
        if file.kind != "task-output":
            continue
        target = out_dir / STASH_NAME / file.rel
        try:
            known = target.stat()
            if (known.st_size, known.st_mtime_ns) == (file.size, file.mtime_ns):
                continue
        except FileNotFoundError:
            pass
        paths.make_dir(target.parent)
        with contextlib.suppress(FileNotFoundError), open_file(file) as output, open(target, "a+b", opener=paths.private) as copy:
            _bring_up_to_date(copy, output, file.size)
            copy.flush()
            os.utime(target, ns=(file.mtime_ns, file.mtime_ns))
            os.fsync(copy.fileno())
            paths.sync_dir(target.parent)
            copied += 1
    return copied


def _bring_up_to_date(copy: BinaryIO, output: BinaryIO, size: int) -> None:
    """Make `copy` hold the first `size` bytes of `output`, as far as a record keeps them. The rest becomes a hole."""
    done = min(copy.seek(0, os.SEEK_END), KEPT_BYTES)
    for place in (0, max(0, done - _COMPARED)):  # the output of a command only grows, so its two ends tell enough
        output.seek(place)
        copy.seek(place)
        if output.read(min(_COMPARED, done - place)) != copy.read(min(_COMPARED, done - place)):
            done = 0
            break
    copy.truncate(done)
    output.seek(done)
    while done < min(size, KEPT_BYTES) and (chunk := output.read(min(1 << 20, size - done, KEPT_BYTES - done))):
        copy.write(chunk)
        done += len(chunk)
    if size > KEPT_BYTES:
        copy.truncate(size)


def with_stash(session: Session, out_dir: Path) -> Session:
    """Add stashed output whose original is gone or can no longer be read."""
    files = {file.rel: file for file in session.files}
    stashed = {copy.rel: copy for copy in _walk(out_dir / STASH_NAME, "", task_output=True)
               if copy.rel not in files or refused(files[copy.rel])}
    return replace(session, files=tuple(sorted((files | stashed).values(), key=_order))) if stashed else session


def stashed_project(out_dir: Path) -> str:
    """The project of a session of which nothing but such output is stored yet, "" when there is none."""
    return next((project_in(copy.rel) for copy in _walk(out_dir / STASH_NAME, "", task_output=True)), "")


def clear_stash(out_dir: Path, captured: Iterable[SourceFile]) -> None:
    """Remove stashed copies that are no newer than what was captured."""
    base = out_dir / STASH_NAME
    if not base.is_dir():
        return
    for file in captured:
        copy = base / file.rel
        if file.kind == "task-output" and copy.exists() and copy.stat().st_mtime_ns <= file.mtime_ns:
            copy.unlink()
    for directory, _, _ in os.walk(base, topdown=False):
        try:
            os.rmdir(directory)
        except OSError:
            pass


# --- Inventory ---

def _place(entry: os.DirEntry, project: str, found: dict, beside: dict) -> None:
    if entry.is_dir(follow_symlinks=False):
        if paths.is_session_id(entry.name):
            files = list(_walk(Path(entry.path), f"{project}/{entry.name}"))
            if files:
                found[entry.name.lower()] += files
        return
    for pattern, target in ((_MAIN, found), (_SET_ASIDE, beside), (_BESIDE, beside)):
        match = pattern.fullmatch(entry.name)
        if match:
            kind = "main" if pattern is _MAIN else match[2].lower() if pattern is _SET_ASIDE else "other"
            files = _stat(Path(entry.path), f"{project}/{entry.name}", kind)
            if files:
                target[match[1].lower()] += files
            return


def _walk(directory: Path, rel: str, task_output: bool = False) -> Iterator[SourceFile]:
    waiting = [(directory, "")]
    while waiting:
        current, inside = waiting.pop()
        for entry in _entries(current):
            path = f"{inside}{entry.name}"
            if entry.is_dir(follow_symlinks=False):
                waiting.append((entry.path, path + "/"))
                continue
            kind = "task-output" if task_output else _kind(path)
            yield from _stat(Path(entry.path), f"{rel}/{path}" if rel else path, kind)


def _task_outputs(session: os.DirEntry, project: str) -> Iterator[SourceFile]:
    for tasks in _entries(session.path) if session.is_dir(follow_symlinks=False) else ():
        for entry in _entries(tasks.path) if tasks.name == "tasks" and tasks.is_dir(follow_symlinks=False) else ():
            if entry.name.endswith(".output"):
                yield from _stat(Path(entry.path), f"tmp/{project}/{session.name}/tasks/{entry.name}", "task-output")


def _kind(inside: str) -> str:
    return next((kind for pattern, kind in _KINDS if pattern.fullmatch(inside)), "other")


def _stat(path: Path, rel: str, kind: str) -> list[SourceFile]:
    """The file as a one-item list, or nothing if it is no regular file."""
    try:
        info = os.lstat(path)
    except OSError:
        return []
    if not stat.S_ISREG(info.st_mode):
        return []
    rel = rel.encode("utf-8", "surrogateescape").decode("utf-8", "replace")
    return [SourceFile(path, rel, kind, info.st_size, info.st_mtime_ns, info.st_ino)]


def _entries(directory) -> list[os.DirEntry]:
    try:
        with os.scandir(directory) as entries:
            return sorted(entries, key=lambda entry: entry.name)
    except OSError:
        return []


def _order(file: SourceFile) -> tuple:
    return file.kind != "main", file.kind not in ROW_KINDS, file.rel
