"""The background service: a launchd agent on macOS, a systemd user unit on Linux.

There is one service per user account. Its file records which Chronicle home it
works for, so a second Chronicle never stops or replaces the service of the first.
"""
from __future__ import annotations

import contextlib
import os
import plistlib
import re
import shlex
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from . import belongings, locks, paths

LABEL = "com.chronicle.daemon"
UNIT = "chronicle-daemon.service"

EXIT_SECONDS = 20    # how long the manager lets a stopping daemon finish
STOP_SECONDS = 30.0
START_SECONDS = 30.0
STEADY_SECONDS = 2.0  # one of 0.12, which does not say how it is, has started when it lives this long

# Besides PATH and the homes: what the daemon needs to find sessions, and what
# `claude` needs to reach the network. No tokens: the file would store them.
_CARRIED = re.compile(
    "CLAUDE_CONFIG_DIR|CLAUDE_CODE_PROJECT_DIR_NAME|CLAUDE_CODE_TMPDIR"
    "|(?i:https?_proxy|all_proxy|no_proxy)"
    "|NODE_EXTRA_CA_CERTS|SSL_CERT_FILE|SSL_CERT_DIR|CLAUDE_CODE_CERT_STORE|CLAUDE_CODE_CLIENT_(CERT|KEY)")

_WATCHED = ("CLAUDE_CONFIG_DIR", "CLAUDE_CODE_PROJECT_DIR_NAME", "CLAUDE_CODE_TMPDIR")  # where the sessions are


class ServiceError(RuntimeError):
    """The service could not be changed; the message says why and what to do."""


class ManagerUnavailable(ServiceError):
    """This machine or login has no service manager to run the daemon."""


@dataclass(frozen=True)
class Status:
    file: Path | None   # None on a system without a supported service manager
    installed: bool
    home: Path | None   # the Chronicle home the installed service works for
    loaded: bool | None  # the service manager knows the service; None if it cannot be asked
    pid: int | None     # the daemon of this home, whoever started it
    trouble: str        # why that daemon records nothing now, "" if it does


def service_file() -> Path | None:
    if sys.platform == "darwin":
        return Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"
    if sys.platform.startswith("linux"):
        return Path.home() / ".config/systemd/user" / UNIT
    return None


def status() -> Status:
    file = service_file()
    installed = file is not None and os.path.lexists(file)
    try:
        loaded = installed and _manager().loaded()
    except ManagerUnavailable:
        loaded = None
    state = locks.daemon_state()
    return Status(file, installed, installed_for(), loaded, locks.running_daemon(), "" if state in (locks.LOOKING, locks.WORKING) else state)


def installed_for() -> Path | None:
    """The home the installed service works for. None: no service, or not one of Chronicle's."""
    file = service_file()
    if file is None or not os.path.lexists(file):
        return None
    try:
        command, env = _manager().parse(file.read_bytes())
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if command[-1:] != ["daemon"]:
        return None
    if env.get("CHRONICLE_HOME"):
        return Path(env["CHRONICLE_HOME"])
    # Written by 0.12.x, which did not record the home.
    if Path(command[0]).name != "chronicle":
        return None
    root = re.fullmatch(r"(/.+)/runtime/chronicle", command[0])
    return Path(root[1]) if root else Path.home() / ".chronicle"


def given() -> dict[str, str]:
    """The environment that the installed service of this home has, {} without one."""
    return _manager().parse(service_file().read_bytes())[1] if is_ours() else {}


def is_ours() -> bool:
    found = installed_for()
    return found is not None and os.path.realpath(found) == os.path.realpath(paths.home())


def problems() -> list[str]:
    """What `doctor` should report about the service."""
    now = status()
    if now.trouble:
        return [f"The daemon runs (process {now.pid}), but records nothing: {now.trouble}"]
    if now.file is None or not now.installed:
        return []
    if not is_ours():
        whose = (f"belongs to the Chronicle in {now.home}. To use this one instead, run `{_off(now.home)}`" if now.home else
                 "was not written by Chronicle. To use Chronicle's, move it away")
        return [f"The service file {now.file} {whose}, then run `chronicle service on`."]
    found = []
    program = Path(_manager().parse(now.file.read_bytes())[0][0])
    if not os.access(program, os.X_OK):
        found.append(f"The service starts {program}, which is missing. Run the installer again.")
    if now.loaded is False:
        found.append("The service is installed but not loaded. Run `chronicle service on`.")
    elif now.pid is None:
        found.append(("The service is loaded but no daemon is running." if now.loaded else
                      "No daemon is running, and from here the service manager cannot be asked why.")
                     + f" See {paths.daemon_log()}, then run `chronicle service on`.")
    return found


