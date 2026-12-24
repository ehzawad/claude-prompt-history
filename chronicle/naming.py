"""What a user means by a number, an id, words of a title or the name of a project.

library.resolve knows only what 1.0 recorded. Here the sessions of 0.12 can be meant too.
"""
from __future__ import annotations

import json
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from itertools import chain, takewhile
from pathlib import Path

from . import db, legacy, library, paths, pipeline, projects, settings, sources
from .wording import many

HERE = "."  # the project of the current folder


class AmbiguousProject(library.LibraryError):
    pass


def session(text: str) -> db.Stored | legacy.Old:
    """The session that `text` names. Raises library.NotFound or library.Ambiguous."""
    if re.fullmatch("-?[0-9]{1,3}", text) or numbered(text):
        return listed(text)
    try:
        return library.resolve(text)
    except library.NotFound:
        found = [library.index(db.get_session, old.id) or old for old in legacy.find(text)]
        if len(found) > 1:
            raise library.Ambiguous(text, found) from None
        if found:
            return found[0]
        if why := _why_not_recorded(text):
            raise library.NotFound(why) from None
        if not library.index(db.list_sessions):
            raise library.NotFound("nothing is recorded yet. See `chronicle list`") from None
        raise library.NotFound(f"no recorded session fits {text!r}. `chronicle list` shows them, `chronicle search` finds words "
                               "in them") from None


def session_to_record(text: str, found: list[sources.Session]) -> db.Stored | sources.Session:
    """Like `session`, but where that finds nothing that 1.0 recorded, the one of Claude Code's that will be recorded now."""
    try:
        named = session(text)
        if isinstance(named, db.Stored):
            return named
        start, unknown = named.id, library.NotFound(_why_not_recorded(named.id) or f"session {named.id[:8]} is known from Chronicle "
                                                    "0.12 only, and Claude Code no longer has it")
    except library.NotFound as error:
        start, unknown = text.strip().lower(), error
    config, removed = settings.load(), library.removed()
    waiting = [one for one in found if len(start) >= 4 and one.id.startswith(start) and one.id not in removed]
    if len(waiting) != 1 or pipeline.is_left_out(waiting[0], config):
        raise unknown
    return waiting[0]


def _why_not_recorded(start: str) -> str:
    """Why nothing is recorded of the session whose id starts so, and what to do. "" if no such session is known."""
    if not re.fullmatch("[0-9a-f-]{4,36}", start := start.strip().lower()):
        return ""
    if deleted := next((one for one in library.removed() if one.startswith(start)), None):
        return f"session {deleted[:8]} was deleted. `chronicle restore {deleted[:8]}` records it again"
    session = next((one for one in sources.discover() if one.id.startswith(start)), None)
    if session is None:
        return ""
    if pipeline.is_left_out(session, settings.load()):
        return f"session {session.id[:8]} is not recorded, because the setting skip_projects leaves it out"
    return f"session {session.id[:8]} is not recorded yet. `chronicle process --no-summaries` records what is new"


def listed(number: str) -> db.Stored | legacy.Old:
    """The session with this number in the last list. Raises library.NotFound."""
    if not (session_id := numbered(number)):
        raise library.NotFound(f"number {number} is not in the last list. `chronicle list` numbers the sessions")
    return next((old for old in legacy.sessions() if old.id == session_id), None) or library.resolve(number)


def numbered(text: str) -> str | None:
    """The id of the session with this number in the last list."""
    ids = json.loads(library.index(db.get_meta, library._LISTED) or "[]")
    return ids[int(text) - 1] if re.fullmatch("[1-9][0-9]*", text) and int(text) <= len(ids) else None


# --- Projects ---

