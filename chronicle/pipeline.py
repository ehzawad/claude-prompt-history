"""One session from Claude Code's files to a stored record and its page."""
from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from . import facts, model, page, paths, record
from .agents import IDLE_SECONDS
from .settings import leaves_out
from .sources import Session, been_in


@dataclass(frozen=True)
class Captured:
    # That of record.Result, or "skipped" (by the skip_projects setting) or "deleted" (by the user).
    # After "busy" and "damaged" everything is as it was.
    status: str
    directory: Path
    # Of the record as it is now, "" when there is none. Whoever keeps an index compares it with
    # this, because a crash can come between the page and the index.
    record_sha256: str = ""
    result: record.Result | None = None
    session: model.Session | None = None  # only when the page was rendered
    facts: dict | None = None


def is_left_out(session: Session, settings: dict) -> bool:
    """Whether skip_projects names a project that the session is in or was in. Reads the transcript if it has to."""
    skipped = settings["skip_projects"]
    return bool(skipped) and any(leaves_out(skipped, project) for project in been_in(session))


def capture_session(session: Session, home: Path, settings: dict, check: bool = False) -> Captured:
    """Bring a session's record, then its page up to date; the caller holds the work lock and indexes last.

    Every step can be repeated: after a crash at any point the next call finishes the work.
    With `check` damage to what is stored is looked for in every byte, and repaired as far as anything still holds
    what was lost. `result.problems` says what is left of it.
    """
    # A session stays in the directory it was first stored in, also when its transcript moves.
    stored = sorted((home / "sessions").glob(f"*/{session.id}"))
    directory = stored[0] if stored else home / "sessions" / session.project / session.id
    if (home / "deleted" / session.id).exists():
        return Captured("deleted", directory)
    if is_left_out(session, settings):
        return Captured("skipped", directory)

    detail = directory / paths.DETAIL_NAME
    shown = partial(page.sources, detail)
    result = record.capture(session, directory, shown=shown)
    if result.status == "unchanged" and _ran_out(session, detail):
        result = record.capture(session, directory, force=True, shown=shown)
    if result.status == "written" and check or result.status == "unchanged" and (
            check or not page.is_current(detail, _sha256(directory))):
        result = record.repair(session, directory, result, shown)
    if result.status == "damaged" or not (directory / paths.RECORD_NAME).exists():
        return Captured(result.status, directory, result=result)
    digest = _sha256(directory)
    if page.is_current(detail, digest, every_byte=check):
        return Captured(result.status, directory, digest, result)
    derived = model.derive(record.load(directory / paths.RECORD_NAME))
    counted = facts.compute(derived)
    page.write(derived, counted, digest, detail)
    return Captured(result.status, directory, digest, result, derived, counted)


def _sha256(directory: Path) -> str:
    with open(directory / paths.RECORD_NAME, "rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _ran_out(session: Session, detail: Path) -> bool:
    """Whether the page shows an agent or workflow as running that has written nothing for too long since.

    Only a new capture time turns it into an interrupted one.
    """
    limit = session.last_write_ns / 1e9 + IDLE_SECONDS
    return page.shows_running(detail) and detail.stat().st_mtime < limit <= time.time()