# --- Turning it on and off ---

def turn_on(keep_environment: bool = False) -> int:
    """Install or refresh the service, restart the daemon and return its process id.

    `keep_environment` is for upgrades: what the installed service was given and
    this environment lacks stays, and so do the sessions that it looks at.
    """
    manager = _manager()
    _refuse_foreign()
    check_files()
    manager.check()
    write_file(keep_environment)
    stop()
    return start()


def turn_off() -> bool:
    """Stop the daemon and remove the service. False if there was no service."""
    _refuse_foreign()
    stop()
    file = service_file()
    if file is None or not os.path.lexists(file):
        return False
    try:
        file.unlink()
        _manager().forget()
    except OSError as error:
        raise ServiceError(f"cannot remove {file}: {paths.told(error)}") from error
    return True


def write_file(keep_environment: bool = False) -> Path:
    _refuse_foreign()
    manager = _manager()
    file = service_file()
    env = environment()
    if keep_environment and file.exists():
        before = manager.parse(file.read_bytes())[1]
        path = [*env["PATH"].split(os.pathsep), *before.get("PATH", "").split(os.pathsep)]
        env = before | env | {"PATH": os.pathsep.join(dict.fromkeys(filter(None, path)))}
        if "CHRONICLE_HOME" in before:  # else 0.12 wrote it, which did not record all of these
            env = {name: value for name, value in env.items() if name not in _WATCHED or name in before}
            env |= {name: before[name] for name in _WATCHED if name in before}
    content = manager.render(command(), env)
    paths.make_dir(paths.home())
    try:
        paths.make_dir(file.parent)
        paths.write_atomic(file, content)
    except OSError as error:
        raise ServiceError(f"cannot write {file}: {paths.told(error, file.parent)}") from error
    return file


def stop() -> None:
    """Stop this home's daemon, also one that no service manager started."""
    if is_ours():
        try:
            _manager().stop()
        except ManagerUnavailable:
            pass
    _stop_process()


def start() -> int:
    """Start the installed service and return the daemon's process id once it has looked at the sessions. status() knows what it found."""
    manager = _manager()
    manager.check()
    log, begin = _begin_log()
    manager.start(service_file())
    return _wait_until_it_works(log, begin)


def check_files(*files: Path) -> None:
    """Refuse when something else made one of these, or of all that the daemon writes into."""
    for file in files or (paths.daemon_log(), paths.daemon_pid()):
        if os.path.exists(file) and file.stat().st_size and not belongings.is_ours(file):
            raise ServiceError(f"{file} was not written by Chronicle. Move it away and try again.")


def _begin_log() -> tuple[Path, int]:
    """The log, which is marked as Chronicle's before a program that may not even start writes into it, and where it ends now."""
    log = paths.daemon_log()
    check_files(log)
    with open(log, "ab", opener=paths.private) as file:
        if not file.tell():
            file.write(log_line("This is the log of Chronicle's daemon.").encode())
        return log, file.tell()


def log_line(text: str) -> str:
    return f"{time.strftime('%Y-%m-%d %H:%M:%S')} {paths.LOG_MARK}{text}\n"


@dataclass(frozen=True)
class Before:
    """How the background work of this home was, for putting it back."""
    file: bytes | None   # None: the account has no service, or one that is not of this home
    running: bool        # by the service manager
    by_hand: bool        # a daemon that the service manager did not start, or cannot start again from here
    pid: int | None


def remember() -> Before:
    now = status()
    ours = is_ours()
    running = bool(ours and now.loaded)
    return Before(now.file.read_bytes() if ours else None, running, now.pid is not None and not running, now.pid)


