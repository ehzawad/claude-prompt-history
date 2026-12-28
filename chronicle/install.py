"""Puts an unpacked runtime into use. install.sh runs it from the new copy itself.

    <home>/runtime/<version>-<random>/chronicle    each installed version
    <home>/runtime/current    -> <version>-<random>
    ~/.local/bin/chronicle    -> <home>/runtime/current/chronicle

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

    Without `with_service` the background work stays as it is, and a new installation begins with it where that is possible.
    """
    check_modules()
    home = paths.home()
    if new.parent != paths.runtime_dir().resolve():
        raise InstallError(f"{new} is not in {paths.runtime_dir()}")
    if (paths.runtime_dir() / "chronicle").exists():
        raise InstallError(f"{home} belongs to Chronicle 0.12, which this version cannot update. Run `chronicle uninstall`, which "
                           "leaves its records there, move that folder away, then run the installer again.")
    check_links()
    old = links.target(paths.runtime_dir() / "current")
    os.chmod(home, 0o700)
    loading.over()

    with _only_installer(), _undo_on_error() as undo:
        # Somebody may have disabled the service without Chronicle, which is as good as `chronicle service off`.
        wanted = service.is_ours() and service.is_enabled() if with_service is None else with_service
        # Recording uses no Claude. Summaries do, and settings from before may have them on.
        begins = with_service is None and old is None and not service.status().installed and not _automatic_summaries()
        if with_service:
            _check_service()
        if wanted:
            service.check_files()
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
        _check_command()
        service_note, why_off = _begin_service(before) if begins else (_set_up_service(wanted, before), "")
        if before.by_hand and locks.running_daemon() is None:
            service_note += f". The daemon that ran without it (process {before.pid}) was stopped"
        _ignore_signals()

    # The new version is in use now, so nothing below may fail the installation.
    say(f"\nChronicle {chronicle.__version__} is installed.")
    say(f"  command  {links.command()}")
    say(f"  data     {home}")
    say(terminal.fitted(service_note, sys.stdout, "  service  "))
    try:
        for note in [why_off, _refresh_hook(), *_hints()]:
            if note:
                say(f"\n{note}")
        problems = _remove_old_runtimes(keep={"current", new.name, old or ""})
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
    link = links.command()
    if links.is_of_others(link):
        owner = links.owner(link)
        raise InstallError(f"{links.whose(link)}. " + (
            f"To update that one, run the installer with CHRONICLE_HOME={shlex.quote(str(owner))}. "
            "To replace it, run `chronicle uninstall` first; that keeps its data." if owner else
            "Move it away, then run the installer again."))


def _check_service() -> None:
    """Refuse `--service` where the service cannot be turned on. One that is there already can wait for its manager."""
    try:
        service.check()
    except service.ManagerUnavailable as error:
        if not service.is_ours():
            raise InstallError(f"The background service cannot be turned on here: {error}. Install without `--service`; "
                               "`chronicle process --no-summaries` records sessions then.") from error


@contextlib.contextmanager
def _only_installer() -> Iterator[None]:
    with locks.home_lock() as stays, locks.program_lock() as alone:
        if not (stays and alone):
            busy = "Another installation or `chronicle service`" if stays else "`chronicle uninstall`"
            raise InstallError(f"{busy} is running. Try again when it is done.")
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
    """Take out of the home what this installation put there, such as the index and the log of a daemon that did not start.

    What another command recorded or set meanwhile stays, and the index with it.
    """
    new = [(item, kind) for item, kind in belongings.ours(paths.home(), belongings.RECORDED) if item.name not in had]
    if any(item.is_dir() or item == paths.config_file() for item, _ in new):
        return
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


def _begin_service(before: service.Before) -> tuple[str, str]:
    """For a new installation: the service is on, or off where it does not work. Describes that, and then says why it is off."""
    try:
        service.check()
        return _set_up_service(True, before), ""
    except service.ServiceError as error:
        service.turn_off()
        return _set_up_service(False, before), f"The background service could not be turned on: {error}"


def _set_up_service(wanted: bool, before: service.Before) -> str:
    """Bring the background service to its new state and describe it."""
    if not wanted:
        if before.file is None and service.status().installed:
            return ("off for this Chronicle, because the service of this account belongs to another Chronicle or program. "
                    "`chronicle process --no-summaries` records sessions once")
        if before.file is not None:
            service.turn_off()
        return ("off, nothing runs in the background. `chronicle service on` records sessions as they happen; "
                "`chronicle process --no-summaries` records them once")
    try:
        pid = service.turn_on(keep_environment=True)
        if trouble := service.status().trouble:
            raise service.ServiceError(f"The background service would record nothing. {trouble}")
    except service.ManagerUnavailable as error:
        service.write_file(keep_environment=True)
        if before.pid is None:
            return f"not running now: {error}. It is set to start at your next login. {_TURN_OFF}"
        pid = service.start_by_hand()  # as in `docker exec`: the daemon was there, but whoever started it cannot be asked
        return f"on and running (process {pid}); the service manager takes over when this computer starts again: {error}. {_TURN_OFF}"
    calls = "" if _automatic_summaries() else " and makes no Claude calls by itself"
    return f"on and running (process {pid}); it records sessions on this computer{calls}. {_TURN_OFF}"


def _automatic_summaries() -> bool:
    with contextlib.suppress(settings.SettingsError):
        return settings.load()["summaries"]
    return False


# --- Afterwards ---

def _refresh_hook() -> str:
    """Put the hook of `session_titles` back, which an uninstall takes out while the setting stays."""
    try:
        if settings.load()["session_titles"]:
            install_hooks.sync()
    except settings.SettingsError:
        pass  # _hints says it
    except install_hooks.HooksError as error:
        return f"session_titles is on, but Claude Code's own settings could not be changed: {error}"
    return ""


def _hints() -> list[str]:
    hints = []
    try:
        summaries = settings.load()["summaries"]
    except settings.SettingsError as error:
        hints.append(str(error))
        summaries = False
    hints.append("Automatic summaries are on: the service writes them, and they use your Claude plan. "
                 "`chronicle config summaries off` turns them off." if summaries else
                 "Automatic summaries are off. `chronicle config summaries on` turns them on; they use your Claude plan.")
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


def _remove_old_runtimes(keep: set[str]) -> list[str]:
    """Remove what neither `current` nor the version just replaced needs. Returns what did not work."""
    paths.remove_stale_temps(paths.runtime_dir())
    unused = [(item, kind) for item, kind in belongings.ours(paths.runtime_dir(), belongings.RUNTIME)
              if item.name not in keep and item.lstat().st_mtime < time.time() - ABANDONED_SECONDS]
    return [problem for item, kind in unused for problem in belongings.delete_item(item, kind)]
