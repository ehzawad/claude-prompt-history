"""The packed program itself: installed, upgraded from the published 0.12.6, and removed.

Runs only where packaging/build.sh was run before:

    CHRONICLE_TEST_RELEASE=dist [CHRONICLE_TEST_OLD_RELEASE=dir] pytest tests/test_install_frozen.py
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.support.computer import Computer, wait_for

RELEASE = os.environ.get("CHRONICLE_TEST_RELEASE")
OLD_RELEASE = os.environ.get("CHRONICLE_TEST_OLD_RELEASE")
REAL_SERVICE = os.environ.get("CHRONICLE_TEST_REAL_SERVICE")
SESSION = "11111111-1111-4111-8111-111111111111"

pytestmark = pytest.mark.skipif(not RELEASE, reason="needs a built release")


def released_version() -> str:
    return re.search(r'^RELEASE="v(.+)"$', Path(RELEASE, "install.sh").read_text(), re.M)[1]


@pytest.fixture
def pc(tmp_path, request):
    # 0.12.6 could not run its service from a folder with these characters.
    home = "home" if "old_version" in request.node.name else "First & Last"
    computer = Computer(tmp_path / "pc", "darwin" if sys.platform == "darwin" else "linux", home)
    shutil.copytree(RELEASE, computer.releases / f"v{released_version()}")
    (computer.releases / "latest").symlink_to(f"v{released_version()}")
    yield computer
    computer.shut_down()


def write_session(home: Path) -> None:
    """A finished session, old enough to be recorded at once."""
    file = home / ".claude/projects/-work-demo" / f"{SESSION}.jsonl"
    file.parent.mkdir(parents=True)
    common = {"sessionId": SESSION, "cwd": "/work/demo", "version": "2.1.0"}
    rows = [
        {"type": "user", "uuid": "a" * 8, "parentUuid": None, "timestamp": "2026-01-01T10:00:00.000Z",
         "message": {"role": "user", "content": "Add a retry to the uploader"}},
        {"type": "assistant", "uuid": "b" * 8, "parentUuid": "a" * 8, "timestamp": "2026-01-01T10:01:00.000Z",
         "message": {"id": "msg_example", "role": "assistant", "model": "claude-example", "stop_reason": "end_turn",
                     "content": [{"type": "text", "text": "It now tries three times."}],
                     "usage": {"input_tokens": 10, "output_tokens": 5}}},
    ]
    file.write_text("".join(json.dumps(row | common) + "\n" for row in rows))
    os.utime(file, (time.time() - 86400,) * 2)


def recorded(home: Path) -> Path:
    return home / ".chronicle/sessions/-work-demo" / SESSION / "detail.html"


def ok(result: subprocess.CompletedProcess) -> str:
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def test_install_record_uninstall(pc):
    write_session(pc.home)
    said = ok(pc.run("/bin/bash", pc.releases / "latest/install.sh"))
    assert f"Chronicle {released_version()} is installed." in said
    assert ok(pc.run(pc.command, "--version")) == f"chronicle {released_version()}\n"
    assert pc.holder() == pc.service_pid() is not None
    wait_for(recorded(pc.home).exists, 90)
    assert "Add a retry to the uploader" in recorded(pc.home).read_text()

    started = time.monotonic()
    result = pc.run(pc.hook, input='{"hook_event_name": "Stop"}')
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "") and time.monotonic() - started < 5
    assert "latest version" in ok(pc.run(pc.command, "update"))

    ok(pc.run(pc.command, "uninstall", "--purge", input="yes\n"))
    assert pc.service_pid() is None and not pc.chronicle.exists() and not pc.service_file().exists()
    assert not os.path.lexists(pc.command) and not os.path.lexists(pc.hook)


@pytest.mark.skipif(not OLD_RELEASE, reason="needs the published 0.12.6")
def test_upgrade_from_the_published_old_version(pc):
    old = pc.root / "old/download/v0.12.6"
    shutil.copytree(OLD_RELEASE, old)
    pc.settings.write_text(json.dumps({"model": "x", "hooks": {"Stop": [{"hooks": [
        {"type": "command", "command": "say done"}]}]}}, indent=2))
    (pc.home / ".local/bin").mkdir(parents=True)
    shutil.copy(pc.bin / "claude", pc.home / ".local/bin/claude")
    # The pretend curl only knows the new address, so the old installer gets the real one and a local mirror.
    (pc.bin / "curl").rename(pc.root / "curl")
    ok(pc.run("/bin/bash", old / "install.sh", CHRONICLE_VERSION="v0.12.6",
              CHRONICLE_BASE_URL=f"file://{old.parent.parent}"))
    (pc.root / "curl").rename(pc.bin / "curl")
    assert ok(pc.run(pc.command, "--version")) == "chronicle 0.12.6\n"
    ok(pc.run(pc.command, "install-daemon"))
    wait_for(lambda: pc.holder() is not None)
    assert pc.settings.read_text().count("chronicle-hook") == 4
    for name in ("projects/work-demo/chronicle.md", ".processed/x", ".failed/y.json", "events.offset"):
        (pc.chronicle / name).parent.mkdir(parents=True, exist_ok=True)
        (pc.chronicle / name).write_text("old data")
    ok(pc.run(pc.hook, input='{"hook_event_name": "Stop", "session_id": "x"}'))
    before, old_daemon = pc.hashes(), pc.holder()
    assert "events.jsonl" in before
    write_session(pc.home)

    said = ok(pc.run("/bin/bash", pc.releases / "latest/install.sh"))
    assert "Removed 4 hooks" in said
    assert json.loads(pc.settings.read_text()) == {"model": "x", "hooks": {"Stop": [{"hooks": [
        {"type": "command", "command": "say done"}]}]}}
    assert ok(pc.run(pc.command, "--version")) == f"chronicle {released_version()}\n"
    assert pc.holder() == pc.service_pid() not in (None, old_daemon)
    wait_for(recorded(pc.home).exists, 90)
    assert pc.hashes() == before

    ok(pc.run(pc.command, "uninstall", "--purge", input="yes\nno\n"))
    left = pc.hashes()
    assert left == {name: value for name, value in before.items() if name != "config.json"}


@pytest.mark.skipif(not REAL_SERVICE or not os.environ.get("CI"), reason="changes the account it runs in")
def test_real_service():
    home = Path.home()
    chronicle, command = home / ".chronicle", home / ".local/bin/chronicle"
    assert not chronicle.exists() and not os.path.lexists(command)
    mirror = Path(RELEASE).parent / "mirror/download" / f"v{released_version()}"
    shutil.copytree(RELEASE, mirror)
    env = os.environ | {"CHRONICLE_BASE_URL": f"file://{mirror.parent.parent}"}
    write_session(home)

    def run(*args, **options) -> str:
        return ok(subprocess.run([str(a) for a in args], env=env, capture_output=True, text=True, timeout=120, **options))

    def daemon() -> str:
        return (chronicle / "daemon.pid").read_text().strip()

    assert "service  on" in run("/bin/bash", mirror / "install.sh")
    first = daemon()
    wait_for(recorded(home).exists, 90)
    assert "service  on" in run("/bin/bash", mirror / "install.sh"), "again, over a running daemon"
    assert daemon() != first
    second = daemon()
    os.kill(int(second), 9)
    wait_for(lambda: daemon() not in ("", second), 40)  # the manager starts it again
    run(command, "uninstall", "--purge", input="yes\n")
    assert not chronicle.exists() and not os.path.lexists(command)
