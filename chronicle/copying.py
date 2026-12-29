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
    into = _into(folder)
    meant = naming.session_or_project(what)
    if is_project := isinstance(meant, str):
        chosen = library.index(db.list_sessions, meant)
        target = into / f"{projects.file_name(library.folder(meant))}-sessions"
    else:
        chosen = [meant]
        target = into / _name(meant)
    if os.path.lexists(target):
        raise library.LibraryError(f"{target} is there already, and nothing is overwritten. Rename it, or name another folder")
    paths.check_writable(into)
    process.say_if_waiting()
    done, copied, new = 0, 0, paths.temp_name(target)
    with claude_cli.stop_on_signals(), Progress() as progress:
        try:
            new.mkdir(mode=0o700)
            for number, session in enumerate(chosen):
                progress.show(f"Copying: {number} of {len(chosen)} done")
                with library.working():
                    if directory := paths.find_session_dir(session.id):
                        copied += _copy(directory, new / _name(session) if is_project else new)
                        done += 1
            if done:
                new.rename(target)
        except library.Stopped:
            say("Stopped. Nothing was copied.")
            return INTERRUPTED
        except OSError as error:
            if error.errno in paths.FULL:
                raise OSError(error.errno, error.strerror, str(target)) from error
            raise
        finally:
            shutil.rmtree(new, ignore_errors=True)
    if done < len(chosen):
        warn(f"the files of {many(len(chosen) - done, 'session')} are missing. `chronicle doctor --verify` says more")
    if done:
        of = f" of {naming.typed(meant)}" if is_project else ""
        say(wrap(f"Copied {many(done, 'session')}{of} ({size(copied)}) to:") + f"\n  {target}")
    return OK if done == len(chosen) else SOME_FAILED


def _into(folder: str) -> Path:
    into = Path(os.path.normpath(paths.absolute(os.path.expanduser(folder))))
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


def _copy(directory: Path, new: Path) -> int:
    """Copy what a person reads and what that is made from, and return how many bytes that is.

    Only output that waits to be recorded stays behind, because nothing in it is masked yet.
    """
    new.mkdir(mode=0o700, exist_ok=True)
    copied = 0
    for item in directory.iterdir():
        if claude_cli.stopping():
            raise library.Stopped
        if item.name == sources.STASH_NAME or paths.TEMP.fullmatch(item.name):
            continue
        if item.is_dir():
            copied += _copy(item, new / item.name)
        elif item.is_file():
            shutil.copyfile(item, new / item.name)
            about = item.stat()
            with contextlib.suppress(OSError):  # not every disk keeps times
                os.utime(new / item.name, ns=(about.st_atime_ns, about.st_mtime_ns))
            copied += about.st_size
    return copied
