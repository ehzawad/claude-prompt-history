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
import re
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import chronicle

from . import install_hooks, paths, service, settings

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
    old = _link_target(paths.runtime_dir() / "current")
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
        _switch(command_link(), str(paths.runtime_dir() / "current/chronicle"), undo)
        _switch(hook_link(), "chronicle", undo)
        _check_command()
        service_note = _set_up_service(wanted, had_service, foreign_service)
        _ignore_signals()

    # The new version is in use now, so nothing below may fail the installation.
    say(f"\nChronicle {chronicle.__version__} is installed.")
    say(f"  command  {command_link()}")
    say(f"  data     {home}")
    say(f"  service  {service_note}")
    try:
        for note in [_clean_hooks(), *_hints(upgrade_from_old)]:
            if note:
                say(f"\n{note}")
        _remove_old_runtimes(keep={new.name, old or ""}, keep_oldest_layout=upgrade_from_old)
    except OSError as error:
        say(f"\nNot everything could be tidied up: {error}")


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


def command_link() -> Path:
    return Path.home() / ".local/bin/chronicle"


def hook_link() -> Path:
    return install_hooks.command_path()


def link_owner(link: Path) -> Path | None:
    """The Chronicle home that a command link of Chronicle's belongs to."""
    target = _link_target(link)
    if target in ("chronicle", str(command_link())) and link == hook_link():
        target = _link_target(command_link())
    found = re.fullmatch(r"(/.+)/runtime/(?:current/)?chronicle", target or "")
    return Path(found[1]) if found else None


def check_links() -> None:
    """Refuse to replace a command that is not this Chronicle's."""
    for link in (command_link(), hook_link()):
        if not os.path.lexists(link):
            continue
        owner = link_owner(link)
        if owner is None and not (link == hook_link() and _link_target(link) == "chronicle"):
            raise InstallError(f"{link} is not Chronicle's. Move it away, then run the installer again.")
        if owner and owner.is_dir() and os.path.realpath(owner) != os.path.realpath(paths.home()):
            raise InstallError(
                f"{link} belongs to the Chronicle in {owner}. To update that one, run the installer with "
                f"CHRONICLE_HOME={owner}. To replace it, run `chronicle uninstall` first; that keeps its data.")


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


def _link_target(link: Path) -> str | None:
    try:
        return os.readlink(link)
    except OSError:
        return None


def _switch(link: Path, target: str, undo: list[Callable[[], None]]) -> None:
    """Point `link` at `target` in one step."""
    before = _link_target(link)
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
    result = subprocess.run([command_link(), "--version"], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                            errors="replace", timeout=60)
    if chronicle.__version__ not in result.stdout.split():
        raise InstallError(f"{command_link()} does not work: {(result.stderr or result.stdout).strip()}")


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
        hints.append(f"{command_link().parent} is not on your PATH. {_path_advice()}\n"
                     f"Until then, use {command_link()}")
    elif not os.path.samefile(found, command_link()):
        hints.append(f"Your shell finds another `chronicle` first: {found}")
    if shutil.which("claude", path=path) is None and not (command_link().parent / "claude").exists():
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


def _remove_old_runtimes(keep: set[str], keep_oldest_layout: bool) -> None:
    """Remove what neither `current` nor the version just replaced needs."""
    runtime = paths.runtime_dir()
    if keep_oldest_layout:  # 0.12.x lies directly in runtime/
        keep = keep | {"chronicle", "chronicle-hook", "_internal"}
    for item in runtime.iterdir():
        if item.name not in keep | {"current"} and item.lstat().st_mtime < time.time() - ABANDONED_SECONDS:
            _remove(item)
    for name in ("runtime.new", "runtime.old"):  # left behind by interrupted 0.12.x installs
        _remove(paths.home() / name)


def _remove(item: Path) -> None:
    if item.is_dir() and not item.is_symlink():
        shutil.rmtree(item, ignore_errors=True)
    else:
        item.unlink(missing_ok=True)
