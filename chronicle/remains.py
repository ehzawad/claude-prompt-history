"""What would go with a stored session: whether there is anything in it, and what nothing but Chronicle holds."""
from __future__ import annotations

import re
import time

from . import db, legacy, library, model, paths, record, sources
from .bodies import string
from .speaker import as_typed

# Notices that stand also in a session in which nobody asked for anything, beside those of hooks.
_BY_ITSELF = ("meta", "command output", "local_command")


def why_not_empty(session_id: str) -> str:
    """What speaks against "nothing was ever asked or done in this session", or "".

    That is judged by all that its record ever held and by its files as they are now, and not by the index, which may be
    behind both. Whoever deletes it for that holds the work lock meanwhile.
    """
    stored = library.index(db.get_session, session_id)
    if not stored:
        return ""
    now = next(iter(sources.discover(only=session_id)), None)
    if now and library.is_changed(now, library.index(db.states, session_id).get(session_id)):
        return "its files changed after it was recorded; `chronicle process --no-summaries` records them"
    if now and now.last_write_ns / 1e9 > time.time() - library.ACTIVE_SECONDS:
        return "it was in use in the last hour and may go on"
    directory = paths.session_dir(session_id, stored.project)
    try:
        held = record.load(directory / paths.RECORD_NAME)
        nodes = [*model.derive(held).nodes, *(node for _, node in library.in_earlier_pages(directory, set()))]
    except (record.Damaged, OSError):
        return "its record cannot be read"
    if any(map(_says_something, nodes)) or any(_was_typed_last(event.row) for event in held.events):
        return "something was said or done in it"
    if session_id in legacy.by_id():
        return "Chronicle 0.12 wrote a summary of it, which would no longer be shown"
    return "you wrote something below its summary" if notes(stored) else ""


def _says_something(node: dict) -> bool:
    if node["t"] == "notice":
        return node["kind"] not in _BY_ITSELF and not node["kind"].startswith("hook_")
    if node.get("origin") != "command":
        return True
    typed = as_typed("\n".join(string(part.get("text")) for part in node["body"])) or ""
    return re.fullmatch(r"/\S+", typed) is None  # /exit alone asks for nothing, "! make" or "/fix the gate" does


def _was_typed_last(row: dict | str) -> bool:
    """Whether this is Claude Code's note of the last prompt, which may be all that is left of it."""
    last = string(row.get("lastPrompt")).strip() if isinstance(row, dict) and row.get("type") == "last-prompt" else ""
    return bool(last) and not last.startswith("/")


def notes(session: db.Stored) -> str:
    """What the user wrote below the summary."""
    return paths.page_and_notes(paths.session_dir(session.id, session.project) / paths.SUMMARY_NAME)[1].strip()


def only_here(session: db.Stored) -> str:
    """How much of a stored session Claude Code has no longer, so that `restore` cannot bring it back: "all", "some" or ""."""
    directory = paths.session_dir(session.id, session.project)
    now = next(iter(sources.discover(only=session.id)), None)
    if not now:
        return "all"
    beside = sources.with_stash(now, directory) != now or record.earlier_pages(directory)
    return "some" if beside or record.holds_more(now, directory) else ""
