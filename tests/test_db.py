import contextlib
import dataclasses
import fcntl
import math
import multiprocessing
import os
import signal
import sqlite3
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from chronicle import db, locks, paths
from chronicle.db import Aside, Entry, Session, Summary

ONE = "11111111-1111-4111-8111-111111111111"
TWO = "22222222-2222-4222-8222-222222222222"
ROOT = Path(__file__).parents[1]
spawn = multiprocessing.get_context("spawn")


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CHRONICLE_HOME", str(tmp_path / "chronicle"))
    return tmp_path / "chronicle"


def session(id=ONE, **values):
    return Session(**{"id": id, "project": "-work-demo", "title": "Rename a function", "ended_at": "2026-05-01T10:00:00Z",
                      "record_sha256": "r1", "facts": {"models": ["example"]}} | values)


def store_on_disk(*ids, project="-work-demo"):
    for id in ids:
        directory = paths.make_dir(paths.sessions_dir() / project / id)
        (directory / paths.RECORD_NAME).write_bytes(b"invented")


# --- sessions ---

def test_a_session_is_stored_and_replaced():
    with db.connect() as conn:
        db.save_session(conn, session(prompts=3, open=True), [Entry("prompt", "please rename it", "t-1")])
        stored = db.get_session(conn, ONE)
        assert (stored.prompts, stored.open, stored.facts, stored.summary) == (3, True, {"models": ["example"]}, Summary())
        db.save_session(conn, session(prompts=4), [Entry("prompt", "now remove it", "t-2"), *[Entry("reply", "done", "s-1")] * 3])
        assert db.get_session(conn, ONE).prompts == 4
        assert db.search(conn, "rename it") == []
        assert db.search(conn, "remove it")[0].ref == "t-2"
        db.save_session(conn, session(prompts=4), [Entry("reply", "done", "s-1"), Entry("reply", "done", "s-2"), Entry("reply", " ")])
        assert [hit.ref for hit in db.search(conn, "done")] == ["s-1", "s-2"]
        assert db.problems(conn) == []
        assert db.get_session(conn, TWO) is None


def test_how_a_summary_stands():
    with db.connect() as conn:
        db.save_session(conn, session(), [])
        assert [s.id for s in db.list_sessions(conn, states=["none", "stale"])] == [ONE]
        db.save_summary(conn, ONE, Summary("ok", "h1", "2026-05-01T11:00:00Z"), "The function has a new name.")
        assert db.list_sessions(conn, states=["none", "stale"]) == []
        failed = Summary("stale", "h1", "2026-05-01T11:00:00Z", "refused", math.inf)
        db.save_summary(conn, ONE, failed)
        assert db.get_session(conn, ONE).summary == failed
        assert db.search(conn, "new name")[0].kind == "summary"
        db.save_session(conn, session(), [Entry("summary", "Another name.")], Summary("ok"))
        assert db.get_session(conn, ONE).summary == Summary("ok") and db.search(conn, "new name") == []


def test_what_a_scan_needs_to_know():
    with db.connect() as conn:
        db.save_session(conn, session(fingerprint="f1", captured_at="2026-05-01T10:05:00Z", open=True, look_at=5.0), [])
        db.save_session(conn, session(TWO), [])
        assert set(db.states(conn)) == {ONE, TWO}
        state = db.State("-work-demo", "2026-05-01T10:05:00Z", True, "f1", "r1", 5.0)
        assert db.states(conn, ONE) == {ONE: state}
        db.seen_unchanged(conn, ONE, "f2", 0)
        assert db.states(conn, ONE) == {ONE: dataclasses.replace(state, fingerprint="f2", look_at=0)}
        for aside in (Aside("unreadable", 1, 50.0), Aside("not wanted", 0, math.inf)):
            db.set_aside(conn, TWO, aside)
            assert db.asides(conn) == {TWO: aside}
        db.set_aside(conn, TWO, None)
        assert db.asides(conn) == {}


