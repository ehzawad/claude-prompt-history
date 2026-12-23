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
PROGRAM = [PACKED] if PACKED else [sys.executable, "-m", "chronicle"]


@dataclass(frozen=True)
class Done:
    code: int
    out: str
    err: str = ""

    @property
    def lines(self) -> list[str]:
        """What a screen would show: a line that is written again replaces what stood there."""
        return [re.sub(r"\x1b\[K", "", re.split(r"\r(?=.)", line)[-1]).rstrip("\r") for line in self.out.replace("\r\n", "\n").split("\n")]


class Shell:
    def __init__(self, root: Path):
        self.root = root
        self.home = Home(root)
        self.home.tasks = root / "tmp" / f"claude-{os.getuid()}"
        self.chronicle = root / "home/.chronicle"
        self.claude = FakeClaude(root)
        command = self.claude.command
        command.write_text(command.read_text().replace("\nexec ", "\n" + _ANSWERS.format(state=self.claude.state) + "exec ", 1))
        self.signed_in()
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

    def signed_in(self, yes: bool = True) -> None:
        (self.claude.state / "auth").write_text('{"loggedIn": true, "authMethod": "claude.ai"}' if yes else '{"loggedIn": false}')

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
        return subprocess.Popen([*PROGRAM, *map(str, words)], cwd=options.pop("cwd", self.root),
                                env={name: value for name, value in env.items() if value is not None}, start_new_session=True, **options)

    def __call__(self, *words: object, input: str = "", **options) -> Done:
        process = self.start(*words, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **options)
        try:
            out, err = process.communicate(input.encode(), timeout=60)
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
        return Done(process.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace"))

    def terminal(self, *words: object, columns: int = 80, typed: str = "", interrupt: Callable[[str], bool] | None = None,
                 patience: float = 60, **options) -> Done:
        """Run in a terminal of so many columns. Ctrl-C is typed once `interrupt` says so about the output so far."""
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
                os.write(ours, b"\x03")
                interrupt = None
        os.close(ours)
        if process.poll() is None and time.monotonic() >= deadline:
            os.killpg(process.pid, signal.SIGKILL)
        return Done(process.wait(10), out.decode("utf-8", "replace"))


# What else than a call is asked of `claude`.
_ANSWERS = '''case "$1" in
    --version) echo "2.1.357 (Claude Code)"; exit ;;
    auth) cat {state}/auth; grep -q true {state}/auth; exit ;;
esac
'''


def _take_terminal() -> None:
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)
