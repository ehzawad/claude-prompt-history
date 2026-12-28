"""install.sh from start to end, on a pretend Mac and a pretend Linux computer."""
from __future__ import annotations

import os
import plistlib
import re
import signal
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from tests.support.computer import REPO, Computer, script, wait_for

PLATFORMS = ["darwin", "linux"]


@pytest.fixture
def computers(tmp_path):
    made = []

    def make(platform="darwin", home="home") -> Computer:
        made.append(Computer(tmp_path / str(len(made)), platform, home))
        return made[-1]

    yield make
    for computer in made:
        computer.shut_down()


def ok(result: subprocess.CompletedProcess) -> str:
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def failed(result: subprocess.CompletedProcess) -> str:
    assert result.returncode == 1, result.stdout + result.stderr
    return result.stderr


def index(home: Path) -> Path:
    """Where Chronicle finds its own index already."""
    subprocess.run([sys.executable, "-c", "from chronicle import db\nwith db.connect(): pass"], check=True, cwd=REPO,
                   env={"CHRONICLE_HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1"})
    return home / "chronicle.db"


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


_IN_A_TERMINAL = "import os, pty, sys; sys.exit(os.waitstatus_to_exitcode(pty.spawn(sys.argv[1:])))"


@pytest.mark.parametrize("platform", PLATFORMS)
def test_what_the_installer_says_fits_the_terminal_and_its_command_stays_in_one_line(computers, platform):
    pc = computers(platform)
    pc.release("1.0.0")
    lines = ok(pc.run(sys.executable, "-c", _IN_A_TERMINAL, "/bin/bash", REPO / "install.sh", COLUMNS="60")).splitlines()
    command, = (line for line in lines if "printf" in line)
    assert command.endswith("/.zshrc\"") and "Automatic summaries are off. `chronicle config summaries on`" in lines
    assert all(len(line) <= 60 or re.fullmatch(r"(.*  )?/\S+", line) for line in lines if line != command), lines


# --- Clean install ---

@pytest.mark.parametrize("platform, home", [
    ("darwin", "home"), ("darwin", "First & Last $HOME 100%h \"it's\" \\"),
    ("linux", "home"), ("linux", "First & Last $HOME 100%h"),
])
def test_clean_install_and_uninstall(computers, platform, home):
    pc = computers(platform, home)
    pc.release("1.0.0")
    said = ok(pc.install("--service"))

    assert "Chronicle 1.0.0 is installed." in said and "Automatic summaries are off." in said
    assert ok(pc.run(pc.command, "--version")) == "chronicle 1.0.0\n"
    assert os.readlink(pc.command) == str(pc.chronicle / "runtime/current/chronicle")
    assert pc.service_pid() == pc.holder() and alive(pc.holder())
    assert pc.daemon_env()["CHRONICLE_HOME"] == str(pc.chronicle)
    assert pc.daemon_env()["HOME"] == str(pc.home)
    assert stat.S_IMODE(pc.chronicle.stat().st_mode) == 0o700
    assert stat.S_IMODE(pc.service_file().stat().st_mode) == 0o600
    assert not pc.settings.exists(), "a new install needs no hooks"
    assert not list(pc.home.glob(".*rc")) and not list(pc.home.glob(".*profile"))
    assert not list((pc.root / "tmp").iterdir()), "the download is cleaned up"

    daemon = pc.holder()
    (pc.chronicle / "sessions").mkdir()
    said = ok(pc.run(pc.command, "uninstall"))
    assert not alive(daemon) and pc.service_pid() is None
    assert not os.path.lexists(pc.command)
    assert not pc.service_file().exists() and not (pc.chronicle / "runtime").exists()
    assert (pc.chronicle / "sessions").is_dir() and "Still in" in said


def test_path_that_systemd_cannot_start(computers):
    pc = computers("linux", "it's")
    pc.release("1.0.0")
    said = failed(pc.install("--service"))
    assert "no program with a quote or backslash in its path" in said and "undone" in said
    said = ok(pc.install())
    assert "service  off" in said and "could not be turned on: systemd starts no program with a quote or backslash in its path" in said
    ok(pc.run(pc.command, "--version"))


def test_piped_into_bash(computers):
    pc = computers()
    pc.release("1.0.0")
    ok(pc.run("/bin/bash", input=(REPO / "install.sh").read_text()))
    ok(pc.run(pc.command, "--version"))


