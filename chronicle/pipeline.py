"""One session from Claude Code's files to a stored record and its page."""
from __future__ import annotations

import time
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path

from . import facts, model, page, paths, projects, record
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
    """Whether the setting skip_projects keeps the session out of the record. Reads the transcript if it has to."""
    return projects.leaves_out(settings["skip_projects"], been_in(session), from_record=True)


def capture_session(session: Session, home: Path, settings: dict, check: bool = False) -> Captured:
    """Bring a session's record, then its page up to date; the caller holds the work lock and indexes last.

    Every step can be repeated: after a crash at any point the next call finishes the work.
    With `check` damage to what is stored is looked for in every byte, and repaired as far as anything still holds
    what was lost. `result.problems` says what is left of it.
    """
    # A session stays in the directory and the project it was first stored in, also when its transcript moves.
    directory = min((home / "sessions").glob(f"*/{session.id}"), key=paths.in_use_first,
                    default=home / "sessions" / session.project / session.id)
    if (home / "deleted" / session.id).exists():
        return Captured("deleted", directory)
    detail = directory / paths.DETAIL_NAME
    if is_left_out(session, settings):  # nothing new is recorded, but what was recorded before keeps its page
        digest, made = "", ()
        if (directory / paths.RECORD_NAME).exists():
            try:
                digest = record.sha256(directory)
                made = () if page.is_current(detail, digest, every_byte=check) else _make_page(directory, digest)
            except record.Damaged:
                if not page.is_whole(detail):
                    raise
                digest = ""  # the page still shows everything
        return Captured("skipped", directory, digest, None, *made)
    session = replace(session, project=directory.parent.name)

    shown = partial(page.sources, detail)
    result = record.capture(session, directory, shown=shown)
    if result.status == "unchanged" and ran_out(detail):
        result = record.capture(session, directory, force=True, shown=shown)
    if result.status == "written" and check or result.status == "unchanged" and (
            check or not page.is_current(detail, record.sha256(directory))):
        result = record.repair(session, directory, result, shown)
    if result.status == "damaged" or not (directory / paths.RECORD_NAME).exists():
        return Captured(result.status, directory, result=result)
    digest = record.sha256(directory)
    if page.is_current(detail, digest, every_byte=check):
        return Captured(result.status, directory, digest, result)
    return Captured(result.status, directory, digest, result, *_make_page(directory, digest))


def _make_page(directory: Path, digest: str) -> tuple[model.Session, dict]:
    derived = model.derive(record.load(directory / paths.RECORD_NAME))
    counted = facts.compute(derived)
    page.write(derived, counted, digest, directory / paths.DETAIL_NAME)
    return derived, counted


def ran_out(detail: Path) -> bool:
    """Whether the page shows an agent or workflow as running that has written nothing for too long since.

    Only a new capture time turns it into an interrupted one.
    """
    return 0 < page.running_until(detail) <= time.time()
