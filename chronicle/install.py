"""Puts an unpacked runtime into use. install.sh runs it from the new copy itself.

    <home>/runtime/<version>-<random>/chronicle    each installed version
    <home>/runtime/current    -> <version>-<random>
    ~/.local/bin/chronicle    -> <home>/runtime/current/chronicle
    ~/.local/bin/chronicle-hook -> chronicle

Everything that can be refused is checked first. After that every step has an
undo, and an error, a daemon that does not start or a signal runs the undos.
The replaced runtime stays until the next update, for commands still using it.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import importlib
import os
import pkgutil
import shlex
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import chronicle

from . import belongings, install_hooks, links, paths, service, settings, terminal

ABANDONED_SECONDS = 3600  # an unpacked copy nothing points to, older than any install takes
_TURN_OFF = "`chronicle service off` turns it off"


class InstallError(RuntimeError):
    """The installation was refused or undone; the message says why."""


class Interrupted(BaseException):
    """A signal asked the installer to stop."""


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="chronicle finish-install")
    parser.add_argument("--no-service", action="store_true")
    options = parser.parse_args(argv)
    terminal.replace_what_the_locale_lacks()
    new = Path(sys.executable).resolve().parent
    for number in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, _interrupt)
    try:
        install(new, with_service=not options.no_service)
    except (InstallError, service.ServiceError, OSError, subprocess.SubprocessError) as error:
        _report(f"ERROR: {error}", error)
        return 1
    except (Interrupted, KeyboardInterrupt) as error:
        _report("Interrupted.", error)
        return 130
    return 0


def install(new: Path, with_service: bool = True) -> None:
    """Switch to the runtime in `new`, a directory in <home>/runtime, or change nothing."""
    check_modules()
    home = paths.home()
    if new.parent != paths.runtime_dir().resolve():
        raise InstallError(f"{new} is not in {paths.runtime_dir()}")
    check_links()
    old = links.target(paths.runtime_dir() / "current")
    upgrade_from_old = old is None and (paths.runtime_dir() / "chronicle").exists()
    had_service = service.is_ours()
    foreign_service = service.status().installed and not had_service
    wanted = with_service and (had_service or old is None) and not foreign_service
    os.chmod(home, 0o700)

    with _only_installer(), _undo_on_error() as undo:
        saved = service.service_file().read_bytes() if had_service else None
        was_running = service.status().loaded
        if had_service or wanted:
            undo.append(lambda: _restore_service(saved, was_running))
        service.stop()
        _switch(paths.runtime_dir() / "current", new.name, undo)
        _switch(links.command(), str(paths.runtime_dir() / "current/chronicle"), undo)
        _switch(links.hook(), "chronicle", undo)
        _check_command()
        service_note = _set_up_service(wanted, had_service, foreign_service)
        _ignore_signals()

    # The new version is in use now, so nothing below may fail the installation.
    say(f"\nChronicle {chronicle.__version__} is installed.")
    say(f"  command  {links.command()}")
    say(f"  data     {home}")
    say(f"  service  {service_note}")
    try:
        for note in [_clean_hooks(), *_hints(upgrade_from_old)]:
            if note:
                say(f"\n{note}")
        problems = _remove_old_runtimes(keep={new.name, old or ""}, keep_oldest_layout=upgrade_from_old)
    except OSError as error:
        problems = [str(error)]
    if problems:
        say(f"\nNot everything could be tidied up: {problems[0]}")


def say(text: str, file=None) -> None:
    with contextlib.suppress(OSError):  # the terminal may be gone
        print(text, file=file, flush=True)


def _report(message: str, error: BaseException) -> None:
    say("\n".join([message, *getattr(error, "__notes__", ["Nothing was changed."])]), sys.stderr)


# --- Checks before anything changes ---

def check_modules() -> None:
    """Load every module, so that an incomplete package is noticed now."""
    for module in pkgutil.iter_modules(chronicle.__path__):
        if not module.name.startswith("_"):
            importlib.import_module(f"chronicle.{module.name}")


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
    fd = os.open(paths.runtime_dir(), os.O_RDONLY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise InstallError("Another installation is running. Try again when it is done.") from None
        yield
    finally:
        os.close(fd)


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
                problems.append(str(error))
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


def _check_command() -> None:
    result = subprocess.run([links.command(), "--version"], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                            errors="replace", timeout=60)
    if chronicle.__version__ not in result.stdout.split():
        raise InstallError(f"{links.command()} does not work: {(result.stderr or result.stdout).strip()}")


def _set_up_service(wanted: bool, had_service: bool, foreign: bool) -> str:
    """Bring the background service to its new state and describe it."""
    if foreign:
        return "not set up: this account's service belongs to another Chronicle or program"
    if not wanted:
        if had_service:
            service.turn_off()
        return "off (turn it on with `chronicle service on`)"
    try:
        pid = service.turn_on(keep_environment=True)
    except service.ManagerUnavailable as error:
        if not had_service:
            return (f"not available: {error}. `chronicle process` records sessions without it; "
                    "`chronicle service on` tries again")
        service.write_file(keep_environment=True)
        return f"starts at your next login: {error}. {_TURN_OFF}"
    calls = "" if _automatic_summaries() else " and makes no Claude calls by itself"
    return f"on (process {pid}); it records sessions on this computer{calls}. {_TURN_OFF}"


def _automatic_summaries() -> bool:
    with contextlib.suppress(settings.SettingsError):
        return settings.load()["summaries"]
    return False


def _restore_service(saved: bytes | None, was_running: bool) -> None:
    if saved is None:
        if service.is_ours():
            service.turn_off()
        return
    service.stop()
    paths.write_atomic(service.service_file(), saved)
    if was_running:
        service.start()


# --- Afterwards ---

def _clean_hooks() -> str:
    try:
        removed = install_hooks.sync()
    except (install_hooks.HooksError, settings.SettingsError) as error:
        return (f"Old hooks may remain in Claude Code's settings: {error}\nThey do nothing now. "
                "Once that is fixed, `chronicle config session_titles off` removes them.")
    return f"Removed {removed} hooks of the old version from Claude Code's settings." if removed else ""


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
    problems = belongings.delete(paths.home(), belongings.LEFTOVERS)
    for item, kind in belongings.ours(paths.runtime_dir(), belongings.RUNTIME):
        if item.name not in keep and item.lstat().st_mtime < time.time() - ABANDONED_SECONDS:
            problems += belongings.delete_item(item, kind)
    return problems
