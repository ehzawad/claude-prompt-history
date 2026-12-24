"""A pretend computer for the install, service, update and uninstall tests.

It has its own HOME, and its own launchctl, systemctl, curl, claude and uname
that come first on PATH. The two service managers really start the daemon, the
way the real ones do: from the service file alone, without the user's shell.
"""
from __future__ import annotations

import hashlib
import json
import os
import plistlib
import shutil
import signal
import subprocess
import sys
import tarfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
RELEASES = "https://github.com/ehzawad/claude-prompt-history/releases"
TARGETS = {"darwin": "darwin-arm64", "linux": "linux-x86_64"}
UNAMES = {"darwin": ("Darwin", "arm64"), "linux": ("Linux", "x86_64")}

MANAGER = r'''
import json, os, plistlib, re, shlex, signal, subprocess, sys, time
from pathlib import Path

state = Path(os.environ["FAKE_STATE"])
job_file, unit_cache = state / "job.json", state / "unit-seen-at-daemon-reload"
name, args = Path(sys.argv[0]).name, sys.argv[1:]
with (state / "calls.log").open("a") as log:
    log.write(" ".join([name, *args]) + "\n")

def flag(text):
    return (state / text).exists()

def say(code, text):
    print(text, file=sys.stderr)
    sys.exit(code)

def job():
    return json.loads(job_file.read_text()) if job_file.exists() else None

def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return "Z" not in subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout

def launch(command, env, cwd, log):
    if flag("hang"):
        (state / "hanging").touch()
        time.sleep(60)
    out = open(log, "ab")
    process = subprocess.Popen(command, env={"USER": "someone", **env}, cwd=cwd, stdin=subprocess.DEVNULL,
                               stdout=out, stderr=out, start_new_session=True)
    job_file.write_text(json.dumps({"pid": process.pid}))

def end():
    pid = job()["pid"]
    if alive(pid):
        os.kill(pid, signal.SIGTERM)
    for _ in range(100):
        if not alive(pid):
            break
        time.sleep(0.05)
    job_file.unlink()

def launchctl(verb, *rest):
    if flag("no-manager"):
        say(112, "Bad request.\nCould not find domain for user gui: 501")
    if verb == "print":
        if not job():
            say(113, 'Bad request.\nCould not find service "com.chronicle.daemon" in domain for user gui: 501')
        print("state = running")
    elif verb == "bootout":
        if not job():
            say(3, "Boot-out failed: 3: No such process")
        end()
    elif verb == "bootstrap":
        busy = state / "busy"
        if busy.exists():
            busy.unlink()
            say(5, "Bootstrap failed: 5: Input/output error")
        if flag("reject") or job():
            say(5, "Bootstrap failed: 5: Input/output error")
        plist = plistlib.loads(Path(rest[1]).read_bytes())
        launch(plist["ProgramArguments"], plist["EnvironmentVariables"], plist["WorkingDirectory"], plist["StandardOutPath"])
    elif verb != "enable":
        say(64, "unexpected: " + verb)

def expand(text):
    return re.sub("%(.)", lambda found: "%" if found[1] == "%" else "<specifier>", text)

def unit_words(text, key):
    return [expand(w) for line in text.splitlines() if line.startswith(key + "=")
            for w in shlex.split(line.split("=", 1)[1])]

def reload(unit):
    unit_cache.write_text(unit.read_text()) if unit.exists() else unit_cache.unlink(missing_ok=True)

def begin(unit):
    if flag("reject"):
        say(1, "Job for chronicle-daemon.service failed.")
    if not unit_cache.exists():  # systemd reads a unit when it is first asked for it, and again only when told to
        reload(unit)
    if not unit_cache.exists():
        say(5, "Failed to start chronicle-daemon.service: Unit chronicle-daemon.service not found.")
    text = unit_cache.read_text()
    program, *arguments = unit_words(text, "ExecStart")
    if set(program) & set("\"'\\"):  # as systemd 259 does
        say(1, "Unit chronicle-daemon.service has a bad unit file setting.")
    env = {"HOME": os.environ["HOME"], **dict(w.split("=", 1) for w in unit_words(text, "Environment"))}
    path = [expand(l.split("=", 1)[1]) for l in text.splitlines() if l.startswith("StandardOutput=append:")]
    launch([program, *(a.replace("$$", "$") for a in arguments)], env, env["HOME"],
           path[0].removeprefix("append:") if path else os.devnull)

def systemctl(user, verb, *rest):
    assert user == "--user"
    if flag("no-manager"):
        say(1, "Failed to connect to bus: No medium found")
    folder = Path(os.environ["HOME"], ".cfg" if flag("other-config") else ".config", "systemd/user")  # by XDG_CONFIG_HOME as the user's systemd has it
    unit = folder / "chronicle-daemon.service"
    link, state = unit.parent / "default.target.wants" / unit.name, "active" if job() else "inactive"
    if verb == "show":
        print("Version=257" if "Version" in rest[0] else "ActiveState=" + state)
    elif verb == "is-active":
        if "--quiet" not in rest:
            print(state)
        sys.exit(0 if job() else 3)
    elif verb == "daemon-reload":
        reload(unit)
    elif verb in ("enable", "disable"):  # both reload by themselves
        given = Path(rest[-1])
        if verb == "enable" and given.is_absolute() and given.parent != folder and given.exists() and not unit.exists():
            folder.mkdir(parents=True, exist_ok=True)
            unit.symlink_to(given)
        if not unit.exists() and not (verb == "disable" and (unit.is_symlink() or link.is_symlink())):
            say(1, f"Failed to {verb} unit: Unit {unit.name} does not exist")
        link.unlink(missing_ok=True)
        if verb == "enable":
            link.parent.mkdir(exist_ok=True)
            link.symlink_to(unit.resolve())
        else:
            if unit.is_symlink():
                unit.unlink()
            if link.parent.is_dir() and not list(link.parent.iterdir()):
                link.parent.rmdir()
        reload(unit)
        if "--now" in rest:
            systemctl(user, "start" if verb == "enable" else "stop", unit.name)
    elif verb == "stop":
        if job():
            end()
    elif verb == "start":
        if not job() or not alive(job()["pid"]):
            begin(unit)
    elif verb == "restart":
        if job():
            end()
        begin(unit)
    elif verb != "reset-failed":
        say(64, "unexpected: " + verb)

try:
    {"launchctl": launchctl, "systemctl": systemctl}[name](*args)
except OSError as error:
    say(1, f"Failed to {args[1]} unit: {error.strerror}")
'''

