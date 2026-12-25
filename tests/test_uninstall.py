import fcntl
import json
import os
import signal
import stat
import subprocess
import sys

import pytest

from chronicle import belongings, paths, uninstall as uninstalling
from tests.support.computer import Computer, wait_for

NEW_DATA = ["sessions/-work-demo/11111111-1111-4111-8111-111111111111/record.jsonl.gz", "stories/x/story.md",
            "deleted/22222222-2222-4222-8222-222222222222", "chronicle.db", "chronicle.db-wal", "chronicle.lock"]


@pytest.fixture(params=["darwin", "linux"])
def pc(request, tmp_path):
    computer = Computer(tmp_path / "pc", request.param)
    computer.release("1.0.0")
    yield computer
    computer.shut_down()


def install(pc: Computer, old: bool = True) -> None:
    if old:
        pc.old_install()
    result = pc.install("--service")
    assert result.returncode == 0, result.stdout + result.stderr
    (pc.chronicle / "daemon-env.json").unlink()  # belongs to the pretend daemon
    for name in NEW_DATA:
        file = pc.chronicle / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("" if name.startswith(("deleted/", "chronicle.lock")) else f"data\n{paths.WRITTEN_AGAIN}\n")


def uninstall(pc: Computer, *args, answers: str = "") -> subprocess.CompletedProcess:
    return pc.run(pc.command, "uninstall", *args, input=answers)


def program_is_gone(pc: Computer) -> bool:
    return not (os.path.lexists(pc.command) or os.path.lexists(pc.hook) or pc.service_file().exists()
                or (pc.chronicle / "runtime").exists() or pc.service_pid() or list(pc.home.rglob("*.wants/*")))


def data_left(pc: Computer) -> bool:
    return all((pc.chronicle / name).exists() for name in NEW_DATA)


def test_keeps_every_record(pc):
    install(pc)
    before = pc.hashes()
    result = uninstall(pc)
    assert result.returncode == 0 and program_is_gone(pc) and data_left(pc) and pc.hashes() == before
    assert "chronicle-hook\"" not in pc.settings.read_text() and "Type yes" not in result.stdout


def test_takes_its_hooks_along(pc):
    install(pc, old=False)
    entry = {"type": "command", "command": str(pc.hook), "args": []}
    pc.settings.write_text(json.dumps({"model": "x", "hooks": {"SessionStart": [{"hooks": [entry]}], "Stop": [
        {"hooks": [entry, {"type": "command", "command": "say done"}]}]}}))
    assert "2 hooks" in uninstall(pc).stdout
    assert json.loads(pc.settings.read_text()) == {"model": "x", "hooks": {"Stop": [
        {"hooks": [{"type": "command", "command": "say done"}]}]}}


@pytest.mark.parametrize("answers, new, old", [("yes\nyes\n", False, False), ("yes\nno\n", False, True),
                                              ("\nyes\n", True, False), ("", True, True)])
def test_purge_asks_about_new_and_old_records_separately(pc, answers, new, old):
    install(pc)
    before = pc.hashes()
    result = uninstall(pc, "--purge", answers=answers)
    assert result.returncode == 0, result.stderr
    assert result.stdout.count("Type yes") == 2 and "which cannot be made again" in result.stdout
    assert program_is_gone(pc)
    assert data_left(pc) is new and pc.hashes() == (before if old else {}), "the settings are by 0.12 too"
    assert pc.chronicle.exists() is (new or old)


def test_purge_without_old_records_asks_once(pc):
    install(pc, old=False)
    result = uninstall(pc, "--purge", answers="yes\n")
    assert result.stdout.count("Type yes") == 1
    assert program_is_gone(pc) and not pc.chronicle.exists()


def test_files_of_others_in_the_home_survive_a_purge(pc):
    install(pc, old=False)
    (pc.chronicle / "my notes.txt").write_text("mine")
    result = uninstall(pc, "--purge", answers="yes\n")
    assert result.returncode == 0 and os.listdir(pc.chronicle) == ["my notes.txt"] and "my notes.txt" in result.stdout


