"""What in a Chronicle home Chronicle made itself.

A home can be a folder that was in use before, with names in it that Chronicle uses too. So nothing is deleted
for the folder it is in, only what has a name that Chronicle gives, in the place where Chronicle puts it, and where
other programs and people use the name as well, only what looks like Chronicle's inside.

A layout maps names, as regular expressions, to the layout of a directory, or to FILE, or to ALL for a directory
that Chronicle fills with names of any kind. A link in the place of a directory is followed: users move large
folders to another disk and leave one.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import stat
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import db, links, paths, settings, sources

FILE, ALL = "file", "all"
type Layout = dict[str, Layout | str | If]


@dataclass(frozen=True)
class If:
    """Of `kind`, and only when `is_ours` says so of the item: its name alone does not tell whose it is."""
    is_ours: Callable[[Path], bool]
    kind: Layout | str = FILE


def _holds(sign: str | re.Pattern) -> Callable[[Path], bool]:
    def is_ours(file: Path) -> bool:
        try:
            return re.search(sign, paths.read_edited(file)) is not None
        except OSError:
            return False
    return is_ours


def is_version(name: str) -> bool:
    """Whether a directory in runtime/ has this name because install.sh made it."""
    return re.fullmatch(_VERSION, name) is not None


_ID = f"(?i:{paths.SESSION_ID.pattern})"
_PROJECT = ".+"  # as the user or Claude Code named it
_SHARED = {_PROJECT, "sessions", "stories", "deleted", "projects", "runtime"}  # a directory of this name counts for what is in it
_PAGE = _holds(paths.END_OF_PAGE)
_INSIGHT = _holds('<meta name="chronicle-sessions" ')


def _of_session(sign: str | re.Pattern) -> If:
    return If(lambda file: any(file.parent.glob(f"*{paths.RECORD_NAME}")) or _holds(sign)(file))


_KEPT = paths.RECORD_NAME, paths.DETAIL_NAME, paths.SUMMARY_NAME, paths.SUMMARY_DATA_NAME
_SESSION: Layout = {
    re.escape(paths.RECORD_NAME): FILE,
    rf"damaged-[0-9a-f]{{8}}-({'|'.join(map(re.escape, _KEPT))})": FILE,
    re.escape(paths.DETAIL_NAME): _of_session('<meta name="chronicle-record" '),
    re.escape(paths.SUMMARY_NAME): _of_session(paths.END_OF_PAGE),
    re.escape(paths.SUMMARY_DATA_NAME): _of_session('"record_sha256"'),
    paths.FILES_NAME: {r"[0-9a-f]{64}\.\w+": FILE}, sources.STASH_NAME: {"tmp": ALL}}


def _is_settings(old: bool) -> Callable[[Path], bool]:
    """Chronicle's own config.json can be by 0.12."""
    def is_ours(file: Path) -> bool:
        try:
            names = set(json.loads(file.read_text("utf-8-sig")))
        except (OSError, ValueError, TypeError):
            return False
        return names <= settings.SETTINGS.keys() | settings.OLD_NAMES and bool(names & settings.OLD_NAMES) == old
    return is_ours


_PID = _holds(r"\A\d+\n.*\n")  # and how the daemon is


def _is_log(file: Path) -> bool:
    """An empty one was emptied by the user, when daemon.pid beside it tells that the daemon ran here."""
    return _holds(rf"(?m)^(\d{{4}}-\d\d-\d\d \d\d:\d\d:\d\d )?{paths.LOG_MARK}")(file) or (
        _holds(r"\A\s*\Z")(file) and _PID(file.with_name("daemon.pid")))


RECORDED: Layout = {
    "sessions": {_PROJECT: {_ID: _SESSION}},
    "stories": {r"insight\.html": If(_INSIGHT), _PROJECT: {r"story\.md": If(_PAGE), r"insight\.html": If(_INSIGHT)}},
    "deleted": {rf"{_ID}(\.restored)?": If(_holds(r"\A([0-9a-f]{16})?\Z"))},
    r"config\.json": If(_is_settings(old=False)),
    r"chronicle\.db(-wal|-shm)?": If(lambda _: not db.is_of_others()),
    r"chronicle\.lock": If(_holds(r"\A\Z")),
    r"daemon\.log": If(_is_log),
    r"daemon\.pid": If(_PID),
    r"chronicle\.damaged|chronicle-hooked\.json": FILE}

# By 0.6 to 0.12, which wrote X first as X.tmp.
_OLD_SESSIONS: Layout = {r"(\d{4}-\d\d-\d\d_\d{4}|unknown)_[^_]{1,8}(_.*)?\.md(\.tmp)?": If(_holds(r"\*\*Session\*\*: "))}