def test_lists_and_lookup():
    with db.connect() as conn:
        db.save_session(conn, session(), [])
        db.save_session(conn, session(TWO, project="-work-other", title="Fix the Größe parser", ended_at="2026-05-02T10:00:00Z"), [])
        assert [s.id for s in db.list_sessions(conn)] == [TWO, ONE]
        assert [s.id for s in db.list_sessions(conn, limit=1)] == [TWO]
        assert [s.id for s in db.list_sessions(conn, project="-work-demo")] == [ONE]
        assert [s.id for s in db.sessions_by_id(conn, "1111")] == [ONE]
        assert db.sessions_by_id(conn, "111") == db.sessions_by_id(conn, "") == db.sessions_by_id(conn, "1111*") == []


def test_odd_text_is_stored():
    with db.connect() as conn:
        db.save_session(conn, session(title="half \ud83d pair", cwd="/x\udce9"), [Entry("prompt", "a \ud83d b\0c needle")])
        assert db.get_session(conn, ONE).title == "half ? pair"
        assert len(db.search(conn, "needle")) == 1


# --- search ---

def test_search():
    texts = ["Fix the parse_config() bug in src/app.py", "修复登录页面的错误", "কোড ঠিক করো", "50% of \"quoted\" AND * NEAR(x)", "is it ok"]
    with db.connect() as conn:
        db.save_session(conn, session(), [Entry("prompt", text, f"t-{n}", "2026-05-01T09:00:00Z") for n, text in enumerate(texts)])

        def refs(query, **options):
            return [hit.ref for hit in db.search(conn, query, **options)]

        assert refs("CONFIG") == refs("src/app.py") == refs("bug parse") == refs('"the parse"') == ["t-0"]
        assert refs('"parse the"') == refs("bug missing") == refs("  ") == refs('""') == []
        assert refs("登录页") == refs("登录") == ["t-1"]
        assert refs("ঠিক") == ["t-2"]
        assert refs("50%") == refs('"') == refs("NEAR(x)") == refs("*") == ["t-3"]
        assert refs("it ok") == ["t-4"]
        assert refs("the", project="-work-other") == []
        hit = db.search(conn, "bug")[0]
        assert (hit.kind, hit.at, hit.title, hit.project) == ("prompt", "2026-05-01T09:00:00Z", "Rename a function", "-work-demo")


def test_one_busy_session_does_not_hide_the_others():
    with db.connect() as conn:
        db.save_session(conn, session(TWO, ended_at="2026-05-02T10:00:00Z"), [Entry("reply", f"needle {n}") for n in range(80)])
        db.save_session(conn, session(), [Entry("reply", "one needle")])
        hits = db.search(conn, "needle", per_session=2)
        assert [(hit.session_id, hit.in_session) for hit in hits] == [(TWO, 80), (TWO, 80), (ONE, 1)]


def test_snippet_shows_the_match():
    with db.connect() as conn:
        db.save_session(conn, session(), [Entry("reply", "before " * 50 + "the\n  Needle here" + " after" * 50)])
        snippet = db.search(conn, "needle")[0].snippet
        assert "the Needle here" in snippet and snippet.startswith("…") and snippet.endswith("…") and len(snippet) < 150


# --- forgetting ---

def test_a_forgotten_session_leaves_no_text_in_the_files(home):
    with db.connect() as conn:
        db.save_session(conn, session(title="unmistakable title"), [Entry("prompt", "unmistakable prompt")] * 50)
        db.save_summary(conn, ONE, Summary("ok"), "unmistakable summary")
        db.save_session(conn, session(TWO), [Entry("prompt", "something else")])
        for owner in (ONE, None, TWO):
            conn.execute("INSERT INTO calls (key, purpose, session_id, automatic, day, reserved_at, deadline, pid, asked_model, effort,"
                         "outcome, answer) VALUES ('k', 'summary', ?, 0, '', 0, 0, 1, '', '', 'ok', ?)",
                         (owner, "kept answer" if owner == TWO else "unmistakable answer"))
        (home / "chronicle.damaged").write_bytes(b"unmistakable")
        db.forget_session(conn, ONE)
        assert db.get_session(conn, ONE) is None and db.search(conn, "unmistakable") == []
        assert db.problems(conn) == []
        for file in home.iterdir():
            content = file.read_bytes().lower()
            assert b"unmistakable" not in content and b"unm" not in content, file
        assert [row[0] for row in conn.execute("SELECT answer FROM calls")] == [None, None, "kept answer"]


