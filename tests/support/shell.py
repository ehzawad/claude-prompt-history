"""The real command in its own process and HOME, with pipes or in a terminal.

    shell = Shell(tmp_path)              # shell.home holds invented sessions, shell.claude is the fake
    done = shell("list", "--all")        # .code, .out, .err
    screen = shell.terminal("process")   # .code, .out: all that was written, .lines: what the screen shows at the end

CHRONICLE_TEST_PROGRAM names a packed program to try instead of this code.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import pty
import re
import select
import signal
import struct
import subprocess
import sys
import termios
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.support.computer import MANAGER, script
from tests.support.fake_claude import FakeClaude
from tests.support.sessions import Home, Session

REPO = Path(__file__).resolve().parents[2]
PACKED = os.environ.get("CHRONICLE_TEST_PROGRAM")
from_source = pytest.mark.skipif(bool(PACKED), reason="a packed program does this only where it was installed")
PROGRAM = [PACKED] if PACKED else [sys.executable, "-X", "utf8", "-m", "chronicle"]  # as packaging/build.sh packs it


@dataclass(frozen=True)
class Done:
    code: int
    out: str
    err: str = ""

    @property
    def lines(self) -> list[str]:
        """What a screen would show: a line that is written again replaces what stood there."""
        return [re.sub(r"\x1b\[K", "", re.split(r"\r(?=.)", line)[-1]).rstrip("\r") for line in self.out.replace("\r\n", "\n").split("\n")]


@dataclass(frozen=True)
class Measured(Done):
    seconds: float = 0.0
    megabytes: float = 0.0


# On Linux a process begins with the memory that the one which started it had at most, so a small one stands between.
_MEASURE = """
import json, os, sys, time
begun = time.monotonic()
pid = os.posix_spawn(sys.argv[2], sys.argv[2:], os.environ)
_, status, used = os.wait4(pid, 0)
with open(sys.argv[1], "w") as file:
    json.dump([os.waitstatus_to_exitcode(status), time.monotonic() - begun, used.ru_maxrss / (1 << 20 if sys.platform == "darwin" else 1 << 10)], file)
"""


class Shell:
    def __init__(self, root: Path):
        self.root = root
        self.home = Home(root)
        self.home.tasks = root / "tmp" / f"claude-{os.getuid()}"
        self.chronicle = root / "home/.chronicle"
        self.claude = FakeClaude(root)
        self.manager = root / "manager"  # what the service manager knows, see tests/support/computer.py
        for directory in (root / "home", self.manager):
            directory.mkdir()
        for name in ("launchctl", "systemctl"):
            script(root / "bin" / name, MANAGER)
        (root / "home/chronicle").symlink_to(REPO / "chronicle")  # the service runs `python -m chronicle` in HOME
        self.env = {
            "HOME": str(root / "home"), "PATH": f"{self.claude.bin}:{root / 'bin'}:/usr/bin:/bin:/usr/sbin:/sbin", "BROWSER": "true",
            "CLAUDE_CONFIG_DIR": str(self.home.root), "CLAUDE_CODE_TMPDIR": str(root / "tmp"), "TMPDIR": str(root),
            "FAKE_STATE": str(self.manager), "LANG": "en_US.UTF-8", "TERM": "xterm", "PYTHONPATH": str(REPO), "PYTHONDONTWRITEBYTECODE": "1"}

    # --- What there is ---

    def session(self, folder: str, prompt: object = "Which seeds do we have?", reply: str = "Beans and peas.", hours: float = 24, **options) -> Session:
        """A finished session that ran in this folder and was last written to so long ago."""
        session = self.home.session(project=re.sub("[^a-zA-Z0-9]", "-", folder), **options)
        session.main.prompt(prompt)
        session.main.reply(reply)
        return self.settle(session, folder, hours)

    def settle(self, session: Session, folder: str = "/work/garden", hours: float = 24) -> Session:
        session.main.path.write_text(session.main.path.read_text().replace('"cwd":"/work/garden"', f'"cwd":"{folder}"'))
        at = time.time() - hours * 3600
        for top in (self.home.root, self.home.tasks):
            for path in top.rglob("*") if top.exists() else ():
                if session.id in str(path):
                    os.utime(path, (at, at))
        return session

    def without_claude(self) -> None:
        self.claude.command.unlink()

    def shut_down(self) -> None:
        """End the background service, if a test turned it on."""
        job = self.manager / "job.json"
        if job.exists():
            with contextlib.suppress(ProcessLookupError):
                os.kill(json.loads(job.read_text())["pid"], signal.SIGKILL)

    # --- What the user does ---

    def start(self, *words: object, **options) -> subprocess.Popen:
        env = self.env | options.pop("env", {})
        return subprocess.Popen([*options.pop("by", ()), *PROGRAM, *map(str, words)], cwd=options.pop("cwd", self.root),
                                env={name: value for name, value in env.items() if value is not None}, start_new_session=True, **options)

    def __call__(self, *words: object, input: str = "", **options) -> Done:
        process = self.start(*words, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **options)
        try:
            out, err = process.communicate(input.encode(), timeout=60)
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
        return Done(process.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace"))

    def measured(self, *words: object, patience: float = 600) -> Measured:
        """Run a command and say how long it took and how much memory it had at most. `.out` also holds the errors."""
        used = self.root / "measured"
        used.unlink(missing_ok=True)
        process = self.start(*words, by=[sys.executable, "-I", "-S", "-c", _MEASURE, used], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT)
        try:
            output, _ = process.communicate(timeout=patience)
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
        code, seconds, megabytes = json.loads(used.read_text())
        return Measured(code, output.decode(), "", seconds, megabytes)

    def terminal(self, *words: object, columns: int = 80, typed: str = "", interrupt: Callable[[str], bool] | None = None,
                 again: Callable[[str], bool] | None = None, patience: float = 60, **options) -> Done:
        """Run in a terminal of so many columns. Ctrl-C is typed once `interrupt` says so about the output so far, and then `again`."""
        ours, theirs = pty.openpty()
        fcntl.ioctl(theirs, termios.TIOCSWINSZ, struct.pack("HHHH", 40, columns, 0, 0))
        process = self.start(*words, stdin=theirs, stdout=theirs, stderr=theirs, preexec_fn=_take_terminal, **options)
        os.close(theirs)
        os.write(ours, typed.encode())
        out, deadline = b"", time.monotonic() + patience
        while time.monotonic() < deadline:
            if not select.select([ours], [], [], 0.05)[0]:
                if process.poll() is not None:
                    break
                continue
            try:
                part = os.read(ours, 65536)
            except OSError:  # Linux says so when the other side is closed
                break
            if not part:
                break
            out += part
            if interrupt and interrupt(out.decode("utf-8", "replace")):
                if b"Type yes" in out.rpartition(b"\n")[2]:
                    time.sleep(0.3)  # nobody types faster, and Python's input() loses a Ctrl-C between its question and its wait for the answer
                os.write(ours, b"\x03")
                interrupt, again = again, None
        os.close(ours)
        if process.poll() is None and time.monotonic() >= deadline:
            os.killpg(process.pid, signal.SIGKILL)
        return Done(process.wait(10), out.decode("utf-8", "replace"))


def _take_terminal() -> None:
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)
