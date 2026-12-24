"""Chronicle comes, is replaced by a newer one, refuses to become an older one, and goes."""
import hashlib
import json
import os
import shutil
import sqlite3

import pytest

from tests.scenarios.checks import is_quiet_failure, is_whole, listed, rows, said
from tests.scenarios.person import DOES_NOT_START, OLD_RELEASE, VERSION
from tests.support import sessions

NEWER, BROKEN = "99.0.8", "99.0.9"  # than any real one


CHANGING = {"runtime", "daemon.pid", "daemon.log", "chronicle.db", "chronicle.db-wal", "chronicle.db-shm", "chronicle.lock", "chronicle-commands.lock"}


def hashes(person) -> dict[str, str]:
    """Every file of the data, with its time, but not the index, the programs and what a running service writes."""
    files = {path.relative_to(person.chronicle): path for path in person.chronicle.rglob("*") if path.is_file()}
    return {str(name): f"{hashlib.sha256(path.read_bytes()).hexdigest()} {path.stat().st_mtime_ns}"
            for name, path in sorted(files.items()) if name.parts[0] not in CHANGING}


def but_pages(data: dict[str, str]) -> dict[str, str]:
    """A new version writes the pages again."""
    return {name: digest for name, digest in data.items() if not name.endswith("/detail.html")}


def version(person) -> str:
    return person("--version").out


def daemon_runs(person) -> bool:
    return person.computer.holder() == person.computer.service_pid() is not None


# --- The first time ---

def test_first_install_and_first_process(newcomer):
    person = newcomer
    old, today = person.works("Plant beans", hours=50), person.works("Mow the lawn", hours=2)
    done = person.installs("service")
    told = said(done)
    assert f"Chronicle {VERSION} is installed." in told and str(person.command) in told and str(person.chronicle) in told
    assert "it records sessions on this computer and makes no Claude calls by itself" in told
    assert daemon_runs(person) and version(person) == f"chronicle {VERSION}\n"
    person.wait_for(lambda: person.is_stored(old) and person.is_stored(today), 40)
    assert person.claude.calls == [] and not person.computer.settings.exists()

    first = person("process")
    assert (first.code, first.err) == (0, "") and "Wrote 2 summaries with 2 Claude calls." in first.out
    is_whole(person, old)
    is_whole(person, today)
    again = person("process")
    assert again.code == 0 and again.out.startswith("Nothing new: every session is recorded already (2).\n") and len(person.claude.calls) == 2
    assert person("doctor", "--verify").code == 0
    assert " yes " in listed(person, old) and "Plant beans" in person("search", "beans").out


def test_the_installer_names_the_command_that_turns_the_service_off(newcomer):
    """Section 13 of the specification asks for it."""
    assert "chronicle service off" in said(newcomer.installs("service"))
    newcomer("config", "summaries", "on")
    again = said(newcomer.runs_installer())
    assert "chronicle service off" in again and "makes no Claude calls" not in again


def test_first_process_without_the_service(person):
    empty = person("process")
    assert (empty.code, empty.err) == (0, "") and person("list").code == 0
    session = person.works("Plant beans")
    done = person("process")
    assert (done.code, done.err) == (0, "") and "Recorded 1 session: 1 new." in done.out
    is_whole(person, session)
    assert person.computer.service_pid() is None


# --- From 0.12.6 ---

def upgrades(person, project: str, session: str) -> None:
    """What every upgrade must do, whatever 0.12.6 left: this session in this project."""
    person.release()
    before, old_daemon = person.computer.hashes(), person.computer.holder()
    new = person.works("Plant onions")
    done = person.runs_installer()
    assert done.code == 0 and "Removed 4 hooks" in said(done) and "untouched and still readable" in said(done)
    assert version(person) == f"chronicle {VERSION}\n" and daemon_runs(person) and person.computer.holder() != old_daemon
    assert str(person.computer.hook) not in person.computer.settings.read_text()
    person.wait_for(lambda: person.is_stored(new), 40)
    assert person("process").code == 0
    person.claude_tells("The garden grows.", session)
    assert person("story", project).code == 0
    is_whole(person, new)
    assert person.computer.hashes() == before
    assert person("doctor").code == 0


def test_upgrade_from_0_12_6(newcomer):
    person = newcomer
    person.computer.old_install()
    upgrades(person, "tmp-demo", "0a0a0a0a")
    old, = (line for line in person("list", "--all").lines if " 0.12 " in line)
    assert "Uploader retries" in old
    assert "Three attempts." in person("show", "0a0a0a0a").out and "Uploader retries" in person("search", "three attempts").out
    refused = person("delete", "0a0a0a0a", "--yes")
    assert is_quiet_failure(refused) and "files this version never changes" in said(refused)


