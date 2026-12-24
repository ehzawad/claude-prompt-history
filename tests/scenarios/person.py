"""Somebody with a computer, Claude Code and an installed Chronicle, all in a temporary directory.

    person = Person(tmp_path)
    person.installs()                          # install.sh, as downloaded from a release
    session = person.works("Plant beans")      # a session of Claude Code, written to a day ago
    done = person("process")                   # .code, .out, .err of the installed `chronicle`

Only Chronicle is real. `claude`, `curl` and the service manager are pretend (tests/support). The release
holds this source code, or the packed program where CHRONICLE_TEST_RELEASE names the directory that
packaging/build.sh wrote. Everything else is the same for both.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import chronicle
from tests.support.computer import MANAGER, REPO, TARGETS, Computer, script, wait_for
from tests.support.fake_claude import FakeClaude
from tests.support.sessions import Home, Session
from tests.support.shell import Done, Shell

RELEASE = os.environ.get("CHRONICLE_TEST_RELEASE")
OLD_RELEASE = os.environ.get("CHRONICLE_TEST_OLD_RELEASE")
PLATFORM = "darwin" if sys.platform == "darwin" else "linux"
VERSION = chronicle.__version__

# On Linux a process begins with the memory that the one which started it had at most, so a small one stands between.
_MEASURE = """
import json, os, sys, time
begun = time.monotonic()
pid = os.posix_spawn(sys.argv[2], sys.argv[2:], os.environ)
_, status, used = os.wait4(pid, 0)
with open(sys.argv[1], "w") as file:
    json.dump([os.waitstatus_to_exitcode(status), time.monotonic() - begun, used.ru_maxrss / (1 << 20 if sys.platform == "darwin" else 1 << 10)], file)
