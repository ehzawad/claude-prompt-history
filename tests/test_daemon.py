"""daemon.run as a real process, with invented sessions and a fake `claude`."""
import contextlib
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from chronicle import belongings, daemon, db, gate, library, locks, page, paths, record, settings, summary
from tests.support import sessions
from tests.support.fake_claude import FakeClaude
from tests.support.library import age, home, rows, stored  # noqa: F401

REPO = Path(__file__).parents[1]
HOUR = 3600


@pytest.fixture(autouse=True)
def fake(tmp_path, monkeypatch):
    fake = FakeClaude(tmp_path)
    monkeypatch.setenv("PATH", f"{fake.bin}:/usr/bin:/bin")
    return fake


class Daemon:
    def __init__(self, change=""):
        """`change` is code to run first, for example to make it look more often."""
        paths.make_dir(paths.home())
        self.log = open(paths.daemon_log(), "ab")
        self.process = subprocess.Popen(
            [sys.executable, "-c", f"from chronicle import daemon, library, gate\ndaemon.LOOK_SECONDS = 0.2\n{change}\n"
                                   "raise SystemExit(daemon.run())"],
            cwd=REPO, env=os.environ | {"PYTHONPATH": str(REPO)}, stdout=self.log, stderr=self.log)

    def said(self):
        return paths.daemon_log().read_text()

    def children(self):
        found = subprocess.run(["pgrep", "-P", str(self.process.pid)], capture_output=True, text=True).stdout
        return [int(pid) for pid in found.split()]

    def stop(self, number=signal.SIGTERM):
        """How it ended and how long that took."""
        begun = time.monotonic()
        self.process.send_signal(number)
        return self.process.wait(30), time.monotonic() - begun


@pytest.fixture
def start():
    running = []

    def begin(change=""):
        running.append(Daemon(change))
        return running[-1]

    yield begin
    for one in running:
        if one.process.poll() is None:
            for pid in [*one.children(), one.process.pid]:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(pid, signal.SIGKILL)
            one.process.wait()
        one.log.close()


def until(condition, seconds=20):
    deadline = time.monotonic() + seconds
    while not (value := condition()):
        assert time.monotonic() < deadline, paths.daemon_log().read_text()
        time.sleep(0.03)
    return value


def captured(count):
    return lambda: paths.database().exists() and len(rows()) == count


def is_alive(pid):
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return state != "" and not state.startswith("Z")


# --- Capturing ---

def test_it_captures_what_is_there_and_what_comes(home, start):
    first = sessions.small(home)
    age(home, HOUR)
    running = start()
    until(captured(1))
    second = sessions.small(home)
    until(captured(2))
    first.main.prompt("And onions?")
    age(home, 2 * library.QUIET_SECONDS, first)
    until(lambda: library.index(db.get_session, first.id).prompts == 2)
    assert running.stop()[0] == 0
    said = running.said()
    assert f"new: -work-garden/{second.id}" in said and f"updated: -work-garden/{first.id}" in said
    assert "seeds" not in said and said.rstrip().endswith("Stopped.")
    assert paths.daemon_log().stat().st_mode & 0o777 == 0o600


def test_a_change_in_an_agent_of_an_active_session_is_noticed(home, start):
    session = home.session()
    session.main.prompt("Count the pots")
    made = session.main.reply(sessions.call("Agent", prompt="Count the pots."))[0]
    agent = session.agent(made)
    age(home, 1000)
    start()
    until(captured(1))
    agent.reply("There are twelve pots.")
    age(home, 2 * library.QUIET_SECONDS)
    until(lambda: library.index(db.search, "twelve pots"))


def test_it_rests_while_nothing_changes(home, start):
    sessions.small(home)
    age(home, 2 * HOUR)
    running = start("real = daemon._Child\n"
                    "daemon._Child = lambda *args: print('a child', flush=True) or real(*args)")
    until(captured(1))
    time.sleep(1)
    count = running.said().count("a child")
    time.sleep(2)  # ten looks
    assert running.said().count("a child") == count <= 3


def test_a_waiting_session_is_captured_when_its_time_comes(home, start):
    session = sessions.small(home)
    running = start("library.QUIET_SECONDS = 2")
    until(captured(1))
    session.main.prompt("And onions?")
    time.sleep(1)
    assert rows()[0].prompts == 1
    until(lambda: rows()[0].prompts == 2)
    assert running.said().count("updated") == 1