CURL = r'''
import os, shutil, sys
from pathlib import Path

state, releases = Path(os.environ["FAKE_STATE"]), Path(os.environ["FAKE_RELEASES"])
args = sys.argv[1:]
url = args[-1]
with (state / "calls.log").open("a") as log:
    log.write("curl " + url + "\n")

def fail(code, why):
    print(f"curl: ({code}) {why}", file=sys.stderr)
    sys.exit(0 if "--retry" in args else code)  # as the real curl 8.14 does

if (state / "offline").exists():
    fail(6, "Could not resolve host: github.com")
latest = (releases / "latest").resolve().name
if url == os.environ["FAKE_URL"] + "/latest":
    print(f"{os.environ['FAKE_URL']}/tag/{latest}", end="")
    sys.exit()
path = url.removeprefix(os.environ["FAKE_URL"]).replace("/latest/download/", f"/download/{latest}/")
file = releases / path.removeprefix("/download/")
if not file.is_file():
    fail(22, "The requested URL returned error: 404")
try:
    shutil.copyfile(file, args[args.index("-o") + 1])
except OSError:
    fail(23, "Failure writing output to destination")
'''

# Stands in for the packaged program: the code of this repository plus the parts
# of the command line these tests use, and a daemon that only holds its lock.
PROGRAM = r'''
import fcntl, json, os, signal, subprocess, sys, time
sys.path.insert(0, REPO)
import chronicle
from chronicle import paths, service
chronicle.__version__ = VERSION
service.START_SECONDS, service.STEADY_SECONDS = 4.0, 0.3
sys.frozen, sys.executable, sys.platform = True, os.path.realpath(__file__), PLATFORM

if os.path.basename(sys.argv[0]) != "chronicle-hook":
    verb = sys.argv[1] if len(sys.argv) > 1 else ""
    if verb == "--version":
        print(f"chronicle {VERSION}")
        sys.exit()
    from chronicle import _entrypoint
    _entrypoint._know_our_home()
    if verb == "daemon":
        if DAEMON == "crash":
            print("Traceback: the new daemon cannot start")
            sys.exit(1)
        from chronicle.locks import DaemonLock
        lock = DaemonLock.acquire()
        if lock is None:
            sys.exit("another daemon is running")
        if DAEMON == "trouble":
            lock.tell("The daemon cannot work now: no access to the sessions")
        (paths.home() / "daemon-env.json").write_text(json.dumps({"version": VERSION, **os.environ}))
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        end = time.monotonic() + 120
        while time.monotonic() < end and paths.home().exists():
            time.sleep(0.1)
        sys.exit()
    if verb == "uninstall":
        from chronicle.uninstall import uninstall
        sys.exit(uninstall(purge="--purge" in sys.argv))
    if verb == "update":
        from chronicle.update import update
        sys.exit(update(*sys.argv[2:]))
    if verb == "service":
        service.turn_on() if sys.argv[2] == "on" else service.turn_off()
        sys.exit()
from chronicle._entrypoint import main
sys.exit(main())
'''

