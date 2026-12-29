"""What a user means by a number, an id, words of a title or the name of a project.

library.resolve knows ids. Here a number of the last list or a project can be meant too.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
from collections.abc import Iterable
from dataclasses import dataclass, field
from itertools import chain, takewhile
from pathlib import Path

from . import db, library, paths, pipeline, projects, settings, sources
from .wording import many

HERE = "."  # the project of the current folder
_ID = re.compile("[0-9a-f-]{4,36}")  # the start of one, or a whole one


class AmbiguousProject(library.LibraryError):
    pass


class NotRecorded(library.NotFound):
    """The project is known, but nothing of it is recorded."""


def session(text: str) -> db.Stored:
    """The session that `text` names: a number, the start of an id or words of a title, in this order. Raises library.NotFound or
    library.Ambiguous."""
    if re.fullmatch("-?[0-9]{1,3}", text) or numbered(text):
        return listed(text)
    if why := _why_not_recorded(text):
        raise library.NotFound(why)
    try:
        return library.resolve(text)
    except library.NotFound:
        if not library.index(db.list_sessions):
            raise library.NotFound("nothing is recorded yet. See `chronicle list`") from None
        raise library.NotFound(f"no recorded session fits {text!r}. `chronicle list` shows them, `chronicle search` finds words "
                               "in them") from None


def session_or_project(text: str) -> db.Stored | str:
    """What `text` names for a command that takes both: a session by a number of the last list, the start of an id or its folder below
    `sessions/`, a project by its whole name or its folder, or a session by words of its title, in this order.
    """
    folder = _folder(text) if _is_folder(text) else None
    if folder and len(kept_in := _below_sessions(folder)) > 1:
        if paths.is_session_id(kept_in[1]):
            return session(kept_in[1])
        raise library.NotFound(f"{folder} is not the folder of a session")
    if numbered(text) or library.index(db.sessions_by_id, text.strip()) or _why_not_recorded(text):
        return session(text)
    try:
        return _meant(text, every_project(), to_record=False, whole=True)
    except NotRecorded:
        raise
    except library.NotFound as error:
        if folder and folder.is_dir():
            raise  # that is no title
        no_project = error
    try:
        return session(text)
    except library.NotFound as error:
        if re.fullmatch("-?[0-9]{1,3}", text):
            raise
        raise library.NotFound(f"no recorded session has a title with {text!r}, and {no_project}") from error


def of_project(project: str, text: str) -> tuple[str, list[db.Stored]]:
    """The recorded sessions that `text` named as this project, and what they are called together. Raises NotRecorded.

    Those are not meant that `text` does not name: of a folder below `sessions/` the ones in another folder, and where Claude Code has one
    name for several folders, such as my-api and my_api, the ones of the others.
    """
    every, stored = library.index(db.list_sessions, project), library.directories()
    if _is_folder(text) and (kept_in := _below_sessions(_folder(text))):
        return kept_in[0], [one for one in every if one.id in stored and stored[one.id].parent.name == kept_in[0]]
    homes = {one.id: projects.folder_of(project, one.facts["directories"]) or ("" if project.startswith("-") else one.cwd) for one in every}
    known = set(homes.values()) - {""}
    if _is_folder(text):
        around = {spelling for place in (_folder(text), *_folder(text).parents) for spelling in projects.spelled(str(place))}
        named = known & around
    else:
        named = {home for home in known if projects.fits(text, Path(home).name, ()) == projects.WHOLE}
    if len(known) > 1 and named:
        home = max(named, key=len)
        return Path(home).name, [one for one in every if homes[one.id] == home]
    names = {stored[one.id].parent.name for one in every if one.id in stored}
    if known and not named and (_is_folder(text) or projects.fits(text, project, names) != projects.WHOLE):
        raise NotRecorded(f"no session of {text} is recorded, only of {', '.join(sorted(known))}")
    return library.folder(project), every


def session_to_record(text: str, found: list[sources.Session]) -> db.Stored | sources.Session:
    """Like `session`, but an id can also be that of one of those `found` that is not recorded yet and will be now."""
    start, settled = text.strip().lower(), library.index(db.states).keys() | set(library.removed())
    waiting = [one for one in found if _ID.fullmatch(start) and one.id.startswith(start) and one.id not in settled]
    if waiting and not numbered(text):
        fitting = [one.id for one in (*waiting, *library.index(db.sessions_by_id, start))]
        if len(fitting) > 1:
            raise library.NotFound(f"{text!r} fits {len(fitting)} sessions. Give the whole id of one:" + "".join(f"\n  {one}" for one in fitting))
        if not pipeline.is_left_out(waiting[0], settings.load()):
            return waiting[0]
    try:
        return session(text)
    except library.NotFound as error:
        if _ID.fullmatch(start) or start.isdigit():
            raise
        raise library.NotFound(f"{error}. A session that is not recorded yet has only its id: `chronicle process --dry-run` shows it") from None


def _why_not_recorded(start: str) -> str:
    """Why nothing is recorded of the session whose id starts so, and what to do. "" if no such session is known, or a recorded one."""
    if not _ID.fullmatch(start := start.strip().lower()) or library.index(db.sessions_by_id, start):
        return ""
    if deleted := next((one for one in library.removed() if one.startswith(start)), None):
        return f"session {deleted[:8]} was deleted. `chronicle restore {deleted[:8]}` records it again"
    session = next((one for one in sources.discover() if one.id.startswith(start)), None)
    if session is None:
        return ""
    if pipeline.is_left_out(session, settings.load()):
        return f"session {session.id[:8]} is not recorded, because the setting skip_projects leaves it out"
    return f"session {session.id[:8]} is not recorded yet. `chronicle process --session {session.id[:8]} --no-summaries` records it"


def listed(number: str) -> db.Stored:
    """The session with this number in the last list. Raises library.NotFound."""
    if not numbered(number):
        raise library.NotFound(f"number {number} is not in the last list. `chronicle list` numbers the sessions")
    return library.resolve(number)


def numbered(text: str) -> str | None:
    """The id of the session with this number in the last list."""
    ids = json.loads(library.index(db.get_meta, library._LISTED) or "[]")
    return ids[int(text) - 1] if re.fullmatch("[1-9][0-9]*", text) and int(text) <= len(ids) else None


# --- Projects ---

@dataclass
class Project:
    """What is known of a project that Claude Code or Chronicle has sessions of."""
    name: str  # Claude Code's
    folders: list[str] = field(default_factory=list)  # for each session the project's own, or else the first that it ran in
    ways: list[list[str]] = field(default_factory=list)  # of a long name, for each session: all that it ran in and that the name may mean
    homes: list[str] = field(default_factory=list)  # of a long name: its own folder or, where its hash is unknown, each that may be it
    kept_in: set[str] = field(default_factory=set)  # the names of its folders below `sessions/`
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


def every_project(found: Iterable[sources.Session] | None = None) -> dict[str, Project]:
    """All of them by their names, first those with the newest recorded sessions. `found` are the sessions that can be recorded, if
    they were looked up before."""
    known: dict[str, Project] = {}

    def of(name: str, folders: Iterable[str]) -> Project:
        project = known.setdefault(name, Project(name))
        if len(name) > paths.PROJECT_LENGTH:
            folders = list(dict.fromkeys(folders))
            project.ways.append([folder for folder in folders if projects.homes(name, [folder])])
        project.folders += filter(None, [projects.folder_or_first(name, folders)])
        return project

    stored_in = library.directories()
    for stored in library.index(db.list_sessions):
        one = of(stored.project, stored.facts["directories"])
        one.recorded = True
        one.kept_in |= {stored_in[stored.id].parent.name} if stored.id in stored_in else set()
    settled = library.index(db.states).keys() | set(library.removed())
    for session in library.discover() if found is None else found:
        if session.id not in settled:
            of(session.project, sources.folders(session)).waiting.append(session)
    for one in known.values():
        fitting = projects.homes(one.name, chain(*one.ways))
        one.homes = [home for home in fitting if all(home in way for way in one.ways)] or fitting
    return known


def typed(project: str) -> str:
    """What a person can type for a project: the last part of its folder or, where that means another one too, all of it."""
    known = every_project()
    one = known.get(project) or Project(project)
    for text in (one.called, *one.homes, *one.folders):
        with contextlib.suppress(library.NotFound, AmbiguousProject):
            # What is printed has one space for several, and commands stand in backquotes.
            if text == " ".join(text.split()) and "`" not in text and not text.startswith("-") and _meant(text, known, to_record=True) == project:
                return text
    return project


def option(project: str | None) -> str:
    """The option that keeps a command to this project, with a space in front; "" for all of them."""
    if not project:
        return ""
    name = typed(project)
    return f" --project{'=' if name.startswith('-') else ' '}{shlex.quote(name)}"


def project(text: str, found: Iterable[sources.Session] | None = None) -> str:
    """The project that `text` names, by its folder, the last part of that, or any part of either; see projects.fits.

    The answer is Claude Code's name for it. One of which nothing is recorded is an answer only
    to a command that records, which gives the sessions that it `found`; otherwise the error says what to do.
    """
    return _meant(text, every_project(found), to_record=found is not None)


def _is_folder(text: str) -> bool:
    return text in (HERE, "..") or "/" in text or text.startswith("~")


def _folder(text: str) -> Path:
    return paths.to_stay(paths.absolute(os.path.expanduser(text)))


def _below_sessions(folder: Path) -> tuple[str, ...]:
    """The way from `sessions/` to this folder, () if it is elsewhere. The home may stand behind a link."""
    for top in (paths.sessions_dir(), paths.sessions_dir().resolve()):
        if top in folder.parents:
            return folder.relative_to(top).parts
    return ()


def _fitting(text: str, known: dict[str, Project], whole: bool = False) -> list[Project]:
    """The projects that `text` may mean. `whole` is for a name that must not be only a part of the project's, and a folder that must
    not be one inside it."""
    if _is_folder(text):
        folder = _folder(text)
        if kept_in := _below_sessions(folder):  # that `chronicle process` tells of; Claude Code can have been used there, too
            itself = _of_folder(folder, known, here=False, alone=True)
            return [one for one in known.values() if kept_in[0] in one.kept_in or one in itself]
        return _of_folder(folder, known, text == HERE, alone=whole and text != HERE)
    if text in known:
        return [known[text]]
    how_well = {name: max((projects.fits(text, name, chain(one.homes or one.folders, one.kept_in)), True),
                          (projects.fits(text, name, chain(*one.ways)), False)) for name, one in known.items()}
    best = max(how_well.values(), default=(projects.NO, True))
    least = projects.WHOLE if whole or text.startswith("-") else projects.PART  # `-a` may be a mistyped option
    return [known[name] for name in sorted(known) if how_well[name] == best and best[0] >= least]


def _meant(text: str, known: dict[str, Project], to_record: bool, whole: bool = False) -> str:
    names = _names([one for one in known.values() if to_record or one.recorded], to_record)
    if not text:
        raise library.NotFound("no project has an empty name" + names)
    folder = _folder(text) if _is_folder(text) else None
    fitting = _fitting(text, known, whole)
    choice = not to_record and [one for one in fitting if one.recorded] or fitting
    if len(choice) > 1:
        raise _ambiguous(str(folder or text), choice, known)
    if choice and (to_record or choice[0].recorded):
        return choice[0].name
    if choice:
        raise NotRecorded(_why_not(choice[0]) + (names if any(one.recorded for one in known.values()) else ""))
    if re.match("-.", text):
        raise library.NotFound(f"unrecognized arguments: {text}. No option and no project has this name" + names)
    if folder:
        raise library.NotFound((f"there is no session of {folder} to record" if to_record else f"no session of {folder} is recorded") + names)
    raise library.NotFound(f"no project fits {text!r}" + names)


def _of_folder(folder: Path, known: dict[str, Project], here: bool, alone: bool = False) -> list[Project]:
    """The projects of a folder or, inside a project and unless it is meant `alone`, of the nearest folder above.

    If there is none, those whose sessions were in one of these folders for a time.
    """
    if here and (chosen := paths.chosen_project()) in known:
        return [known[chosen]]
    every = [one for _, one in sorted(known.items())]
    above = takewhile(lambda place: place not in (Path.home(), Path("/")), folder.parents)
    around = [projects.spelled(str(place)) for place in (folder, *(() if alone else above))]
    for spellings in around:
        names = set(map(paths.project_of, spellings))
        if found := ([one for one in every if one.name in names or spellings.intersection(one.homes)]
                     or [one for one in every if spellings.intersection(one.homes or one.folders)]):
            return found
    return next(filter(None, ([one for one in every if spellings.intersection(chain(*one.ways))] for spellings in around)), [])


def _ambiguous(text: str, found: list[Project], known: dict[str, Project]) -> AmbiguousProject:
    """Lists what can be typed instead: their folders, or Claude Code's names where a folder does not tell which one is meant."""
    folders = [max(one.folders, key=one.folders.count, default="") for one in found]
    longest = max(len(one.name) for one in found)
    is_clear = all(folder and _fitting(folder, known) == [one] for one, folder in zip(found, folders))
    choices = map(shlex.quote, folders) if is_clear else [f"{one.name:{longest}}  {folder}".rstrip() for one, folder in zip(found, folders)]
    return AmbiguousProject("\n  ".join((
        f"{text!r} fits {len(found)} projects. Give the {'folder' if is_clear else 'whole name'} of one:", *choices)))


def _why_not(one: Project) -> str:
    """Why nothing is recorded of this project, and what to do."""
    config, there = settings.load(), len(one.waiting)
    wanted = sum(not pipeline.is_left_out(session, config) for session in one.waiting)
    if not wanted:
        return f"nothing of {one.called} is recorded, because the setting skip_projects leaves it out"
    return (f"no session of {one.called} is recorded yet. Claude Code has {many(there, 'session')} there: `chronicle process "
            f"{option(one.name).lstrip()} --no-summaries` records {f'{wanted:,} of them' if wanted < there else 'it' if there == 1 else 'them'}")


def _names(known: list[Project], to_record: bool, most: int = 12) -> str:
    """The end of an error: the projects that the user can name."""
    if not known:
        if to_record and library.removed():
            return ". `chronicle restore` lists the deleted sessions"
        return (f", because Claude Code has none in {paths.claude_root() / 'projects'}" if to_record else
                ", because nothing is recorded yet. See `chronicle list`")
    names = list(dict.fromkeys(one.called for one in known))
    return (f". {'Projects' if to_record else 'Recorded projects'}: {', '.join(names[:most])}"
            + (f" and {len(names) - most} more" if len(names) > most else ""))