# --- the file ---

def test_files_are_for_the_owner_only(home):
    old = os.umask(0)
    try:
        with db.connect() as conn:
            db.save_session(conn, session(), [])
            names = sorted(file.name for file in home.iterdir())
            assert names == ["chronicle.db", "chronicle.db-shm", "chronicle.db-wal"]
            assert {stat.S_IMODE(file.stat().st_mode) for file in home.iterdir()} == {0o600}
        (home / "chronicle.db").chmod(0o644)
        with db.connect() as conn:
            db.set_meta(conn, "k", "v")
            assert {stat.S_IMODE(file.stat().st_mode) for file in home.iterdir()} == {0o600}
    finally:
        os.umask(old)
    assert stat.S_IMODE(home.stat().st_mode) == 0o700


def test_settings_of_the_connection():
    with db.connect() as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == db.BUSY_SECONDS * 1000


def test_a_first_database_needs_no_rebuild():
    with db.connect() as conn:
        assert not db.needs_rebuild(conn)
        assert conn.execute("SELECT count(*) FROM pauses").fetchone()[0] == 0


def describe(directory):
    if directory.name == TWO:
        raise ValueError("damaged record")
    return session(directory.name, project=directory.parent.name), Summary("ok", "h"), [Entry("prompt", "from disk"), Entry("summary", "in short")]


def test_a_deleted_database_is_rebuilt_from_disk(home):
    with db.connect() as conn:
        db.save_session(conn, session(), [])
    three, four = ONE.replace("1", "3"), ONE.replace("1", "4")
    store_on_disk(ONE, TWO, three, four)
    store_on_disk("not-a-session")
    paths.make_dir(paths.deleted_dir())
    paths.deleted_marker(three).touch()
    (home / "chronicle.db").unlink()
    with db.connect() as conn:
        assert db.needs_rebuild(conn)

        def describe_slowly(directory):
            if directory.name == four:
                db.save_session(conn, session(four, title="captured meanwhile"), [])
            return describe(directory)

        failed = db.rebuild(conn, describe_slowly)
        assert [(directory.name, str(error)) for directory, error in failed] == [(TWO, "damaged record")]
        assert not db.needs_rebuild(conn)
        assert {s.id: s.summary.state for s in db.list_sessions(conn)} == {ONE: "ok", four: "none"}
        assert db.get_session(conn, four).title == "captured meanwhile"
        assert {hit.kind for q in ("from disk", "in short") for hit in db.search(conn, q)} == {"prompt", "summary"}
        kind, until = conn.execute("SELECT kind, until FROM pauses").fetchone()
        assert kind == "rebuilt" and 0 < until - time.time() <= 25 * 3600


NO_DATABASE = pytest.mark.parametrize("content", [b"", b"this is not a database " * 500])


@NO_DATABASE
def test_a_file_that_is_no_database_any_more_is_set_aside(home, content):
    """Where sessions are recorded it was the index of them."""
    store_on_disk(ONE)
    (home / "chronicle.db").write_bytes(content)
    with db.connect() as conn:
        assert db.needs_rebuild(conn)
        db.save_session(conn, session(), [])
        assert db.problems(conn) == []
    assert (home / "chronicle.damaged").read_bytes() == content


@NO_DATABASE
def test_a_file_that_another_program_made_is_left_alone(home, content):
    """In a home that was in use before, with sessions that are not Chronicle's either."""
    (home / "sessions/of the choir/friday").mkdir(parents=True)
    (home / "chronicle.db").write_bytes(content)
    for _ in range(2):
        with pytest.raises(db.NotUsable, match="chronicle.db is not a database of Chronicle. Move it away"), db.connect():
            pass
    assert (home / "chronicle.db").read_bytes() == content and sorted(os.listdir(home)) == ["chronicle.db", "sessions"]