def _is_old_project(folder: Path) -> bool:
    """Claude wrote the story and the insight page, so nothing in them tells that it was for Chronicle. What lies beside
    them does: a session, or the list of all, which stays when the last session is deleted."""
    stored = folder / "sessions"
    return _holds("<!-- (/timeline|details) -->")(folder / "chronicle.md") or stored.is_dir() and has_ours(stored, _OLD_SESSIONS)


def _was_home_of_0_12(home: Path) -> bool:
    marked = home / ".processed"
    return _is_packed(home / "runtime/chronicle") or marked.is_dir() and all(re.fullmatch(_MARKED, name) for name in _left(marked))


def _by_0_12(sign: str) -> If:
    """For what tells nothing by itself, such as a number or an empty file."""
    return If(lambda file: _was_home_of_0_12(file.parent) and _holds(sign)(file))


_MARKED = r"[0-9a-f]{16}(\.attempts)?"

OLD: Layout = {
    "projects": {_PROJECT: If(_is_old_project, {
        r"(chronicle|story)\.md(\.tmp)?|insight\.html": FILE, "sessions": If(Path.is_dir, _OLD_SESSIONS)})},
    r"\.processed": {_MARKED: FILE},
    r"\.failed": {r"[0-9a-f]{16}\.json": FILE},
    r"config\.(json|tmp)": If(_is_settings(old=True)),
    r"events\.jsonl": If(lambda file: file.with_name("events.offset").exists() or _holds('"chronicle_timestamp"')(file)),
    r"events\.(offset|tmp)": If(_holds(r"\A\d+\s*\Z")),
    r"daemon\.log": If(lambda file: not _is_log(file) and (_holds(r"(?m)^\[chronicle\] ")(file) or _was_home_of_0_12(file.parent))),
    r"daemon\.pid": _by_0_12(r"\A\d+\Z"),
    r"processing\.lock": _by_0_12(r"\A\Z"),
    r"hook-errors\.log": If(_holds(r"(?m)^--- \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ ---$")),
    r"install-errors\.log": If(_holds("chronicle"))}


def _is_packed(item: Path) -> bool:
    """Whether a program of Chronicle lies here, whole."""
    return (item.parent / "chronicle").is_file() and (item.parent / "_internal").is_dir()


_VERSION = r"\d+\.\d+\.\d+[\w.-]*-\w{6}"
_COMMANDS = "chronicle(-hook)?"
_PACKED: Layout = {_COMMANDS: If(_is_packed), "_internal": If(_is_packed, ALL)}
RUNTIME: Layout = {  # 0.12 had its program directly in runtime/
    "current": If(lambda link: is_version(links.target(link) or "")), _VERSION: {_COMMANDS: FILE, "_internal": ALL}, **_PACKED}
LEFTOVERS: Layout = {r"runtime\.(new|old)": _PACKED}  # by interrupted installs of 0.12
PROGRAM: Layout = {"runtime": RUNTIME, **LEFTOVERS}


def is_ours(file: Path) -> bool:
    """Whether this file of the home has a name that Chronicle or 0.12 gave, and was made by it."""
    kinds = [kind for layout in (RECORDED, OLD) for name, kind in layout.items() if re.fullmatch(name, file.name)]
    return any(not isinstance(kind, If) or kind.is_ours(file) for kind in kinds)


def ours(directory: Path, layout: Layout, alone: bool = False) -> list[tuple[Path, Layout | str]]:
    """What in a directory the layout names, and what it is there.

    `alone` is for whoever holds the home alone. Temporary files are left over then, whatever process now has the number in
    their names. Before that somebody may still write them; paths.remove_stale_temps() deletes those of the dead.
    """
    mine = []
    for item in sorted(directory.iterdir()):
        name = next((name for name in layout if re.fullmatch(name, item.name)), "")
        kind = FILE if alone and paths.TEMP.fullmatch(item.name) else layout.get(name)
        if is_known := isinstance(kind, If):
            kind = kind.kind if kind.is_ours(item) else None
        if kind is None or item.is_dir() != (kind != FILE) and not (kind == FILE and item.is_symlink()):
            continue
        if isinstance(kind, str) or is_known or name not in _SHARED or has_ours(item, kind, alone):
            mine.append((item, kind))
    return mine


def has_ours(directory: Path, layout: Layout, alone: bool = False) -> bool:
    try:
        return bool(ours(directory, layout, alone))
    except OSError:  # deleting it will say why
        return True


