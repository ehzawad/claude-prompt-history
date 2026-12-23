import os
import signal
import subprocess
import sys

import pytest

from chronicle import update
from tests.support.computer import Computer, wait_for


@pytest.fixture
def pc(tmp_path):
    computer = Computer(tmp_path / "pc")
    computer.release("1.0.0")
    result = computer.install()
    assert result.returncode == 0, result.stderr
    computer.set_flag("calls.log", False)
    yield computer
    computer.shut_down()


def unchanged(pc: Computer) -> bool:
    return pc.holder() == pc.service_pid() is not None and len(pc.runtimes()) == 1 and "bootout" not in pc.calls()


def test_offline(pc):
    pc.set_flag("offline")
    result = pc.run(pc.command, "update")
    assert result.returncode == 1 and "Nothing was updated" in result.stderr and "resolve host" in result.stderr
    assert unchanged(pc)


@pytest.mark.parametrize("content", ["", "<html>Sign in to the hotel network</html>", "#!/bin/bash\necho hello\n", "half"])
def test_something_that_is_not_the_installer(pc, content):
    pc.release("1.0.1")
    installer = pc.releases / "v1.0.1/install.sh"
    installer.write_text(installer.read_text()[:-9] if content == "half" else content)
    result = pc.run(pc.command, "update")
    assert result.returncode == 1 and "is not a Chronicle installer" in result.stderr
    assert unchanged(pc)


def test_unknown_version(pc):
    assert pc.run(pc.command, "update", "9.9.9").returncode == 1
    result = pc.run(pc.command, "update", "../../other/repo")
    assert result.returncode == 2 and "is not a version" in result.stderr
    assert unchanged(pc)


def test_failure_of_the_installer_is_passed_on(pc):
    pc.release("1.0.1", daemon="crash")
    result = pc.run(pc.command, "update")
    assert result.returncode == 1 and "undone" in result.stderr
    assert pc.run(pc.command, "--version").stdout == "chronicle 1.0.0\n"


def test_the_version_asked_for_wins_over_the_environment(pc):
    pc.release("1.0.1")
    result = pc.run(pc.command, "update", CHRONICLE_VERSION="v1.0.0")
    assert result.returncode == 0, result.stderr
    assert pc.run(pc.command, "--version").stdout == "chronicle 1.0.1\n"


def test_ctrl_c_waits_for_the_undo(pc):
    pc.release("1.0.1")
    pc.set_flag("hang")
    running = subprocess.Popen([pc.command, "update"], env=pc.env, start_new_session=True, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, text=True)
    wait_for((pc.state / "hanging").exists)
    pc.set_flag("hang", False)
    os.killpg(running.pid, signal.SIGINT)
    said = running.communicate(timeout=30)[0]
    assert running.returncode == 130 and "undone" in said
    assert pc.run(pc.command, "--version").stdout == "chronicle 1.0.0\n"
    assert not list((pc.root / "tmp").iterdir())


def test_source_checkout(monkeypatch, capsys):
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setattr(update.subprocess, "run", lambda *a, **k: pytest.fail("nothing to download"))
    assert update.update() == 2
    assert "source code" in capsys.readouterr().err
