"""`chronicle uninstall`: takes Chronicle off this account.

What people recorded stays unless they ask for `--purge`, and what 0.12.x wrote
gets a question of its own, because it cannot be made again.
"""
from __future__ import annotations

import contextlib
import os
import shutil
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import install, install_hooks, locks, paths, service

DATA = ["sessions", "stories", "deleted", "config.json", "chronicle.db", "chronicle.db-wal", "chronicle.db-shm",
        "chronicle.damaged", "daemon.log", "daemon.pid", "chronicle.lock"]
OLD_DATA = ["projects", ".processed", ".failed", "events.jsonl", "events.offset", "processing.lock",
            "hook-errors.log"]


@dataclass
class Plan:
    """What an uninstall would remove."""
    service: Path | None = None
    hooks: int = 0
    links: list[Path] = field(default_factory=list)
    runtime: Path | None = None
    data: list[Path] = field(default_factory=list)
    old_data: list[Path] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def program(self) -> list[str]:
        """The parts that are not data, in words."""
        return [*([f"the background service, {self.service}"] if self.service else []),
                *([f"{self.hooks} hooks in Claude Code's settings"] if self.hooks else []),
                *map(str, self.links),
                *([str(self.runtime)] if self.runtime else [])]


def plan() -> Plan:
    """Look at everything Chronicle may have installed. Raises HooksError if settings.json is unreadable."""
    home, found = paths.home(), Plan()
    if service.is_ours():
        found.service = service.service_file()
    elif service.status().installed:
        found.notes.append(f"{service.service_file()} is not this Chronicle's; it stays.")
    found.hooks = install_hooks.count()
    for link in (install.command_link(), install.hook_link()):
        owner = install.link_owner(link)
        if owner and os.path.realpath(owner) == os.path.realpath(home):
            found.links.append(link)
        elif os.path.lexists(link):
            found.notes.append(f"{link} is not this Chronicle's; it stays.")
    if os.path.lexists(paths.runtime_dir()):
        found.runtime = paths.runtime_dir()
    found.data = [*(home / name for name in DATA if os.path.lexists(home / name)), *home.glob(".*.tmp")]
    found.old_data = [home / name for name in OLD_DATA if os.path.lexists(home / name)]
    return found


def uninstall(purge: bool = False, ask: Callable[[str], bool] | None = None) -> int:
    """Remove the program, and with `purge` the data `ask` agrees to. Returns the exit code."""
    ask = ask or _ask
    try:
        found = plan()
    except install_hooks.HooksError as error:
        return _stopped(error)
    for note in found.notes:
        print(note)
    if not found.program() and not (purge and (found.data or found.old_data)):
        print("Chronicle is not installed for this user.")
        return 0

    unwanted: list[Path] = []
    if purge:
        for items, what in ((found.data, "Everything Chronicle recorded"),
                            (found.old_data, "Records written by Chronicle 0.12, which cannot be made again")):
            if items:
                print(f"{what}:", *items, sep="\n  ")
                if ask("Delete this for ever?"):
                    unwanted += items

    try:
        # Hooks first: one that starts a deleted program would complain in every session.
        install_hooks.remove()
        service.turn_off() if found.service else service.stop()
    except (install_hooks.HooksError, service.ServiceError) as error:
        return _stopped(error)
    with _work_lock() as free:
        if not free:
            return _stopped("Another `chronicle` command is running. Uninstall again when it is done.")
        problems = [problem for item in [*found.links, *unwanted, found.runtime] if item
                    for problem in _delete(item)]

    for word, items in (("Removed", found.program()), ("Deleted", unwanted)):
        gone = [item for item in items if not os.path.lexists(item)]
        if gone:
            print(f"{word}:", *gone, sep="\n  ")
    home = paths.home()
    with contextlib.suppress(OSError):
        home.rmdir()  # only if nothing is left in it
    if home.is_dir():
        print(f"Still in {home}:", *sorted(item.name for item in home.iterdir()), sep="\n  ")
    for problem in problems:
        print(f"ERROR: {problem}", file=sys.stderr)
    return 1 if problems else 0


def _work_lock():
    return locks.work_lock(wait=False) if paths.lock_file().exists() else contextlib.nullcontext(True)


def _stopped(why: object) -> int:
    print(f"ERROR: {why}\nThe program and its records are still here.", file=sys.stderr)
    return 1


def _delete(item: Path) -> list[str]:
    problems: list[str] = []
    if item.is_dir() and not item.is_symlink():
        shutil.rmtree(item, onexc=lambda function, path, error: problems.append(f"cannot remove {path}: {error}"))
    else:
        try:
            item.unlink(missing_ok=True)
        except OSError as error:
            problems.append(f"cannot remove {item}: {error}")
    return problems[:3]


def _ask(question: str) -> bool:
    try:
        return input(f"{question} Type yes to confirm: ").strip().lower() == "yes"
    except EOFError:
        print()
        return False
