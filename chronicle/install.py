"""Puts an unpacked runtime into use. install.sh runs it from the new copy itself.

    <home>/runtime/<version>-<random>/chronicle    each installed version
    <home>/runtime/current    -> <version>-<random>
    ~/.local/bin/chronicle    -> <home>/runtime/current/chronicle
    ~/.local/bin/chronicle-hook -> chronicle       for entries of 0.12 in Claude Code's settings

Everything that can be refused is checked first. After that every step has an
undo, and an error, a daemon that does not start or a signal runs the undos.
The replaced runtime stays until the next update, for commands still using it.
"""
from __future__ import annotations

import argparse
import contextlib
import importlib
import os
import pkgutil
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import chronicle

from . import belongings, daemon, db, install_hooks, library, links, loading, locks, paths, service, settings, terminal
from .wording import many

ABANDONED_SECONDS = 3600  # an unpacked copy nothing points to, older than any install takes
_TURN_OFF = "`chronicle service off` turns it off"


class InstallError(RuntimeError):
    """The installation was refused or undone; the message says why."""


class Interrupted(BaseException):
    """A signal asked the installer to stop."""


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="chronicle finish-install")
    parser.add_argument("--service", action=argparse.BooleanOptionalAction)
    options = parser.parse_args(argv)
    terminal.replace_what_the_locale_lacks()
    new = Path(sys.executable).resolve().parent
    for number in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, _interrupt)
    try:
        install(new, with_service=options.service)
    except (InstallError, service.ServiceError, OSError, subprocess.SubprocessError) as error:
        _report(f"ERROR: {paths.told(error)}", error)
        return 1
    except (Interrupted, KeyboardInterrupt) as error:
        _report("Interrupted.", error)
        return 130
    return 0


def install(new: Path, with_service: bool | None = None) -> None:
    """Switch to the runtime in `new`, a directory in <home>/runtime, or change nothing.

    Without `with_service` the background work stays as it is, which is off on a new computer.
    """
    check_modules()
    home = paths.home()
    if new.parent != paths.runtime_dir().resolve():
        raise InstallError(f"{new} is not in {paths.runtime_dir()}")
    check_links()
    old = links.target(paths.runtime_dir() / "current")
    upgrade_from_old = old is None and (paths.runtime_dir() / "chronicle").exists()
    had_service = service.is_ours()
    foreign_service = service.status().installed and not had_service
    # 0.12 had daemons that no service manager started. One of today's was started by hand, for as long as it runs.
    worked = had_service or upgrade_from_old and locks.running_daemon() is not None
    wanted = (worked if with_service is None else with_service) and not foreign_service
    if wanted:
        service.check_files()
    os.chmod(home, 0o700)
    loading.over()

    with _only_installer(), _undo_on_error() as undo:
        had, lacks = set(os.listdir(home)), _missing_folders()
        try:
            _check_data()
        except BaseException:
            _remove_new(had)
            raise
        undo.append(lambda: _remove_new(had))
        before = service.remember()
        # The last one runs first: the old daemon starts when the old program is in its place again.
        undo[:] = [lambda: _remove_empty(lacks), lambda: service.put_back(before), *undo, service.stop]
        service.stop()
        _switch(paths.runtime_dir() / "current", new.name, undo)
        _switch(links.command(), str(paths.runtime_dir() / "current/chronicle"), undo)
        _switch(links.hook(), "chronicle", undo)
        _check_command()
        service_note = _set_up_service(wanted, had_service, foreign_service, before)
        if before.by_hand and locks.running_daemon() is None:
            service_note += f". The daemon that ran without it (process {before.pid}) was stopped"
        _ignore_signals()

    # The new version is in use now, so nothing below may fail the installation.
    say(f"\nChronicle {chronicle.__version__} is installed.")
    say(f"  command  {links.command()}")
    say(f"  data     {home}")
    say(terminal.fitted(service_note, sys.stdout, "  service  "))
    try:
        for note in [_clean_hooks(), *_hints(upgrade_from_old)]:
            if note:
                say(f"\n{note}")
        problems = _remove_old_runtimes(keep={new.name, old or ""}, keep_oldest_layout=upgrade_from_old)
    except OSError as error:
        problems = [paths.told(error)]
    if problems:
        say(f"\nNot everything could be tidied up: {problems[0]}")


def say(text: str, file=None) -> None:
    with contextlib.suppress(OSError):  # the terminal may be gone
        terminal.say(text, file)