def found(layout: Layout) -> list[Path]:
    """What there is of a layout in the home, for whoever holds that alone. A directory stands for everything in it, unless something else is in it too."""
    return _found(paths.home(), layout)[0] if paths.home().is_dir() else []


def _found(directory: Path, layout: Layout) -> tuple[list[Path], bool]:
    """... in a directory, and whether that is everything in it."""
    items: list[Path] = []
    try:
        mine = ours(directory, layout, alone=True)
        whole = not _left(directory) - {item.name for item, _ in mine}
    except OSError:  # deleting it will say why
        return [], True
    for item, kind in mine:
        inside, everything = _found(item, kind) if isinstance(kind, dict) else ([], True)
        items += [item] if everything else inside
        whole &= everything
    return items, whole


def _left(directory: Path) -> set[str]:
    """The names in a directory, without what the Finder of a Mac leaves in every folder that it showed."""
    return {name for name in os.listdir(directory) if name != ".DS_Store"}


def obstacles(directory: Path, layout: Layout) -> list[str]:
    """Why delete() would not finish, as far as that can be seen before it begins."""
    try:
        mine = ours(directory, layout, alone=True)
    except FileNotFoundError:
        return []
    except OSError as error:
        return [_unread(error)]
    found = _closed(directory) if mine else []
    found += [why for item in directory.iterdir() if any(re.fullmatch(name, item.name) for name in layout) for why in _out_of_reach(item)]
    for item, kind in mine:
        found += _locked(item)
        if isinstance(kind, dict):
            found += obstacles(item, kind)
            continue
        target = item.resolve()
        if kind == ALL:
            for folder, folders, files in os.walk(target, onerror=lambda error: found.append(_unread(error))):
                found += _closed(Path(folder)) if folders or files else []
                found += [why for name in (*folders, *files) for why in _locked(Path(folder, name))]
        if item.is_symlink() and (kind == ALL or _is_moved(item)):
            found += in_the_way(target)
    return found


def in_the_way(file: Path) -> list[str]:
    """Why a file, or a link itself, could not be deleted."""
    return _closed(file.parent) + _locked(file)


def _unread(error: OSError) -> str:
    return f"cannot look into {error.filename}: {error.strerror}"


def _out_of_reach(item: Path) -> list[str]:
    """A link into a closed folder. One that leads nowhere is just deleted."""
    try:
        item.stat()
    except PermissionError as error:
        return [_unread(error)]
    except OSError:
        pass
    return []


def _closed(directory: Path) -> list[str]:
    if os.access(directory, os.W_OK | os.X_OK):
        return []
    try:
        paths.check_writable(directory)
    except OSError as error:
        return [str(error)]
    return []


def _locked(item: Path) -> list[str]:
    """What the Finder of a Mac calls locked, and a few flags like that."""
    with contextlib.suppress(FileNotFoundError):
        if getattr(item.lstat(), "st_flags", 0) & (stat.UF_IMMUTABLE | stat.UF_APPEND | stat.SF_IMMUTABLE | stat.SF_APPEND):
            return [f"{item} is locked"]
    return []


def delete(directory: Path, layout: Layout) -> list[str]:
    """Delete what the layout names in a directory, for whoever holds the home alone. Returns what did not work."""
    problems = []
    try:
        for item, kind in ours(directory, layout, alone=True):
            problems += delete_item(item, kind)
    except OSError as error:
        problems.append(f"cannot look into {directory}: {error}")
    return problems


def delete_item(item: Path, kind: Layout | str) -> list[str]:
    problems: list[str] = []
    try:
        if kind == ALL:
            shutil.rmtree(item.resolve(), onexc=lambda _, path, error: problems.append(f"cannot remove {path}: {error}"))
        elif kind == FILE:
            _delete_file(item)
        else:
            problems = delete(item, kind)
            if not problems:
                _delete_empty(item)
        if item.is_symlink() and not item.exists():
            item.unlink()
    except OSError as error:
        problems.append(f"cannot remove {item}: {error}")
    return problems


def _is_moved(file: Path) -> bool:
    """Whether a link leads to a file that was moved to have room. One to settings leads to the user's own collection of them."""
    return file.is_symlink() and file.is_file() and file.name != paths.config_file().name


def _delete_file(item: Path) -> None:
    if _is_moved(item):
        item.resolve().unlink()
    item.unlink(missing_ok=True)


def _delete_empty(directory: Path) -> None:
    if _left(directory):
        return
    if directory.is_symlink():
        directory.unlink()
        return
    (directory / ".DS_Store").unlink(missing_ok=True)
    directory.rmdir()
