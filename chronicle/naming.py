"""What a user means by a number, an id, words of a title or the name of a project.

library.resolve knows only what 1.0 recorded. Here the sessions of 0.12 can be meant too.
"""
from __future__ import annotations

import json
import os
import re
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path

from . import db, legacy, library, paths
from .story import project_name

HERE = "."  # the project of the current folder


class AmbiguousProject(library.LibraryError):
    pass


def session(text: str) -> db.Stored | legacy.Old:
    """The session that `text` names. Raises library.NotFound or library.Ambiguous."""
    if session_id := numbered(text):
        return next((old for old in legacy.sessions() if old.id == session_id), None) or library.resolve(text)
    if re.fullmatch("[0-9]{1,3}", text):  # library.resolve would look for it in the titles
        raise library.NotFound(f"number {text} is not in the last list. `chronicle list` numbers the sessions")
    try:
        return library.resolve(text)
    except library.NotFound:
        old = legacy.find(text)
        if len(old) > 1:
            raise library.Ambiguous(text, old) from None
        if old:
            return old[0]
        if not library.index(db.list_sessions):
            raise library.NotFound("nothing is recorded yet. See `chronicle list`") from None
        raise library.NotFound(f"no recorded session fits {text!r}. `chronicle list` shows them, `chronicle search` finds words "
                               "in them") from None


def numbered(text: str) -> str | None:
    """The id of the session with this number in the last list."""
    listed = json.loads(library.index(db.get_meta, library._LISTED) or "[]")
    return listed[int(text) - 1] if re.fullmatch("[1-9][0-9]*", text) and int(text) <= len(listed) else None


def project(text: str, others: Iterable[str] = ()) -> str:
    """The project that `text` names: a folder, its last part, or any part of the name Claude Code gives the project.

    The answer is that name, as under `sessions/`. `others` are such names of projects that are not recorded yet.
    """
    folders = _folders()
    for name in others:
        folders[name]
    if not text:
        raise library.NotFound("no project has an empty name" + _known(folders))
    if text in folders:
        return text
    if text == HERE or "/" in text or text.startswith("~"):
        return _of_folder(Path(os.path.abspath(os.path.expanduser(text))), folders)
    word = text.casefold()
    called = {name: project_name(places, name).casefold() for name, places in folders.items()}
    for fits in ((name for name in folders if called[name] == word),
                 (name for name in folders if word in name.casefold() or word in called[name])):
        if found := sorted(fits):
            return _only(text, found, folders)
    raise library.NotFound(f"no project fits {text!r}" + _known(folders))


def _folders() -> dict[str, list[str]]:
    """The folders that the sessions of each project ran in, the projects used last first."""
    folders: dict[str, list[str]] = defaultdict(list)
    for stored in library.index(db.list_sessions):
        folders[stored.project].append(stored.cwd)
    for old in legacy.sessions():
        folders[old.project].append(old.directory)
    return folders


def _of_folder(folder: Path, folders: dict[str, list[str]]) -> str:
    """The project of a folder or, inside a project, of the nearest folder above."""
    for place in (folder, *folder.parents):
        if place == Path.home() and place != folder or place == Path("/"):
            break
        names = {str(place), os.path.realpath(place)}
        encoded = set(map(paths.project_of, names))
        if found := sorted(name for name, places in folders.items() if name[:paths.PROJECT_LENGTH] in encoded or names.intersection(places)):
            return _only(str(folder), found, folders)
    raise library.NotFound(f"no session of {folder} is recorded" + _known(folders))


def _only(text: str, found: list[str], folders: dict[str, list[str]]) -> str:
    if len(found) == 1:
        return found[0]
    longest = max(map(len, found))
    choices = "".join(f"\n  {name:{longest}}  {max(places, key=places.count, default='')}".rstrip()
                      for name, places in ((name, folders[name]) for name in found))
    raise AmbiguousProject(f"{text!r} fits {len(found)} projects. Give the whole name or the folder of one:{choices}")


def _known(folders: dict[str, list[str]], most: int = 12) -> str:
    if not folders:
        return ", because nothing is recorded yet. See `chronicle list`"
    names = list(dict.fromkeys(project_name(places, name) for name, places in folders.items()))
    return f". Recorded projects: {', '.join(names[:most])}" + (f" and {len(names) - most} more" if len(names) > most else "")
