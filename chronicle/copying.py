"""`chronicle copy`: what is recorded of a session or of a whole project, in another folder, to read or to share."""
from __future__ import annotations

import contextlib
import os
import re
import shutil
from pathlib import Path

from . import claude_cli, db, library, naming, paths, process, projects, sources
from .story import day
from .terminal import INTERRUPTED, OK, SOME_FAILED, Progress, say, warn, wrap
from .wording import many, size

_LONGEST = 60  # letters of a title in the name of a folder
_BETWEEN_WORDS = re.compile(r"[\s\x00-/:-@\[-`{-\x9f]+")  # everything in ASCII but letters and digits


def copy(what: str, folder: str) -> int:
    """Copy the sessions into a new folder inside this one, all of them or nothing."""
    into, meant = _into(folder), naming.session_or_project(what)
    called, chosen = naming.of_project(meant, what) if isinstance(meant, str) else ("", [meant])
    target = into / (f"{projects.file_name(called) or 'project'}-sessions" if called else _name(meant))
    if os.path.lexists(target):
        raise library.LibraryError(f"{target} is there already, and nothing is overwritten. Rename it, or name another folder")
    paths.check_writable(into)
    process.say_if_waiting()
    new = paths.temp_name(target)
    # Patient, or a second Ctrl-C would end this while it removes what was begun.
    with claude_cli.stop_on_signals(patient=True), Progress() as progress:
        try:
            done, copied = _copy_all(chosen, new, bool(called), progress)
            if done:
                new.rename(target)
        except library.Stopped:
            done = None
        except OSError as error:
            if error.errno in paths.FULL:
                raise OSError(error.errno, error.strerror, str(target)) from error
            raise
        finally:
            shutil.rmtree(new, ignore_errors=True)
    if done is None:
        say("Stopped. Nothing was copied.")
        return INTERRUPTED
    if done < len(chosen):
        warn(f"the files of {many(len(chosen) - done, 'session')} are missing. `chronicle doctor --verify` says more")
    if done:
        say(wrap(f"Copied {many(done, 'session')}{f' of {called}' if called else ''} ({size(copied)}) to:") + f"\n  {target}")
    return OK if done == len(chosen) else SOME_FAILED


def _copy_all(chosen: list[db.Stored], new: Path, is_project: bool, progress: Progress) -> tuple[int, int]:
    """How many sessions were there to copy, and how many bytes that is. Raises library.Stopped."""
    done = copied = 0
    if is_project:
        new.mkdir(mode=0o700)
    for number, session in enumerate(chosen):
        progress.show(f"Copying: {number} of {len(chosen)} done")
        place = new / _name(session) if is_project else new
        if place.exists():  # the start of an id can be that of another one, too
            place = place.with_name(f"{place.name}{session.id[8:]}")
        with library.working():
            directory = paths.find_session_dir(session.id)
            if directory and any((directory / name).exists() for name in (paths.DETAIL_NAME, paths.RECORD_NAME)):
                copied += _copy(directory, place, directory.resolve() / sources.STASH_NAME)
                done += 1
    if claude_cli.stopping():
        raise library.Stopped
    return done, copied


def _into(folder: str) -> Path:
    into = paths.to_stay(paths.absolute(os.path.expanduser(folder)))
    if not into.exists():
        raise library.NotFound(f"there is no folder {into}. Make it first, or name one that exists. A title of several words needs quotes")
    if not into.is_dir():
        raise library.NotFound(f"{into} is a file, not a folder")
    if into.resolve().is_relative_to(paths.home().resolve()):
        raise library.NotFound(f"{into} belongs to Chronicle itself. Name another folder")
    return into


def _name(session: db.Stored) -> str:
    """The name of its folder in a copy: when it was last active, as `list` says it, its title and the start of its id."""
    title = "-".join(filter(None, _BETWEEN_WORDS.split(session.title.lower())))
    if len(title) > _LONGEST:
        title = title[:_LONGEST + 1].rpartition("-")[0] or title[:_LONGEST]
    return "-".join(filter(None, (day(session.ended_at), projects.file_name(title), session.id[:8])))


def _copy(directory: Path, new: Path, unmasked: Path) -> int:
    """Copy what a person reads and what that is made from, and return how many bytes that is.

    Only output that waits to be recorded stays behind, because nothing in this `unmasked` folder is masked yet.
    """
    new.mkdir(mode=0o700)
    copied = 0
    for item in directory.iterdir():
        if claude_cli.stopping():
            raise library.Stopped
        if item.resolve().is_relative_to(unmasked) or paths.TEMP.fullmatch(item.name):
            continue
        if item.is_dir():
            if directory.resolve().is_relative_to(item.resolve()):
                continue  # a link to a folder around it would go on for ever
            copied += _copy(item, new / item.name, unmasked)
        elif item.is_file():
            shutil.copyfile(item, new / item.name)
            about = item.stat()
            with contextlib.suppress(OSError):  # not every disk keeps times
                os.utime(new / item.name, ns=(about.st_atime_ns, about.st_mtime_ns))
            copied += about.st_size
    return copied
