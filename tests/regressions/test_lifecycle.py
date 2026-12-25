"""Coming, staying in the background and going: what once went wrong there, tried again.

Everybody here has the real installer and the real program made from this source code, on a pretend
Mac or a pretend Linux computer (tests/scenarios/person.py). The other tests of these parts are in
test_install.py, test_service.py, test_install_hooks.py, test_uninstall.py, test_update.py and test_doctor.py.
"""
from __future__ import annotations

import contextlib
import gzip
import json
import os
import plistlib
import re
import shutil
import signal
import subprocess

import pytest

from chronicle import claude_cli, service
from tests.scenarios import person as persons
from tests.scenarios.person import VERSION, Person
from tests.support.computer import MANAGER, REPO, script, wait_for
from tests.support.shell import Done

NEWER = "99.0.8"  # than any real one
PLATFORMS = ["darwin", "linux"]
KEY = "sk-ant-api03-" + "Ab1" * 30 + "-AA"  # invented

# The pretend platform, and a daemon that counts as started a little sooner.
_SETTING = """
import shutil, subprocess
sys.platform = {platform!r}
from chronicle import claude_cli, service
service.STEADY_SECONDS = 0.3
# Only programs of this test and of the system: the usual places could hold the real `claude`.
_usual = claude_cli._search_path
claude_cli._search_path = lambda shell: ":".join(p for p in _usual(shell).split(":") if p.startswith(({root!r}, "/usr/bin", "/bin", "/usr/sbin", "/sbin")))
"""

SLOW_TO_STOP = """
if sys.argv[1:] == ["daemon"]:
    import time
    from chronicle import daemon, paths
    _work = daemon.run
    def _run():
        code = _work()
        time.sleep(1.5)
        paths.make_dir(paths.insight_page().parent)
        paths.insight_page().write_text('<meta name="chronicle-sessions" content="">written while stopping')
        return code
    daemon.run = _run
"""


class Account(Person):
    """A person on either kind of computer."""

    def __init__(self, root, platform: str):
        self.platform = platform
        self.started: list[subprocess.Popen] = []
        super().__init__(root)

    def release(self, version: str = VERSION, change: str = "", latest: bool = True) -> None:
        super().release(version, _SETTING.format(platform=self.platform, root=str(self.root)) + change, latest)

    def start(self, *words: object, **options) -> subprocess.Popen:
        self.started.append(super().start(*words, **options))
        return self.started[-1]

    def shut_down(self) -> None:
        """Also what a failed test left running."""
        for pid in [*(one.pid for one in self.started if one.poll() is None), *(call["pid"] for call in self.claude.calls)]:
            with contextlib.suppress(ProcessLookupError, PermissionError):  # a Mac says the second of one that ended a moment ago
                os.killpg(pid, signal.SIGKILL)
        super().shut_down()

    def manager(self, text: str) -> None:
        """Another service manager. Every version of it answers both names."""
        for name in ("launchctl", "systemctl"):
            script(self.computer.bin / name, "import signal\n[signal.signal(number, signal.SIG_DFL) for number in (1, 2, 15)]\n" + text)

    def daemon_runs(self) -> bool:
        return self.computer.holder() == self.computer.service_pid() is not None and alive(self.computer.holder())

    def starts_a_session(self, event: str, **env: str) -> subprocess.CompletedProcess:
        """Claude Code runs the hook that is in its settings."""
        entry, = json.loads(self.computer.settings.read_text())["hooks"]["SessionStart"][0]["hooks"]
        return self.computer.run(entry["command"], *entry["args"], input=event, **env)

    def said_by_doctor(self, **options) -> tuple[Done, dict[str, str]]:
        """What `doctor --json` printed, and what its checks said by their names."""
        done = self("doctor", "--json", **options)
        checks: dict[str, str] = {}
        for one in json.loads(done.out)["checks"]:
            checks[one["name"]] = f"{checks.get(one['name'], '')}{one['state']}: {one['text']}\n"
        return done, checks


@pytest.fixture
def account(tmp_path, monkeypatch):
    made: list[Account] = []

    def make(platform: str = persons.PLATFORM) -> Account:
        monkeypatch.setattr(persons, "PLATFORM", platform)
        made.append(Account(tmp_path / str(len(made)), platform))
        return made[-1]

    yield make
    for one in made:
        one.shut_down()


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def ok(done: Done) -> str:
    assert done.code == 0, done.out + done.err
    return done.out


def writable(directory) -> bool:
    return os.access(directory, os.W_OK)


# --- The advice about PATH, followed to the letter ---

def follow(person: Account, shell: str, **env: str) -> str:
    """Install, and run the command that the installer advises. Returns that command."""
    person.release()
    person.env["PATH"] = person.env["PATH"].replace(f"{person.command.parent}:", "")
    told = ok(person.runs_installer("--no-service", SHELL=shell, **env))
    advised = told.split("open a new terminal:\n", 1)[1].split("\nUntil then", 1)[0]
    if not shell.endswith("fish"):
        done = person.computer.run("/bin/bash", "-c", advised, **env)
        assert done.returncode == 0, done.stderr
    return advised


@pytest.mark.parametrize("platform, options", [("darwin", ["-l"]), ("linux", ["-i"])])
def test_a_new_bash_window_finds_the_command_after_the_advice(account, platform, options):
    """Terminal on macOS opens login shells, which skip .bashrc; Linux opens the other kind."""
    person = account(platform)
    follow(person, "/bin/bash")
    found = person.computer.run("/bin/bash", *options, "-c", "command -v chronicle", PATH="/usr/bin:/bin")
    assert found.stdout == f"{person.command}\n"


def test_the_advice_for_bash_keeps_what_the_users_profile_does(account):
    """bash reads only the first of .bash_profile, .bash_login and .profile."""
    person = account("darwin")
    (person.computer.home / ".profile").write_text("export GARDEN=beans\n")
    follow(person, "/bin/bash")
    window = person.computer.run("/bin/bash", "-l", "-c", 'echo "$GARDEN"; command -v chronicle', PATH="/usr/bin:/bin")
    assert window.stdout == f"beans\n{person.command}\n"