def test_hooks_that_cannot_be_removed_stop_everything(pc):
    install(pc)
    pc.settings.write_text('{"hooks": {"Stop": [{"hooks": [{"command": "' + str(pc.hook) + '", "args": []}]}]},}')
    result = uninstall(pc, "--purge", answers="yes\nyes\n")
    assert result.returncode == 1 and "The program and its records are still here" in result.stderr
    assert pc.command.exists() and pc.service_pid() == pc.holder() is not None and data_left(pc)


def test_foreign_commands_and_unknown_service_stay(pc):
    install(pc, old=False)
    pc.hook.unlink()
    pc.hook.write_text("mine")
    result = uninstall(pc)
    assert result.returncode == 0 and pc.hook.read_text() == "mine" and f"{pc.hook} is not this Chronicle's" in result.stdout
    assert not os.path.lexists(pc.command) and pc.service_pid() is None


def everything(pc: Computer) -> tuple:
    return (pc.service_file().read_bytes(), pc.settings.exists() and pc.settings.read_text(), os.readlink(pc.command), os.readlink(pc.hook), pc.runtimes(), pc.hashes(),
            data_left(pc))


@pytest.mark.parametrize("name, mode", [("chronicle-commands.lock", fcntl.LOCK_SH), ("chronicle.lock", fcntl.LOCK_EX)])
def test_nothing_changes_while_another_command_runs(pc, name, mode):
    install(pc)
    before = everything(pc)
    with (pc.chronicle / name).open("a") as lock:
        fcntl.flock(lock, mode)
        result = uninstall(pc, "--purge", answers="yes\nyes\n")
    assert result.returncode == 1 and "Another `chronicle` command is running" in result.stderr
    assert everything(pc) == before and pc.service_pid() == pc.holder() is not None
    assert uninstall(pc, "--purge", answers="yes\nyes\n").returncode == 0 and program_is_gone(pc) and not data_left(pc)


@pytest.mark.parametrize("by_hand", [False, True])
def test_the_daemon_runs_again_when_the_hooks_cannot_be_changed(pc, by_hand):
    """The settings can be read, but not written."""
    install(pc)
    entry = {"type": "command", "command": str(pc.hook), "args": []}
    pc.settings.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [entry]}]}}))
    if by_hand:
        assert pc.run(pc.command, "service", "off").returncode == 0
        subprocess.Popen([pc.command, "daemon"], env=pc.env, start_new_session=True)
        wait_for(lambda: pc.holder() is not None)
    before, folder = None if by_hand else everything(pc), pc.settings.resolve().parent
    folder.chmod(0o500)
    try:
        if os.access(folder, os.W_OK):
            pytest.skip("this user can write anything")
        result = uninstall(pc)
    finally:
        folder.chmod(0o700)
    assert result.returncode == 1 and "The program and its records are still here" in result.stderr
    assert "does not run any more" not in result.stderr and pc.holder() is not None
    assert by_hand and pc.service_pid() is None or everything(pc) == before and pc.service_pid() == pc.holder()


@pytest.mark.parametrize("closed", ["the service files", "the commands", "the second settings", "the home", "the program"])
def test_a_folder_that_cannot_be_written_to_stops_everything(pc, closed):
    install(pc)
    work = pc.home / "work/settings.json"
    folder = {"the service files": pc.service_file().parent, "the commands": pc.command.parent, "the second settings": work.parent,
              "the home": pc.chronicle, "the program": pc.chronicle / "runtime"}[closed]
    entry = {"type": "command", "command": str(pc.hook), "args": []}
    for file in (pc.settings, work):
        file.parent.mkdir(exist_ok=True)
        file.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [entry]}], "SessionEnd": [{"hooks": [{"type": "command", "command": "x"}]}]}}))
    before = (*everything(pc), work.read_text(), list(pc.home.rglob("*.wants/*")))
    folder.chmod(0o500)
    try:
        if os.access(folder, os.W_OK):
            pytest.skip("this user can write anything")
        result = pc.run(pc.command, "uninstall", CLAUDE_CONFIG_DIR=str(work.parent))
    finally:
        folder.chmod(0o700)
    assert result.returncode == 1 and "Permission denied" in result.stderr
    assert "The program and its records are still here" in result.stderr and "does not run any more" not in result.stderr
    assert (*everything(pc), work.read_text(), list(pc.home.rglob("*.wants/*"))) == before
    assert pc.service_pid() == pc.holder() is not None
    assert pc.run(pc.command, "uninstall", CLAUDE_CONFIG_DIR=str(work.parent)).returncode == 0 and program_is_gone(pc)
    assert str(pc.hook) not in pc.settings.read_text() + work.read_text()