def put_back(before: Before) -> None:
    if remember() == before:
        return
    if before.file is not None:
        stop()
        if not service_file().exists() or service_file().read_bytes() != before.file:  # it may be in a folder that cannot be written to
            paths.write_atomic(service_file(), before.file)
        if before.running:
            start()
    elif is_ours():
        turn_off()
    if before.by_hand and locks.running_daemon() is None:
        start_by_hand()


def start_by_hand() -> int:
    """Start a daemon without the service manager, in the background, and return its process id."""
    oldest = paths.runtime_dir() / "chronicle"
    log, begin = _begin_log()
    with open(log, "ab", opener=paths.private) as out:
        subprocess.Popen([str(oldest), "daemon"] if oldest.exists() and not (paths.runtime_dir() / "current").exists() else command(),
                         env=os.environ | {"CHRONICLE_HOME": str(paths.home())}, cwd=Path.home(), stdin=subprocess.DEVNULL,
                         stdout=out, stderr=out, start_new_session=True)
    return _wait_until_it_works(log, begin)


def command() -> list[str]:
    if not getattr(sys, "frozen", False):
        return [sys.executable, "-m", "chronicle", "daemon"]
    program = paths.runtime_dir() / "current" / "chronicle"
    if not program.exists():
        raise ServiceError(f"{program} is missing. Run the installer first.")
    return [str(program), "daemon"]


def environment() -> dict[str, str]:
    """What the daemon gets: a service manager starts it without the user's shell setup."""
    env = {name: value for name, value in os.environ.items() if _CARRIED.fullmatch(name) and value}
    if "CLAUDE_CONFIG_DIR" in env:
        env["CLAUDE_CONFIG_DIR"] = str(paths.claude_root())
    given = [part for part in os.environ.get("PATH", "").split(os.pathsep) if os.path.isabs(part)]
    env["PATH"] = os.pathsep.join(dict.fromkeys([*given, "/usr/bin", "/bin", "/usr/sbin", "/sbin"]))
    env["HOME"] = str(Path.home())
    env["CHRONICLE_HOME"] = str(paths.home())
    return env


def _refuse_foreign() -> None:
    file = service_file()
    if file is None or not os.path.lexists(file) or is_ours():
        return
    owner = installed_for()
    if owner:
        raise ServiceError(f"The background service of this account works for the Chronicle in {owner}, not for this one. "
                           f"`{_off(owner)}` turns it off.")
    raise ServiceError(f"{file} was not written by Chronicle. Move it away and try again.")


def _off(home: Path) -> str:
    """The command that turns off the service of the Chronicle in `home`."""
    return f"CHRONICLE_HOME={shlex.quote(str(home))} chronicle service off"


def _stop_process() -> None:
    pid = locks.running_daemon()
    if pid is None:
        return
    for number, patience in ((signal.SIGTERM, STOP_SECONDS), (signal.SIGKILL, 5.0)):
        try:
            os.kill(pid, number)
        except ProcessLookupError:
            pass
        except PermissionError as error:
            raise ServiceError(f"cannot stop the running daemon (process {pid}): {error}") from error
        if _wait(lambda: locks.running_daemon() != pid, patience):
            return
    raise ServiceError(f"The running daemon (process {pid}) does not stop.")


def _wait_until_it_works(log: Path, begin: int) -> int:
    deadline = time.monotonic() + START_SECONDS
    seen, since = None, 0.0
    while time.monotonic() < deadline:
        pid, state = locks.running_daemon(), locks.daemon_state()
        if pid != seen:
            seen, since = pid, time.monotonic()
        elif pid is not None and state != locks.LOOKING and (state or time.monotonic() - since >= STEADY_SECONDS):
            return pid
        time.sleep(0.1)
    raise ServiceError(f"The daemon did not start.{_new_log_lines(log, begin)}")


def _new_log_lines(log: Path, begin: int) -> str:
    try:
        with log.open("rb") as file:
            file.seek(begin if log.stat().st_size >= begin else 0)
            text = file.read().decode("utf-8", "replace").strip()
    except OSError:
        text = ""
    if text:
        return f" From {log}:\n" + "\n".join(text.splitlines()[-15:])
    paths.check_writable(log.parent)  # on a full disk the daemon cannot say so
    return f" {log} says nothing about it."