OLD_PROGRAM = r'''
import fcntl, os, signal, sys, time
from pathlib import Path
home = Path(os.environ.get("CHRONICLE_HOME") or Path.home() / ".chronicle")
if sys.argv[1:] == ["--version"]:
    print("chronicle 0.12.6")
elif sys.argv[1:] == ["daemon"]:
    fd = os.open(home / "daemon.pid", os.O_CREAT | os.O_WRONLY, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    os.write(fd, str(os.getpid()).encode())
    os.ftruncate(fd, len(str(os.getpid())))
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    end = time.monotonic() + 120
    while time.monotonic() < end and home.exists():
        time.sleep(0.1)
'''


def script(path: Path, body: str, **names: object) -> Path:
    settings = "".join(f"{name} = {value!r}\n" for name, value in names.items())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!{sys.executable}\n{settings}{body}")
    path.chmod(0o755)
    return path


class Computer:
    def __init__(self, root: Path, platform: str = "darwin", home: str = "home"):
        self.root, self.platform = root, platform
        self.home = root / home
        self.chronicle = self.home / ".chronicle"
        self.state = root / "state"
        self.releases = root / "releases"
        self.bin = root / "bin"
        self.command = self.home / ".local/bin/chronicle"
        self.hook = self.home / ".local/bin/chronicle-hook"
        self.settings = self.home / ".claude/settings.json"
        for directory in (self.home / ".claude", self.state, self.releases, self.bin, root / "tmp"):
            directory.mkdir(parents=True)
        for name in ("launchctl", "systemctl"):
            script(self.bin / name, MANAGER)
        script(self.bin / "curl", CURL)
        system, machine = UNAMES[platform]
        for name, body in (("uname", f'[ "$1" = -m ] && echo {machine} || echo {system}'), ("claude", "exit 0"),
                           ("xattr", "exit 0")):
            file = self.bin / name
            file.write_text(f"#!/bin/sh\n{body}\n")
            file.chmod(0o755)
        self.env = {
            "HOME": str(self.home), "PATH": f"{self.bin}:/usr/bin:/bin:/usr/sbin:/sbin", "SHELL": "/bin/zsh",
            "TMPDIR": str(root / "tmp"), "LANG": "en_US.UTF-8", "BROWSER": "true", "PYTHONDONTWRITEBYTECODE": "1",
            "FAKE_STATE": str(self.state), "FAKE_RELEASES": str(self.releases), "FAKE_URL": RELEASES,
        }

    # --- What is on the computer ---

    def release(self, version: str, daemon: str = "ok", latest: bool = True) -> Path:
        """Publish a release; the next install or update can find it."""
        directory = self.releases / f"v{version}"
        name = f"chronicle-{TARGETS[self.platform]}"
        program = script(directory / "build" / name / "chronicle", PROGRAM, REPO=str(REPO), VERSION=version,
                         PLATFORM=self.platform, DAEMON=daemon)
        (program.parent / "_internal").mkdir()
        (program.parent / "_internal/library").write_text("library")
        archive = directory / f"{name}.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(program.parent, name)
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        archive.with_name(archive.name + ".sha256").write_text(f"{digest}  {archive.name}\n")
        installer = (REPO / "install.sh").read_text().replace('RELEASE=""', f'RELEASE="v{version}"')
        (directory / "install.sh").write_text(installer)
        if latest:
            link = self.releases / "latest"
            link.unlink(missing_ok=True)
            link.symlink_to(directory.name)
        return archive

    def set_flag(self, name: str, on: bool = True) -> None:
        (self.state / name).touch() if on else (self.state / name).unlink(missing_ok=True)

    def service_file(self) -> Path:
        return self.home / ("Library/LaunchAgents/com.chronicle.daemon.plist" if self.platform == "darwin"
                            else ".config/systemd/user/chronicle-daemon.service")

    def service_pid(self) -> int | None:
        job = self.state / "job.json"
        return json.loads(job.read_text())["pid"] if job.exists() else None

    def daemon_env(self) -> dict:
        return json.loads((self.chronicle / "daemon-env.json").read_text())

    def calls(self) -> str:
        log = self.state / "calls.log"
        return log.read_text() if log.exists() else ""

    def runtimes(self) -> list[str]:
        return sorted(item.name for item in (self.chronicle / "runtime").iterdir() if item.name != "current")

    # --- What the user does ---

    def run(self, *args, input: str | None = None, **env: str) -> subprocess.CompletedProcess:
        return subprocess.run([str(a) for a in args], env=self.env | env, input=input or "", capture_output=True,
                              text=True, timeout=240, cwd=self.root)

    def install(self, *args, **env: str) -> subprocess.CompletedProcess:
        return self.run("/bin/bash", REPO / "install.sh", *args, **env)

    def old_install(self, service: bool = True) -> dict[str, str]:
        """The state 0.12.6 leaves behind in background mode. Returns the hashes of its data."""
        script(self.chronicle / "runtime/chronicle", OLD_PROGRAM)
        (self.chronicle / "runtime/_internal").mkdir()
        (self.chronicle / "runtime/_internal/library").write_text("old library")
        for name in ("chronicle", "_internal"):
            os.utime(self.chronicle / "runtime" / name, (0, 0))
        self.command.parent.mkdir(parents=True)
        self.command.symlink_to(self.chronicle / "runtime/chronicle")
        self.hook.symlink_to("chronicle")
        data = {
            "projects/tmp-demo/chronicle.md": "# demo\n\n## Uploader retries\n",
            "projects/tmp-demo/sessions/2026-01-01_1000_0a0a0a0a.md": "# Uploader retries\n\n**Session**: 0a0a0a0a\n\nThree attempts.\n",
            ".processed/0a0a0a0a00000001": "",
            ".failed/0a0a0a0a00000002.json": '{"attempts": 2, "terminal": false}\n',
            "events.jsonl": '{"hook_event_name":"Stop","session_id":"0a0a0a0a-0000-4000-8000-000000000001"}\n',
            "events.offset": "84",
            "processing.lock": "",
            "hook-errors.log": "\n--- 2026-01-01T10:00:00Z ---\nTraceback (most recent call last):\n",
            "config.json": json.dumps({"processing_mode": "background" if service else "foreground", "concurrency": 5,
                                       "model": None, "skip_projects": []}, indent=2),
        }
        for name, text in data.items():
            file = self.chronicle / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(text)
        self.old_settings()
        if service:
            self.old_service()
        return self.hashes()

    def hashes(self) -> dict[str, str]:
        """Every file 0.12.x wrote, also config.json, which an upgrade does not need to touch."""
        found = {}
        for top in ("projects", ".processed", ".failed", "events.jsonl", "events.offset", "processing.lock",
                    "hook-errors.log", "config.json"):
            item = self.chronicle / top
            for file in sorted(item.rglob("*")) if item.is_dir() else [item]:
                if file.is_file():
                    found[str(file.relative_to(self.chronicle))] = (
                        f"{hashlib.sha256(file.read_bytes()).hexdigest()} {file.stat().st_mtime_ns}")
        return found

    def old_settings(self) -> None:
        """A settings.json linked from a dotfiles folder, with Chronicle's four hooks among others."""
        hook = {"type": "command", "command": str(self.hook), "args": []}
        content = {
            "permissions": {"allow": ["Bash(ls:*)"]},
            "language": "Türkçe",
            "hooks": {
                "SessionStart": [
                    {"matcher": "startup", "hooks": [{"type": "command", "command": "/opt/tools/chronicle-hook-stats"}]},
                    {"hooks": [hook | {"statusMessage": "Loading chronicle context..."}]}],
                "Stop": [{"hooks": [{"type": "command", "command": "say done"}, hook | {"async": True}]}],
                "UserPromptSubmit": [{"hooks": [hook | {"async": True}]}],
                "SessionEnd": [{"hooks": [hook | {"async": True}]}],
                "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "guard", "args": ["-x"]}]}],
            },
            "statusLine": {"type": "command", "command": "status"},
        }
        real = self.home / "dotfiles/claude-settings.json"
        real.parent.mkdir()
        real.write_text(json.dumps(content, indent=4, ensure_ascii=False) + "\n", "utf-8")
        real.chmod(0o640)
        self.settings.symlink_to(real)

    def old_service(self) -> None:
        program, file = self.chronicle / "runtime/chronicle", self.service_file()
        file.parent.mkdir(parents=True)
        if self.platform == "darwin":
            file.write_bytes(plistlib.dumps({
                "Label": "com.chronicle.daemon", "ProgramArguments": [str(program), "daemon"],
                "WorkingDirectory": str(self.home), "RunAtLoad": True, "KeepAlive": True, "ExitTimeOut": 20,
                "EnvironmentVariables": {"PATH": "/opt/old/bin:/usr/bin:/bin", "HOME": str(self.home)},
                "StandardOutPath": str(self.chronicle / "daemon.log"),
                "StandardErrorPath": str(self.chronicle / "daemon.log")}))
            self.run("launchctl", "bootstrap", "gui/501", file)
        else:
            file.write_text(f"""[Unit]
Description=Decision Chronicle Daemon
After=default.target

[Service]
Type=simple
WorkingDirectory=%h
Environment="PATH=/opt/old/bin:/usr/bin:/bin"
ExecStart={program} daemon
Restart=on-failure
RestartSec=10
TimeoutStopSec=20s
KillMode=control-group

[Install]
WantedBy=default.target
""")
            for verb in (["daemon-reload"], ["enable", "--now", file.name]):
                self.run("systemctl", "--user", *verb)
        wait_for(lambda: self.holder() == self.service_pid())

    def holder(self) -> int | None:
        """The process id in daemon.pid."""
        try:
            return int((self.chronicle / "daemon.pid").read_text().splitlines()[0])
        except (OSError, ValueError, IndexError):
            return None

    def shut_down(self) -> None:
        for pid in {self.service_pid(), self.holder()} - {None}:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        shutil.rmtree(self.chronicle, ignore_errors=True)


def wait_for(condition, seconds: float = 20.0) -> None:
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "waited in vain"
        time.sleep(0.05)