def test_half_a_script_does_nothing(computers):
    pc = computers()
    pc.release("1.0.0")
    text = (REPO / "install.sh").read_text()
    for size in (len(text) // 2, len(text) - 12):
        pc.run("/bin/bash", input=text[:size])
    assert not pc.chronicle.exists() and "curl" not in pc.calls()


def test_path_advice_changes_no_file(computers):
    pc = computers()
    pc.release("1.0.0")
    said = ok(pc.install("--service", SHELL="/bin/bash"))
    assert "is not on your PATH" in said and "~/.bash_profile" in said and str(pc.command) in said
    said = ok(pc.install(PATH=f"{pc.command.parent}:{pc.env['PATH']}"))
    assert "PATH" not in said


def test_the_commands_the_installer_prints_can_be_pasted(computers):
    pc = computers(home="First Last")
    pc.release("1.0.0")
    said = ok(pc.install("--service"))
    ok(pc.run("/bin/sh", "-c", said.split("Until then, use ")[1].splitlines()[0] + " --version"))
    refused = failed(pc.install(CHRONICLE_HOME=str(pc.root / "second")))
    assignment = refused.split("run the installer with ")[1].split(". To replace it")[0]
    assert pc.run("/bin/sh", "-c", f'{assignment}; printf %s "$CHRONICLE_HOME"').stdout == str(pc.chronicle)


def test_another_chronicle_first_on_path_is_mentioned(computers):
    pc = computers()
    pc.release("1.0.0")
    other = pc.bin / "chronicle"
    other.write_text("#!/bin/sh\n")
    other.chmod(0o755)
    assert f"another `chronicle` first: {other}" in ok(pc.install("--service"))


# --- Where things go ---

@pytest.mark.parametrize("platform", PLATFORMS)
def test_custom_homes_are_remembered(computers, platform):
    pc = computers(platform)
    pc.release("1.0.0")
    pc.chronicle = pc.home / "my data/chronicle"
    config = pc.home / "work claude"
    ok(pc.install("--service", CHRONICLE_HOME=str(pc.chronicle), CLAUDE_CONFIG_DIR=str(config), https_proxy="http://proxy:1"))
    env = pc.daemon_env()
    assert (env["CHRONICLE_HOME"], env["CLAUDE_CONFIG_DIR"], env["https_proxy"]) == (
        str(pc.chronicle), str(config), "http://proxy:1")
    assert not (pc.home / ".chronicle").exists()

    # Later commands come from shells that lack all of these variables.
    pc.release("1.0.1")
    ok(pc.run(pc.command, "update"))
    env = pc.daemon_env()
    assert (env["version"], env["CHRONICLE_HOME"], env["CLAUDE_CONFIG_DIR"], env["https_proxy"]) == (
        "1.0.1", str(pc.chronicle), str(config), "http://proxy:1")
    ok(pc.install())
    assert not (pc.home / ".chronicle").exists()

    # Or from one that uses another directory of Claude Code. Only `service on` changes whose sessions are recorded.
    other = str(pc.home / "private claude")
    ok(pc.install(CLAUDE_CONFIG_DIR=other))
    assert pc.daemon_env()["CLAUDE_CONFIG_DIR"] == str(config)
    ok(pc.run(pc.command, "service", "on", CLAUDE_CONFIG_DIR=other))
    assert pc.daemon_env()["CLAUDE_CONFIG_DIR"] == other
    ok(pc.run(pc.command, "uninstall"))
    assert not (pc.chronicle / "runtime").exists() and pc.service_pid() is None


@pytest.mark.parametrize("given, place", [("~/data", "home/data"), ("relative dir", "relative dir")])
def test_home_that_is_not_absolute(computers, given, place):
    pc = computers()
    pc.release("1.0.0")
    pc.chronicle = pc.root / place
    ok(pc.install("--service", CHRONICLE_HOME=given))
    ok(pc.run(pc.command, "--version"))
    assert (pc.chronicle / "runtime/current/chronicle").exists()


@pytest.mark.parametrize("platform", PLATFORMS)
def test_the_folder_that_the_installer_ran_in_is_not_needed_later(computers, platform):
    """Such as an unpacked download, when the data goes beside it."""
    pc = computers(platform)
    pc.release("1.0.0")
    pc.chronicle = pc.root / "data"
    ok(pc.run("/bin/bash", "-c", f"mkdir unpacked && cd unpacked && CHRONICLE_HOME=../data CLAUDE_CONFIG_DIR=../claude bash '{REPO}/install.sh' --service"))
    env = pc.daemon_env()
    assert (env["CHRONICLE_HOME"], env["CLAUDE_CONFIG_DIR"]) == (str(pc.chronicle), str(pc.root / "claude"))
    (pc.root / "unpacked").rmdir()
    ok(pc.run(pc.command, "service", "on"))
    assert pc.service_pid() == pc.holder() is not None and alive(pc.holder())


def test_second_home_does_not_take_over(computers):
    pc = computers()
    pc.release("1.0.0")
    ok(pc.install("--service"))
    daemon, before = pc.holder(), os.readlink(pc.command)
    assert "belongs to the Chronicle in" in failed(pc.install(CHRONICLE_HOME=str(pc.home / "isolated")))
    assert pc.holder() == daemon == pc.service_pid() and alive(daemon) and os.readlink(pc.command) == before
    assert not (pc.home / "isolated").exists()


# --- What was there before ---

def test_0_12_is_refused_before_anything_changes(computers):
    pc = computers()
    pc.release("1.0.0")
    for name in ("runtime/chronicle", "runtime/_internal/library", "projects/garden/chronicle.md", "events.jsonl"):
        file = pc.chronicle / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("old")
    before = sorted(pc.home.rglob("*"))
    said = failed(pc.install("--service"))
    assert "belongs to Chronicle 0.12, which this version cannot update" in said and "Nothing was changed." in said
    assert sorted(pc.home.rglob("*")) == before and pc.service_pid() is None


@pytest.mark.parametrize("platform", PLATFORMS)
def test_a_service_that_was_disabled_without_chronicle_stays_off(computers, platform):
    pc = computers(platform)

    def disable():
        for words in (("launchctl", "bootout", "gui/501/com.chronicle.daemon"), ("launchctl", "disable", "gui/501/com.chronicle.daemon")
                      ) if platform == "darwin" else (("systemctl", "--user", "disable", "--now", "chronicle-daemon.service"),):
            assert pc.run(*words).returncode == 0
    start_with(pc, "new")
    disable()
    pc.release("1.0.1", daemon="crash")
    before = snapshot(pc)
    assert "everything is as it was before" in failed(pc.install("--service")) and snapshot(pc) == before
    asked = pc.run("launchctl", "print-disabled", "gui/501") if platform == "darwin" else pc.run("systemctl", "--user", "is-enabled", "x")
    assert ('"com.chronicle.daemon" => disabled' if platform == "darwin" else "disabled\n") in asked.stdout
    pc.release("1.0.2")
    assert "service  off, nothing runs" in ok(pc.install()) and pc.service_pid() is None
    assert "service  on" in ok(pc.install("--service")) and pc.service_pid() == pc.holder() is not None


def test_what_another_command_recorded_meanwhile_survives_a_failed_install(computers):
    pc = computers()
    pc.release("1.0.0", daemon="crash")
    pc.set_flag("hang")
    going = subprocess.Popen(["/bin/bash", REPO / "install.sh", "--service"], env=pc.env, start_new_session=True,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    wait_for((pc.state / "hanging").exists)
    pc.set_flag("hang", False)
    record = pc.chronicle / "sessions/-work-demo/11111111-1111-4111-8111-111111111111/record.jsonl.gz"
    record.parent.mkdir(parents=True)
    record.write_text("mine")
    os.killpg(going.pid, signal.SIGTERM)
    assert "undone" in going.communicate(timeout=30)[0] and going.returncode == 130
    assert record.read_text() == "mine" and (pc.chronicle / "chronicle.db").exists() and not os.path.lexists(pc.command)


@pytest.mark.parametrize("options", [[], ["--no-service"]])
def test_a_daemon_in_a_terminal_does_not_become_a_service(computers, options):
    pc = computers()
    pc.release("1.0.0")
    ok(pc.install("--no-service"))
    stray = subprocess.Popen([pc.command, "daemon"], env=pc.env, start_new_session=True)
    wait_for(lambda: pc.holder() == stray.pid)
    said = ok(pc.install(*options))
    assert stray.wait(5) == 0 and "service  off" in said and f"(process {stray.pid}) was stopped" in said
    assert pc.service_pid() is None and not pc.service_file().exists()


@pytest.mark.parametrize("platform", PLATFORMS)
def test_daemon_that_no_service_manager_started_runs_again_after_a_failed_update(computers, platform):
    pc = computers(platform)
    pc.release("1.0.0")
    ok(pc.install("--no-service"))
    stray = subprocess.Popen([pc.command, "daemon"], env=pc.env, start_new_session=True)
    wait_for(lambda: pc.holder() == stray.pid)
    pc.release("1.0.1", daemon="crash")
    assert "everything is as it was before" in failed(pc.install("--service"))
    assert stray.wait(5) == 0 and pc.holder() and alive(pc.holder()) and pc.service_pid() is None and not pc.service_file().exists()
    assert "/runtime/current/chronicle daemon" in subprocess.run(["ps", "-ww", "-o", "command=", "-p", str(pc.holder())], capture_output=True, text=True).stdout


@pytest.mark.parametrize("spoil", ["invalid", "read-only"])
def test_settings_that_cannot_be_edited(computers, spoil):
    """An uninstall took the hook out, and the setting stayed on."""
    pc = computers()
    pc.release("1.0.0")
    pc.settings.write_text("{} // comment" if spoil == "invalid" else "{}")
    pc.settings.chmod(0o400 if spoil == "read-only" else 0o600)
    text = pc.settings.read_text()
    said = ok(pc.install())
    assert "session_titles" not in said, "Claude Code's settings do not matter without it"
    (pc.chronicle / "config.json").write_text('{"session_titles": true}')
    said = ok(pc.install())
    assert "session_titles is on, but Claude Code's own settings could not be changed: " in said and pc.settings.read_text() == text
    pc.settings.chmod(0o600)
    pc.settings.write_text("{}")
    assert "session_titles" not in ok(pc.install()) and "session-titles" in pc.settings.read_text()


def without_index(home: Path) -> Path:
    for file in home.glob("chronicle.db*"):
        file.unlink()
    return home


@pytest.mark.parametrize("spoil, says", [
    (lambda home: (home / "config.json").write_bytes('{"skip_projects": ["é"]}'.encode("latin-1")), "Repair the file or delete it"),
    (lambda home: sqlite3.connect(index(home)).execute("PRAGMA user_version = 99").connection.close(), "made by a newer Chronicle"),
    (lambda home: (home / "sessions").write_text("mine"), "/sessions: Not a directory"),
    (lambda home: (home / "chronicle.lock").symlink_to("/"), "Is a directory: "),
    (lambda home: index(home).chmod(0o400), "attempt to write a readonly database"),
    (lambda home: index(home).with_name("chronicle.db-wal").mkdir(), "chronicle.db cannot be used now: "),
    (lambda home: sqlite3.connect(without_index(home) / "chronicle.db").execute("CREATE TABLE beans (kind)").connection.close(), "not a database of Chronicle"),
    (lambda home: (without_index(home) / "chronicle.db").write_text("beans=3\n" * 1000), "not a database of Chronicle")])
@pytest.mark.parametrize("options", [[], ["--no-service"]])
def test_an_update_that_could_record_nothing_is_refused_before_anything_changes(computers, spoil, says, options):
    pc = computers()
    pc.release("1.0.0")
    ok(pc.install("--service"))
    spoil(pc.chronicle)
    if "readonly" in says and os.access(pc.chronicle / "chronicle.db", os.W_OK):
        pytest.skip("this user can write anything")
    before, daemon = snapshot(pc), pc.holder()
    said = failed(pc.install(*options))
    assert says in said and "Nothing was changed." in said and snapshot(pc) == before and pc.holder() == daemon and alive(daemon)
    for item in (*pc.chronicle.glob("chronicle.*"), pc.chronicle / "config.json", pc.chronicle / "sessions"):
        item.rmdir() if item.is_dir() and not item.is_symlink() else item.unlink(missing_ok=True)
    assert "service  on" in ok(pc.install())


@pytest.mark.parametrize("name", ["daemon.log", "daemon.pid"])
def test_a_file_of_another_daemon_is_not_written_into(computers, name):
    """In a home that was in use before."""
    pc = computers()
    pc.release("1.0.0")
    file = pc.chronicle / name
    file.parent.mkdir()
    file.write_text("4711\n")
    said = failed(pc.install("--service"))
    assert f"{file} was not written by Chronicle. Move it away" in said and "Nothing was changed." in said
    assert not os.path.lexists(pc.command) and os.listdir(pc.chronicle) == [name]
    assert f"could not be turned on: {file} was not written by Chronicle." in ok(pc.install())
    refused = pc.run(pc.command, "service", "on")
    assert refused.returncode == 1 and f"{file} was not written by Chronicle" in refused.stderr and not pc.service_file().exists()
    ok(pc.run(pc.command, "uninstall", "--purge", input="yes\n"))
    assert file.read_text() == "4711\n" and os.listdir(pc.chronicle) == [name]


@pytest.mark.parametrize("options", [[], ["--no-service"]])
def test_a_folder_that_nothing_can_be_stored_in_refuses_a_first_install(computers, options):
    pc = computers()
    pc.release("1.0.0")
    folder = pc.chronicle / "sessions"
    folder.mkdir(parents=True)
    folder.chmod(0o500)
    try:
        if os.access(folder, os.W_OK):
            pytest.skip("this user can write anything")
        said = failed(pc.install(*options))
    finally:
        folder.chmod(0o700)
    assert f"cannot write to {folder}: Permission denied" in said and "Nothing was changed." in said
    assert not os.path.lexists(pc.command) and os.listdir(pc.chronicle) == ["sessions"]


def test_temporary_files_that_somebody_still_writes_survive_an_update(computers):
    """The new daemon already works while the installer tidies up."""
    pc = computers()
    pc.release("1.0.0")
    ok(pc.install("--service"))
    ended = subprocess.Popen(["true"])
    ended.wait()
    live, stale = ([pc.chronicle / name for name in (f".chronicle.db.{pid}.0a1b2c3d.tmp", f"runtime/.current.{pid}.0a1b2c3d.tmp")]
                   for pid in (os.getpid(), ended.pid))
    for file in (*live, *stale):
        file.touch()
        os.utime(file, (0, 0))
    ok(pc.install())
    assert all(file.exists() for file in live) and not stale[1].exists()


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize("state", ["nothing", "new"])
def test_a_daemon_that_runs_but_can_record_nothing_is_rolled_back(computers, platform, state):
    """Such as one that may not read a folder which the terminal may."""
    pc = computers(platform)
    start_with(pc, state)
    before = snapshot(pc)
    pc.release("1.0.1", daemon="trouble")
    said = failed(pc.install("--service"))
    assert "would record nothing. The daemon cannot work now: no access to the sessions" in said and "undone" in said
    assert snapshot(pc) == before and (state != "nothing" or not (pc.chronicle / "runtime").exists())


# --- Updates ---

def test_update_replaces_the_daemon_and_keeps_one_older_version(computers):
    pc = computers("linux")
    pc.release("1.0.0")
    ok(pc.install("--service"))
    for number in (1, 2):
        for item in (pc.chronicle / "runtime").iterdir():
            if not item.is_symlink():
                os.utime(item, (0, 0))
        pc.release(f"1.0.{number}")
        ok(pc.run(pc.command, "update"))
        assert pc.daemon_env()["version"] == f"1.0.{number}" and pc.holder() == pc.service_pid()
    assert [name[:5] for name in pc.runtimes()] == ["1.0.1", "1.0.2"]


def test_update_says_when_there_is_nothing_new(computers):
    pc = computers()
    pc.release("1.0.0")
    ok(pc.install("--service"))
    daemon = pc.holder()
    assert "1.0.0 is the latest version" in ok(pc.run(pc.command, "update"))
    assert pc.holder() == daemon


def test_service_that_was_turned_off_stays_off(computers):
    pc = computers()
    pc.release("1.0.0")
    ok(pc.install("--service"))
    ok(pc.run(pc.command, "service", "off"))
    pc.release("1.0.1")
    assert "service  off" in ok(pc.run(pc.command, "update"))
    assert pc.service_pid() is None and not pc.service_file().exists()


@pytest.mark.parametrize("platform", PLATFORMS)
def test_a_new_installation_records_and_then_only_the_user_turns_that_on_or_off(computers, platform):
    """Installing again or updating leaves the service as it is. The installer says how that is."""
    pc = computers(platform)
    pc.release("1.0.0")

    def is_off(said: str) -> bool:
        return ("service  off, nothing runs in the background. `chronicle service on`" in said
                and not (pc.holder() and alive(pc.holder())) and pc.service_pid() is None and not pc.service_file().exists())

    def is_on(said: str) -> bool:
        return (f"service  on and running (process {pc.holder()}); it records sessions on this computer and makes no Claude calls by itself. "
                "`chronicle service off` turns it off\n" in said and pc.holder() == pc.service_pid() is not None)
    assert is_on(ok(pc.install())) and is_on(ok(pc.install()))
    pc.release("1.0.1")
    assert is_on(ok(pc.run(pc.command, "update")))
    ok(pc.run(pc.command, "service", "off"))
    assert is_off(ok(pc.install()))
    pc.release("1.0.2")
    assert is_off(ok(pc.run(pc.command, "update")))
    ok(pc.run(pc.command, "service", "on"))
    assert is_on(ok(pc.install()))
    assert is_off(ok(pc.install("--no-service"))) and is_off(ok(pc.install())) and is_on(ok(pc.install("--service")))
    ok(pc.run(pc.command, "service", "off"))
    ok(pc.run(pc.command, "uninstall"))
    assert is_on(ok(pc.install())), "it is new again"


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize("daemon, flag, reason", [
    ("ok", "no-manager", {"darwin": "nobody is logged in to the desktop", "linux": "systemd does not run for this user"}),
    ("ok", "reject", {"darwin": "launchctl did not accept the service", "linux": "systemctl restart failed"}),
    ("ok", "read-only", {"darwin": "cannot write ", "linux": "cannot write "}),
    ("crash", "", {"darwin": "the new daemon cannot start", "linux": "the new daemon cannot start"}),
    ("trouble", "", {"darwin": "no access to the sessions", "linux": "no access to the sessions"})])
def test_a_new_installation_goes_without_a_service_that_does_not_work(computers, platform, daemon, flag, reason):
    """Nobody asked for it, so it is no reason to install nothing. The installer says why it is off."""
    pc = computers(platform)
    pc.release("1.0.0", daemon=daemon)
    pc.set_flag(flag or "nothing")
    folder = pc.service_file().parent
    if flag == "read-only":
        folder.mkdir(parents=True)
        folder.chmod(0o500)
        if os.access(folder, os.W_OK):
            pytest.skip("this user can write anything")
    try:
        said = ok(pc.install())
        assert "service  off, nothing runs in the background. `chronicle service on`" in said
        assert reason[platform] in said.split("\nThe background service could not be turned on: ")[1]
        assert not list(pc.home.rglob("*chronicle*daemon*")) and pc.service_pid() is None and not (pc.holder() and alive(pc.holder()))
        assert ok(pc.run(pc.command, "--version")) == "chronicle 1.0.0\n"
        again = ok(pc.install())
        assert "service  off" in again and "could not be turned on" not in again, "only a new installation tries it"
    finally:
        if flag == "read-only":
            folder.chmod(0o700)
    pc.set_flag(flag or "nothing", False)
    if daemon == "ok":
        ok(pc.run(pc.command, "service", "on"))
        assert pc.service_pid() == pc.holder() is not None


def test_settings_from_before_do_not_let_a_new_installation_use_claude(computers):
    pc = computers()
    pc.release("1.0.0")
    ok(pc.install())
    ok(pc.run(pc.command, "config", "summaries", "on"))
    said = ok(pc.install())
    assert "service  on" in said and "makes no Claude calls" not in said and "Automatic summaries are on: " in said
    ok(pc.run(pc.command, "uninstall"))
    said = ok(pc.install())
    assert "service  off" in said and "Automatic summaries are on: " in said and "could not be" not in said and pc.service_pid() is None
    ok(pc.run(pc.command, "config", "summaries", "off"))
    ok(pc.run(pc.command, "uninstall"))
    said = ok(pc.install())
    assert "service  on" in said and "Automatic summaries are off. " in said and pc.service_pid() == pc.holder() is not None


def test_no_service_option(computers):
    pc = computers()
    pc.release("1.0.0")
    ok(pc.install("--no-service"))
    assert pc.service_pid() is None and not pc.service_file().exists()
    ok(pc.run(pc.command, "service", "on"))
    assert pc.service_pid() == pc.holder()
    ok(pc.install("--no-service"))
    assert pc.service_pid() is None and not pc.service_file().exists()


def test_version_can_be_pinned(computers):
    pc = computers()
    pc.release("1.0.0")
    pc.release("1.0.1")
    ok(pc.install("--service", "--version", "v1.0.0"))
    assert ok(pc.run(pc.command, "--version")) == "chronicle 1.0.0\n"
    ok(pc.install(CHRONICLE_VERSION="1.0.1"))
    assert ok(pc.run(pc.command, "--version")) == "chronicle 1.0.1\n"
    ok(pc.run(pc.command, "update", "1.0.0"))
    assert ok(pc.run(pc.command, "--version")) == "chronicle 1.0.0\n"


def test_published_installer_belongs_to_its_release(computers):
    pc = computers()
    pc.release("1.0.0")
    pc.release("1.0.1")
    ok(pc.run("/bin/bash", pc.releases / "v1.0.0/install.sh"))
    assert ok(pc.run(pc.command, "--version")) == "chronicle 1.0.0\n"


# --- Refused before anything changes ---

def spoil_checksum(pc):
    file = pc.releases / "v1.0.0" / "chronicle-darwin-arm64.tar.gz"
    file.write_bytes(file.read_bytes() + b"x")


def spoil_version(pc):
    archive = pc.release("1.0.9")
    for suffix in ("", ".sha256"):
        os.replace(f"{archive}{suffix}", pc.releases / "v1.0.0" / (archive.name + suffix))


@pytest.mark.parametrize("prepare, args, reason", [
    (lambda pc: pc.set_flag("offline"), [], "Cannot reach"),
    (spoil_checksum, [], "damaged"),
    (spoil_version, ["--version", "1.0.0"], "not 1.0.0"),
    (lambda pc: None, ["--version", "v2.0.0"], "Cannot download"),
    (lambda pc: None, ["--version", "v0.12.6"], "for Chronicle 1.0 and newer"),
    (lambda pc: None, ["--version", "latest-ish"], "is not a version"),
    (lambda pc: None, ["--frobnicate"], "Unknown option"),
    (lambda pc: pc.bin.joinpath("uname").write_text("#!/bin/sh\necho Plan9\n"), [], "no build for"),
], ids=["offline", "checksum", "wrong version inside", "unknown version", "old version", "no version", "option", "platform"])
def test_refused_download_leaves_the_old_install_alone(computers, prepare, args, reason):
    pc = computers()
    pc.release("1.0.0")
    ok(pc.install("--service"))
    before, daemon, calls = snapshot(pc), pc.holder(), pc.calls()
    prepare(pc)
    assert reason in failed(pc.install(*args)) and snapshot(pc) == before
    assert pc.holder() == daemon and alive(daemon)
    assert "launchctl" not in pc.calls().removeprefix(calls)


def test_new_installer_with_an_old_latest_release(computers):
    pc = computers()
    pc.release("1.0.0")
    (pc.releases / "v1.0.0").rename(pc.releases / "v0.12.6")
    (pc.releases / "latest").unlink()
    (pc.releases / "latest").symlink_to("v0.12.6")
    assert "not for v0.12.6. Nothing was changed." in failed(pc.install("--service"))
    assert not pc.chronicle.exists()


def test_checksum_failure_on_an_empty_computer_leaves_nothing(computers):
    pc = computers()
    pc.release("1.0.0")
    spoil_checksum(pc)
    failed(pc.install("--service"))
    assert not pc.chronicle.exists() and not pc.command.parent.exists()


@pytest.mark.parametrize("kind", ["file", "link", "directory"])
def test_foreign_command_in_the_way(computers, kind):
    pc = computers()
    pc.release("1.0.0")
    file = pc.command
    file.parent.mkdir(parents=True)
    if kind == "file":
        file.write_text("mine")
    elif kind == "link":
        file.symlink_to("/opt/other/tool")
    else:
        file.mkdir()
    assert f"{file} is not Chronicle's" in failed(pc.install("--service"))
    assert os.path.lexists(file) and pc.service_pid() is None and not pc.chronicle.exists()
    if kind == "file":
        assert file.read_text() == "mine"


def test_foreign_service_file_stays(computers):
    pc = computers()
    pc.release("1.0.0")
    pc.service_file().parent.mkdir(parents=True)
    pc.service_file().write_bytes(plistlib.dumps({"Label": "com.chronicle.daemon", "ProgramArguments": ["/bin/other"]}))
    before = pc.service_file().read_bytes()
    assert "was not written by Chronicle" in (said := failed(pc.install("--service"))) and "Nothing was changed." in said
    assert "service  off for this Chronicle, because the service of this account belongs to another" in ok(pc.install())
    assert pc.service_file().read_bytes() == before and pc.service_pid() is None
    ok(pc.run(pc.command, "uninstall"))
    assert pc.service_file().read_bytes() == before


# --- Failure and interruption ---

def snapshot(pc: Computer) -> dict:
    return {
        "command": os.readlink(pc.command) if pc.command.is_symlink() else None,
        "service": pc.service_file().read_bytes() if pc.service_file().exists() else None,
        "runs": pc.service_pid() is not None,
        "settings": pc.settings.read_text() if pc.settings.exists() else None,
        "runtimes": pc.runtimes() if (pc.chronicle / "runtime").exists() else [],
        "current": os.path.realpath(pc.chronicle / "runtime/current"),
    }


def start_with(pc: Computer, state: str) -> None:
    if state == "new":
        pc.release("1.0.0")
        ok(pc.install())


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize("state", ["nothing", "new"])
def test_daemon_that_does_not_start_is_rolled_back(computers, platform, state):
    pc = computers(platform)
    start_with(pc, state)
    before = snapshot(pc)
    pc.release("1.0.1", daemon="crash")
    said = failed(pc.install("--service"))
    assert "The daemon did not start." in said and "the new daemon cannot start" in said
    assert "The installation was undone; everything is as it was before." in said
    assert snapshot(pc) == before and (state == "new" or not list(pc.chronicle.glob("chronicle.db*")))
    if state != "nothing":
        assert alive(pc.service_pid()) and pc.holder() == pc.service_pid()


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize("daemon, flag", [("crash", ""), ("ok", "reject")])
def test_a_first_install_that_is_undone_leaves_nothing(computers, platform, daemon, flag):
    pc = computers(platform)
    pc.release("1.0.0", daemon=daemon)
    pc.set_flag(flag or "nothing")
    before = sorted(pc.home.rglob("*"))
    assert "The installation was undone; everything is as it was before." in failed(pc.install("--service"))
    assert sorted(pc.home.rglob("*")) == before
    mine = pc.chronicle / "notes.txt"
    mine.parent.mkdir()
    mine.touch()
    before = sorted(pc.home.rglob("*"))
    failed(pc.install("--service"))
    assert sorted(pc.home.rglob("*")) == before, "in a folder that was in use"


@pytest.mark.parametrize("platform", PLATFORMS)
def test_a_service_file_that_cannot_be_replaced_leaves_the_old_daemon_running(computers, platform):
    pc = computers(platform)
    start_with(pc, "new")
    before = snapshot(pc)
    pc.release("1.0.1")
    folder = pc.service_file().parent
    folder.chmod(0o500)
    try:
        if os.access(folder, os.W_OK):
            pytest.skip("this user can write anything")
        said = failed(pc.install("--service"))
    finally:
        folder.chmod(0o700)
    assert "cannot write" in said and "everything is as it was before" in said and snapshot(pc) == before
    assert alive(pc.service_pid()) and pc.holder() == pc.service_pid() and pc.daemon_env()["version"] == "1.0.0"


@pytest.mark.parametrize("platform", PLATFORMS)
def test_service_that_is_not_accepted_is_rolled_back(computers, platform):
    pc = computers(platform)
    pc.release("1.0.0")
    pc.set_flag("reject")
    assert "undone" in failed(pc.install("--service"))
    assert snapshot(pc)["command"] is None and not pc.service_file().exists()
    ok(pc.install("--no-service"))


@pytest.mark.parametrize("recorded", [True, False])
def test_a_disk_without_room_for_a_folder_is_left_as_it_was(computers, recorded):
    pc = computers()
    pc.release("1.0.0")
    script(pc.bin / "mktemp", "import os, sys\nif 'runtime' in sys.argv[-1]: sys.exit('No space left on device')\nos.execv('/usr/bin/mktemp', sys.argv)")
    if recorded:
        pc.chronicle.mkdir()
        (pc.chronicle / "chronicle.db").touch()
    assert "Cannot make a folder" in failed(pc.install())
    assert os.listdir(pc.chronicle) == ["chronicle.db"] if recorded else not pc.chronicle.exists()


@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP])
@pytest.mark.parametrize("state", ["nothing", "new"])
def test_interrupted_install_is_undone(computers, number, state):
    pc = computers()
    start_with(pc, state)
    before = snapshot(pc)
    pc.release("1.0.1")
    pc.set_flag("hang")
    install = subprocess.Popen(["/bin/bash", REPO / "install.sh"], env=pc.env, start_new_session=True,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    wait_for((pc.state / "hanging").exists)
    pc.set_flag("hang", False)
    os.killpg(install.pid, number)
    said = install.communicate(timeout=30)[0]
    assert install.returncode == 130, said
    assert "undone" in said and snapshot(pc) == before
    if state != "nothing":
        assert alive(pc.service_pid())


@pytest.mark.parametrize("word, loads", [("finish-install", "chronicle.paths"), ("finish-install", "chronicle.install"), ("finish-install", "chronicle.db"),
                                         ("list", "chronicle.paths"), ("list", "chronicle.__main__"), ("list", "chronicle.db")])
def test_ctrl_c_while_the_program_still_loads(tmp_path, word, loads):
    start = f"""
import os, signal, sys
class Terminal:
    def find_spec(name, *_):
        if name == {loads!r}:
            os.kill(os.getpid(), signal.SIGINT)
sys.meta_path.insert(0, Terminal)
from chronicle import loading
loading.begin()
from chronicle._entrypoint import main
sys.exit(main())"""
    done = subprocess.run([sys.executable, "-c", start, word], cwd=REPO, env={"HOME": str(tmp_path), "PYTHONDONTWRITEBYTECODE": "1"},
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
    assert (done.returncode, done.stdout) == (130, "")
    assert done.stderr == ("Interrupted.\nNothing was changed.\n" if word == "finish-install" else "")


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize("state", ["nothing", "new"])
def test_killed_install_can_be_repeated(computers, platform, state):
    pc = computers(platform)
    start_with(pc, state)
    pc.release("1.0.1")
    pc.set_flag("hang")
    install = subprocess.Popen(["/bin/bash", REPO / "install.sh"], env=pc.env, start_new_session=True,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    wait_for((pc.state / "hanging").exists)
    pc.set_flag("hang", False)
    os.killpg(install.pid, signal.SIGKILL)
    install.wait()
    assert pc.run(pc.command, "--version").returncode == 0, "the command works even now"
    ok(pc.install())
    assert ok(pc.run(pc.command, "--version")) == "chronicle 1.0.1\n"
    assert pc.holder() == pc.service_pid() is not None and pc.daemon_env()["version"] == "1.0.1"


def test_two_installs_at_once(computers):
    pc = computers()
    pc.release("1.0.0")
    pc.set_flag("hang")
    first = subprocess.Popen(["/bin/bash", REPO / "install.sh", "--service"], env=pc.env, start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    wait_for((pc.state / "hanging").exists)
    pc.set_flag("hang", False)
    assert "Another installation or `chronicle service` is running" in failed(pc.install("--service"))
    held = subprocess.run([sys.executable, "-m", "chronicle", "service", "off"], cwd=REPO, env=pc.env, capture_output=True, text=True, timeout=60)
    assert held.returncode == 1 and "An installation, or another `chronicle service`, is running." in " ".join(held.stderr.split())
    os.killpg(first.pid, signal.SIGTERM)
    first.wait(30)
    ok(pc.install())


# --- Another folder for units, and no service manager ---

def test_a_systemd_that_looks_for_units_elsewhere(computers):
    """XDG_CONFIG_HOME is set for the user's systemd, and not in the terminal."""
    pc = computers("linux")
    pc.release("1.0.0")
    pc.set_flag("other-config")
    for _ in range(2):
        assert "service  on" in ok(pc.install("--service")) and pc.service_pid() == pc.holder() is not None
    ok(pc.run(pc.command, "service", "off"))
    assert pc.service_pid() is None and not list(pc.home.rglob("*chronicle-daemon*"))
    ok(pc.run(pc.command, "service", "on"))
    assert pc.service_pid() == pc.holder() is not None
    ok(pc.run(pc.command, "uninstall"))
    assert pc.service_pid() is None and not list(pc.home.rglob("*chronicle-daemon*"))


@pytest.mark.parametrize("platform", PLATFORMS)
def test_without_a_service_manager(computers, platform):
    pc = computers(platform)
    pc.release("1.0.0")
    pc.set_flag("no-manager")
    said = failed(pc.install("--service"))
    assert "cannot be turned on here" in said and "Install without `--service`" in said and "Nothing was changed." in said
    assert not os.path.lexists(pc.command)
    assert "service  off" in ok(pc.install()) and not pc.service_file().exists()
    ok(pc.run(pc.command, "uninstall"))
    assert not (pc.chronicle / "runtime").exists()


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize("runs", [False, True])
def test_update_where_the_service_manager_cannot_be_asked(computers, platform, runs):
    """Over ssh, where nobody is logged in, the service waits for the next login. A daemon that ran goes on running."""
    pc = computers(platform)
    pc.release("1.0.0")
    ok(pc.install("--service"))
    pc.release("1.0.1")
    if not runs:
        pc.run("launchctl", "bootout", "gui/501/com.chronicle.daemon") if platform == "darwin" else pc.run("systemctl", "--user", "stop", "x")
    pc.set_flag("no-manager")
    said = ok(pc.install())
    if runs:
        assert "takes over when this computer starts again" in said and "was stopped" not in said
        assert pc.daemon_env()["version"] == "1.0.1" and alive(pc.holder()) and f"on and running (process {pc.holder()})" in said
    else:
        assert "service  not running now" in said and "set to start at your next login" in said and not alive(pc.holder())
    assert b"runtime/current/chronicle" in pc.service_file().read_bytes()