def _wait(condition, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)
    return True


# --- The two service managers ---

def _manager():
    if sys.platform == "darwin":
        return _Launchd
    if sys.platform.startswith("linux"):
        return _Systemd
    raise ManagerUnavailable(f"Chronicle has no background service for {sys.platform}.")


def _run(*args: str) -> subprocess.CompletedProcess:
    env = os.environ | {"LC_ALL": "C"}
    session = Path(f"/run/user/{os.getuid()}")
    if args[0] == "systemctl" and session.is_dir() and not _is_mine(env.get("XDG_RUNTIME_DIR")):
        # systemctl finds the user's systemd by these. `su -` and cron set none, a plain `su` leaves those of the user before.
        env["XDG_RUNTIME_DIR"] = str(session)
        env.pop("DBUS_SESSION_BUS_ADDRESS", None)
    try:
        return subprocess.run(args, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              errors="replace", timeout=90)
    except FileNotFoundError as error:
        raise ManagerUnavailable(f"{args[0]} was not found") from error
    except subprocess.TimeoutExpired as error:
        raise ServiceError(f"`{' '.join(args)}` did not finish") from error


def _is_mine(directory: str | None) -> bool:
    try:
        return directory is not None and os.stat(directory).st_uid == os.getuid()
    except OSError:
        return False


def _said(result: subprocess.CompletedProcess) -> str:
    return (result.stderr or result.stdout).strip() or f"exit code {result.returncode}"


class _Launchd:
    BUSY = (5, 37)  # what bootstrap says while an earlier instance is still going away

    @staticmethod
    def _domain() -> str:
        return f"gui/{os.getuid()}"

    @classmethod
    def _target(cls) -> str:
        return f"{cls._domain()}/{LABEL}"

    @classmethod
    def loaded(cls) -> bool:
        result = _run("launchctl", "print", cls._target())
        if result.returncode != 0 and re.search("Could not find domain|Domain does not support", result.stderr):
            raise ManagerUnavailable("nobody is logged in to the desktop of this Mac as this user")
        return result.returncode == 0

    @classmethod
    def check(cls) -> None:
        cls.loaded()

    @classmethod
    def stop(cls) -> None:
        if not cls.loaded():
            return
        result = _run("launchctl", "bootout", cls._target())
        if not _wait(lambda: not cls.loaded(), STOP_SECONDS):
            raise ServiceError(f"launchctl could not stop the service: {_said(result)}")

    @classmethod
    def start(cls, file: Path) -> None:
        _run("launchctl", "enable", cls._target())
        for _ in range(10):
            result = _run("launchctl", "bootstrap", cls._domain(), str(file))
            if result.returncode == 0 or cls.loaded():
                return
            if result.returncode not in cls.BUSY:
                break
            time.sleep(0.5)
        raise ServiceError(f"launchctl did not accept the service: {_said(result)}")

    @staticmethod
    def forget() -> None:
        pass

    @staticmethod
    def render(command: list[str], env: dict[str, str]) -> bytes:
        log = str(paths.daemon_log())
        return plistlib.dumps({
            "Label": LABEL,
            "ProgramArguments": command,
            "EnvironmentVariables": env,
            "WorkingDirectory": str(Path.home()),
            "RunAtLoad": True,
            "KeepAlive": {"SuccessfulExit": False},
            "ExitTimeOut": EXIT_SECONDS,
            "Umask": 0o077,
            "StandardOutPath": log,
            "StandardErrorPath": log,
        }, sort_keys=False)

    @staticmethod
    def parse(content: bytes) -> tuple[list[str], dict[str, str]]:
        try:
            job = plistlib.loads(content)
        except Exception as error:  # expat's error is not a ValueError
            # 0.12.x wrote "&" in a path as it is, which makes the file unreadable.
            old = re.search(rb"<string>(/[^\n]+/chronicle)</string>\s*<string>daemon</string>", content)
            if old:
                return [old[1].decode(), "daemon"], {}
            raise ValueError(str(error)) from error
        return list(job["ProgramArguments"]), dict(job.get("EnvironmentVariables", {}))


