"""What in a Chronicle home Chronicle made itself.

A home can be a folder that was in use before, with names in it that Chronicle uses too. So nothing is deleted
for the folder it is in, only what has a name that Chronicle gives, in the place where Chronicle puts it.

A layout maps names, as regular expressions, to the layout of a directory, or to FILE, or to ALL for a directory
that Chronicle fills with names of any kind. A link in the place of a directory is followed: users move large
folders to another disk and leave one.
"""
from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

from . import links, paths, settings, sources

FILE, ALL = "file", "all"
type Layout = dict[str, Layout | str]

_ID = f"(?i:{paths.SESSION_ID.pattern})"
_SESSION: Layout = {
    r"(damaged-[0-9a-f]{8}-)?record\.jsonl\.gz|detail\.html|summary\.(md|json)": FILE,
    paths.FILES_NAME: {r"[0-9a-f]{64}\.\w+": FILE}, sources.STASH_NAME: ALL}
RECORDED: Layout = {
    "sessions": {".+": {_ID: _SESSION}},
    "stories": {r"insight\.html": FILE, ".+": {r"story\.md|insight\.html": FILE}},
    "deleted": {rf"{_ID}(\.restored)?": FILE},
    r"(config|hooked)\.json|chronicle\.(db|db-wal|db-shm|damaged|lock)|daemon\.(log|pid)|commands\.lock": FILE}

# By 0.6 to 0.12, which wrote X first as X.tmp.
OLD: Layout = {
    "projects": {".+": {r"(chronicle|story)\.md(\.tmp)?|insight\.html": FILE,
                        "sessions": {r"(\d{4}-\d\d-\d\d_\d{4}|unknown)_[^_]{1,8}(_.*)?\.md(\.tmp)?": FILE}}},
    r"\.processed": {r"[0-9a-f-]+(\.attempts)?": FILE},
    r"\.failed": {r"[0-9a-f-]+\.json": FILE},
    r"config\.(json|tmp)|events\.(jsonl|offset|tmp)|processing\.lock|(hook|install)-errors\.log": FILE}

_VERSION = r"\d+\.\d+\.\d+[\w.-]*-\w{6}"
_PROGRAM: Layout = {"chronicle(-hook)?": FILE, "_internal": ALL}
RUNTIME: Layout = {"current": FILE, _VERSION: _PROGRAM, **_PROGRAM}  # 0.12 had its program directly in runtime/
LEFTOVERS: Layout = {r"runtime\.(new|old)": _PROGRAM}  # by interrupted installs of 0.12
PROGRAM: Layout = {"runtime": RUNTIME, **LEFTOVERS}

_TEMP = r"\..+\.\d+\.[0-9a-f]{8}\.tmp"  # as paths.temp_name() makes them


def ours(directory: Path, layout: Layout) -> list[tuple[Path, Layout | str]]:
    """What in a directory the layout names, and what it is there."""
    mine = []
    for item in sorted(directory.iterdir()):
        kind = next((kind for name, kind in ({_TEMP: FILE} | layout).items() if re.fullmatch(name, item.name)), None)
        fits = item.is_symlink() or not item.is_dir() if kind == FILE else item.is_dir()
        if kind is not None and fits and not _is_of_others(item, layout):
            mine.append((item, kind))
    return mine


def _is_of_others(item: Path, layout: Layout) -> bool:
    """Of the names that other programs use as well, only what looks like Chronicle's counts."""
    if item == paths.config_file():
        return not _is_settings(item, old=layout is OLD)
    if layout is RUNTIME and item.name == "current":
        return not is_version(links.target(item) or "")
    if layout is _PROGRAM or layout is RUNTIME and item.name in ("chronicle", "_internal"):
        beside = item.parent
        return not is_version(beside.name) and not ((beside / "chronicle").is_file() and (beside / "_internal").is_dir())
    return False


def is_version(name: str) -> bool:
    """Whether a directory in runtime/ has this name because install.sh made it."""
    return re.fullmatch(_VERSION, name) is not None


def _is_settings(file: Path, old: bool) -> bool:
    """config.json is a name that many programs use, and Chronicle's own one can be by 0.12."""
    try:
        names = set(json.loads(file.read_text("utf-8-sig")))
    except (OSError, ValueError, TypeError):
        return False
    return names <= settings.SETTINGS.keys() | settings.OLD_NAMES and bool(names & settings.OLD_NAMES) == old


def found(layout: Layout) -> list[Path]:
    """What there is of a layout in the home. A directory stands for everything in it, unless something else is in it too."""
    return _found(paths.home(), layout)[0] if paths.home().is_dir() else []


def _found(directory: Path, layout: Layout) -> tuple[list[Path], bool]:
    """... in a directory, and whether that is everything in it."""
    items: list[Path] = []
    try:
        mine = ours(directory, layout)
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


def delete(directory: Path, layout: Layout) -> list[str]:
    """Delete what the layout names in a directory. Returns what did not work."""
    problems = []
    try:
        for item, kind in ours(directory, layout):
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


def _delete_file(item: Path) -> None:
    # Settings behind a link are in the user's own collection of settings; anything else was moved to have room.
    if item.is_symlink() and item.is_file() and item.name != paths.config_file().name:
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
