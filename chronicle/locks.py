"""Locks between Chronicle processes.

All of them are `flock` locks, which the system releases when their owner dies,
so a crash never leaves one behind.
"""
from __future__ import annotations

import contextlib
import fcntl
import os
import time
from collections.abc import Iterator
from pathlib import Path

from . import paths


@contextlib.contextmanager
def _flock(path: Path, flags: int, mode: int) -> Iterator[bool]:
    fd = os.open(path, flags, 0o600)
    try:
        try:
            fcntl.flock(fd, mode)
        except BlockingIOError:
            yield False
        else:
            yield True
    finally:
        os.close(fd)


def work_lock(wait: bool = True):
    """Held while capturing or deleting. Yields False if `wait` is off and it is taken.

    Not re-entrant: a second use in the same process waits for the first.
    """
    paths.make_dir(paths.home())
    return _flock(paths.lock_file(), os.O_RDWR | os.O_CREAT,
                  fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)


@contextlib.contextmanager
def home_lock(alone: bool = False) -> Iterator[bool]:
    """Held by every command while it runs, so that uninstall, which holds it `alone`, removes nothing under its hands.

    Yields False if the others do not allow it. The file goes when nobody needs it any more, which is after `alone`.
    """
    paths.make_dir(paths.home())
    fd = _open_locked(paths.commands_lock(), fcntl.LOCK_EX if alone else fcntl.LOCK_SH)
    try:
        yield fd is not None
        if alone and fd is not None:
            paths.commands_lock().unlink(missing_ok=True)
    finally:
        if fd is not None:
            os.close(fd)


def _open_locked(path: Path, mode: int) -> int | None:
    """A descriptor of the file that is at `path` now, or None if others hold it."""
    while True:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, mode | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            return None
        if _is_open_as(fd, path):
            return fd
        os.close(fd)  # removed between opening and locking it


def _is_open_as(fd: int, path: Path) -> bool:
    try:
        return os.path.samestat(os.fstat(fd), os.stat(path))
    except OSError:
        return False


def directory_lock(directory: Path, shared: bool = False, wait: bool = True):
    """A lock on a directory itself, for creating or replacing files in it. Yields False if `wait` is off and it is taken."""
    return _flock(directory, os.O_RDONLY, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | (0 if wait else fcntl.LOCK_NB))


def program_lock():
    """Held while the program or its service changes. Yields False if something else is changing them."""
    directory = paths.runtime_dir()
    return directory_lock(directory, wait=False) if directory.is_dir() else contextlib.nullcontext(True)


LOOKING, WORKING = "looking", "working"


class DaemonLock:
    """The one running daemon: a locked daemon.pid that holds its process id, and behind it in one line how it is."""

    def __init__(self, fd: int):
        self._fd = fd

    @classmethod
    def acquire(cls) -> DaemonLock | None:
        """The lock, or None if another daemon runs."""
        paths.make_dir(paths.home())
        fd = os.open(paths.daemon_pid(), os.O_RDWR | os.O_CREAT, 0o600)
        for _ in range(10):
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                # running_daemon() holds the lock for an instant while it looks.
                time.sleep(0.05)
        else:
            os.close(fd)
            return None
        os.ftruncate(fd, 0)
        os.pwrite(fd, f"{os.getpid()}\n\n".encode(), 0)
        return cls(fd)

    def tell(self, state: str) -> None:
        """LOOKING, WORKING or the trouble, in one line, for daemon_state()."""
        with contextlib.suppress(OSError):  # a full disk
            text = f"{os.getpid()}\n{state}\n".encode()
            os.pwrite(self._fd, text, 0)
            os.ftruncate(self._fd, len(text))

    def still_valid(self) -> bool:
        """False once daemon.pid was removed or replaced: another daemon can then start."""
        return _is_open_as(self._fd, paths.daemon_pid())

    def release(self) -> None:
        os.close(self._fd)


def running_daemon() -> int | None:
    """The process id of the running daemon, or None.

    The lock decides, not the number in the file: a number left by a dead daemon
    may belong to an unrelated process by now.
    """
    return _told_by_daemon()[0]


def daemon_state() -> str:
    """What the running daemon said last: LOOKING, WORKING or its trouble. "" without one, or when it has not said anything yet."""
    return _told_by_daemon()[1]


def _told_by_daemon() -> tuple[int | None, str]:
    try:
        fd = os.open(paths.daemon_pid(), os.O_RDONLY)
    except OSError:
        return None, ""
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        for _ in range(10):
            pid, _, state = (said := os.pread(fd, 10_000, 0).decode("utf-8", "replace")).partition("\n")
            # A number alone is of another program, which is not to be stopped, and a dead one of the daemon before this one.
            if pid.isdigit() and said != f"{pid}\n" and is_alive(int(pid)):
                return int(pid), state.partition("\n")[0]
            time.sleep(0.05)  # locked, but the number is not written yet
    finally:
        os.close(fd)
    return None, ""


def is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True