class _Systemd:
    @staticmethod
    def _call(*args: str) -> subprocess.CompletedProcess:
        result = _run("systemctl", "--user", *args)
        if result.returncode != 0 and re.search("Failed to connect to|not been booted with systemd", result.stderr):
            raise ManagerUnavailable(f"systemd does not run for this user ({_said(result)})")
        return result

    @classmethod
    def loaded(cls) -> bool:
        shown = cls._call("show", "--property=ActiveState", UNIT).stdout
        return any(f"ActiveState={state}" in shown for state in ("active", "activating", "reloading"))

    @classmethod
    def check(cls) -> None:
        cls._call("show", "--property=Version")

    @classmethod
    def stop(cls) -> None:
        result = cls._call("stop", UNIT)
        if result.returncode != 0 and cls.loaded():
            raise ServiceError(f"systemctl could not stop the service: {_said(result)}")

    @classmethod
    def start(cls, file: Path) -> None:
        # By its path, because this systemd may look for units in another folder than ours. It makes links there then.
        for args in (("daemon-reload",), ("reset-failed", UNIT), ("enable", str(file)), ("restart", UNIT)):
            result = cls._call(*args)
            if result.returncode != 0 and args[0] != "reset-failed":
                raise ServiceError(f"systemctl {args[0]} failed: {_said(result)}")

    @classmethod
    def forget(cls) -> None:
        with contextlib.suppress(ManagerUnavailable):
            cls._call("disable", UNIT)
            cls._call("daemon-reload")
        wants = service_file().parent / "default.target.wants"  # what is left when systemd cannot be asked
        (wants / UNIT).unlink(missing_ok=True)
        with contextlib.suppress(OSError):
            wants.rmdir()

    @classmethod
    def render(cls, command: list[str], env: dict[str, str]) -> bytes:
        if re.search(r"""["'\\]""", command[0]):
            raise ServiceError(f"systemd starts no program with a quote or backslash in its path: {command[0]}")
        log = _plain(paths.daemon_log())
        lines = [
            "[Unit]",
            "Description=Chronicle, a record of Claude Code sessions",
            "",
            "[Service]",
            # systemd replaces variables in the arguments, not in the program's path.
            "ExecStart=" + " ".join(_quoted(part) for part in [command[0], *(a.replace("$", "$$") for a in command[1:])]),
            *("Environment=" + _quoted(f"{name}={value}") for name, value in env.items()),
            f"WorkingDirectory={_plain(Path.home())}",
            f"StandardOutput=append:{log}",
            f"StandardError=append:{log}",
            "UMask=0077",
            "Restart=on-failure",
            "RestartSec=10",
            f"TimeoutStopSec={EXIT_SECONDS}",
            "",
            "[Install]",
            "WantedBy=default.target",
        ]
        return os.fsencode("\n".join(lines) + "\n")  # the bytes of a path are the same in every locale

    @staticmethod
    def parse(content: bytes) -> tuple[list[str], dict[str, str]]:
        text = os.fsdecode(content)
        start = re.search(r"^ExecStart=(.+)$", text, re.M)
        if not start:
            raise ValueError("no ExecStart")
        old = re.fullmatch(r"([^\"]+/chronicle) daemon", start[1])  # 0.12.x did not quote
        program, *arguments = [old[1], "daemon"] if old else _unquoted(start[1])
        assignments = [part for line in re.findall(r"^Environment=(.+)$", text, re.M) for part in _unquoted(line)]
        return [program, *(a.replace("$$", "$") for a in arguments)], dict(part.split("=", 1) for part in assignments if "=" in part)


def _plain(path: Path) -> str:
    """A path in a unit setting that takes the rest of the line as it is."""
    _refuse_control(str(path))
    return str(path).replace("%", "%%")


def _quoted(text: str) -> str:
    _refuse_control(text)
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'


def _unquoted(line: str) -> list[str]:
    parts = re.findall(r'"((?:[^"\\]|\\.)*)"|(\S+)', line)
    return [(re.sub(r"\\(.)", r"\1", quoted) if quoted else bare).replace("%%", "%") for quoted, bare in parts]


def _refuse_control(text: str) -> None:
    if re.search(r"[\x00-\x1f\x7f]", text):
        raise ServiceError(f"a service file cannot hold this value: {text!r}")