@dataclass
class Project:
    """What is known of a project that Claude Code or Chronicle has sessions of."""
    name: str  # Claude Code's, as under `sessions/`
    folders: list[str] = field(default_factory=list)  # for each session the project's own, or else the first that it ran in
    ways: list[list[str]] = field(default_factory=list)  # of a long name, for each session: all that it ran in and that the name may mean
    homes: list[str] = field(default_factory=list)  # of a long name: its own folder or, where its hash is unknown, each that may be it
    recorded: bool = False
    waiting: list[sources.Session] = field(default_factory=list)  # that are not recorded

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

    def of(name: str, folders: Iterable[str]) -> Project:
        project = known.setdefault(name, Project(name))
        if len(name) > paths.PROJECT_LENGTH:
            folders = list(dict.fromkeys(folders))
            project.ways.append([folder for folder in folders if projects.homes(name, [folder])])
        project.folders += filter(None, [projects.folder_or_first(name, folders)])
        return project

    for stored in library.index(db.list_sessions):
        of(stored.project, stored.facts["directories"]).recorded = True
    for old in legacy.sessions():
        of(old.project, [old.directory]).recorded = True
    settled = library.index(db.states).keys() | set(library.removed())
    for session in sources.discover():
        if session.id not in settled:
            of(session.project, sources.folders(session)).waiting.append(session)
    for one in known.values():
        fitting = projects.homes(one.name, chain(*one.ways))
        one.homes = [home for home in fitting if all(home in way for way in one.ways)] or fitting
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
    is_folder = text in (HERE, "..") or "/" in text or text.startswith("~")
    folder = Path(os.path.normpath(paths.absolute(os.path.expanduser(text)))) if is_folder else None
    if text in known and not folder:
        found = [known[text]]
    elif folder:
        found = _of_folder(folder, known, text == HERE)
    else:
        how_well = {name: max((projects.fits(text, name, one.homes or one.folders), True), (projects.fits(text, name, chain(*one.ways)), False))
                    for name, one in known.items()}
        best = max(how_well.values(), default=(projects.NO, True))
        least = projects.WHOLE if text.startswith("-") else projects.PART  # `-a` may be a mistyped option
        found = [known[name] for name in sorted(known) if how_well[name] == best and best[0] >= least]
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
    """The projects of a folder or, inside a project, of the nearest folder above.

    If there is none, those whose sessions were in one of these folders for a time.
    """
    if here and (chosen := paths.chosen_project()) in known:
        return [known[chosen]]
    every = [one for _, one in sorted(known.items())]
    above = takewhile(lambda place: place not in (Path.home(), Path("/")), folder.parents)
    around = [projects.spelled(str(place)) for place in (folder, *above)]
    for spellings in around:
        names = set(map(paths.project_of, spellings))
        if found := ([one for one in every if one.name in names or spellings.intersection(one.homes)]
                     or [one for one in every if spellings.intersection(one.homes or one.folders)]):
            return found
    return next(filter(None, ([one for one in every if spellings.intersection(chain(*one.ways))] for spellings in around)), [])


def _ambiguous(text: str, found: list[Project]) -> AmbiguousProject:
    folders = [max(one.folders, key=one.folders.count, default="") for one in found]
    longest = max(len(one.name) for one in found)
    choices = "".join(f"\n  {one.name:{longest}}  {folder}".rstrip() for one, folder in zip(found, folders))
    how = "the whole name or the folder" if len(set(folders)) == len(found) else "the whole name"
    return AmbiguousProject(f"{text!r} fits {len(found)} projects. Give {how} of one:{choices}")


def _why_not(found: list[Project]) -> str:
    """Why nothing is recorded of these projects, and what to do."""
    config, names = settings.load(), " or ".join(one.called for one in found)
    waiting = [session for one in found for session in one.waiting]
    if all(pipeline.is_left_out(session, config) for session in waiting):
        return f"nothing of {names} is recorded, because the setting skip_projects leaves it out"
    count = many(len(waiting), "session")
    return f"no session of {names} is recorded yet. Claude Code has {count} there: `chronicle process --no-summaries` records what is new"


def _names(recorded: list[Project], most: int = 12) -> str:
    if not recorded:
        return ", because nothing is recorded yet. See `chronicle list`"
    names = list(dict.fromkeys(one.called for one in recorded))
    return f". Recorded projects: {', '.join(names[:most])}" + (f" and {len(names) - most} more" if len(names) > most else "")