def test_the_advice_for_zsh_names_the_file_that_zsh_reads(account):
    """With ZDOTDIR set, zsh does not look at ~/.zshrc."""
    person = account()
    folder = person.computer.home / ".config/zsh"
    folder.mkdir(parents=True)
    advised = follow(person, "/bin/zsh", ZDOTDIR=str(folder))
    assert (folder / ".zshrc").exists() and ".local/bin" in (folder / ".zshrc").read_text(), advised


@pytest.mark.parametrize("shell, name", [("/bin/zsh", ".zshrc"), ("/bin/bash", ".bashrc"), ("/bin/dash", ".profile")])
def test_the_advice_leaves_a_last_line_without_a_line_break_whole(account, shell, name):
    person = account("linux")
    file = person.computer.home / name
    file.write_text("alias ll='ls -l'\nsource ~/tools.sh")
    follow(person, shell)
    lines = file.read_text().splitlines()
    assert lines[:2] == ["alias ll='ls -l'", "source ~/tools.sh"] and "export PATH=" in "\n".join(lines[2:])


@pytest.mark.parametrize("shell", ["/bin/zsh", "/bin/bash", "/usr/bin/fish"])
def test_a_shell_start_file_that_cannot_be_written_does_not_matter(account, shell):
    person = account()
    files = [person.computer.home / name for name in (".zshrc", ".bashrc", ".bash_profile")]
    for file in files:
        file.write_text("# mine\n")
        file.chmod(0o400)
    person.release()
    person.env["PATH"] = person.env["PATH"].replace(f"{person.command.parent}:", "")
    told = ok(person.runs_installer("--no-service", SHELL=shell))
    assert "is not on your PATH" in told and "Chronicle 1" in told and {file.read_text() for file in files} == {"# mine\n"}
    assert not (person.computer.home / ".config/fish").exists()


# --- Which computers ---

@pytest.mark.parametrize("translated", [True, False])
def test_a_terminal_under_rosetta_gets_the_build_for_apple_silicon(account, translated):
    person = account("darwin")
    script(person.computer.bin / "uname", 'import sys\nprint("x86_64" if sys.argv[1:] == ["-m"] else "Darwin")\n')
    script(person.computer.bin / "sysctl", "import sys\nasked = sys.argv[1:] == ['-n', 'sysctl.proc_translated']\n"
           "print(1) if TRANSLATED and asked else sys.exit(1)\n", TRANSLATED=translated)
    person.release()
    done = person.runs_installer("--no-service")
    if translated:
        assert "for darwin-arm64" in ok(done) and person("--version").out == f"chronicle {VERSION}\n"
    else:
        assert done.code == 1 and "There is no build for Macs with an Intel processor." in done.err


@pytest.mark.parametrize("system, machine", [("Linux", "aarch64"), ("Darwin", "x86_64")])
def test_a_refusal_does_not_point_to_help_that_was_not_printed(account, system, machine):
    person = account("linux" if system == "Linux" else "darwin")
    script(person.computer.bin / "uname", f'import sys\nprint({machine!r} if sys.argv[1:] == ["-m"] else {system!r})\n')
    script(person.computer.bin / "sysctl", "raise SystemExit(1)\n")
    person.release()
    done = person.runs_installer("--service")
    assert done.code == 1 and done.err.startswith("ERROR: There is no build for ") and done.err.count("\n") == 1
    assert not re.search("above|recipe|below", done.err) and not person.chronicle.exists()


def test_a_program_that_the_system_cannot_load_is_noticed_before_the_running_version_is_stopped(account):
    person = account("linux")
    person.release()
    ok(person.runs_installer("--service"))
    daemon = person.computer.holder()
    loader = "libm.so.6: version `GLIBC_2.35' not found"
    person.release(NEWER, f"if '--version' in sys.argv: sys.exit({loader!r})")
    done = person("update")
    assert done.code == 1 and "The program does not run on this computer. Nothing was changed." in done.err and loader in done.err
    assert person.computer.holder() == daemon and person.daemon_runs() and person("--version").out == f"chronicle {VERSION}\n"


def test_releases_are_built_on_images_that_github_still_has():
    """GitHub ends jobs on a retired image with an error, and then nothing is published."""
    retired = {"macos-11", "macos-12", "macos-13", "macos-14", "ubuntu-18.04", "ubuntu-20.04"}
    for file in (REPO / ".github/workflows").glob("*.yml"):
        images = set(re.findall(r"\b(?:macos|ubuntu)-[\w.]+", re.sub("#.*", "", file.read_text())))
        assert images and not images & retired, file.name


# --- Installing and updating ---

@pytest.mark.parametrize("state", ["nothing", "installed"])
def test_a_command_folder_that_cannot_be_written_changes_nothing(account, state):
    person = account()
    computer = person.computer
    person.release()
    if state == "installed":
        ok(person.runs_installer("--service"))
        ok(person("config", "session_titles", "on"))
    else:
        computer.settings.write_text('{"model": "x"}')
    before, daemon = computer.settings.read_text(), computer.holder()
    computer.command.parent.mkdir(parents=True, exist_ok=True)
    computer.command.parent.chmod(0o500)
    if writable(computer.command.parent):
        pytest.skip("this user can write anything")
    person.release(NEWER)
    done = person.runs_installer()
    computer.command.parent.chmod(0o700)
    if state == "nothing":
        assert done.code == 1 and str(computer.command.parent) in done.err and "Permission denied" in done.err and "Traceback" not in done.err
        assert not person.chronicle.exists() and not computer.service_file().exists() and computer.service_pid() is None
    else:  # the links are right already, so nothing is written there
        assert "is installed." in ok(done) and computer.holder() != daemon and person.daemon_runs()
    assert computer.settings.read_text() == before