@pytest.mark.skipif(not OLD_RELEASE, reason="needs the published 0.12.6")
def test_upgrade_from_the_published_0_12_6(newcomer):
    """The published program installs itself, records and summarizes a session, and is replaced."""
    person = newcomer
    computer = person.computer
    download = person.root / "old/download/v0.12.6"
    shutil.copytree(OLD_RELEASE, download)
    computer.settings.write_text(json.dumps({"model": "x"}))
    pretend, aside = computer.bin / "curl", person.root / "curl"
    pretend.rename(aside)  # the old installer reads a local copy of its release with the real one
    done = computer.run("/bin/bash", download / "install.sh", CHRONICLE_VERSION="v0.12.6", CHRONICLE_BASE_URL=f"file://{download.parent.parent}")
    aside.rename(pretend)
    assert done.returncode == 0, done.stdout + done.stderr
    assert version(person) == "chronicle 0.12.6\n" and computer.settings.read_text().count("chronicle-hook") == 4

    beans = person.works("Plant beans", "Beans are in.", hours=60)
    person.claude_says({"type": "result", "subtype": "success", "is_error": False, "result": "", "total_cost_usd": 0.0, "structured_output": {
        "is_empty": False, "title": "Beans", "summary": "The beans were planted.", "narrative": "A row of beans.",
        "decisions": [{"what": "Beans first", "why": "It is warm."}], "problems_solved": []}})
    hook = json.dumps({"hook_event_name": "SessionEnd", "session_id": beans.id, "transcript_path": str(beans.main.path), "cwd": "/work/garden"})
    computer.run(computer.hook, input=hook)
    old = person("process")
    assert old.code == 0 and list(person.chronicle.glob("projects/*/sessions/*.md")), old
    assert computer.run(person.command, "install-daemon").returncode == 0
    person.wait_for(lambda: computer.holder() is not None)
    person.has_claude()

    upgrades(person, "garden", beans.id)
    assert json.loads(computer.settings.read_text()) == {"model": "x"} or json.loads(computer.settings.read_text()) == {"model": "x", "hooks": {}}
    is_whole(person, beans)  # its transcript still exists, so it is now a session like any other
    beans.main.path.unlink()
    person("delete", beans.id[:8], "--yes")
    assert "Beans" not in person("list").out  # 0.12 still has it, and still nobody writes there


# --- Newer and older ---

def test_update_to_a_newer_version(newcomer):
    person = newcomer
    person.installs("service")
    session = person.works("Plant beans")
    assert person("process").code == 0
    assert f"Chronicle {VERSION} is the latest version." in person("update").out
    before, daemon = hashes(person), person.computer.holder()
    person.release(NEWER)
    done = person("update")
    assert done.code == 0 and f"Chronicle {NEWER} is installed." in done.out and version(person) == f"chronicle {NEWER}\n"
    assert daemon_runs(person) and person.computer.holder() != daemon
    assert but_pages(hashes(person)) == but_pages(before)
    calls = len(person.claude.calls)
    done = person("process")
    assert done.code == 0 and len(person.claude.calls) == calls and "Plant beans" in person("list").out
    is_whole(person, session)


@pytest.mark.parametrize("wanted", ["0.12.6", "v0.12.6"])
def test_downgrade_is_refused(person, wanted):
    session = person.works("Plant beans")
    assert person("process").code == 0
    before, current = hashes(person), os.path.realpath(person.command)
    for done in (person("update", wanted), person.runs_installer("--version", wanted)):
        assert is_quiet_failure(done), done
        assert version(person) == f"chronicle {VERSION}\n" and os.path.realpath(person.command) == current and hashes(person) == before
    is_whole(person, session)


def test_the_installer_says_which_versions_it_can_install(person):
    done = person.runs_installer("--version", "0.12.6")
    assert "This installer is for Chronicle 1.0 and newer" in said(done) and "Nothing was changed" in said(done)


def test_a_database_of_a_newer_version_is_left_alone(person):
    """As after going back from some later version to this one."""
    session = person.works("Plant beans")
    person("process")
    rows(person, "PRAGMA user_version = 99")
    rows(person, "PRAGMA wal_checkpoint(TRUNCATE)")
    file = person.chronicle / "chronicle.db"
    for words in (("list",), ("process",), ("show", session.id[:8]), ("search", "beans"), ("delete", session.id[:8], "--yes")):
        done = person(*words)
        assert is_quiet_failure(done) and "was made by a newer Chronicle. Update Chronicle, or delete the file to build it again." in said(done), words
    assert "newer Chronicle" in said(person("doctor")) and person("doctor").code == 1
    conn = sqlite3.connect(file)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 99 and conn.execute("SELECT count(*) FROM sessions").fetchone()[0] == 1
    conn.close()
    for path in person.chronicle.glob("chronicle.db*"):
        path.unlink()
    assert person("process").code == 0 and "Plant beans" in person("list").out
    is_whole(person, session)


# --- An update that fails ---

