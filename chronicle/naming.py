"""What a user means by a number, an id, words of a title or the name of a project.

library.resolve knows only what 1.0 recorded. Here the sessions of 0.12 can be meant too.
"""
from __future__ import annotations

import json
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from . import db, legacy, library, paths, projects, settings, sources, story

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
        found = [library.index(db.get_session, old.id) or old for old in legacy.find(text)]
        if len(found) > 1:
            raise library.Ambiguous(text, found) from None
        if found:
            return found[0]
        if not library.index(db.list_sessions):
            raise library.NotFound("nothing is recorded yet. See `chronicle list`") from None
        raise library.NotFound(f"no recorded session fits {text!r}. `chronicle list` shows them, `chronicle search` finds words "
                               "in them") from None


def numbered(text: str) -> str | None:
    """The id of the session with this number in the last list."""
    listed = json.loads(library.index(db.get_meta, library._LISTED) or "[]")
    return listed[int(text) - 1] if re.fullmatch("[1-9][0-9]*", text) and int(text) <= len(listed) else None


# --- Projects ---

@dataclass
class Project:
    """What is known of a project that Claude Code or Chronicle has sessions of."""
    name: str  # Claude Code's, as under `sessions/`
    folders: list[str] = field(default_factory=list)  # one for each session: the project's own where the session tells it
    recorded: bool = False
    waiting: int = 0  # sessions that are not recorded

    @property
    def called(self) -> str:
        return projects.called(self.name, self.folders)

    def left_out(self, entries: Iterable[str]) -> dict[str, bool]:
        """Whether skip_projects means it, for each of the folders that share its name, such as shop/web and shop-web."""
        ran_in: dict[str, list[str]] = {}
        for folder in self.folders or [""]:
            ran_in.setdefault(projects.folder_of(self.name, [folder]), []).append(folder)
        return {projects.called(self.name, [own, *folders]): projects.leaves_out(entries, projects.places([self.name], filter(None, folders)))
                for own, folders in ran_in.items()}


def every_project() -> dict[str, Project]:
    """All of them by their names, first those with the newest recorded sessions."""
    known: dict[str, Project] = {}

    def of(name: str, folder: str) -> Project:
        project = known.setdefault(name, Project(name))
        project.folders += [folder] if folder else []
        return project

    for stored in library.index(db.list_sessions):
        of(stored.project, stored.cwd).recorded = True
    for old in legacy.sessions():
        of(old.project, old.directory).recorded = True
    settled = library.index(db.states).keys() | set(library.removed())
    for session in sources.discover():
        if session.id not in settled:
            of(session.project, sources.folder(session)).waiting += 1
    return known


def project(text: str, to_record: bool = False) -> str:
    """The project that `text` names, by its folder, the last part of that, or any part of either; see projects.fits.

    The answer is Claude Code's name for it, as under `sessions/`. One of which nothing is recorded is an answer only
    `to_record`; otherwise the error says what to do.
    """
    known = every_project()
    recorded = [one for one in known.values() if one.recorded]
    if not text:
        raise library.NotFound("no project has an empty name" + _names(recorded))
    try:
        folder = Path(os.path.abspath(os.path.expanduser(text))) if text in (HERE, "..") or "/" in text or text.startswith("~") else None
    except FileNotFoundError:
        raise library.NotFound("the current folder was deleted, so nothing tells which project is meant. Name it, or go to another "
                               "folder") from None
    if text in known and not folder:
        found = [known[text]]
    elif folder:
        found = _of_folder(folder, known, text == HERE)
    else:
        how_well = {name: projects.fits(text, name, one.folders) for name, one in known.items()}
        best = max(how_well.values(), default=projects.NO)
        least = projects.WHOLE if text.startswith("-") else projects.PART  # `-a` may be a mistyped option
        found = [known[name] for name in sorted(known) if how_well[name] == best >= least]
    choice = found if to_record else [one for one in found if one.recorded]
    if len(choice) == 1:
        return choice[0].name
    if choice:
        raise _ambiguous(str(folder or text), choice)
    if found:
        raise library.NotFound(_why_not(found) + (_names(recorded) if recorded else ""))
    if re.match("-.", text):
        raise library.NotFound(f"unrecognized arguments: {text}. No option and no project has this name" + _names(recorded))
    raise library.NotFound((f"no session of {folder} is recorded" if folder else f"no project fits {text!r}") + _names(recorded))


def _of_folder(folder: Path, known: dict[str, Project], here: bool) -> list[Project]:
    """The projects of a folder or, inside a project, of the nearest folder above."""
    if here and (chosen := paths.chosen_project()) in known:
        return [known[chosen]]
    for place in (folder, *folder.parents):
        if place in (Path.home(), Path("/")) and place != folder:
            break
        spellings, every = projects.spelled(str(place)), [one for _, one in sorted(known.items())]
        if found := ([one for one in every if any(projects.is_named_after(spelling, one.name, one.folders) for spelling in spellings)]
                     or [one for one in every if spellings.intersection(one.folders)]):
            return found
    return []


def _ambiguous(text: str, found: list[Project]) -> AmbiguousProject:
    longest = max(len(one.name) for one in found)
    choices = "".join(f"\n  {one.name:{longest}}  {max(one.folders, key=one.folders.count, default='')}".rstrip() for one in found)
    return AmbiguousProject(f"{text!r} fits {len(found)} projects. Give the whole name or the folder of one:{choices}")


def _why_not(found: list[Project]) -> str:
    """Why nothing is recorded of these projects, and what to do."""
    skipped, names = settings.load()["skip_projects"], " or ".join(one.called for one in found)
    if all(all(one.left_out(skipped).values()) for one in found):
        return f"nothing of {names} is recorded, because the setting skip_projects leaves it out"
    count = story.many(sum(one.waiting for one in found), "session")
    return f"no session of {names} is recorded yet. Claude Code has {count} there: `chronicle process --no-summaries` records what is new"


def _names(recorded: list[Project], most: int = 12) -> str:
    if not recorded:
        return ", because nothing is recorded yet. See `chronicle list`"
    names = list(dict.fromkeys(one.called for one in recorded))
    return f". Recorded projects: {', '.join(names[:most])}" + (f" and {len(names) - most} more" if len(names) > most else "")