def _report(message: str, error: BaseException) -> None:
    say("\n".join([message, *getattr(error, "__notes__", ["Nothing was changed."])]), sys.stderr)


# --- Checks before anything changes ---

def check_modules() -> None:
    """Load every module, so that an incomplete package is noticed now."""
    for module in pkgutil.iter_modules(chronicle.__path__):
        if not module.name.startswith("_"):
            importlib.import_module(f"chronicle.{module.name}")


def _check_data() -> None:
    """Look once at the sessions and what is recorded, as every later command will. That makes the index, if there is none."""
    try:
        daemon.first_look()
    except settings.SettingsError as error:
        raise InstallError(str(error)) from error
    except (OSError, sqlite3.Error, db.NotUsable) as error:
        raise InstallError(library.said(error)) from error


def check_links() -> None:
    """Refuse to replace a link that is not this Chronicle's."""
    current = paths.runtime_dir() / "current"
    if os.path.lexists(current) and not belongings.is_version(links.target(current) or ""):
        raise InstallError(f"{current} is not Chronicle's. Move it away, then run the installer again.")
    for link in filter(links.is_of_others, (links.command(), links.hook())):
        owner = links.owner(link)
        raise InstallError(f"{links.whose(link)}. " + (
            f"To update that one, run the installer with CHRONICLE_HOME={shlex.quote(str(owner))}. "
            "To replace it, run `chronicle uninstall` first; that keeps its data." if owner else
            "Move it away, then run the installer again."))


@contextlib.contextmanager
def _only_installer() -> Iterator[None]:
    with locks.home_lock() as stays, locks.directory_lock(paths.runtime_dir(), wait=False) as alone:
        if not (stays and alone):
            raise InstallError(f"{'Another installation is' if stays else '`chronicle uninstall` is'} running. Try again when it is done.")
        yield


# --- Steps and undos ---

@contextlib.contextmanager
def _undo_on_error() -> Iterator[list[Callable[[], None]]]:
    undo: list[Callable[[], None]] = []
    try:
        yield undo
    except BaseException as cause:
        _ignore_signals()
        problems = []
        for step in reversed(undo):
            try:
                step()
            except Exception as error:
                problems.append(paths.told(error))
        if undo:
            cause.add_note("\n".join(["The previous state could not be restored completely:", *problems])
                           if problems else "The installation was undone; everything is as it was before.")
        raise


def _interrupt(number, frame):
    raise Interrupted


def _ignore_signals() -> None:
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, signal.SIG_IGN)


def _switch(link: Path, target: str, undo: list[Callable[[], None]]) -> None:
    """Point `link` at `target` in one step."""
    before = links.target(link)
    if before == target:
        return
    undo.append(lambda: _point(link, before))
    _point(link, target)


def _point(link: Path, target: str | None) -> None:
    if target is None:
        link.unlink(missing_ok=True)
        return
    paths.make_dir(link.parent)
    temp = paths.temp_name(link)
    os.symlink(target, temp)
    os.replace(temp, link)


def _remove_new(had: set[str]) -> None:
    """Take out of the home what this installation put there, such as the index and the log of a daemon that did not start."""
    new = [(item, kind) for item, kind in belongings.ours(paths.home(), belongings.RECORDED) if item.name not in had]
    if problems := [problem for item, kind in new for problem in belongings.delete_item(item, kind)]:
        raise InstallError("\n".join(problems))


def _missing_folders() -> list[Path]:
    """Those outside the home that an installation makes, the innermost first."""
    files = filter(None, (links.command(), service.service_file()))
    return [folder for file in files for folder in file.parents if not folder.exists()]


def _remove_empty(folders: list[Path]) -> None:
    for folder in folders:
        with contextlib.suppress(OSError):  # something else is in it by now
            folder.rmdir()


def _check_command() -> None:
    result = subprocess.run([links.command(), "--version"], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                            errors="replace", timeout=60)
    if chronicle.__version__ not in result.stdout.split():
        raise InstallError(f"{links.command()} does not work: {(result.stderr or result.stdout).strip()}")


