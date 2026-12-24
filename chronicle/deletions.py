"""Which sessions the user deleted, and whether that was after something had been read from them.

`deleted/<id>` marks a deleted session. When the session is recorded again the marker becomes `<id>.restored`, because
work that takes minutes, such as a summary, must not take the new session for the one that it had read before.
"""
from __future__ import annotations

import contextlib
import secrets
from collections.abc import Iterable

from . import paths

_UNDONE = ".restored"


def mark(session_id: str) -> None:
    paths.make_dir(paths.deleted_dir())
    paths.write_atomic(paths.deleted_marker(session_id), secrets.token_hex(8))  # no two deletions are alike


def undo(session_id: str) -> None:
    marker = paths.deleted_marker(session_id)
    with contextlib.suppress(FileNotFoundError):
        marker.replace(marker.with_name(marker.name + _UNDONE))
        paths.sync_dir(marker.parent)


def ids() -> set[str]:
    """The sessions that are deleted and were not restored."""
    return {marker.name for marker in paths.deleted_dir().glob("*") if paths.is_session_id(marker.name)}


def known() -> dict[str, str]:
    """All that was deleted or restored until now, for `any_since`. Look before reading anything."""
    found = {}
    for marker in paths.deleted_dir().glob("*"):
        with contextlib.suppress(FileNotFoundError):
            found[marker.name] = marker.read_text("utf-8", "replace")
    return found


def any_since(before: dict[str, str], session_ids: Iterable[str]) -> bool:
    """Whether one of these sessions was deleted, even if it was restored after that."""
    now = known()
    return any(one in before or one in now or before.get(one + _UNDONE) != now.get(one + _UNDONE) for one in session_ids)