def test_it_goes_on_with_a_command_at_its_side(home, start):
    ids = {sessions.small(home).id for _ in range(12)}
    age(home, HOUR)
    start()
    library.scan()
    until(captured(12))
    assert {row.id for row in rows()} == ids
    for session_id in ids:
        assert record.verify(stored(session_id)) == []
        assert record.load(stored(session_id) / paths.RECORD_NAME).header["capture"] == 1


# --- Starting and stopping ---

def test_only_one_daemon_runs(home, start):
    first = start()
    until(locks.running_daemon)
    second = start()
    assert second.process.wait(20) == 0
    assert "Another daemon runs already" in second.said()
    assert locks.running_daemon() == first.process.pid
    code, seconds = first.stop()
    assert code == 0 and seconds < 1 and locks.running_daemon() is None


@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGHUP])
def test_other_signals_stop_it_too(start, number):
    running = start()
    until(locks.running_daemon)
    until(lambda: "Started" in running.said())
    assert running.stop(number)[0] == 0


SLOW = ("from chronicle import pipeline; import time\nreal = pipeline.capture_session\n"
        "def slow(*args):\n    time.sleep(0.5)\n    return real(*args)\npipeline.capture_session = slow")


def test_a_signal_during_a_scan(home, start):
    ids = {sessions.small(home).id for _ in range(20)}
    running = start(SLOW)
    until(captured(2))
    code, seconds = running.stop()
    assert code == 0 and seconds < 3
    done = {row.id for row in rows()}
    assert 2 <= len(done) < 20
    for session_id in done:
        row = library.index(db.get_session, session_id)
        assert page.is_current(stored(session_id) / paths.DETAIL_NAME, row.record_sha256)
    start()
    until(captured(20))
    assert {row.id for row in rows()} == ids


def test_a_child_that_does_not_stop_is_killed(home, start):
    sessions.small(home)
    running = start("daemon.STOP_SECONDS = 1\nfrom chronicle import pipeline; import signal, time\n"
                    "def stuck(*args):\n    signal.pthread_sigmask(signal.SIG_BLOCK, [signal.SIGTERM])\n    time.sleep(60)\n"
                    "pipeline.capture_session = stuck")
    child, = until(running.children)
    time.sleep(0.5)
    code, seconds = running.stop()
    assert code == 0 and seconds < 5 and not is_alive(child)


def test_after_a_kill_the_next_daemon_starts_at_once_and_finishes(home, start):
    ids = {sessions.small(home).id for _ in range(12)}
    age(home, HOUR)
    first = start(SLOW)
    until(captured(2))
    child, = first.children()
    first.stop(signal.SIGKILL)
    assert is_alive(child) and locks.running_daemon() is None
    second = start()
    until(captured(12))
    assert second.process.poll() is None and locks.running_daemon() == second.process.pid
    until(lambda: not is_alive(child))
    assert {row.id for row in rows()} == ids
    assert library.scan().results == []


def test_it_gives_way_when_its_lock_file_is_gone(start):
    running = start()
    until(locks.running_daemon)
    paths.daemon_pid().unlink()
    assert running.process.wait(20) == 1
    assert "daemon.pid was removed" in running.said()


# --- Trouble ---

def test_a_session_that_kills_its_process_does_not_stop_the_others(home, start):
    ids = [sessions.small(home).id for _ in range(3)]
    age(home, HOUR)
    running = start(f"daemon.TROUBLE_SECONDS = 0.2\nfrom chronicle import pipeline; import os\nreal = pipeline.capture_session\n"
                    f"pipeline.capture_session = lambda *args: os.abort() if args[0].id == {ids[2]!r} else real(*args)")
    until(captured(2))
    assert running.process.poll() is None
    assert "ended before it was done" in running.said()
    assert {row.id for row in rows()} == set(ids[:2])
    assert library.index(db.asides)[ids[2]].tries == 2