@pytest.mark.parametrize("closed", ["sessions", "sessions/-work-demo", "sessions/-work-demo/11111111-1111-4111-8111-111111111111", "deleted",
                                    "stories/x", "projects/tmp-demo/sessions", ".processed", "runtime/VERSION", "runtime/VERSION/_internal"])
def test_a_folder_that_cannot_be_emptied_stops_everything(pc, closed):
    install(pc)
    folder = pc.chronicle / closed.replace("VERSION", next(name for name in pc.runtimes() if name.startswith("1.0.0")))
    before, daemon = everything(pc), pc.holder()
    folder.chmod(0o500)
    try:
        if os.access(folder, os.W_OK):
            pytest.skip("this user can write anything")
        result = uninstall(pc, "--purge", answers="yes\nyes\n")
    finally:
        folder.chmod(0o700)
    assert result.returncode == 1 and f"cannot write to {folder}: Permission denied" in result.stderr, result
    assert "The program and its records are still here" in result.stderr and not {"Deleted:", "Removed:"} & set(result.stdout.split())
    assert everything(pc) == before and pc.holder() == pc.service_pid() == daemon, "it was not even stopped"
    assert uninstall(pc, "--purge", answers="yes\nyes\n").returncode == 0 and program_is_gone(pc) and not pc.chronicle.exists()


def test_a_closed_folder_does_not_matter_when_nothing_in_it_goes(pc):
    install(pc, old=False)
    folder = pc.chronicle / "sessions/-work-demo"
    folder.chmod(0o500)
    try:
        assert uninstall(pc).returncode == 0 and program_is_gone(pc) and data_left(pc)
    finally:
        folder.chmod(0o700)


@pytest.mark.skipif(sys.platform != "darwin", reason="files are locked like this on a Mac")
def test_a_file_that_the_finder_locked_stops_everything(pc):
    install(pc, old=False)
    before, page = everything(pc), pc.chronicle / "stories/x/story.md"
    os.chflags(page, stat.UF_IMMUTABLE)
    try:
        result = uninstall(pc, "--purge", answers="yes\n")
    finally:
        os.chflags(page, 0)
    assert result.returncode == 1 and f"{page} is locked" in result.stderr and everything(pc) == before and pc.service_pid() == pc.holder() is not None


def test_a_home_that_is_in_a_closed_folder_is_left_empty(pc):
    install(pc, old=False)
    pc.home.chmod(0o500)
    try:
        if os.access(pc.home, os.W_OK):
            pytest.skip("this user can write anything")
        result = uninstall(pc, "--purge", answers="yes\n")
    finally:
        pc.home.chmod(0o700)
    assert result.returncode == 0 and program_is_gone(pc) and f"{pc.chronicle} is empty now.\n" in result.stdout, result