def _set_up_service(wanted: bool, had_service: bool, foreign: bool, before: service.Before) -> str:
    """Bring the background service to its new state and describe it."""
    if foreign:
        return "not set up: this account's service belongs to another Chronicle or program"
    if not wanted:
        if had_service:
            service.turn_off()
        return ("off, nothing runs in the background. `chronicle service on` records sessions as they happen; "
                "`chronicle process --no-summaries` records them once")
    try:
        pid = service.turn_on(keep_environment=True)
        if trouble := service.status().trouble:
            raise InstallError(f"The background service would record nothing. {trouble}")
    except service.ManagerUnavailable as error:
        if not had_service:
            return (f"not available: {error}. `chronicle process --no-summaries` records sessions without it; "
                    "`chronicle service on` tries again")
        service.write_file(keep_environment=True)
        if before.pid is None:
            return f"starts at your next login: {error}. {_TURN_OFF}"
        pid = service.start_by_hand()  # as in `docker exec`: the daemon was there, but whoever started it cannot be asked
        return f"on and running (process {pid}); the service manager takes over when this computer starts again: {error}. {_TURN_OFF}"
    calls = "" if _automatic_summaries() else " and makes no Claude calls by itself"
    return f"on and running (process {pid}); it records sessions on this computer{calls}. {_TURN_OFF}"


def _automatic_summaries() -> bool:
    with contextlib.suppress(settings.SettingsError):
        return settings.load()["summaries"]
    return False


# --- Afterwards ---

def _clean_hooks() -> str:
    try:
        removed = install_hooks.sync()
    except (install_hooks.HooksError, settings.SettingsError) as error:
        return (f"Old hooks may remain in Claude Code's settings: {error}\nThey do nothing now. "
                "Once that is fixed, `chronicle config session_titles off` removes them.")
    return f"Removed {many(removed, 'hook')} of the old version from Claude Code's settings." if removed else ""


def _hints(upgrade_from_old: bool) -> list[str]:
    hints = []
    if upgrade_from_old:
        hints.append(f"What the old version wrote in {paths.home()} is untouched and still readable.")
    try:
        summaries = settings.load()["summaries"]
    except settings.SettingsError as error:
        hints.append(str(error))
        summaries = False
    if not summaries:
        hints.append("Automatic summaries are off. `chronicle config summaries on` turns them on; "
                     "they use your Claude plan.")
    path = os.environ.get("PATH", "")
    found = shutil.which("chronicle", path=path)
    if found is None:
        hints.append(f"{links.command().parent} is not on your PATH. {_path_advice()}\n"
                     f"Until then, use {shlex.quote(str(links.command()))}")
    elif not os.path.samefile(found, links.command()):
        hints.append(f"Your shell finds another `chronicle` first: {found}")
    if shutil.which("claude", path=path) is None and not (links.command().parent / "claude").exists():
        hints.append("Claude Code's `claude` command was not found. Summaries need it; recording does not.")
    return hints


def _path_advice() -> str:
    shell = Path(os.environ.get("SHELL", "")).name
    if shell == "fish":
        return "Run this once, then open a new terminal:\n  fish_add_path ~/.local/bin"
    file = "~/.profile"
    if shell == "zsh":
        file = '"${ZDOTDIR:-$HOME}/.zshrc"'  # for zsh to fill in, because the variable need not be exported
    elif shell == "bash":
        file = _bash_login_file() if sys.platform == "darwin" else "~/.bashrc"
    # The line break in front ends a last line that has none.
    return ("Run this once, then open a new terminal:\n"
            f"  printf '\\nexport PATH=\"$HOME/.local/bin:$PATH\"\\n' >> {file}")


def _bash_login_file() -> str:
    """Terminal windows on macOS are login shells, for which bash reads only the first of these that there is."""
    names = ("~/.bash_profile", "~/.bash_login", "~/.profile")
    return next((name for name in names if os.access(os.path.expanduser(name), os.R_OK)), names[0])


def _remove_old_runtimes(keep: set[str], keep_oldest_layout: bool) -> list[str]:
    """Remove what neither `current` nor the version just replaced needs. Returns what did not work."""
    keep = keep | {"current"}
    if keep_oldest_layout:  # 0.12.x lies directly in runtime/
        keep |= {"chronicle", "chronicle-hook", "_internal"}
    paths.remove_stale_temps(paths.runtime_dir())
    unused = belongings.ours(paths.home(), belongings.LEFTOVERS)
    unused += [(item, kind) for item, kind in belongings.ours(paths.runtime_dir(), belongings.RUNTIME)
               if item.name not in keep and item.lstat().st_mtime < time.time() - ABANDONED_SECONDS]
    return [problem for item, kind in unused for problem in belongings.delete_item(item, kind)]