def test_a_folder_the_user_already_has_in_the_home_keeps_its_files(account):
    """CHRONICLE_HOME may be a folder that is in use, with a `runtime` of its own."""
    person = account()
    home = person.computer.home / "tools"
    mine = [home / "runtime/my-build.sh", home / "runtime/bin/build", home / "runtime.old/notes.txt"]
    for file in mine:
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("mine")
    for path in home.rglob("*"):
        os.utime(path, (0, 0))
    person.release()
    done = person.runs_installer("--no-service", CHRONICLE_HOME=str(home))
    assert [str(file) for file in mine if not file.exists()] == [], done.out + done.err
    if done.code == 0:
        ok(person("uninstall"))
        assert [str(file) for file in mine if not file.exists()] == []


@pytest.mark.parametrize("folder", ["data", "日本 data"])
def test_installing_updating_and_doctor_in_a_locale_with_few_characters(account, folder):
    person = account()
    latin = {"LC_ALL": "en_US.ISO8859-1", "LANG": "en_US.ISO8859-1"}
    person.release()
    done = person.runs_installer("--service", CHRONICLE_HOME=str(person.computer.home / folder), **latin)
    assert "Traceback" not in done.err and "service  on" in ok(done)
    person.release(NEWER)
    assert "service  on" in ok(person("update", env=latin))
    doctor = person("doctor", env=latin)
    assert "No problem found." in ok(doctor) and "on, process" in doctor.out and doctor.err == ""


@pytest.mark.parametrize("platform", PLATFORMS)
def test_an_update_reads_no_start_files_and_renews_the_service_file(account, platform):
    person = account(platform)
    person.release()
    ok(person.runs_installer("--service"))
    for name in (".bash_profile", ".bash_login", ".profile", ".bashrc"):
        (person.computer.home / name).write_text("export PATH=/nowhere\nexit 0\n")
    file = person.computer.service_file()
    good = file.read_text()
    key = r"\s*<key>ExitTimeOut</key>\s*<integer>\d+</integer>" if platform == "darwin" else r"TimeoutStopSec=\d+\n"
    file.write_text(re.sub(key, "", good))
    assert file.read_text() != good
    person.release(NEWER)
    assert f"Chronicle {NEWER} is installed." in ok(person("update"))
    assert person("--version").out == f"chronicle {NEWER}\n" and person.daemon_runs()
    assert re.search(key, file.read_text())


# What the start code of PyInstaller does before the program runs.
_START_CODE = """
if "LD_LIBRARY_PATH" in os.environ:
    os.environ["LD_LIBRARY_PATH_ORIG"] = os.environ["LD_LIBRARY_PATH"]
os.environ["LD_LIBRARY_PATH"] = os.path.dirname(sys.executable) + "/_internal"
"""


@pytest.mark.parametrize("original", ["", "/opt/lib"])
def test_the_systems_programs_do_not_get_the_packed_programs_libraries(account, original):
    """With its OpenSSL in the way, curl and systemctl of a newer system do not start."""
    person = account("linux")
    computer, log = person.computer, person.root / "libraries"
    itself = computer.bin / "itself"
    itself.mkdir()
    for name in ("curl", "systemctl"):
        (computer.bin / name).rename(itself / name)
        script(computer.bin / name, "import os, sys\nopen(LOG, 'a').write(os.environ.get('LD_LIBRARY_PATH', '') + '\\n')\n"
               "os.execv(REAL, [REAL, *sys.argv[1:]])\n", LOG=str(log), REAL=str(itself / name))
    person.release(VERSION, _START_CODE)
    # The updater of 0.12 hands its own variables on. bash sets them here, because macOS takes them away from system programs.
    given = {"LD_LIBRARY_PATH": f"{person.chronicle}/runtime/_internal"} | ({"LD_LIBRARY_PATH_ORIG": original} if original else {})
    exports = " ".join(f"{name}='{value}'" for name, value in given.items())
    done = computer.run("/bin/bash", "-c", f"export {exports}; . '{computer.releases}/latest/install.sh'")
    assert done.returncode == 0, done.stderr
    person.release(NEWER, _START_CODE)
    user = {"LD_LIBRARY_PATH": original or None}
    ok(person("update", env=user))
    ok(person("service", "on", env=user))
    seen = log.read_text().splitlines()
    assert len(seen) > 10 and set(seen) == {original} and person.daemon_runs()


def test_leftovers_of_an_old_failed_update_go(account):
    person = account()
    person.computer.old_install()
    shutil.copytree(person.chronicle / "runtime", person.chronicle / "runtime.new")
    person.release()
    ok(person.runs_installer())
    assert not (person.chronicle / "runtime.new").exists()
    ok(person("uninstall"))
    assert not list(person.chronicle.glob("runtime*"))


# --- A service manager that takes its time, refuses or cannot be reached ---

def test_an_old_daemon_that_is_slow_to_stop_is_waited_for(account):
    """launchd answers before the old job is gone, and takes no new one until then."""
    person = account("darwin")
    hasty = MANAGER.replace("def end():\n", """def end():
    if name == "launchctl":
        os.kill(job()["pid"], signal.SIGTERM)
        say(36, "Boot-out failed: 36: Operation now in progress")
""").replace("def job():\n", """def job():
    if job_file.exists() and not alive(json.loads(job_file.read_text())["pid"]):
        job_file.unlink()
""")
    assert hasty.count("36") == 2 and hasty.count("job_file.unlink()") == 2
    person.manager(hasty)
    person.release(VERSION, SLOW_TO_STOP)
    ok(person.runs_installer("--service"))

    first = person.computer.holder()
    ok(person("install-daemon"))
    assert person.daemon_runs() and person.computer.holder() != first and not alive(first)

    person.release(NEWER, SLOW_TO_STOP)
    assert "service  on" in ok(person("update"))
    assert person.daemon_runs() and person("--version").out == f"chronicle {NEWER}\n"

    last = person.computer.holder()
    ok(person("uninstall", "--purge", input="yes\n"))
    assert not alive(last) and not person.chronicle.exists(), "nothing is written after everything was deleted"