def test_an_interrupted_uninstall_changes_nothing(pc):
    """Control-C while it waits for a daemon that is slow to stop."""
    install(pc)
    before, daemon = everything(pc), pc.holder()
    pc.set_flag("calls.log", False)
    os.kill(daemon, signal.SIGSTOP)
    going = subprocess.Popen([pc.command, "uninstall"], env=pc.env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, start_new_session=True)
    asked = "launchctl bootout" if pc.platform == "darwin" else "systemctl --user stop"
    wait_for(lambda: asked in pc.calls())
    os.killpg(going.pid, signal.SIGINT)
    os.kill(daemon, signal.SIGCONT)
    said = going.communicate(timeout=30)
    assert going.returncode != 0 and "Interrupted" in said[1] and "still here" in said[1] and "Still in" not in said[0], said
    assert everything(pc) == before and pc.service_pid() == pc.holder() is not None


@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGHUP], ids=["Ctrl-C", "the window is closed"])
def test_the_same_command_finishes_a_purge_that_was_cut_short(pc, number):
    install(pc)
    (pc.root / "slow").mkdir()  # deleting takes 20 seconds, so that it is cut short on a busy computer too
    (pc.root / "slow/sitecustomize.py").write_text(
        "import os, shutil, time\nrmdir = os.rmdir\nos.rmdir = lambda *a, **k: (time.sleep(0.02), rmdir(*a, **k))[1]\n")
    for session in range(1000):
        folder = pc.chronicle / f"sessions/-work-demo/22222222-2222-4222-8222-{session:012}"
        folder.mkdir()
        (folder / "record.jsonl.gz").touch()
    before = len(list(pc.chronicle.glob("sessions/*/*")))
    going = subprocess.Popen([pc.command, "uninstall", "--purge"], env=pc.env | {"PYTHONPATH": str(pc.root / "slow")},
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
    going.stdin.write("yes\nyes\n")
    going.stdin.flush()
    wait_for(lambda: len(list(pc.chronicle.glob("sessions/*/*"))) < before)
    os.killpg(going.pid, number)
    out, err = going.communicate(timeout=30)
    left = len(list(pc.chronicle.glob("sessions/*/*")))
    assert 0 < left < before and pc.service_pid() is None
    if number == signal.SIGINT:
        assert going.returncode == 130 and err == "Interrupted. The same command deletes the rest.\n", err
        assert f"{pc.chronicle}/chronicle.db\n" in out.split("Deleted:")[1] and out.endswith("\n  runtime\n  sessions\n  stories\n"), out
    result = uninstall(pc, "--purge", answers="yes\nyes\n")
    assert result.returncode == 0 and program_is_gone(pc) and not pc.chronicle.exists(), result


def test_twice(pc):
    install(pc, old=False)
    program = (pc.chronicle / "runtime/current/chronicle").resolve()
    copy = pc.root / "copy/chronicle"
    copy.parent.mkdir()
    copy.write_bytes(program.read_bytes())
    copy.chmod(0o755)
    assert uninstall(pc, "--purge", answers="yes\n").returncode == 0
    result = pc.run(copy, "uninstall")
    assert result.returncode == 0 and "not installed" in result.stdout
    pc.chronicle.mkdir()
    (pc.chronicle / "mine").touch()
    result = pc.run(copy, "uninstall")
    assert result.stdout == "Chronicle is not installed for this user.\n" and os.listdir(pc.chronicle) == ["mine"]


def test_one_hook_is_not_told_as_several():
    said = [uninstalling.Plan(hooks=hooks).program() for hooks in (0, 1, 2)]
    assert said == [[], ["1 hook in Claude Code's settings"], ["2 hooks in Claude Code's settings"]]


def test_what_nobody_could_foresee_is_reported(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    marker = paths.deleted_dir() / "22222222-2222-4222-8222-222222222222"
    marker.parent.mkdir(parents=True)
    marker.touch()
    monkeypatch.setattr(belongings, "delete", lambda *_: [f"cannot remove file {number}" for number in range(8)])
    monkeypatch.setattr(signal, "signal", lambda *_: None)
    assert uninstalling.uninstall(purge=True, ask=lambda _: True) == 1 and marker.exists()
    said = capsys.readouterr()
    assert "ERROR: cannot remove file 0\n" in said.err and "\nand 6 more" in said.err and "Deleted:" not in said.out
