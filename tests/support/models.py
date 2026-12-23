"""Capture an invented session, derive its model and look things up in it."""
from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from chronicle import model, paths, record, sources
from tests.support.sessions import Home


def derive(home: Home, out: Path) -> model.Session:
    """The model of the only session, after another capture. Holds for every session: no row is unaccounted for."""
    found, = sources.discover(home.root, home.tasks)
    record.capture(found, out)
    loaded = record.load(out / paths.RECORD_NAME)
    session = model.derive(loaded)
    assert sum(session.rows.values()) == len(loaded.events)
    ids = [node["id"] for node in session.nodes] + [call["id"] for call in calls(session)]
    assert len(ids) == len(set(ids))
    return session


def of(session: model.Session, what: str, thread: str = "main", /, **wanted: object) -> list[dict]:
    """The turns, steps or notices of a thread whose fields have these values."""
    return [node for part in session.threads if part.id == thread for node in part.nodes
            if node["t"] == what and all(node[name] == value for name, value in wanted.items())]


def calls(session: model.Session, thread: str = "") -> Iterator[dict]:
    for node in session.nodes:
        if node["t"] == "step" and thread in ("", node["thread"]):
            yield from model.every_call(node)


def named(session: model.Session, name: str | None) -> dict:
    """The node or call with this id."""
    return next(item for item in (*session.nodes, *calls(session), *session.shapes) if item["id"] == name)


def said(item: dict | list) -> str:
    """The text of a node, of a call's result or of a body."""
    if isinstance(item, dict):
        parts = item.get("body") or item.get("blocks") or (item.get("result") or {}).get("body") or ()
    else:
        parts = item
    return "\n".join(part["text"] for part in parts if "text" in part)
