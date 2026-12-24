import errno
import json
import os
import plistlib
import re
import shlex
import signal
import subprocess
import sys
import tempfile

import pytest

from chronicle import locks, paths, service
from tests.support.computer import Computer, script, wait_for

DAEMON = r'''
import json, os, signal, sys, time
sys.path.insert(0, REPO)
from chronicle import paths
from chronicle.locks import DaemonLock
if (paths.home() / "crash").exists():
    print((paths.home() / "crash").read_text())
    sys.exit(1)
lock = DaemonLock.acquire()
(paths.home() / "daemon-env.json").write_text(json.dumps(dict(os.environ)))
signal.signal(signal.SIGTERM, signal.SIG_IGN if (paths.home() / "stubborn").exists() else lambda *_: sys.exit(0))
end = time.monotonic() + 60
while time.monotonic() < end and paths.home().exists():
    time.sleep(0.05)
'''


@pytest.fixture(params=["darwin", "linux"])
def pc(request, tmp_path, monkeypatch):
    computer = Computer(tmp_path / "pc", request.param)
    for name in list(os.environ):
        if name.startswith(("CHRONICLE", "CLAUDE")) or name.lower().endswith("_proxy"):
            monkeypatch.delenv(name)
    for name, value in computer.env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(sys, "platform", request.param)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(service, "START_SECONDS", 3.0)
    monkeypatch.setattr(service, "STEADY_SECONDS", 0.2)
    monkeypatch.setattr(service, "STOP_SECONDS", 5.0)
    script(paths.runtime_dir() / "v" / "chronicle", DAEMON, REPO=str(service.__file__.rsplit("/", 2)[0]))
    (paths.runtime_dir() / "current").symlink_to("v")
    yield computer
    computer.shut_down()


def test_on_and_off(pc):
    assert service.status() == service.Status(pc.service_file(), False, None, False, None, "")
    assert service.problems() == []
    pid = service.turn_on()
    assert pid == locks.running_daemon() == pc.service_pid()
    assert service.status() == service.Status(pc.service_file(), True, pc.chronicle, True, pid, "")
    assert service.problems() == [] and service.is_ours()
    assert service.turn_off() is True
    assert service.status() == service.Status(pc.service_file(), False, None, False, None, "")
    assert not list(pc.home.rglob("*chronicle-daemon*"))
    assert service.turn_off() is False


def test_on_again_restarts_the_daemon_with_the_new_environment(pc, monkeypatch):
    first = service.turn_on()
    monkeypatch.setenv("PATH", f"{os.environ['PATH']}:/opt/new/bin")
    second = service.turn_on()
    assert first != second == pc.service_pid()
    assert "/opt/new/bin" in json.loads((pc.chronicle / "daemon-env.json").read_text())["PATH"]


def test_environment(pc, monkeypatch):
    monkeypatch.setenv("PATH", f"/opt/node/bin:relative:{os.environ['PATH']}:/opt/node/bin")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(pc.home / "other claude"))
    monkeypatch.setenv("HTTPS_PROXY", "http://user:pass@proxy:8080")
    monkeypatch.setenv("no_proxy", "localhost")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "not-for-a-file")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-for-a-file")
    service.turn_on()
    got = json.loads((pc.chronicle / "daemon-env.json").read_text())
    path = got["PATH"].split(":")
    assert path[0] == "/opt/node/bin" and path.count("/opt/node/bin") == 1, "the user's order decides which claude runs"
    assert "relative" not in path
    assert got["CLAUDE_CONFIG_DIR"] == str(pc.home / "other claude")
    assert got["HTTPS_PROXY"] == "http://user:pass@proxy:8080" and got["no_proxy"] == "localhost"
    assert got["CHRONICLE_HOME"] == str(pc.chronicle)
    assert b"not-for-a-file" not in pc.service_file().read_bytes()
    assert pc.service_file().stat().st_mode & 0o777 == 0o600