@pytest.mark.parametrize("trouble", ["the daemon does not start", "the service manager refuses", "the download is damaged", "no network"])
def test_a_failed_update_is_rolled_back(newcomer, trouble):
    person = newcomer
    person.installs("service")
    session = person.works("Plant beans")
    assert person("process").code == 0
    before, service = hashes(person), person.computer.service_file().read_bytes()
    person.release(BROKEN, DOES_NOT_START if trouble == "the daemon does not start" else "")
    if trouble == "the service manager refuses":
        person.computer.set_flag("reject")
    elif trouble == "the download is damaged":
        archive, = (person.computer.releases / f"v{BROKEN}").glob("*.tar.gz")
        archive.write_bytes(archive.read_bytes()[:-20])
    elif trouble == "no network":
        person.computer.set_flag("offline")
    done = person("update")
    assert done.code == 1 and "Traceback" not in done.out + done.err, done
    if trouble in ("the daemon does not start", "the service manager refuses"):
        assert "The installation was undone" in said(done) or "could not be restored completely" in said(done)
    else:
        assert "Nothing was" in said(done)
    assert version(person) == f"chronicle {VERSION}\n" and hashes(person) == before
    assert person.computer.service_file().read_bytes() == service
    if trouble != "the service manager refuses":
        person.wait_for(lambda: daemon_runs(person))
    person.computer.set_flag("reject", False)
    person.computer.set_flag("offline", False)
    if not daemon_runs(person):
        assert person("service", "on").code == 0 and daemon_runs(person)
    person.goes_on(session, "And peas")
    assert person("process").code == 0
    is_whole(person, session)

    person.release(BROKEN + "1")
    assert person("update").code == 0 and version(person) == f"chronicle {BROKEN}1\n" and daemon_runs(person)


# --- Going ---

def program_is_gone(person) -> bool:
    computer = person.computer
    return not (os.path.lexists(computer.command) or os.path.lexists(computer.hook) or computer.service_file().exists()
                or computer.service_pid() or (person.chronicle / "runtime").exists())


def test_uninstall_keeps_what_was_recorded(newcomer):
    person = newcomer
    person.computer.settings.write_text('{\n  "model": "x"\n}\n')
    person.installs("service")
    session = person.works("Plant beans")
    assert person("config", "session_titles", "on").code == 0 and "session-titles" in person.computer.settings.read_text()
    assert person("process").code == 0
    before = hashes(person)
    done = person("uninstall")
    assert (done.code, done.err) == (0, "") and program_is_gone(person) and hashes(person) == before
    assert "session-titles" not in person.computer.settings.read_text() and '"model": "x"' in person.computer.settings.read_text()
    assert person.page(session).endswith("</html>\n") and "sessions" in said(done)

    assert person.runs_installer().code == 0
    calls = len(person.claude.calls)
    assert person("process").code == 0 and len(person.claude.calls) == calls and "Plant beans" in person("list").out
    is_whole(person, session)


def test_uninstall_purge(newcomer):
    person = newcomer
    old = person.computer.old_install()
    person.release()
    assert person.runs_installer().code == 0
    person.works("Plant beans")
    assert person("process").code == 0
    transcripts = {path: path.read_bytes() for path in person.home.projects.rglob("*.jsonl")}
    done = person("uninstall", "--purge", input="yes\nno\n")
    assert done.code == 0 and program_is_gone(person) and done.out.count("Type yes to confirm") == 2
    assert not (person.chronicle / "sessions").exists() and not list(person.chronicle.glob("chronicle.db*"))
    assert person.computer.hashes() == old
    assert {path: path.read_bytes() for path in transcripts} == transcripts  # these are Claude Code's


def test_uninstall_purge_leaves_nothing(newcomer):
    person = newcomer
    person.installs("service")
    session = person.works("Plant beans")
    person.settle(sessions.everything(person.home, project="-work-shed"), "/work/shed", hours=30)
    person("process")
    person.claude_tells("The garden.", session.id)
    person("story", "garden")
    person.claude_observes("Beans came first.")
    person("insight")
    person("insight", "shed")
    person("config", "session_titles", "on")
    person("delete", session.id[:8], "--yes")
    home = person.computer.home
    kept = {path.name for path in person.chronicle.rglob("*")}
    assert {"files", "story.md", "insight.html", "summary.json", "chronicle-hooked.json", session.id} <= kept
    done = person("uninstall", "--purge", input="yes\n")
    assert done.code == 0 and program_is_gone(person) and not person.chronicle.exists()
    assert [str(path.relative_to(home)) for path in home.rglob("*") if path.is_file() and ".claude" not in path.parts] == []


def test_uninstall_purge_without_a_yes_deletes_no_record(newcomer):
    person = newcomer
    person.installs("service")
    session = person.works("Plant beans")
    person("process")
    before = hashes(person)
    done = person("uninstall", "--purge", input="no\n")
    assert done.code == 0 and program_is_gone(person) and hashes(person) == before and person.is_stored(session)
