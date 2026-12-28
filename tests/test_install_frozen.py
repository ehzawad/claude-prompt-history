"""The packed program itself: installed, updated and removed.

Runs only where packaging/build.sh was run before:

    CHRONICLE_TEST_RELEASE=dist pytest tests/test_install_frozen.py
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import textwrap
import time
from pathlib import Path

import pytest

from tests.support.computer import TARGETS, Computer, wait_for

RELEASE = os.environ.get("CHRONICLE_TEST_RELEASE")
REAL_SERVICE = os.environ.get("CHRONICLE_TEST_REAL_SERVICE")
SESSION = "11111111-1111-4111-8111-111111111111"

pytestmark = pytest.mark.skipif(not RELEASE, reason="needs a built release")


def released_version() -> str:
    return re.search(r'^RELEASE="v(.+)"$', Path(RELEASE, "install.sh").read_text(), re.M)[1]


@pytest.fixture
def pc(tmp_path):
    computer = Computer(tmp_path / "pc", "darwin" if sys.platform == "darwin" else "linux", "First & Last")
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


def break_daemon(release: Path) -> None:
    """The program in this copy of the release does everything but start as a daemon."""
    archive, = release.glob(f"chronicle-{TARGETS['darwin' if sys.platform == 'darwin' else 'linux']}.tar.gz")
    with tempfile.TemporaryDirectory() as directory:
        with tarfile.open(archive) as tar:
            tar.extractall(directory, filter="tar")
        folder, = Path(directory).iterdir()
        (folder / "chronicle").rename(folder / "chronicle-real")
        script = """#!/bin/sh
        [ "$1" != daemon ] || { echo "this daemon cannot start"; exit 1; }
        exec "$(dirname "$(readlink -f "$0")")/chronicle-real" "$@"
        """
        (folder / "chronicle").write_text(textwrap.dedent(script))
        (folder / "chronicle").chmod(0o755)
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(folder, folder.name)
    archive.with_name(f"{archive.name}.sha256").write_text(f"{hashlib.sha256(archive.read_bytes()).hexdigest()}  {archive.name}\n")


def recorded(home: Path) -> Path:
    return home / ".chronicle/sessions/-work-demo" / SESSION / "detail.html"


def ok(result: subprocess.CompletedProcess) -> str:
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def test_install_record_uninstall(pc):
    write_session(pc.home)
    said = ok(pc.run("/bin/bash", pc.releases / "latest/install.sh"))
    assert f"Chronicle {released_version()} is installed." in said and "service  on and running" in said
    assert ok(pc.run(pc.command, "--version")) == f"chronicle {released_version()}\n"
    assert pc.holder() == pc.service_pid() is not None
    wait_for(recorded(pc.home).exists, 90)
    assert "Add a retry to the uploader" in recorded(pc.home).read_text()

    ok(pc.run(pc.command, "config", "session_titles", "on"))
    event = json.dumps({"hook_event_name": "SessionStart", "cwd": "/work/demo", "transcript_path": str(pc.home / ".claude/projects/-work-demo/x.jsonl")})
    entry, = json.loads(pc.settings.read_text())["hooks"]["SessionStart"][0]["hooks"]
    started = time.monotonic()
    assert "Add a retry to the uploader" in ok(pc.run(entry["command"], *entry["args"], input=event)) and time.monotonic() - started < 5
    assert "usage: chronicle" in pc.run(pc.command, input="").stdout
    assert "latest version" in ok(pc.run(pc.command, "update"))

    ok(pc.run(pc.command, "uninstall", "--purge", input="yes\n"))
    assert pc.service_pid() is None and not pc.chronicle.exists() and not pc.service_file().exists()
    assert not os.path.lexists(pc.command)


def test_a_failed_update_is_rolled_back(pc):
    ok(pc.run("/bin/bash", pc.releases / "latest/install.sh", "--service"))
    before, daemon = os.readlink(pc.chronicle / "runtime/current"), pc.holder()
    break_daemon(pc.releases / f"v{released_version()}")
    failed = pc.run("/bin/bash", pc.releases / "latest/install.sh")
    assert failed.returncode == 1 and "this daemon cannot start" in failed.stderr and "everything is as it was before" in failed.stderr
    assert os.readlink(pc.chronicle / "runtime/current") == before and pc.runtimes() == [before]
    assert pc.holder() == pc.service_pid() not in (None, daemon) and "service is on" in ok(pc.run(pc.command, "service"))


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
        return ((chronicle / "daemon.pid").read_text().splitlines() or [""])[0]  # empty for an instant while it starts

    assert "service  on and running" in run("/bin/bash", mirror / "install.sh")
    wait_for(recorded(home).exists, 90)
    for options in (["--no-service"], []):
        assert "service  off" in run("/bin/bash", mirror / "install.sh", *options) and "service is off" in run(command, "service")
    assert "service  on and running" in run("/bin/bash", mirror / "install.sh", "--service")
    first = daemon()
    assert "service  on" in run("/bin/bash", mirror / "install.sh"), "again, over a running daemon"
    assert daemon() != first
    broken = Path(RELEASE).parent / "broken/download" / f"v{released_version()}"
    shutil.copytree(RELEASE, broken)
    break_daemon(broken)
    failed = subprocess.run(["/bin/bash", broken / "install.sh"], env=env | {"CHRONICLE_BASE_URL": f"file://{broken.parent.parent}"},
                            capture_output=True, text=True, timeout=300)
    assert failed.returncode == 1 and "everything is as it was before" in failed.stderr, failed.stdout + failed.stderr
    assert "service is on" in run(command, "service")
    wait_for(daemon)
    second = daemon()
    os.kill(int(second), 9)
    wait_for(lambda: daemon() not in ("", second), 40)  # the manager starts it again
    run(command, "uninstall", "--purge", input="yes\n")
    assert not chronicle.exists() and not os.path.lexists(command)