@pytest.mark.parametrize("platform", PLATFORMS)
def test_a_service_that_the_manager_does_not_stop_is_not_called_off(account, platform):
    person = account(platform)
    refuses = MANAGER.replace("""        end()
    elif verb == "bootstrap":
""", """        say(1, "Boot-out failed: 1: Operation not permitted")
    elif verb == "bootstrap":
""").replace("""    elif verb == "stop":
""", """    elif verb == "stop":
        say(1, "Failed to stop chronicle-daemon.service: Access denied")
""")
    assert "Operation not permitted" in refuses and "Access denied" in refuses
    person.release(VERSION, "service.STOP_SECONDS = 0.5")
    ok(person.runs_installer("--service"))
    person.manager(refuses)
    file, daemon = person.computer.service_file(), person.computer.holder()
    for words in (("uninstall-daemon",), ("uninstall",)):
        done = person(*words)
        assert done.code == 1 and re.search("Operation not permitted|Access denied", done.err) and "is off" not in done.out, done
        assert file.exists() and person.computer.holder() == daemon and person.daemon_runs() and person.command.exists()


def test_without_the_users_systemd_turning_the_service_off_still_ends_the_daemon(account):
    person = account("linux")
    person.release()
    ok(person.runs_installer("--service"))
    daemon = person.computer.holder()
    person.computer.set_flag("no-manager")
    assert "is off" in ok(person("uninstall-daemon"))
    assert not alive(daemon) and not person.computer.service_file().exists()
    assert not list(person.computer.home.rglob("*.wants/*")), "it does not come back at the next login"


# A systemd that can only be reached through the runtime directory of its user, which exists.
_BUS = """
import os, sys
if os.environ.get("XDG_RUNTIME_DIR") != f"/run/user/{os.getuid()}" or "DBUS_SESSION_BUS_ADDRESS" in os.environ:
    print("Failed to connect to bus: No medium found", file=sys.stderr)
    sys.exit(1)
"""
_RUNTIME_DIRECTORY = """
from pathlib import Path
_is_dir = Path.is_dir
Path.is_dir = lambda self, **options: str(self) == f"/run/user/{os.getuid()}" or _is_dir(self, **options)
"""


@pytest.mark.parametrize("given", [None, "/run/user/0"], ids=["cron or su -", "su from root"])
def test_an_update_from_another_kind_of_login_leaves_a_daemon_running(account, given):
    """cron and `su -` set no XDG_RUNTIME_DIR, a plain `su` keeps the one of the user before."""
    person = account("linux")
    person.manager(_BUS + MANAGER)
    person.release(VERSION, _RUNTIME_DIRECTORY)
    ok(person.runs_installer("--service", XDG_RUNTIME_DIR=f"/run/user/{os.getuid()}"))
    person.release(NEWER, _RUNTIME_DIRECTORY)
    done = person("update", env={"XDG_RUNTIME_DIR": given, "DBUS_SESSION_BUS_ADDRESS": given and f"unix:path={given}/bus"})
    assert "service  on" in ok(done) and person.daemon_runs()


def test_doctor_does_not_call_a_running_daemon_broken_when_systemd_cannot_be_asked(account):
    """As in `docker exec`, or after `su`."""
    person = account("linux")
    person.release()
    ok(person.runs_installer("--service"))
    assert ok(person("doctor", "--json"))
    person.computer.set_flag("no-manager")
    done, checks = person.said_by_doctor()
    assert person.daemon_runs() and done.code == 0, checks["service"]


# --- The daemon ---

