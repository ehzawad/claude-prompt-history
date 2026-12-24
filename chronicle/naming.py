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

from . import db, facts, legacy, library, paths, pipeline, projects, settings, sources, story

HERE = "."  # the project of the current folder


class AmbiguousProject(library.LibraryError):
    pass


def session(text: str) -> db.Stored | legacy.Old:
    """The session that `text` names. Raises library.NotFound or library.Ambiguous."""
    if re.fullmatch("[0-9]{1,3}", text) or numbered(text):
        return listed(text)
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
    homes: dict[str, bool] = field(default_factory=dict)  # that a long name fits and every session was in, and whether all ended there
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
            folders = list(folders)
            ended = projects.homes(name, folders)
            homes = {home: home in ended for folder in dict.fromkeys(folders) for home in projects.homes(name, [folder])}
            project.homes = {home: project.homes[home] and homes[home] for home in project.homes if home in homes} or project.homes | homes
        project.folders += filter(None, projects.homes_or_first(name, folders)[:1])
        return project

    for stored in library.index(db.list_sessions):
        of(stored.project, facts.way(stored.facts, stored.project)).recorded = True
    for old in legacy.sessions():
        of(old.project, [old.directory]).recorded = True
    settled = library.index(db.states).keys() | set(library.removed())
    for session in sources.discover():
        if session.id not in settled:
            of(session.project, sources.folders(session)).waiting.append(session)
    _tell_apart([one for one in known.values() if one.homes])
    return known


def _tell_apart(long: list[Project]) -> None:
    """Give each project with a long name the likeliest folder of those that are not certainly another's.

    Certain is the only one that all its sessions were in, then the only one that all ended in.
    """
    def possible(one: Project, at_the_end: bool) -> list[str]:
        return [home for home, ended in one.homes.items() if ended or not at_the_end]

    for at_the_end in (False, True):
        before = None
        while before != (certain := {homes[0] for one in long if len(homes := possible(one, at_the_end)) == 1}):
            before = certain
            for one in long:
                if len(possible(one, at_the_end)) != 1:
                    one.homes = {home: ended for home, ended in one.homes.items() if home not in certain} or one.homes
    for one in long:
        one.folders = [min(one.homes, key=lambda home: (not one.homes[home], len(home)))]  # Claude's own commands go deeper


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
        how_well = {name: max((projects.fits(text, name, one.folders), True), (projects.fits(text, name, one.homes), False))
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
    """The projects of a folder or, inside a project, of the nearest folder above."""
    if here and (chosen := paths.chosen_project()) in known:
        return [known[chosen]]
    for place in (folder, *folder.parents):
        if place in (Path.home(), Path("/")) and place != folder:
            break
        spellings, every = projects.spelled(str(place)), [one for _, one in sorted(known.items())]
        if found := ([one for one in every if one.name in map(paths.project_of, spellings) or one.homes and one.folders[0] in spellings]
                     or [one for one in every if spellings.intersection([*one.folders, *one.homes])]):
            return found
    return []


def _ambiguous(text: str, found: list[Project]) -> AmbiguousProject:
    longest = max(len(one.name) for one in found)
    choices = "".join(f"\n  {one.name:{longest}}  {max(one.folders, key=one.folders.count, default='')}".rstrip() for one in found)
    return AmbiguousProject(f"{text!r} fits {len(found)} projects. Give the whole name or the folder of one:{choices}")


def _why_not(found: list[Project]) -> str:
    """Why nothing is recorded of these projects, and what to do."""
    config, names = settings.load(), " or ".join(one.called for one in found)
    waiting = [session for one in found for session in one.waiting]
    if all(pipeline.is_left_out(session, config) for session in waiting):
        return f"nothing of {names} is recorded, because the setting skip_projects leaves it out"
    count = story.many(len(waiting), "session")
    return f"no session of {names} is recorded yet. Claude Code has {count} there: `chronicle process --no-summaries` records what is new"


def _names(recorded: list[Project], most: int = 12) -> str:
    if not recorded:
        return ", because nothing is recorded yet. See `chronicle list`"
    names = list(dict.fromkeys(one.called for one in recorded))
    return f". Recorded projects: {', '.join(names[:most])}" + (f" and {len(names) - most} more" if len(names) > most else "")