"""

# The program of a release that is made from this source code. `CHANGE` is what is different in it.
_PROGRAM = """
import os, sys
sys.dont_write_bytecode = True
sys.path.insert(0, REPO)
sys.frozen, sys.executable = True, os.path.realpath(__file__)
import chronicle
chronicle.__version__ = VERSION
exec(CHANGE)
from chronicle import _entrypoint
raise SystemExit(_entrypoint.main())
"""
DOES_NOT_START = "if sys.argv[1:] == ['daemon']: sys.exit('the new daemon cannot start')"


_TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z")


def _iso(at: datetime) -> str:
    return at.isoformat(timespec="milliseconds").replace("+00:00", "Z")


class ClaudeFiles(Home):
    """What Claude Code keeps in ~/.claude and in the directory for temporary files."""

    def __init__(self, root: Path, tasks: Path):
        self.root, self.tasks, self.projects = root, tasks, root / "projects"
        self.projects.mkdir(parents=True)
        self._seed = 0

    def session(self, hours: float = 24, **options) -> Session:
        """A new session, begun so many hours ago by the real clock, which tells Chronicle what still runs."""
        made = super().session(**options)
        made.clock = datetime.now(UTC) - timedelta(hours=hours)
        return made


class Person(Shell):
    """Shell knows how to type a command. Here it is the one that install.sh put in place, in a HOME like any other."""

    def __init__(self, root: Path):
        root.mkdir(parents=True, exist_ok=True)
        self.root = root
        self.computer = Computer(root, PLATFORM)
        self.chronicle, self.command = self.computer.chronicle, self.computer.command
        self.home = ClaudeFiles(self.computer.home / ".claude", root / "tmp" / f"claude-{os.getuid()}")
        self.claude = FakeClaude(root)
        self._claude_command = self.claude.command.read_text()
        (self.computer.bin / "claude").unlink()
        for manager in ("launchctl", "systemctl"):  # the real ones do not pass on which signals their caller ignores
            script(self.computer.bin / manager, "import signal\n[signal.signal(number, signal.SIG_DFL) for number in (1, 2, 15)]\n" + MANAGER)
        self.computer.env |= {"PATH": f"{self.claude.bin}:{self.command.parent}:{self.computer.env['PATH']}",
                              "CLAUDE_CODE_TMPDIR": str(root / "tmp"), "TERM": "xterm"}
        self.env = self.computer.env

    # --- Installing ---

    def release(self, version: str = VERSION, change: str = "", latest: bool = True) -> None:
        """Publish a release. The packed program is used for its own version, when nothing is changed in it."""
        directory = self.computer.releases / f"v{version}"
        if RELEASE and version == VERSION and not change:
            shutil.copytree(RELEASE, directory)
        else:
            name = f"chronicle-{TARGETS[PLATFORM]}"
            program = script(directory / "build" / name / "chronicle", _PROGRAM, REPO=str(REPO), VERSION=version, CHANGE=change)
            archive = directory / f"{name}.tar.gz"
            with tarfile.open(archive, "w:gz") as tar:
                tar.add(program.parent, name)
            archive.with_name(f"{archive.name}.sha256").write_text(f"{hashlib.sha256(archive.read_bytes()).hexdigest()}  {archive.name}\n")
            (directory / "install.sh").write_text((REPO / "install.sh").read_text().replace('RELEASE=""', f'RELEASE="v{version}"'))
        if latest:
            link = self.computer.releases / "latest"
            link.unlink(missing_ok=True)
            link.symlink_to(directory.name)

    def runs_installer(self, *options: str, **env: str) -> Done:
        """`bash install.sh` with the file that belongs to the latest release."""
        done = self.computer.run("/bin/bash", self.computer.releases / "latest/install.sh", *options, **env)
        return Done(done.returncode, done.stdout, done.stderr)

    def installs(self, *options: str, **env: str) -> Done:
        """Chronicle from its first release, without the background service unless `service` is among the options."""
        self.release()
        done = self.runs_installer(*(option for option in options or ("--no-service",) if option != "service"), **env)
        assert done.code == 0, done.out + done.err
        return done

    def start(self, *words: object, **options) -> subprocess.Popen:
        env = self.env | options.pop("env", {})
        return subprocess.Popen([str(self.command), *map(str, words)], cwd=options.pop("cwd", self.root),
                                env={name: value for name, value in env.items() if value is not None}, start_new_session=True, **options)

    def measured(self, *words: object, patience: float = 600) -> Measured:
        """Run a command and say how long it took and how much memory it had at most. `.out` also holds the errors."""
        used = self.root / "measured"
        used.unlink(missing_ok=True)
        process = subprocess.Popen([sys.executable, "-I", "-S", "-c", _MEASURE, used, self.command, *map(str, words)], cwd=self.root, env=self.env,
                                   start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        try:
            output, _ = process.communicate(timeout=patience)
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
        code, seconds, megabytes = json.loads(used.read_text())
        return Measured(code, output.decode(), "", seconds, megabytes)

    # --- Claude Code ---

    def works(self, prompt: object, reply: str = "It is done.", folder: str = "/work/garden", hours: float = 24, **options) -> Session:
        """One prompt and one answer in this folder, so many hours ago."""
        session = self.home.session(hours, project=re.sub("[^a-zA-Z0-9]", "-", folder), **options)
        session.main.prompt(prompt)
        session.main.reply(reply)
        return self.settle(session, folder, hours)

    def goes_on(self, session: Session, prompt: object, reply: str = "", hours: float = 24, days: float = 0) -> None:
        """The same session again: `claude --resume`, so many days after its last row."""
        session.clock += timedelta(days=days)
        session.main.prompt(prompt)
        session.main.reply(reply or f"That is done too, at {session.clock:%H:%M:%S}.")
        self.settle(session, hours=hours)

    def ended(self, session: Session, seconds: float) -> None:
        """Move all rows of a session that was not recorded yet, so that the last one is this old."""
        moved = datetime.now(UTC) - timedelta(seconds=seconds) - session.clock
        session.clock += moved
        for path in (session.main.path, *(path for path in session.dir.rglob("*") if path.is_file())):
            path.write_text(_TIME.sub(lambda found: _iso(datetime.fromisoformat(found[0]) + moved), path.read_text()))
        self.settle(session, hours=seconds / 3600)

    def has_claude(self) -> None:
        self.claude.command.write_text(self._claude_command)
        self.claude.command.chmod(0o755)

    def claude_summarizes(self, text: str) -> None:
        """From now on every summary says this everywhere."""
        self.claude.answer = {"title": text, "outcome": text, "what_happened": [text], "decisions": [
            {"what": text, "why": text, "alternatives": [text], "evidence": []}], "open_items": [text]}

    def claude_tells(self, text: str, session: str) -> None:
        """What `chronicle story` gets. The text rests on this session."""
        cited = {"sessions": [session[:8]]}
        self.claude.answer = {
            "overview": text, "chapters": [{"title": text, "paragraphs": [{"text": text, **cited}]}],
            "turning_points": [{"what": text, "why": text, **cited}], "still_open": [{"what": text, **cited}]}

    def claude_observes(self, text: str) -> None:
        """What `chronicle insight` gets. The figure f1 always exists."""
        self.claude.answer = {"observations": [{"title": text, "text": text, "figures": ["f1"]}]}

    def claude_says(self, *events: dict | str, code: int = 0) -> None:
        """Another version of `claude`, which answers every call with these lines. Words that explain a failure go to stderr."""
        said = "".join(f"cat {'>&2 ' if code and isinstance(event, str) else ''}<<'END'\n"
                       f"{event if isinstance(event, str) else json.dumps(event)}\nEND\n" for event in events)
        self.claude.command.write_text(self._claude_command.replace(
            "exec ", f"cat >/dev/null; echo call >>{self.claude.state}/other-calls\n{said}exit {code}\n", 1))

    def calls_of_other_claude(self) -> int:
        log = self.claude.state / "other-calls"
        return len(log.read_text().splitlines()) if log.exists() else 0

    # --- What Chronicle keeps ---

    def stored(self, session: Session | str) -> Path:
        """The one directory of a session."""
        directory, = self.chronicle.glob(f"sessions/*/{session if isinstance(session, str) else session.id}")
        return directory

    def is_stored(self, session: Session) -> bool:
        return bool(list(self.chronicle.glob(f"sessions/*/{session.id}")))

    def page(self, session: Session) -> str:
        return (self.stored(session) / "detail.html").read_text()

    def record(self, session: Session) -> list[dict]:
        """Every line of a record."""
        with gzip.open(self.stored(session) / "record.jsonl.gz") as lines:
            return [json.loads(line) for line in lines]

    def summaries(self) -> list[Path]:
        return sorted(self.chronicle.glob("sessions/*/*/summary.json"))

    def log(self) -> str:
        return (self.chronicle / "daemon.log").read_text()

    wait_for = staticmethod(wait_for)

    def shut_down(self) -> None:
        self.computer.shut_down()


@dataclass(frozen=True)
class Measured(Done):
    seconds: float = 0.0
    megabytes: float = 0.0
