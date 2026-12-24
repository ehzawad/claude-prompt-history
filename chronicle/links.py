"""The commands in ~/.local/bin: links into the runtime of one Chronicle home.

There is one pair of them per user account, so a second Chronicle in another home has none of its own.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from . import paths

TITLES = ["session-titles"]  # what makes the command the hook of Claude Code


def command() -> Path:
    return Path.home() / ".local/bin/chronicle"


def hook() -> Path:
    """What 0.12 put into Claude Code's settings. It does nothing now."""
    return command().with_name("chronicle-hook")


def target(link: Path) -> str | None:
    try:
        return os.readlink(link)
    except OSError:
        return None


def owner(link: Path) -> Path | None:
    """The Chronicle home that a link belongs to."""
    to = target(link)
    if link == hook() and to in ("chronicle", str(command())):
        to = target(command())
    found = re.fullmatch(r"(/.+)/runtime/(?:current/)?chronicle", to or "")
    return Path(found[1]) if found else None


def is_ours(link: Path) -> bool:
    found = owner(link)
    if found is None:
        return link == hook() and target(link) == "chronicle"  # only Chronicle makes this one, and its command is gone
    return os.path.realpath(found) == os.path.realpath(paths.home())


def is_of_others(link: Path) -> bool:
    """Whether something else is there: another program, or the command of a Chronicle in another home that still exists."""
    if not os.path.lexists(link) or is_ours(link):
        return False
    found = owner(link)
    return found is None or found.is_dir()


def whose(link: Path) -> str:
    """Says of a link that is of others whose it is."""
    found = owner(link)
    return f"{link} belongs to the Chronicle in {found}" if found else f"{link} is not Chronicle's"
