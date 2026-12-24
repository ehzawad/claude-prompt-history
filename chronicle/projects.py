"""What a person calls a project, and which project a person means. Every command and setting asks here.

Claude Code names a project after its folder, with a dash for everything but plain letters and digits, so
"my_api", "my api" and "家計" lose what tells them apart. What a person writes is therefore compared with the
folders themselves, which the transcripts name, and with Claude Code's name only as it stands.
"""
from __future__ import annotations

import contextlib
import os
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Iterator
from functools import reduce
from itertools import chain, islice
from pathlib import Path

from . import paths

NO, PART, WHOLE = range(3)

CUT = "…"  # stands in lists for the middle of a long name
_SAYS_SOMETHING = re.compile(rf"[^\W_]|[^\x00-\x7f{CUT}]")  # punctuation alone is a part of every name


def homes(project: str, folders: Iterable[str]) -> list[str]:
    """The folder that Claude Code named a project after, among those where a session was, in their order, and those around them.

    A long name fits several, because Claude Code keeps only its beginning. The likeliest is first: the last that is not
    inside one before, because Claude's own commands go deeper and come back, and the user moves a session anywhere with /cd.
    """
    fitting = (home for folder in folders if folder and (home := _named_so(project, folder)))
    if len(project) <= paths.PROJECT_LENGTH:
        return list(islice(fitting, 1))
    found = list(dict.fromkeys(fitting))
    likeliest = reduce(lambda one, other: one if one and _is_inside(other, one) else other, found, "")
    return sorted(found, key=lambda home: home != likeliest)


def _named_so(project: str, folder: str) -> str:
    return next((str(place) for place in (Path(folder), *Path(folder).parents)
                 if paths.project_of(str(place)) == project[:paths.PROJECT_LENGTH]), "")


def folder_of(project: str, folders: Iterable[str]) -> str:
    """The first of `homes`, "" if there is none."""
    return next(iter(homes(project, folders)), "")


def homes_or_first(project: str, folders: Iterable[str]) -> list[str]:
    """Where nothing among the folders is the project's own, the first of them stands in. Asks for no more of them than it needs."""
    folders = iter(folders)
    first = next(folders, "")
    return homes(project, chain([first], folders)) or [first]


def called(project: str, folders: Iterable[str]) -> str:
    """What a person calls the project: the last part of its folder, or the name that CLAUDE_CODE_PROJECT_DIR_NAME gave it.

    Where its folder is not among `folders`, the one that is there most often stands in.
    """
    known = [folder for folder, _ in Counter(filter(None, folders)).most_common()]
    folder = next(filter(None, (_named_so(project, folder) for folder in known)), "") or (known[0] if known and project.startswith("-") else "")
    return Path(folder).name or folder or project


def fits(text: str, project: str, folders: Iterable[str]) -> int:
    """How well a word fits a project: WHOLE as its name or the last part of its folder, PART as some of either, or NO."""
    folders, word = list(filter(None, folders)), _plain(text)
    says_something = _SAYS_SOMETHING.search(text)
    whole = re.compile(".*".join(map(re.escape, word.split(CUT) if says_something else [word])), re.S)
    if any(whole.fullmatch(_plain(name)) for name in (project, *(Path(folder).name for folder in folders))):
        return WHOLE
    return PART if says_something and any(word in _plain(place) for place in (project, *folders)) else NO


def places(projects: Iterable[str], folders: Iterable[str]) -> Iterator[str]:
    """Where a session has been: its folders, then those of its projects, as Claude Code names them, that none of these explains.

    A folder inside an earlier one is no other project unless Claude Code made it one: Claude's own commands go there and come back.
    One to which Claude Code may have given the project's long name counts too, so that nothing goes to Claude that may be left out.
    """
    names, seen = dict.fromkeys(projects), []
    for folder in folders:
        if folder not in seen and (not any(_is_inside(folder, place) for place in seen)
                                   or any(_named_so(name, folder) == folder for name in names)):
            seen.append(folder)
            yield folder
    yield from (name for name in names if not folder_of(name, seen))


def leaves_out(entries: Iterable[str], places: Iterable[str]) -> bool:
    """Whether an entry of the setting skip_projects means one of these places."""
    meant = [entry for entry in map(os.path.expanduser, entries) if _SAYS_SOMETHING.search(entry)]
    return bool(meant) and any(_means(entry, place) for place in places for entry in meant)  # places may take long to find


def _means(entry: str, place: str) -> bool:
    """A path means the folder with all that is in it, a word every folder with this word in its path."""
    if "/" not in entry:
        return fits(entry, paths.project_of(place), [place]) != NO
    if not entry.startswith("/"):
        return f"/{_plain(entry).strip('/')}/" in f"{_plain(place)}/"
    spellings = spelled(entry)
    if place.startswith("/"):
        return any(_is_inside(_plain(place), _plain(folder)) for folder in spellings)
    return place[:paths.PROJECT_LENGTH] in map(paths.project_of, spellings)


def spelled(folder: str) -> set[str]:
    """A folder as it was written and as it is behind links, which is how Claude Code notes it, both in composed letters."""
    folder = os.path.normpath(folder)
    spellings = {folder}
    with contextlib.suppress(ValueError):  # characters that no path can have
        spellings.add(os.path.realpath(folder))
    return {unicodedata.normalize("NFC", one) for one in spellings}


def _is_inside(folder: str, other: str) -> bool:
    return f"{folder}/".startswith(f"{other.rstrip('/')}/")


def _plain(text: str) -> str:
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", text).casefold())