def test_unusable_settings_stop_it_until_they_are_repaired(home, start):
    paths.make_dir(paths.home())
    paths.config_file().write_text('{"summaries": ')
    sessions.small(home)
    running = start()
    until(lambda: "Nothing is captured" in running.said())
    assert locks.daemon_state().startswith("Nothing is captured until this is repaired: ")
    time.sleep(1)
    assert running.said().count("Nothing is captured") == 1 and not paths.sessions_dir().exists()
    paths.config_file().write_text("{}")
    until(captured(1))
    until(lambda: "Working again" in running.said())
    until(lambda: locks.daemon_state() == locks.WORKING)


def test_its_first_look_does_not_wait_for_the_first_scan(home, start):
    sessions.small(home)
    start("daemon._scan = lambda: daemon.time.sleep(60)")
    until(lambda: locks.daemon_state() == locks.WORKING)
    assert not paths.sessions_dir().exists()


def test_a_folder_of_sessions_that_may_not_be_read_is_told(home, start):
    sessions.small(home)
    projects = paths.claude_root() / "projects"
    projects.chmod(0)
    try:
        if os.access(projects, os.R_OK):
            pytest.skip("this user can read anything")
        running = start()
        until(lambda: str(projects) in locks.daemon_state())
        time.sleep(1)
        assert "Working again" not in running.said()
    finally:
        projects.chmod(0o700)


@pytest.mark.parametrize("name", ["sessions", "deleted"])
def test_a_folder_that_nothing_can_be_stored_in_is_told(home, start, name):
    sessions.small(home)
    age(home, HOUR)
    paths.make_dir(paths.home())
    (paths.home() / name).write_text("in the way")
    running = start("daemon.RETRY_SECONDS = 0.2")
    until(lambda: locks.daemon_state().endswith(f"cannot write to {paths.home() / name}: Not a directory"))
    time.sleep(1)
    assert "Working again" not in running.said() and "failed" not in running.said()
    (paths.home() / name).unlink()
    until(captured(1))
    until(lambda: locks.daemon_state() == locks.WORKING)


def test_a_full_disk_is_named_by_a_daemon_that_cannot_start(home, start):
    running = start("from chronicle import locks\ndef full():\n    raise OSError(28, 'No space left on device', '/disk/chronicle/daemon.pid')\n"
                    "locks.DaemonLock.acquire = full")
    assert running.process.wait(20) == 1
    assert running.said().endswith("Cannot start: the disk is full, so nothing can be stored in /disk/chronicle (No space left on device). "
                                   "Make room, then try again.\n")


def test_the_first_look_makes_the_database(home, start):
    """Whoever waits for it knows then that there can be one."""
    sessions.small(home)
    start("daemon._scan = lambda: daemon.time.sleep(60)")
    until(lambda: locks.daemon_state() == locks.WORKING)
    assert paths.database().exists()


def test_a_passing_error_of_the_database_costs_seconds(home, start):
    sessions.small(home)
    age(home, HOUR)
    running = start("import pathlib, sqlite3\nreal, count = daemon.db.connect, pathlib.Path(daemon.paths.home(), 'count')\ncount.touch()\n"
                    "def connect():\n    if count.stat().st_size < 2:\n        count.open('a').write('x')\n"
                    "        raise sqlite3.OperationalError('disk I/O error')\n    return real()\n"
                    "daemon.db.connect = connect")
    until(captured(1))
    until(lambda: "Working again" in running.said())  # which it says after the capture
    assert "disk I/O error" in running.said()


def test_the_wait_grows_while_nothing_works():
    one, waits = daemon._Daemon(Told()), []
    for _ in range(9):
        one._scanned({"trouble": "the disk is gone"}, now=1000)
        waits.append(one.look_at - 1000)
    assert waits == [5, 10, 20, 40, 80, 160, 300, 300, 300]
    one._scanned({"captured": False, "busy": [], "active": [], "look_again": time.time() + 60}, now=1000)
    one._scanned({"trouble": "the disk is gone"}, now=1000)
    assert one.look_at == 1005


class Told:
    def tell(self, state):
        pass


def test_a_newer_database_is_left_alone(home, start):
    sessions.small(home)
    library.scan()
    with db.connect() as conn:
        conn.execute("PRAGMA user_version = 99")
    running = start("daemon.TROUBLE_SECONDS = 0.2")
    until(lambda: "newer Chronicle" in running.said())
    time.sleep(1)
    assert running.said().count("newer Chronicle") == 1 and running.process.poll() is None
    with pytest.raises(db.NotUsable):
        rows()
    for file in paths.home().glob("chronicle.db*"):
        file.unlink()
    until(captured(1))