def test_an_upgrade_keeps_what_this_shell_lacks(pc, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/srv/claude")
    monkeypatch.setenv("https_proxy", "http://old:1")
    service.write_file()
    monkeypatch.delenv("CLAUDE_CONFIG_DIR")
    monkeypatch.setenv("https_proxy", "http://new:1")
    service.write_file(keep_environment=True)
    _, env = service._manager().parse(pc.service_file().read_bytes())
    assert env["CLAUDE_CONFIG_DIR"] == "/srv/claude" and env["https_proxy"] == "http://new:1"
    service.write_file()
    assert "CLAUDE_CONFIG_DIR" not in service._manager().parse(pc.service_file().read_bytes())[1]


def test_a_daemon_that_ends_at_once(pc):
    (pc.chronicle / "crash").write_text("something is wrong")
    (pc.chronicle / "daemon.log").write_text(service.log_line("old line"))
    with pytest.raises(service.ServiceError, match="did not start.*\n.*something is wrong") as error:
        service.turn_on()
    assert "old line" not in str(error.value)
    assert any("no daemon is running" in p or "not loaded" in p for p in service.problems())


def test_a_full_disk_is_named_and_not_a_temporary_file(pc, monkeypatch):
    def full(*given, **options):
        raise OSError(errno.ENOSPC, "No space left on device", *given[:1])

    says = r"the disk is full, so nothing can be stored in {} \(No space left on device\)\. Make room, then try again\.$"
    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", lambda file: full())
        with pytest.raises(service.ServiceError, match=f"^cannot write {pc.service_file()}: {says.format(pc.service_file().parent)}"):
            service.turn_on()
    (pc.chronicle / "crash").touch()
    monkeypatch.setattr(tempfile, "TemporaryFile", full)
    with pytest.raises(OSError) as error:
        service.turn_on()
    assert re.match(says.format(pc.chronicle), paths.told(error.value))


def test_service_rejected_by_the_manager(pc):
    pc.set_flag("reject")
    with pytest.raises(service.ServiceError, match="Input/output error|Job for .* failed"):
        service.turn_on()


def test_no_manager(pc):
    pc.set_flag("no-manager")
    with pytest.raises(service.ManagerUnavailable):
        service.turn_on()
    assert not pc.service_file().exists() and service.status().loaded is False
    service.turn_off()


def test_a_manager_that_cannot_be_asked_is_not_a_service_that_does_not_run(pc):
    pid = service.turn_on()
    pc.set_flag("no-manager")
    assert (service.status().loaded, service.status().pid, service.problems()) == (None, pid, [])
    os.kill(pid, signal.SIGKILL)
    wait_for(lambda: locks.running_daemon() is None)
    assert "No daemon is running" in service.problems()[0]


def test_manager_program_missing(pc, monkeypatch):
    monkeypatch.setenv("PATH", str(pc.root / "nothing"))
    with pytest.raises(service.ManagerUnavailable, match="was not found"):
        service.turn_on()


def test_unsupported_system(pc, monkeypatch):
    monkeypatch.setattr(sys, "platform", "freebsd14")
    assert service.status().file is None and service.problems() == [] and service.turn_off() is False
    with pytest.raises(service.ManagerUnavailable, match="freebsd14"):
        service.turn_on()


def test_a_daemon_nobody_manages_is_replaced(pc):
    stray = subprocess.Popen([paths.runtime_dir() / "current/chronicle", "daemon"],
                             env=os.environ | {"CHRONICLE_HOME": str(pc.chronicle)}, start_new_session=True)
    wait_for(lambda: locks.running_daemon() == stray.pid)
    assert service.turn_on() != stray.pid
    assert stray.wait(5) == 0


def test_a_daemon_that_ignores_the_request_to_stop(pc, monkeypatch):
    monkeypatch.setattr(service, "STOP_SECONDS", 0.5)
    (pc.chronicle / "stubborn").touch()
    stray = subprocess.Popen([paths.runtime_dir() / "current/chronicle", "daemon"],
                             env=os.environ | {"CHRONICLE_HOME": str(pc.chronicle)}, start_new_session=True)
    wait_for(lambda: locks.running_daemon() == stray.pid and (pc.chronicle / "daemon-env.json").exists())
    subprocess.run(["sleep", "0.3"])
    service.stop()
    assert stray.wait(5) == -signal.SIGKILL


def test_a_number_in_daemon_pid_is_not_enough_to_be_killed(pc):
    bystander = subprocess.Popen(["sleep", "30"])
    paths.daemon_pid().write_text(str(bystander.pid))
    service.stop()
    assert bystander.poll() is None
    bystander.kill()
    bystander.wait()


def test_another_program_that_locks_its_daemon_pid_goes_on(pc):
    """In a home that was in use before."""
    paths.daemon_pid().write_text("")
    other = subprocess.Popen([sys.executable, "-c", "import fcntl, os, sys, time\nfile = open(sys.argv[1], 'w')\n"
                              "fcntl.flock(file, fcntl.LOCK_EX)\nprint(os.getpid(), file=file, flush=True)\ntime.sleep(60)", paths.daemon_pid()])
    try:
        wait_for(lambda: paths.daemon_pid().read_text() == f"{other.pid}\n")
        assert locks.running_daemon() is None
        service.stop()
        with pytest.raises(service.ServiceError, match="daemon.pid was not written by Chronicle"):
            service.turn_on()
        assert other.poll() is None and not pc.service_file().exists()
    finally:
        other.kill()
        other.wait()


def test_service_of_another_home_is_left_alone(pc, monkeypatch):
    pid = service.turn_on()
    before = pc.service_file().read_bytes()
    monkeypatch.setenv("CHRONICLE_HOME", str(pc.home / "second"))
    assert not service.is_ours() and service.installed_for() == pc.chronicle
    off = f"CHRONICLE_HOME={shlex.quote(str(pc.chronicle))} chronicle service off"
    for change in (service.turn_on, service.turn_off, service.write_file):
        with pytest.raises(service.ServiceError, match="works for the Chronicle in .*, not for this one") as error:
            change()
        assert str(error.value).endswith(f"`{off}` turns it off.")
    service.stop()
    assert pc.service_file().read_bytes() == before and pc.service_pid() == pid
    assert service.problems() == [f"The service file {pc.service_file()} belongs to the Chronicle in {pc.chronicle}. "
                                  f"To use this one instead, run `{off}`, then run `chronicle service on`."]


@pytest.mark.parametrize("content", [b"", b"not a service file", b"[Service]\nExecStart=/usr/bin/other daemon\n",
                                     plistlib.dumps({"Label": "x"}),
                                     plistlib.dumps({"ProgramArguments": ["/usr/bin/other", "daemon"]})])
def test_foreign_file_is_never_replaced(pc, content):
    paths.make_dir(pc.service_file().parent)
    pc.service_file().write_bytes(content)
    for change in (service.turn_on, service.turn_off, service.write_file):
        with pytest.raises(service.ServiceError, match="not written by Chronicle"):
            change()
    assert pc.service_file().read_bytes() == content
    assert "was not written by Chronicle. To use Chronicle's, move it away, then run `chronicle service on`." in service.problems()[0]


def test_problems(pc):
    service.turn_on()
    os.kill(pc.service_pid(), signal.SIGKILL)
    wait_for(lambda: locks.running_daemon() is None)
    assert "no daemon is running" in service.problems()[0]
    service.stop()
    assert "not loaded" in service.problems()[0]
    (paths.runtime_dir() / "current").unlink()
    assert "is missing" in service.problems()[0]


def test_the_pretend_systemd_does_what_0_12_asks_of_the_real_one(tmp_path):
    """Its installer and its commands use other verbs than this version."""
    pc = Computer(tmp_path / "pc", "linux")
    unit, link = pc.service_file().name, pc.service_file().parent / "default.target.wants" / pc.service_file().name

    def systemctl(*words):
        done = pc.run("systemctl", "--user", *words)
        return done.returncode, done.stdout.strip()

    try:
        assert systemctl("enable", "--now", unit)[0] == systemctl("disable", "--now", unit)[0] == 1 and systemctl("start", unit)[0] == 5
        pc.old_install()
        assert systemctl("is-active", unit) == (0, "active") and systemctl("is-active", "--quiet", unit) == (0, "") and link.is_symlink()
        first = pc.service_pid()
        assert systemctl("start", unit)[0] == 0 and pc.service_pid() == first
        assert systemctl("stop", unit)[0] == 0 and systemctl("is-active", unit) == (3, "inactive") and link.is_symlink()
        assert systemctl("start", unit)[0] == 0 and pc.service_pid() not in (None, first)
        assert systemctl("disable", "--now", unit)[0] == 0 and pc.service_pid() is None and not os.path.lexists(link)
    finally:
        pc.shut_down()


# --- The files themselves ---

NASTY = ["plain", "with space", 'quo"te', "it's", "back\\slash", "100%h", "$HOME ${X}", "a & b <c>", "ünï", "\\", "x\\\\\" y"]


@pytest.mark.parametrize("manager", [service._Launchd, service._Systemd])
def test_any_path_survives(manager, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    program = "-".join(NASTY) if manager is service._Launchd else "with space 100%h $HOME ${X} a & b <c> ünï"
    command = [f"/opt/{program}/chronicle", *NASTY, "daemon"]
    env = {f"V{number}": text for number, text in enumerate(NASTY)} | {"EQUALS": "a=b=c", "EMPTY": ""}
    assert manager.parse(manager.render(command, env)) == (command, env)


def test_a_path_that_is_not_utf_8_survives_in_a_unit(tmp_path, monkeypatch):
    """A folder that was named in another locale."""
    monkeypatch.setenv("HOME", str(tmp_path))
    command, env = [os.fsdecode(b"/opt/caf\xe9/chronicle"), "daemon"], {"CHRONICLE_HOME": os.fsdecode(b"/srv/caf\xe9")}
    content = service._Systemd.render(command, env)
    assert b"/opt/caf\xe9/chronicle" in content and service._Systemd.parse(content) == (command, env)


def test_unit_as_another_parser_reads_it(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", f"{tmp_path}/a b%c")
    monkeypatch.delenv("CHRONICLE_HOME", raising=False)
    text = service._Systemd.render(["/a b/$x/chronicle", "$y", "daemon"], {"P": 'a"b\\c %d $e'}).decode()
    values = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
    assert shlex.split(values["ExecStart"]) == ["/a b/$x/chronicle", "$$y", "daemon"]
    assert shlex.split(values["Environment"]) == ['P=a"b\\c %%d $e']
    assert values["WorkingDirectory"] == f"{tmp_path}/a b%%c"
    assert values["StandardOutput"] == f"append:{tmp_path}/a b%%c/.chronicle/daemon.log"


def test_line_breaks_cannot_add_settings_to_a_unit(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    with pytest.raises(service.ServiceError, match="cannot hold"):
        service._Systemd.render(["/x"], {"A": "1\nExecStartPre=/bin/evil"})


def test_launchd_is_asked_again_while_the_old_job_goes_away(tmp_path, monkeypatch):
    pc = Computer(tmp_path / "pc")
    for name, value in pc.env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("CHRONICLE_HOME", raising=False)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(service, "STEADY_SECONDS", 0.2)
    script(paths.runtime_dir() / "current/chronicle", DAEMON, REPO=str(service.__file__.rsplit("/", 2)[0]))
    pc.set_flag("busy")
    try:
        assert service.turn_on() == pc.service_pid()
        assert pc.calls().count("bootstrap") == 2
    finally:
        pc.shut_down()


def test_source_checkout_runs_through_python(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert service.command() == [sys.executable, "-m", "chronicle", "daemon"]