def test_the_own_database_is_known_when_only_its_head_is_left(home):
    with db.connect() as conn:
        db.save_session(conn, session(), [])
    file = home / "chronicle.db"
    file.write_bytes(file.read_bytes()[:4096])
    with db.connect() as conn:
        assert db.list_sessions(conn) == [] and db.needs_rebuild(conn) and (home / "chronicle.damaged").exists()


def test_damage_found_while_working_is_repaired_at_the_next_connection(home):
    with db.connect() as conn:
        for n in range(200):
            db.save_session(conn, session(f"{n:08x}{ONE[8:]}"), [Entry("prompt", f"text number {n} " * 40)])
    file = home / "chronicle.db"
    size = file.stat().st_size
    with file.open("r+b") as raw:
        raw.seek(size // 4)  # beyond what is read to open it
        raw.write(os.urandom(size - size // 4))
    with pytest.raises(sqlite3.DatabaseError):
        with db.connect() as conn:
            assert db.problems(conn)
            for one in db.list_sessions(conn):
                db.forget_session(conn, one.id)
            db.search(conn, "number")
    with db.connect() as conn:
        assert db.needs_rebuild(conn) and db.list_sessions(conn) == [] and db.problems(conn) == []


def test_a_log_without_its_database_is_not_replayed(home):
    with db.connect() as conn:
        db.save_session(conn, session(), [Entry("prompt", "from the old log")])
        log = (home / "chronicle.db-wal").read_bytes()
        assert log
    (home / "chronicle.db").unlink()
    (home / "chronicle.db-wal").write_bytes(log)
    with db.connect() as conn:
        assert db.list_sessions(conn) == [] and db.problems(conn) == []


def test_a_database_another_process_made_is_kept(home):
    with db.connect() as conn:
        db.save_session(conn, session(), [])
    db._create()
    db._create(replacing=12345)
    with db.connect() as conn:
        assert db.get_session(conn, ONE)


def test_a_newer_database_is_left_alone(home):
    with db.connect() as conn:
        conn.execute(f"PRAGMA user_version = {db.VERSION + 1}")
    before = (home / "chronicle.db").stat().st_ino
    with pytest.raises(db.NotUsable, match="Update Chronicle"):
        with db.connect():
            pass
    assert (home / "chronicle.db").stat().st_ino == before


def test_a_failed_transaction_changes_nothing():
    with db.connect() as conn:
        with pytest.raises(KeyError):
            with db.writing(conn):
                db.set_meta(conn, "k", "v")
                raise KeyError
        assert db.get_meta(conn, "k") is None


def test_a_transaction_locks_out_other_writers_from_its_start():
    with db.connect() as conn, db.connect() as other:
        other.execute("PRAGMA busy_timeout = 0")
        with db.writing(conn):
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                with db.writing(other):
                    pass
            assert db.list_sessions(other) == []  # reading goes on
        with db.writing(other):
            pass


# --- several processes ---

def _write_sessions(worker, count, start):
    start.wait()
    for n in range(count):
        with db.connect() as conn:
            db.save_session(conn, session(f"{worker:08x}-0000-4000-8000-{n:012x}"), [Entry("prompt", f"worker {worker} text {n}")] * 20)
            db.set_meta(conn, "counter", str(n))


def test_processes_write_at_the_same_time():
    """The first connections race to create the file."""
    start = spawn.Event()
    workers = [spawn.Process(target=_write_sessions, args=(n, 15, start)) for n in range(6)]
    for worker in workers:
        worker.start()
    start.set()
    for worker in workers:
        worker.join(60)
    assert [worker.exitcode for worker in workers] == [0] * 6
    with db.connect() as conn:
        assert len(db.list_sessions(conn)) == 90
        assert conn.execute("SELECT count(*) FROM entries").fetchone()[0] == 1800
        assert db.problems(conn) == [] and not db.needs_rebuild(conn)


def _count() -> int:
    with db.connect() as conn:
        return len(db.list_sessions(conn))


def test_killing_a_writer_leaves_whole_sessions(home):
    script = ("from tests.test_db import _write_sessions\n"
              "class Go:\n    wait = staticmethod(lambda: None)\n_write_sessions(1, 100000, Go)")
    for _ in range(4):
        writer = subprocess.Popen([sys.executable, "-c", script], cwd=ROOT)
        time.sleep(0.6)
        while not _count():  # a slow computer has not even started Python by then
            assert writer.poll() is None
            time.sleep(0.05)
        writer.send_signal(signal.SIGKILL)
        assert writer.wait() == -signal.SIGKILL
        with db.connect() as conn:
            stored = len(db.list_sessions(conn))
            assert stored and conn.execute("SELECT count(*) FROM entries").fetchone()[0] == 20 * stored
            assert db.problems(conn) == []


# --- locks ---

def _hold_daemon_lock(ready, end):
    assert locks.DaemonLock.acquire()
    ready.set()
    end.wait()


def test_one_daemon():
    assert locks.running_daemon() is None
    ready, end = spawn.Event(), spawn.Event()
    other = spawn.Process(target=_hold_daemon_lock, args=(ready, end))
    other.start()
    ready.wait(20)
    assert locks.running_daemon() == other.pid
    assert locks.DaemonLock.acquire() is None
    other.kill()
    other.join()
    assert paths.daemon_pid().read_text().strip() == str(other.pid)
    assert locks.running_daemon() is None
    mine = locks.DaemonLock.acquire()
    assert mine.still_valid() and locks.running_daemon() == os.getpid()
    paths.daemon_pid().unlink()
    assert not mine.still_valid()
    mine.release()


def test_a_daemon_that_begins_is_not_taken_for_the_one_before(monkeypatch):
    """It has the lock an instant before its number is in the file, where that of the one before still stands."""
    gone = subprocess.Popen([sys.executable, "-c", ""])
    gone.wait()
    paths.make_dir(paths.home())
    paths.daemon_pid().write_text(f"{gone.pid}\n{locks.WORKING}\n")
    monkeypatch.setattr(time, "sleep", lambda _: paths.daemon_pid().write_text(f"{os.getpid()}\n{locks.LOOKING}\n"))
    with open(paths.daemon_pid()) as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        assert (locks.running_daemon(), locks.daemon_state()) == (os.getpid(), locks.LOOKING)


def test_work_lock():
    with locks.work_lock() as held:
        assert held
        with locks.work_lock(wait=False) as second:
            assert not second
    with locks.work_lock(wait=False) as held:
        assert held


def test_an_error_tells_which_one_of_its_kind_it_is():
    """SQLite has the same words for thirty kinds of "disk I/O error"."""
    paths.make_dir(paths.database())
    with pytest.raises(sqlite3.OperationalError) as error:
        sqlite3.connect(paths.database()).execute("SELECT 1 FROM x")
    assert db.explain(error.value) == f"{paths.database()} cannot be used now: unable to open database file, SQLITE_CANTOPEN"


def test_a_full_disk_is_named(monkeypatch):
    """SQLite says "unable to open database file" or "disk I/O error" instead."""
    paths.make_dir(paths.home())
    error = sqlite3.OperationalError("unable to open database file")
    assert db.explain(error) == f"{paths.database()} cannot be used now: unable to open database file"
    usage = db.shutil.disk_usage(paths.home())
    monkeypatch.setattr(db.shutil, "disk_usage", lambda _: usage._replace(free=db.LEAST_SPACE - 1))
    assert "the disk is full" in db.explain(error)


@pytest.mark.parametrize("home", ["{}/100% of it", "{}/a?b#c", "{}/Jürgen", "{}/two words", "/{}/two slashes in front"])
def test_a_home_with_signs_that_mean_something_in_an_address(home, tmp_path, monkeypatch):
    monkeypatch.setenv("CHRONICLE_HOME", home.format(tmp_path))
    with db.connect():
        pass
    with contextlib.closing(sqlite3.connect(paths.database_uri("mode=ro"), uri=True)) as conn:
        assert conn.execute("PRAGMA application_id").fetchone() == (db.APPLICATION,)
    assert not db.is_of_others()