def test_the_daemon_pid_of_another_program_is_left_alone(home, start):
    paths.make_dir(paths.home())
    paths.daemon_pid().write_text("4711\n")
    running = start()
    assert running.process.wait(20) == 1 and "daemon.pid was not written by Chronicle" in running.said()
    assert paths.daemon_pid().read_text() == "4711\n"


def test_a_long_log_is_cut_in_place(home, start):
    paths.make_dir(paths.home())
    paths.daemon_log().write_text("an old line\n" * 100_000)
    before = paths.daemon_log().stat().st_ino
    running = start("daemon.LOG_BYTES, daemon.LOG_KEPT = 100_000, 20_000")
    until(lambda: paths.daemon_log().stat().st_size < 100_000)
    sessions.small(home)
    until(captured(1))
    running.stop()
    said = running.said()
    assert paths.daemon_log().stat().st_ino == before
    assert said.startswith("an old line\n") and "\0" not in said and said.rstrip().endswith("Stopped.")


def test_whatever_is_left_of_a_log_that_was_cut_tells_whose_it_is(home, start):
    """Also after a mistake in a child of the daemon."""
    sessions.small(home)
    age(home, HOUR)
    running = start("def broken(): raise SystemExit('beans')\ndaemon._scan = broken")
    until(lambda: "ended before it was done" in running.said())
    running.stop()
    said = running.said().splitlines(keepends=True)
    assert any(line.endswith(" SystemExit: beans\n") for line in said)
    for line in said:
        paths.daemon_log().write_text(line)
        assert belongings.is_ours(paths.daemon_log()), line


def test_the_log_can_be_read_in_a_terminal(capsys):
    daemon._say("failed: \x1b[2Jbeans\u202e\nand\rpeas")
    assert re.fullmatch(r"[-0-9]{10} [:0-9]{8} chronicle: failed: beans andpeas\n", capsys.readouterr().err)


# --- Summaries ---

def answers(fake):
    return len(fake.calls)


def test_without_consent_there_are_no_calls(home, start, fake):
    sessions.small(home)
    age(home, HOUR)
    start()
    until(captured(1))
    time.sleep(1)
    assert fake.calls == []


def test_summaries_are_written_one_at_a_time_the_newest_first(home, start, fake):
    settings.save("summaries", True)
    made = [sessions.small(home) for _ in range(3)]
    empty = home.session()
    empty.main.note("mode", mode="default")
    age(home, HOUR)
    busy = sessions.small(home)
    fake.plan("slow")
    start()
    until(lambda: [row.summary.state for row in rows()].count("ok") == 3)
    time.sleep(1)
    assert len(fake.calls) == 3
    states = {row.id: row.summary.state for row in rows()}
    assert states[busy.id] == states[empty.id] == "none"
    with db.connect() as conn:
        calls = conn.execute("SELECT session_id, automatic, reserved_at, ended_at FROM calls ORDER BY id").fetchall()
    assert [call["session_id"] for call in calls] == [session.id for session in reversed(made)]
    assert all(call["automatic"] for call in calls)
    assert all(a["ended_at"] <= b["reserved_at"] for a, b in zip(calls, calls[1:]))
    assert (stored(made[0].id) / paths.SUMMARY_DATA_NAME).exists()


def test_a_summary_is_written_where_the_session_is_now(home, monkeypatch):
    """The folder of its project was renamed below `sessions/` after the last scan."""
    session = sessions.small(home)
    library.scan()
    (paths.sessions_dir() / "-work-garden").rename(paths.sessions_dir() / "-work-plot")
    asked = []
    monkeypatch.setattr(library, "summarize", lambda directory, automatic: asked.append(directory) or summary.Outcome("ok", calls=1))
    daemon._summarize_one([])
    assert asked == [stored(session.id)]


def test_what_was_recorded_of_a_project_that_is_left_out_later_gets_no_summary(home, start, fake):
    left, other = sessions.small(home, project="-work-cellar"), sessions.small(home)
    age(home, HOUR, left)
    age(home, 2 * HOUR, other)
    library.scan()
    settings.save("skip_projects", ["-work-cellar"])
    settings.save("summaries", True)
    start()
    until(lambda: library.index(db.get_session, other.id).summary.state == "ok")
    time.sleep(1)
    assert library.index(db.get_session, left.id).summary.state == "none" and len(fake.calls) == 1