def test_a_daemon_nobody_manages_is_ended_by_every_way_to_turn_chronicle_off(account):
    person = account()
    person.release()
    ok(person.runs_installer("--no-service"))
    for words in (("uninstall-daemon",), ("daemon", "--stop"), ("uninstall",)):
        stray = person.start("daemon", stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        wait_for(lambda: person.computer.holder() == stray.pid)
        done, checks = person.said_by_doctor()
        assert f"a daemon runs (process {stray.pid})" in checks["service"], "doctor tells of it"
        ok(person(*words))
        assert stray.wait(5) == 0


@pytest.mark.parametrize("platform", PLATFORMS)
def test_daemon_stop_is_not_undone_by_the_service_manager(account, platform):
    person = account(platform)
    person.release()
    ok(person.runs_installer("--service"))
    daemon = person.computer.holder()
    ok(person("daemon", "--stop"))
    assert not alive(daemon) and person.computer.service_pid() is None and not person.computer.service_file().exists()


@pytest.mark.parametrize("platform", PLATFORMS)
def test_uninstall_ends_a_service_whose_file_somebody_deleted(account, platform):
    person = account(platform)
    person.release()
    ok(person.runs_installer("--service"))
    daemon, file = person.computer.holder(), person.computer.service_file()
    only_after_failure = (plistlib.loads(file.read_bytes())["KeepAlive"] == {"SuccessfulExit": False} if platform == "darwin"
                          else "\nRestart=on-failure\n" in file.read_text())
    file.unlink()
    ok(person("uninstall"))
    assert not alive(daemon) and only_after_failure and person.log().endswith("Stopped.\n"), "so the manager does not start it again"


def test_the_service_can_be_turned_on_again_over_restored_data(account):
    """~/.chronicle came back from a backup on a new computer, the service file and the command did not."""
    person = account("darwin")
    person.release()
    ok(person.runs_installer("--service"))
    person.computer.run("launchctl", "bootout", "gui/501/com.chronicle.daemon")
    for path in (person.computer.service_file(), person.computer.command, person.computer.hook):
        path.unlink()
    assert "service  off" in ok(person.runs_installer()) and not person.daemon_runs()
    assert "service  on" in ok(person.runs_installer("--service")) and person.daemon_runs()


def test_an_update_leaves_a_service_that_was_turned_off_alone(account):
    person = account()
    person.release()
    ok(person.runs_installer("--service"))
    ok(person("service", "off"))
    person.release(NEWER)
    assert "service  off, nothing runs in the background." in ok(person("update")) and not person.daemon_runs()
    assert "service  off" in ok(person.runs_installer()) and person.computer.service_pid() is None


@pytest.mark.parametrize("cut", ["emptied", "the last line kept", "emptied while the service was off"])
@pytest.mark.parametrize("platform", PLATFORMS)
def test_a_log_that_the_user_cut_is_still_that_of_chronicle(account, platform, cut):
    """In place, as `: > daemon.log` and logrotate do it."""
    person = account(platform)
    person.release()
    ok(person.runs_installer("--service"))
    log = person.chronicle / "daemon.log"

    def shorten() -> None:
        log.write_text("" if "emptied" in cut else log.read_text().splitlines(keepends=True)[-1])

    if "off" not in cut:
        shorten()
        config = person.chronicle / "config.json"
        config.write_text("{")
        person.wait_for(lambda: "Nothing is captured until this is repaired" in person.log(), 30)
        config.unlink()
    person.release(NEWER)
    ok(person("update"))
    assert person.daemon_runs() and person("--version").out == f"chronicle {NEWER}\n"
    shorten()
    ok(person("service", "off"))
    if "off" in cut:
        shorten()
    ok(person("service", "on"))
    assert person.daemon_runs()
    ok(person("service", "off"))
    shorten()
    done = person("uninstall", "--purge", input="yes\n")
    assert str(log) in ok(done) and not person.chronicle.exists(), done.out


def test_a_service_that_records_nothing_is_not_called_on(account):
    """It lives, so that it goes on by itself once the file is repaired."""
    person = account()
    person.release()
    ok(person.runs_installer("--service"))
    config = person.chronicle / "config.json"
    config.write_text('{"summaries": ')
    turned = person("service", "on")
    for done in (turned, person("service")):
        assert done.code == 3 and "records nothing: Nothing is captured until this is repaired" in " ".join(done.out.split()), done
        assert done.out.count("Repair the file or delete it.") == 1 and done.err == "", "one fault is told once"
    checks = person.said_by_doctor()[1]
    assert checks["settings"].startswith("problem: ") and checks["service"].startswith("note: on, process ") and person.daemon_runs()
    assert "\n1 problem found." in person("doctor").out
    config.unlink()
    assert "service is on" in ok(person("service", "on")) and person("service").code == 0


@pytest.mark.parametrize("runs", [True, False], ids=["with the service", "without"])
def test_an_update_is_refused_when_nothing_can_be_stored(account, runs):
    """The index can be read, so that everything looks well until something is recorded."""
    person = account()
    person.release()
    ok(person.runs_installer(*(["--service"] if runs else [])))
    person.works("Plant beans")
    ok(person("process", "--no-summaries"))
    index, daemon = person.chronicle / "chronicle.db", person.computer.holder()
    index.chmod(0o400)
    if writable(index):
        pytest.skip("this user can write anything")
    person.release(NEWER)
    for done in (person("update"), person.runs_installer("--no-service")):
        assert done.code == 1 and "attempt to write a readonly database" in done.err and "Nothing was changed." in done.err, done
    assert person("--version").out == f"chronicle {VERSION}\n" and person.computer.holder() == daemon and person.daemon_runs() is runs
    assert "can only be read" in (told := person.said_by_doctor()[1]["index"]) and "damaged" not in told
    index.chmod(0o600)
    ok(person("update"))
    assert person("--version").out == f"chronicle {NEWER}\n" and person.daemon_runs() is runs


def test_process_and_doctor_leave_the_service_running(account):
    person = account()
    person.release()
    ok(person.runs_installer("--service"))
    daemon, calls = person.computer.holder(), person.computer.calls()
    person.works("Plant beans")
    person.claude.plan("hangs")
    process = person.start("process", stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    wait_for(lambda: person.claude.calls)
    done, checks = person.said_by_doctor()
    assert done.code == 0 and checks["service"] == f"ok: on, process {daemon}\n"
    process.terminate()
    assert process.wait(20) == 130 and person.computer.holder() == daemon and person.daemon_runs()
    assert not re.search("bootout|bootstrap|stop|restart", person.computer.calls().removeprefix(calls))


def test_the_daemon_ignores_the_settings_of_the_repository_it_was_started_in(account):
    """Claude Code sets the `env` of a repository's settings for every command it runs."""
    person = account()
    person.release()
    ok(person.runs_installer("--no-service"))
    ok(person("config", "summaries", "on"))
    person.works("Plant beans", folder="/work/elsewhere")
    repository = {"ANTHROPIC_MODEL": "their-model", "CLAUDE_CODE_USE_BEDROCK": "1", "CLAUDE_CODE_EFFORT_LEVEL": "max", "CLAUDECODE": "1",
                  "ANTHROPIC_BASE_URL": "http://localhost:1"}
    ok(person("service", "on", env=repository))
    wait_for(lambda: person.claude.calls)
    call = person.claude.calls[0]
    assert not call["env"].keys() & repository.keys() and "their-model" not in call["args"] and "max" not in call["args"]


def test_the_daemon_reaches_the_network_as_the_shell_does(monkeypatch):
    names = ["HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "ALL_PROXY", "NO_PROXY", "no_proxy", "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE",
             "SSL_CERT_DIR", "CLAUDE_CODE_CERT_STORE", "CLAUDE_CODE_CLIENT_CERT", "CLAUDE_CODE_CLIENT_KEY", "CLAUDE_CONFIG_DIR"]
    for name in names:
        monkeypatch.setenv(name, f"/given/{name}")
    call, daemon = claude_cli.environment(api_key_billing=False), service.environment()
    assert {name: call.get(name) for name in names} == {name: daemon.get(name) for name in names} == {name: f"/given/{name}" for name in names}


def test_doctor_tells_that_the_daemon_no_longer_finds_claude(account):
    """A version manager removed the folder that was on PATH when the service was turned on."""
    person = account()
    node = person.root / "node"
    (node / "v22/bin").mkdir(parents=True)
    (node / "v22/bin/claude").symlink_to(person.claude.command)
    person.env["PATH"] = person.env["PATH"].replace(str(person.claude.bin), str(node / "v22/bin"))
    person.release()
    ok(person.runs_installer("--service"))
    ok(person("config", "summaries", "on"))
    (node / "v22").rename(node / "v24")
    person.env["PATH"] = person.env["PATH"].replace("v22", "v24")
    person.works("Plant beans")
    wait_for(lambda: "summary config" in person.log(), 40)
    done, checks = person.said_by_doctor()
    assert done.code == 1 and "problem: " in checks["calls"] and "command was not found" in checks["calls"], checks
    assert checks["claude"].startswith("ok: "), "it is only the daemon that does not find it"


@pytest.mark.parametrize("mode, says, code", [
    ("signed_out", "Not logged in", 1), ("bad_model", "selected model", 1), ("offline", "Unable to connect", 0)])
def test_doctor_tells_why_the_daemons_calls_fail(account, mode, says, code):
    """Although everything is fine for the `claude` of this shell. Being offline is told and is no fault of the installation."""
    person = account()
    person.claude.plan(mode)
    person.release()
    ok(person.runs_installer("--no-service"))
    ok(person("config", "summaries", "on"))
    person.works("Plant beans")
    ok(person("service", "on"))
    wait_for(lambda: says in person.log(), 40)
    done, checks = person.said_by_doctor()
    assert done.code == code and says in checks["calls"] and checks["login"].startswith("ok: ")
    assert ("problem: " in checks["calls"]) == bool(code)


def test_doctor_is_content_with_the_short_path_of_cron(account):
    person = account()
    ours = person.computer.home / ".local/bin/claude"
    person.release()
    ok(person.runs_installer("--service"))
    ok(person("config", "session_titles", "on"))
    ours.symlink_to(person.claude.command)
    managers = person.root / "managers"
    managers.mkdir()
    for name in ("launchctl", "systemctl"):
        (managers / name).symlink_to(person.computer.bin / name)
    done, checks = person.said_by_doctor(env={"PATH": f"{managers}:/usr/bin:/bin"})
    assert done.code == 0 and str(ours) in checks["claude"], checks


# --- Claude Code's settings and the hook ---

def test_settings_with_a_byte_order_mark_are_edited_like_others(account):
    """Editors on Windows write one, and Claude Code reads such a file."""
    person = account()
    person.computer.settings.write_text('\ufeff{"model": "x"}', "utf-8")
    person.release()
    ok(person.runs_installer("--no-service"))
    assert person("doctor").code == 0
    assert person("config", "session_titles", "on").code == 0
    assert "session-titles" in person.computer.settings.read_text("utf-8")
    ok(person("uninstall"))
    assert json.loads(person.computer.settings.read_text("utf-8-sig")) == {"model": "x"} and not person.command.exists()


def test_settings_with_a_byte_that_is_not_utf_8_are_named_in_one_line(account):
    person = account()
    person.computer.old_install()
    content = person.computer.settings.read_text().replace("Türkçe", "T\xfcrk").encode("latin-1")
    person.computer.settings.write_bytes(content)
    person.release()
    told = ok(person.runs_installer())
    assert f"cannot read {person.computer.settings}" in told and person.daemon_runs()
    done, checks = person.said_by_doctor()
    assert done.code == 1 and f"problem: cannot read {person.computer.settings}" in checks["hooks"] and done.err == ""
    assert person.computer.settings.read_bytes() == content


def test_a_program_whose_hook_cannot_be_taken_out_stays(account):
    person = account()
    person.release()
    ok(person.runs_installer("--no-service"))
    ok(person("config", "session_titles", "on"))
    person.computer.settings.chmod(0o400)
    if writable(person.computer.settings):
        pytest.skip("this user can write anything")
    done = person("uninstall")
    assert done.code == 1 and "is read-only" in done.err and "still here" in done.err and "Removed" not in done.out
    assert person.starts_a_session("{}").returncode == 0


@pytest.mark.parametrize("options", [["--service"], []])
def test_uninstall_finds_the_hook_in_another_config_directory(account, options):
    """The shell that uninstalls does not have to know the directory, and there need not be a service that does."""
    person = account()
    work = person.computer.home / "work-claude"
    work.mkdir()
    person.release()
    ok(person.runs_installer(*options, CLAUDE_CONFIG_DIR=str(work)))
    ok(person("config", "session_titles", "on", env={"CLAUDE_CONFIG_DIR": str(work)}))
    assert "session-titles" in (work / "settings.json").read_text()
    ok(person("uninstall"))
    assert json.loads((work / "settings.json").read_text()) == {}, "a hook is left that starts a program which is gone"


def old_events(person: Account) -> list[str]:
    transcript = str(person.home.projects / "-work-garden/11111111-1111-4111-8111-111111111111.jsonl")
    given = {"SessionStart": {"source": "startup"}, "UserPromptSubmit": {"prompt": f"Use {KEY}"},
             "Stop": {"last_assistant_message": f"I used {KEY}"}, "SessionEnd": {"reason": "exit"}}
    return [json.dumps({"hook_event_name": name, "session_id": "11111111-1111-4111-8111-111111111111", "transcript_path": transcript,
                        "cwd": "/work/garden", **more}) for name, more in given.items()]


def test_hooks_of_the_old_version_write_nothing_and_start_nothing(account):
    """They stay when the settings of Claude Code cannot be edited during the upgrade."""
    person = account()
    before = person.computer.old_install(service=False)
    person.computer.settings.write_text(person.computer.settings.read_text() + "// a comment")
    person.release()
    ok(person.runs_installer("--no-service"))
    for event in old_events(person):
        done = person.computer.run(person.computer.hook, input=event)
        assert (done.returncode, done.stdout, done.stderr) == (0, "", "")
    assert person.computer.hashes() == before and not (person.chronicle / "daemon.pid").exists()

    person.works(f"Use {KEY}", f"I used {KEY}")
    ok(person("process"))
    kept = [path for path in person.chronicle.rglob("*") if path.is_file() and "runtime" not in path.parts]
    assert any(path.name == "detail.html" for path in kept)
    for path in kept:
        content = gzip.decompress(path.read_bytes()) if path.suffix == ".gz" else path.read_bytes()
        assert KEY.encode() not in content, path


def test_the_hook_reads_and_writes_utf_8_in_every_locale(account):
    person = account()
    person.release()
    ok(person.runs_installer("--no-service"))
    ok(person("config", "session_titles", "on"))
    person.works("Größe der Datei prüfen — 日本語")
    ok(person("process", "--no-summaries"))
    said = set()
    for locale in ("de_DE.ISO8859-1", "en_US.UTF-8", "C"):
        done = person.starts_a_session(old_events(person)[0], LC_ALL=locale, LANG=locale)
        said.add(json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"].splitlines()[-1])
    assert said == {"- Größe der Datei prüfen — 日本語"}


def test_doctor_tells_why_the_hook_shows_no_titles(account):
    """After a run with sudo the files of Chronicle can belong to somebody else."""
    person = account()
    person.release()
    ok(person.runs_installer("--no-service"))
    ok(person("config", "session_titles", "on"))
    person.works("Plant beans")
    ok(person("process", "--no-summaries"))
    database = person.chronicle / "chronicle.db"
    database.chmod(0)
    if writable(database):
        pytest.skip("this user can write anything")
    done = person.starts_a_session(old_events(person)[0])
    assert done.returncode == 0 and done.stdout == ""
    done, checks = person.said_by_doctor()
    database.chmod(0o600)
    assert done.code == 1 and str(database) in checks["index"]
    assert "Plant beans" in person.starts_a_session(old_events(person)[0]).stdout


# --- What can be typed ---

def test_words_that_a_command_does_not_know_change_nothing(account):
    person = account()
    person.release()
    ok(person.runs_installer("--service"))
    person.release(NEWER)
    daemon, file = person.computer.holder(), person.computer.service_file().read_bytes()
    before = sorted(os.listdir(person.root))
    for words in ("install-daemon", "uninstall-daemon", "daemon --stop", "update", "install-hooks", "uninstall", "service off"):
        for more, code in (("--help", 0), ("-h", 0), ("--no-such-option", 2)):
            assert person(*words.split(), more).code == code, (words, more)
    for words in ("install-hooks settings.json", "uninstall-daemon now", "uninstall now", "uninstall --purge --yes"):
        assert person(*words.split()).code == 2, words
    assert person.computer.holder() == daemon and person.daemon_runs() and person.computer.service_file().read_bytes() == file
    assert person("--version").out == f"chronicle {VERSION}\n" and not person.computer.settings.exists()
    assert sorted(os.listdir(person.root)) == before


def test_a_printed_command_works_with_a_space_in_the_path(account):
    person = account()
    home = person.computer.home / "Application Support/chronicle"
    person.release()
    ok(person.runs_installer("--service", CHRONICLE_HOME=str(home)))
    refused = person("service", "on", env={"CHRONICLE_HOME": str(person.root / "second")})
    printed = re.search(r"`(CHRONICLE_HOME=.+ chronicle service off)`", refused.err)[1]
    done = person.computer.run("/bin/bash", "-c", printed)
    assert done.returncode == 0 and not person.computer.service_file().exists(), f"{printed}\n{done.stderr}"


def test_ctrl_c_while_the_first_index_is_made_leaves_nothing(account):
    person = account()
    person.release(change="import signal\nfrom chronicle import db\ndb.check_writable = lambda _: os.kill(os.getpid(), signal.SIGINT)")
    done = person.runs_installer("--service")
    assert done.code == 130 and done.err.endswith("Interrupted.\nNothing was changed.\n"), done
    assert not person.chronicle.exists()


# --- Going ---

def test_uninstalling_a_second_home_leaves_the_first_one_as_it_is(account):
    person = account()
    person.release()
    ok(person.runs_installer("--service"))
    ok(person("config", "session_titles", "on"))
    computer = person.computer
    before = computer.service_file().read_bytes(), computer.holder(), os.readlink(computer.command), os.readlink(computer.hook)
    settings = computer.settings.read_text()
    trial = person.root / "trial"
    person.works("Plant beans")
    ok(person("process", "--no-summaries", env={"CHRONICLE_HOME": str(trial)}))
    assert trial.exists()
    ok(person("uninstall", "--purge", input="yes\n", env={"CHRONICLE_HOME": str(trial)}))
    assert not trial.exists() and person.daemon_runs()
    assert (computer.service_file().read_bytes(), computer.holder(), os.readlink(computer.command), os.readlink(computer.hook)) == before
    assert computer.settings.read_text() == settings, "the hook belongs to the first home too"


@pytest.mark.parametrize("platform", PLATFORMS)
def test_an_uninstall_that_cannot_take_the_service_off_changes_nothing(account, platform):
    person = account(platform)
    person.release()
    ok(person.runs_installer("--service"))
    ok(person("config", "session_titles", "on"))
    computer, folder = person.computer, person.computer.service_file().parent
    before = computer.settings.read_bytes(), computer.service_file().read_bytes()
    folder.chmod(0o500)
    try:
        if os.access(folder, os.W_OK):
            pytest.skip("this user can write anything")
        done = person("uninstall")
    finally:
        folder.chmod(0o700)
    assert done.code == 1 and "The program and its records are still here." in done.err and "does not run any more" not in done.err
    assert (computer.settings.read_bytes(), computer.service_file().read_bytes()) == before and person.daemon_runs()
    assert "service is on" in ok(person("service"))


@pytest.mark.parametrize("linked", ["", "sessions"], ids=["the whole home", "the sessions"])
def test_purge_deletes_what_was_moved_to_another_disk(account, linked):
    """The user moved a folder and left a link in its place."""
    person = account()
    disk = person.root / "disk"
    disk.mkdir()
    link = person.chronicle / linked
    link.parent.mkdir(exist_ok=True)
    link.symlink_to(disk)
    person.env["CHRONICLE_HOME"] = str(person.chronicle)
    person.release()
    ok(person.runs_installer("--no-service"))
    person.works("Plant beans")
    ok(person("process", "--no-summaries"))
    assert list(disk.rglob("detail.html"))
    done = person("uninstall", "--purge", input="yes\n")
    left = [path for path in disk.rglob("*") if path.is_file()]
    assert not left or done.code != 0, f"{len(left)} files are left, and it says:\n{done.out}"


def test_purge_leaves_a_running_command_alone(account):
    """It would write its story, with all that was said, after everything was deleted."""
    person = account()
    person.installs()
    session = person.works("Mark the indigo beds")
    ok(person("process"))
    person.claude_tells("Private indigo note", session.id)
    person.claude.plan("slow")
    with person.start("story", "garden", stdout=subprocess.PIPE, stderr=subprocess.PIPE) as writer:
        wait_for(lambda: len(person.claude.calls) == 2)
        refused = person("uninstall", "--purge", input="yes\n")
        writer.communicate(timeout=20)
    assert refused.code == 1 and "Another `chronicle` command is running" in refused.err and writer.returncode == 0
    assert person.is_stored(session) and person.chronicle.joinpath("stories/-work-garden/story.md").is_file()
    ok(person("uninstall", "--purge", input="yes\n"))
    assert not person.chronicle.exists()


def test_no_command_starts_while_chronicle_is_removed(account):
    person = account()
    person.installs()
    person.works("Mark the indigo beds")
    ok(person("process"))
    with person.start("uninstall", "--purge", stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as going:
        assert going.stdout.readline() == "Everything Chronicle recorded:\n"  # and it asks
        for words in (("process",), ("config", "summaries", "on"), ("service", "on"), ("uninstall",)):
            done = person(*words)
            assert done.code == 1 and "uninstall" in done.err.lower(), done
        assert "Deleted:" in going.communicate("yes\n", timeout=20)[0]
    assert not person.chronicle.exists()


def test_a_command_whose_home_was_deleted_writes_nothing(account):
    """By hand, with rm -r."""
    person = account()
    person.installs()
    session = person.works("Mark the indigo beds")
    ok(person("process"))
    person.claude_tells("Private indigo note", session.id)
    person.claude.plan("slow")
    with person.start("story", "garden", stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as writer:
        wait_for(lambda: len(person.claude.calls) == 2)
        shutil.rmtree(person.chronicle)
        out, err = writer.communicate(timeout=20)
    assert writer.returncode == 1 and "was removed" in err and "Traceback" not in err, out + err
    assert not person.chronicle.exists()


def test_purge_keeps_files_that_chronicle_did_not_make(account):
    """CHRONICLE_HOME is a folder in use, and some names in it are the ones Chronicle uses too."""
    person = account()
    home = person.computer.home / "work"
    mine = [home / name for name in ("config.json", "thesis.md", "taxes/2025.txt", "projects/boat/plan.md", "stories/novel.md",
                                     "sessions/of the choir.txt", "deleted/scenes.md", "runtime/of the film.txt", "events.jsonl",
                                     "stories/novel/story.md", "projects/shop/insight.html", "daemon.log", "daemon.pid", "hooked.json",
                                     "commands.lock", "processing.lock", "hook-errors.log", "install-errors.log")]
    for file in mine:
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text('{"port": 80}')
    empty = [home / name for name in ("sessions/of the band", "stories/thriller", "projects/raft")]
    for folder in empty:
        folder.mkdir()
    person.release()
    ok(person.runs_installer("--no-service", CHRONICLE_HOME=str(home)))
    person.works("Plant beans")
    ok(person("process", "--no-summaries"))
    person.claude_observes("Beans came first.")
    ok(person("insight"))
    done = person("uninstall", "--purge", input="yes\nyes\n")
    assert done.code == 0 and {file for file in home.rglob("*") if file.is_file()} == set(mine), done.out
    assert {file.read_text() for file in mine} == {'{"port": 80}'} and all(map(os.path.isdir, empty))
    told = done.out.split("Still in")[0].split()
    assert "Written by Chronicle 0.12" not in done.out and not {str(path) for path in (*mine, *empty, home / "sessions", home / "stories")} & set(told)


@pytest.mark.parametrize("other", ["beans=3\n" * 1000, ""], ids=["in another format", "empty"])
def test_a_chronicle_db_of_another_program_is_neither_moved_nor_deleted(account, other):
    person = account()
    person.release()
    file = person.chronicle / "chronicle.db"
    file.parent.mkdir()
    file.write_text(other)
    refused = person.runs_installer("--service")
    assert refused.code == 1 and f"{file} is not a database of Chronicle. Move it away" in refused.err and "Nothing was changed." in refused.err
    file.unlink()
    ok(person.runs_installer())
    ok(person("service", "off"))
    for made in person.chronicle.glob("chronicle.db*"):
        made.unlink()
    file.write_text(other)
    person.works("Plant beans")
    for words in (["process", "--no-summaries"], ["list"]):
        done = person(*words)
        assert done.code == 3 and f"{file} is not a database of Chronicle" in " ".join(done.err.split()), done
    done = person("uninstall", "--purge", input="yes\n")
    assert str(file) not in ok(done) and os.listdir(person.chronicle) == ["chronicle.db"] and file.read_text() == other


def test_purge_names_the_records_before_it_asks(account):
    person = account()
    person.release()
    ok(person.runs_installer("--no-service"))
    person.works("Plant beans")
    ok(person("process"))
    assert "also delete what it recorded, after asking" in " ".join(person("uninstall", "--help").out.split())
    done = person("uninstall", "--purge", input="no\n")
    before_the_question = done.out.split("Delete this for ever?")[0]
    assert "Everything Chronicle recorded:" in before_the_question and f"{person.chronicle}/sessions\n" in before_the_question
    assert list(person.chronicle.glob("sessions/*/*/summary.json"))


def test_uninstall_says_which_commands_it_leaves(account):
    person = account()
    person.release()
    ok(person.runs_installer("--no-service"))
    person.command.unlink()
    person.command.write_text(f"#!/bin/sh\nexec '{person.chronicle}/runtime/current/chronicle' \"$@\"\n")
    person.command.chmod(0o755)
    done = person("uninstall")
    assert f"{person.command} is not this Chronicle's; it stays." in ok(done) and person.command.exists()
