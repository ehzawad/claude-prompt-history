"""For tests of the library and the daemon.

    from tests.support.library import home  # the fixture: invented sessions and an empty Chronicle
"""
from __future__ import annotations

import os
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from chronicle import claude_cli, db, library, paths, record
from tests.support.sessions import Home, Session


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch) -> Home:
    """A Claude Code directory without sessions. Chronicle, also in other processes, reads it and writes beside it."""
    made = Home(tmp_path)
    made.tasks = tmp_path / "tmp" / f"claude-{os.getuid()}"
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CHRONICLE_HOME", str(tmp_path / "chronicle"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(made.root))
    monkeypatch.setenv("CLAUDE_CODE_TMPDIR", str(tmp_path / "tmp"))
    monkeypatch.setattr(claude_cli, "_stopping", False)
    return made


def age(home: Home, seconds: float, session: Session | None = None) -> None:
    """Make every file, or those of one session, look last written so long ago."""
    at = time.time() - seconds
    for root in (home.root, home.tasks):
        for path in root.rglob("*") if root.exists() else ():
            if session is None or session.id in str(path):
                os.utime(path, (at, at))


def set_clock(monkeypatch, at: datetime) -> None:
    """Let Chronicle in this process believe that it is this time now. The clock goes on from there."""
    passed = at - datetime.now(UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, zone=None):
            return datetime.now(zone) + passed

    monkeypatch.setattr(time, "time", lambda: Clock.now(UTC).timestamp())
    monkeypatch.setattr(record, "datetime", Clock)


def rows() -> list[db.Stored]:
    return library.index(db.list_sessions)


def stored(session_id: str) -> Path:
    """The directory of a stored session."""
    directory, = paths.sessions_dir().glob(f"*/{session_id}")
    return directory