def test_switching_summaries_on_needs_no_restart(home, start, fake):
    sessions.small(home)
    age(home, HOUR)
    start("daemon.SCAN_SECONDS = 1")
    until(captured(1))
    settings.save("summaries", True)
    until(lambda: rows()[0].summary.state == "ok")


def test_a_limit_stops_all_summaries_and_captures_go_on(home, start, fake):
    settings.save("summaries", True)
    fake.plan("limit")
    for _ in range(3):
        sessions.small(home)
    age(home, HOUR)
    start("daemon.SCAN_SECONDS = 1")
    until(lambda: fake.calls)
    sessions.small(home)
    until(captured(4))
    time.sleep(2)
    assert len(fake.calls) == 1
    assert {row.summary.state for row in rows()} == {"none"}


def test_summaries_go_on_by_themselves_when_a_login_works_again(home, start, fake):
    """Claude Code shows no difference. What finds it out tells nothing of a session, and nothing is looked at while no summary is lacking."""
    settings.save("summaries", True)
    fake.plan("login_expired", "login_expired", "ok")
    for _ in range(2):
        sessions.small(home)
    age(home, HOUR)
    start("gate.LOGIN_LOOK, gate.SETUP_PAUSE, daemon.SCAN_SECONDS = 1, 2, 1")
    until(lambda: [row.summary.state for row in rows()] == ["ok", "ok"])
    assert [call["prompt"] == gate._TRY for call in fake.calls] == [False, True, True, False, False]
    fake.plan("login_expired")
    gate.ask("Something else.", {"type": "object"}, purpose="test")
    looks = fake.looks
    time.sleep(4)
    assert (len(fake.calls), fake.looks) == (6, looks)


def test_captures_go_on_during_a_claude_call(home, start, fake):
    settings.save("summaries", True)
    fake.plan("hangs")
    sessions.small(home)
    age(home, HOUR)
    start()
    until(lambda: fake.calls)
    sessions.small(home)
    until(captured(2))
    assert is_alive(fake.calls[0]["pid"])


@pytest.mark.parametrize("mode", ["hangs", "stubborn"])
def test_a_signal_during_a_claude_call_ends_it(home, start, fake, mode):
    settings.save("summaries", True)
    fake.plan(mode)
    sessions.small(home)
    age(home, HOUR)
    running = start("from chronicle import claude_cli; claude_cli.STOP_GRACE = 0.5")
    until(lambda: fake.calls and (mode == "hangs" or (fake.state / "child").exists()))
    code, seconds = running.stop()
    assert code == 0 and seconds < 5
    assert not is_alive(fake.calls[0]["pid"])
    if mode == "stubborn":
        assert not is_alive(int((fake.state / "child").read_text()))
    with db.connect() as conn:
        assert [row["outcome"] for row in conn.execute("SELECT * FROM calls")] == ["cancelled"]
    row, = rows()
    assert (row.summary.state, row.summary.retry_at) == ("none", 0)
    fake.plan("ok")
    start()
    until(lambda: rows()[0].summary.state == "ok")


def test_a_folder_that_vanishes_during_a_look_is_passed_over(home, monkeypatch):
    session = sessions.small(home)
    (home.projects / "-work-gone").mkdir()
    listed = daemon._entries

    def entries(directory):
        found = listed(directory)
        if Path(directory) == home.projects:
            (home.projects / "-work-gone").rmdir()
        return found

    monkeypatch.setattr(daemon, "_entries", entries)
    names = [one[0] for one in daemon._look([])]
    assert session.main.path.name in names and "-work-gone" not in names


def test_a_look_sees_what_changes(home):
    session = sessions.small(home)
    before = daemon._look([])
    assert daemon._look([]) == before
    session.main.prompt("And onions?")
    grown = daemon._look([])
    assert grown != before
    session.write("notes.txt", "one")
    active = daemon._look([session.id])
    (session.dir / "notes.txt").write_text("one more")
    assert daemon._look([session.id]) != active and daemon._look([]) == daemon._look([])
    json.dumps(active)
