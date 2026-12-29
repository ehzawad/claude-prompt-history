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
from itertools import chain, count
from pathlib import Path

from . import paths

NO, PART, WHOLE = range(3)

CUT = "…"  # stands in lists for the middle of a long name
_SAYS_SOMETHING = re.compile(rf"[^\W_]|[^\x00-\x7f{CUT}]")  # punctuation alone is a part of every name


def homes(project: str, folders: Iterable[str]) -> list[str]:
    """The folder that Claude Code named a project after, among those where a session was and those around them.

    A long name ends with a hash. Where it is none that we know, nothing tells which of the folders that the rest of the
    name fits is the one: then all of them.
    """
    alike: dict[str, None] = {}
    for folder in filter(None, folders):
        names = {str(place): paths.project_of(str(place)) for place in (Path(folder), *Path(folder).parents)}
        if own := next((place for place, name in names.items() if name == project), ""):
            return [own]
        cut = paths.PROJECT_LENGTH + 1
        alike |= dict.fromkeys([place for place, name in names.items() if name[:cut] == project[:cut]][:1])
    return list(alike)


def folder_of(project: str, folders: Iterable[str]) -> str:
    """The first of `homes`, "" if there is none."""
    return next(iter(homes(project, folders)), "")


def folder_or_first(project: str, folders: Iterable[str]) -> str:
    """Where nothing among the folders is the project's own, the first of them stands in. Asks for no more of them than it needs."""
    folders = iter(folders)
    first = next(folders, "")
    return folder_of(project, chain([first], folders)) or first


def called(project: str, folders: Iterable[str]) -> str:
    """What a person calls the project: the last part of its folder, or the name that CLAUDE_CODE_PROJECT_DIR_NAME gave it.

    Where its folder is not among `folders`, the one that is there most often stands in.
    """
    folder = _best_folder(project, folders)
    return Path(folder).name or folder or project


def _best_folder(project: str, folders: Iterable[str]) -> str:
    known = [folder for folder, _ in Counter(filter(None, folders)).most_common()]
    return folder_of(project, known) or (known[0] if known and project.startswith("-") else "")


_NO_NAME = re.compile("[/\x00-\x1f\x7f-\x9f\u2028-\u202e\u2066-\u2069]+")  # what no name of a file has, or a terminal does not print
_NAME_BYTES = 200  # a file system takes 255


def file_name(text: str) -> str:
    """The text as the name of a file that is easy to type: it is not hidden, looks like no option, and may be "" in the end."""
    name = _NO_NAME.sub("-", unicodedata.normalize("NFC", text)).encode("utf-8", "replace")[:_NAME_BYTES].decode("utf-8", "ignore")
    return name.lstrip(".- ").rstrip(". ")


def name_for_folder(project: str, folders: Iterable[str], taken: Iterable[str]) -> str:
    """What Chronicle calls the folder that it makes for a project: what a person calls the project or, if one of the `taken`
    names looks like that, with the folder above in front. A file system may not tell capital letters from small ones.
    Claude Code's name stands in where nothing tells the project's folder.
    """
    known = _best_folder(project, folders)
    if not known and project.startswith("-"):
        return project
    folder = Path(known or project)
    names = [*filter(None, map(file_name, (folder.name, "-".join(folder.parts[-2:]))))] or ["project"]
    return name_like(names[0], taken, *names[1:])


def name_like(name: str, taken: Iterable[str], *others: str) -> str:
    """This name, or if it is taken one of the others, or else this one with a number."""
    taken = set(map(_plain, taken))
    return next(one for one in chain((name, *others), (f"{name}-{number}" for number in count(2))) if _plain(one) not in taken)


def fits(text: str, project: str, folders: Iterable[str]) -> int:
    """How well a word fits a project: WHOLE as its name or the last part of its folder, PART as some of either, or NO."""
    folders, word = list(filter(None, folders)), _plain(text)
    says_something = _SAYS_SOMETHING.search(text)
    whole = re.compile(".*".join(map(re.escape, word.split(CUT) if says_something else [word])), re.S)
    if any(whole.fullmatch(_plain(name)) for name in (project, *(Path(folder).name for folder in folders))):
        return WHOLE
    return PART if says_something and any(word in _plain(place) for place in (project, *folders)) else NO


def places(projects: Iterable[str], folders: Iterable[str]) -> Iterator[tuple[str, bool]]:
    """Where a session has been: its folders, then those of its projects, or Claude Code's name of one that none of these explains.

    With each, whether the user chose it. To a folder inside an earlier one, only a command of Claude's may have gone.
    """
    seen: list[str] = []
    for folder in folders:
        if folder not in seen:
            inside = any(_is_inside(folder, place) for place in seen)
            seen.append(folder)
            yield folder, not inside
    for name in dict.fromkeys(projects):
        known = homes(name, seen)
        yield from ((place, True) for place in known)
        if name not in map(paths.project_of, known):
            yield name, True


def leaves_out(entries: Iterable[str], places: Iterable[tuple[str, bool]], from_record: bool = False) -> bool:
    """Whether an entry of the setting skip_projects means one of these places, so that nothing of the session goes to Claude.

    It is also left out `from_record`, unless it is only a word that means a folder which the user may not have chosen.
    """
    meant = [entry for entry in map(os.path.expanduser, entries) if entry.startswith("/") or _SAYS_SOMETHING.search(entry)]
    return bool(meant) and any(_means(entry, place) for place, chosen in places for entry in meant  # places may take long to find
                               if chosen or "/" in entry or not from_record)


def _means(entry: str, place: str) -> bool:
    """A path means the folder with all that is in it, a word every folder with this word in its path.

    Nothing tells which folder the hash in a long name is of, so such a name counts for all that it may stand for.
    """
    if "/" not in entry:
        return fits(entry, paths.project_of(place)[:paths.PROJECT_LENGTH], [place]) != NO
    if not entry.startswith("/"):
        return f"/{_plain(entry).strip('/')}/" in f"{_plain(place)}/"
    spellings = spelled(entry)
    if "/" in spellings:  # that is everywhere, also in a project that only has Claude Code's name
        return True
    if place.startswith("/"):
        return any(_is_inside(_plain(place), _plain(folder)) for folder in spellings)
    cut = paths.PROJECT_LENGTH + 1
    return any(place[:cut] == paths.project_of(folder)[:cut] for folder in spellings)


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
