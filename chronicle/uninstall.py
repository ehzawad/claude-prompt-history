"""`chronicle uninstall`: takes Chronicle off this account.

What people recorded stays unless they ask for `--purge`.
"""
from __future__ import annotations

import contextlib
import os
import signal
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from . import belongings, install_hooks, links, locks, paths, service, terminal
from .wording import many

_SHOWN = 10  # problems
_BUSY = "Another `chronicle` command is running. Uninstall again when it is done."
_INTERRUPTED = 130


@dataclass
class Plan:
    """What an uninstall would remove."""
    service: Path | None = None
    hooks: int = 0
    command: Path | None = None
    runtime: list[Path] = field(default_factory=list)
    data: list[Path] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def program(self) -> list[str]:
        """The parts that are not data, in words."""
        return [*([f"the background service, {self.service}"] if self.service else []),
                *([f"{many(self.hooks, 'hook')} in Claude Code's settings"] if self.hooks else []),
                *([str(self.command)] if self.command else []), *map(str, self.runtime)]


def plan() -> Plan:
    """Look at everything Chronicle may have installed. Raises HooksError if settings.json is unreadable."""
    found = Plan()
    if service.is_ours():
        found.service = service.service_file()
    elif service.status().installed:
        found.notes.append(f"{service.service_file()} is not this Chronicle's; it stays.")
    found.hooks = install_hooks.count()
    if links.is_ours(links.command()):
        found.command = links.command()
    elif os.path.lexists(links.command()):
        found.notes.append(f"{links.command()} is not this Chronicle's; it stays.")
    found.runtime = belongings.found(belongings.PROGRAM)
    found.data = belongings.found(belongings.RECORDED)
    return found


def uninstall(purge: bool = False, ask: Callable[[str], bool | None] = terminal.ask) -> int:
    """Remove the program, and with `purge` the data `ask` agrees to. Returns the exit code."""
    home = paths.home()
    if not home.is_dir():
        return _uninstall(purge, ask)[0]
    with locks.home_lock(alone=True) as free:
        if not free:
            return _stopped(_BUSY)
        code, done = _uninstall(purge, ask)
    if not done:
        return code
    with contextlib.suppress(OSError):
        home.rmdir()  # only if nothing is left in it
    if home.is_dir():
        left = sorted(item.name for item in home.iterdir())
        _tell(f"Still in {home}:" if left else f"{home} is empty now" + (f". It is a link to {home.resolve()}." if home.is_symlink() else "."), left)
    if code == _INTERRUPTED:
        terminal.say("Interrupted. The same command deletes the rest.", sys.stderr)
    return code


def _uninstall(purge: bool, ask: Callable[[str], bool | None]) -> tuple[int, bool]:
    """Also returns whether anything was removed."""
    try:
        found = plan()
    except install_hooks.HooksError as error:
        return _stopped(error), False
    for note in found.notes:
        _tell(note)
    if not found.program() and not (purge and found.data):
        _tell("Chronicle is not installed for this user.")
        return 0, False

    unwanted: list[Path] = []
    if purge and found.data:
        _tell("Everything Chronicle recorded:", map(_shown, found.data))
        if ask("Delete this for ever?"):
            unwanted = found.data
    home, layouts = paths.home(), [*([belongings.RECORDED] if unwanted else []), belongings.PROGRAM]
    if obstacles := [*(why for layout in layouts for why in belongings.obstacles(home, layout)),
                     *(belongings.in_the_way(found.command) if found.command else [])]:
        return _stopped(_some(obstacles)), False

    before = service.remember()
    with contextlib.ExitStack() as held:
        # What can still be undone comes first. The hooks are the last of it, because they put themselves back when they cannot go.
        try:
            service.stop()
            if paths.lock_file().exists() and not held.enter_context(locks.work_lock(wait=False)):
                return _put_back(before, _BUSY), False
            if found.service:
                service.turn_off()
            install_hooks.remove()
        except (install_hooks.HooksError, service.ServiceError, OSError) as error:
            return _put_back(before, paths.told(error)), False
        except KeyboardInterrupt:
            _put_back(before, "Interrupted.")
            raise
        problems, interrupted = [], True
        with contextlib.suppress(KeyboardInterrupt):
            if unwanted:
                problems += belongings.delete(home, belongings.RECORDED)
            interrupted = False
        signal.signal(signal.SIGINT, signal.SIG_IGN)  # what is left to do and to say takes an instant
        if not interrupted:  # The command goes last, because it is what finishes an uninstall that was cut short.
            problems += _delete_program(home, found.command)

    for word, items in (("Removed", found.program()), ("Deleted", unwanted)):
        gone = [item for item in items if not os.path.lexists(item)]
        if gone:
            _tell(f"{word}:", gone)
    if problems:
        terminal.say(f"ERROR: {_some(problems)}", sys.stderr)
    return (_INTERRUPTED if interrupted else 1 if problems else 0), True


def _delete_program(home: Path, command: Path | None) -> list[str]:
    problems = belongings.delete(home, belongings.PROGRAM) if home.is_dir() else []
    if command:
        try:
            command.unlink(missing_ok=True)
        except OSError as error:
            problems.append(f"cannot remove {command}: {error}")
    return problems


def _some(problems: list[str]) -> str:
    more = [f"and {len(problems) - _SHOWN:,} more"] if len(problems) > _SHOWN else []
    return "\n".join(problems[:_SHOWN] + more)


def _put_back(before: service.Before, why: str) -> int:
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):  # else a second Ctrl-C leaves the service off
        signal.signal(number, signal.SIG_IGN)
    try:
        service.put_back(before)
    except (service.ServiceError, OSError) as error:
        why = f"{why}\nThe background service does not run any more: {paths.told(error)}\n`chronicle service on` starts it."
    return _stopped(why)


def _stopped(why: str) -> int:
    terminal.say(f"ERROR: {why}\nThe program and its records are still here.", sys.stderr)
    return 1


def _tell(text: str, items: Iterable[object] = ()) -> None:
    # Not flushed: a reader that is gone must not end the work halfway.
    print(terminal.fitted(text, sys.stdout), *(terminal.fitted(str(item), sys.stdout, "  ") for item in items), sep="\n")


def _shown(item: Path) -> str:
    return f"{item}, a link to {item.resolve()}" if item.is_symlink() else str(item)

