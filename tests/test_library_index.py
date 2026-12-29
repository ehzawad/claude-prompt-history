"""library: finding sessions, removing them, and an index that was lost."""
import json
import math
import re
import shutil
import subprocess
import sys
import threading
import time

import pytest

from chronicle import claude_cli, db, gate, library, locks, paths, record, summary
from tests.support import sessions
from tests.support.library import age, home, rows, stored  # noqa: F401


def content():
    """Everything the index holds about sessions, except when to look again, which a rebuild can only guess."""
    def read(conn):
        return ([dict(row) | {"look_at": 0} for row in conn.execute("SELECT * FROM sessions ORDER BY id")],
                sorted(tuple(row)[1:] for row in conn.execute("SELECT * FROM entries")))
    return library.index(read)


def write_summary(session_id, **changed):
    """A summary.json as summary.write leaves it."""
    directory = stored(session_id)
    data = {"schema": 1, "session": session_id, "project": directory.parent.name, "input_hash": "h1",
            "record_sha256": library.index(db.get_session, session_id).record_sha256, "at": "2031-04-01T10:00:00.000Z",
            "model": "claude-test-1", "effort": "medium", "title": "Counting seeds", "outcome": "There are two kinds.",
            "what_happened": ["The shed was searched."], "decisions": [
                {"what": "Keep the peas", "why": "They are fresh", "alternatives": ["Buy marrows"], "evidence": []}],
            "open_items": ["Order onions"], "facts": library.index(db.get_session, session_id).facts} | changed
    (directory / paths.SUMMARY_DATA_NAME).write_text(json.dumps(data))
    return data


def summarized(monkeypatch, state, *, data=None, **options):
    """library.summarize with a stand-in for summary.write."""
    outcome = summary.Outcome(state, data, **options)
    monkeypatch.setattr(summary, "write", lambda directory, **options: outcome)
    session = rows()[0]
    assert library.summarize(stored(session.id), automatic=True) is outcome
    return library.index(db.get_session, session.id).summary


# --- An index that was lost ---

@pytest.fixture
def two_sessions(home):
    one = sessions.everything(home)
    two = sessions.small(home)
    age(home, 7200)
    library.scan()
    write_summary(two.id)
    library.index(db.save_summary, two.id, db.Summary("ok", "h1", "2031-04-01T10:00:00.000Z"),
                  library.describe(stored(two.id))[2][-1].text)
    return one, two


def damage(how):
    file = paths.database()
    if how == "missing":
        for path in file.parent.glob("chronicle.db*"):
            path.unlink()
    elif how == "empty":
        file.write_bytes(b"")
    elif how == "no database":
        file.write_bytes(b"something else " * 1000)
    else:
        with db.connect() as conn:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        data = file.read_bytes()
        file.write_bytes(data[:4096] + b"\xff" * (len(data) - 4096))


@pytest.mark.parametrize("how", ["missing", "empty", "no database", "damaged inside"])
def test_a_lost_index_is_filled_again_from_the_files(two_sessions, monkeypatch, how):
    before = content()
    assert before[0][0] and len(before[1]) > 30
    damage(how)
    assert content() == before
    monkeypatch.setattr(library.pipeline, "capture_session", None)
    assert library.scan().results == []
    assert library.resolve("Garden work").id == two_sessions[0].id
    assert (paths.home() / "chronicle.damaged").exists() == (how != "missing")


def test_damage_in_the_middle_of_a_search(two_sessions):
    hits = library.index(db.search, "seeds")
    damage("damaged inside")
    assert library.index(db.search, "seeds") == hits


def test_a_database_of_a_newer_chronicle_is_left_alone(two_sessions):
    two_sessions[1].main.prompt("And onions?")
    with db.connect() as conn:
        conn.execute("PRAGMA user_version = 99")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    files = {path: path.read_bytes() for path in paths.home().rglob("*") if path.is_file() and "db-" not in path.name}
    for use in (library.scan, rows, lambda: library.resolve("seeds"), lambda: library.scan(wait_for_quiet=True)):
        with pytest.raises(db.NotUsable, match="newer Chronicle"):
            use()
    assert {path: path.read_bytes() for path in files} == files


def test_a_rebuild_goes_past_a_record_that_cannot_be_read(two_sessions):
    one, two = two_sessions
    shutil.rmtree(home_of(one))
    file = stored(one.id) / paths.RECORD_NAME
    file.write_bytes(file.read_bytes()[:-100])
    damage("missing")
    assert [row.id for row in rows()] == [two.id]
    assert paths.RECORD_NAME in library.index(db.asides)[one.id].why


def home_of(session):
    return session.main.path.parent


def test_a_signal_ends_a_rebuild_and_the_next_one_goes_on(two_sessions, monkeypatch):
    before = content()
    damage("missing")
    describe, described = library.describe, []

    def once(directory):
        described.append(directory.name)
        claude_cli.stop()
        return describe(directory)

    monkeypatch.setattr(library, "describe", once)
    with pytest.raises(library.Stopped):
        rows()
    assert library.scan().stopped
    monkeypatch.setattr(claude_cli, "_stopping", False)
    assert content() == before
    assert sorted(described) == sorted(session.id for session in two_sessions)


# --- Finding ---

def test_resolve(home):
    ids = [sessions.small(home).id for _ in range(3)]
    library.scan()
    with db.connect() as conn:
        for number, title in enumerate(("Plant beans", "Plant peas", "Buy a gro\u0308ße spade")):
            conn.execute("UPDATE sessions SET title = ? WHERE id = ?", (title, ids[number]))
    assert library.resolve(ids[0][:4]).id == library.resolve(f" {ids[0].upper()} ").id == ids[0]
    assert library.resolve("spade größe").id == ids[2]
    library.remember([ids[2], ids[0]])
    assert (library.resolve("1").id, library.resolve("2").id) == (ids[2], ids[0])
    with pytest.raises(library.Ambiguous, match="fits 2 sessions") as raised:
        library.resolve("plant")
    assert {session.id for session in raised.value.candidates} == set(ids[:2])
    for nobody in ("3", "0", "", "ffff" if not any(i.startswith("ffff") for i in ids) else "eeee", "shovel"):
        with pytest.raises(library.NotFound):
            library.resolve(nobody)
    library.remove([ids[2]])
    with pytest.raises(library.NotFound, match="number 1"):
        library.resolve("1")


# --- Removing and bringing back ---

def everything_under(directory):
    return b"".join(path.read_bytes() for path in directory.rglob("*") if path.is_file())


def test_a_removed_session_leaves_nothing_and_does_not_come_back(home):
    session, other = sessions.small(home), sessions.small(home)
    session.main.prompt("An unmistakable heirloom")
    library.scan()
    age(home, 7200)
    assert library.remove([session.id]) == {}
    assert not list(paths.sessions_dir().glob(f"*/{session.id}")) and library.removed() == [session.id]
    with db.connect() as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    assert b"heirloom" not in everything_under(paths.home())
    assert re.fullmatch("[0-9a-f]{16}", paths.deleted_marker(session.id).read_text())
    for resumed in (False, True):
        if resumed:
            session.main.prompt("Another heirloom")
            session.task_output("b1", "heirloom")
        for waiting in (False, True):
            assert library.scan(wait_for_quiet=waiting).results == []
    damage("missing")
    assert [row.id for row in rows()] == [other.id]
    assert b"heirloom" not in everything_under(paths.home())


def test_what_a_killed_process_had_begun_to_write_goes_too(home):
    session, other = sessions.small(home), sessions.small(home)
    library.scan()
    dead = subprocess.Popen([sys.executable, "-c", ""])
    dead.wait()
    places = [paths.home() / "config.json", paths.insight_page(), (library.story_folder(session.project) / "story.md"),
              stored(other.id) / "summary.json", stored(other.id) / "files" / "x.png"]
    begun = [paths.make_dir(place.parent) / f".{place.name}.{dead.pid}.abcd1234.tmp" for place in places]
    ours = paths.temp_name(paths.insight_page())
    for clean in (library.scan, lambda: library.remove([session.id])):
        for path in (*begun, ours):
            path.write_text("heirloom")
        clean()
        assert not any(path.exists() for path in begun) and ours.exists()
    begun[0].write_text("heirloom")
    library.scan(wait_for_quiet=True)
    assert begun[0].exists()  # the background service looks once a day


def test_an_empty_project_goes_with_its_last_session(home):
    one, two = sessions.small(home), sessions.small(home)
    library.scan()
    library.remove([one.id])
    assert stored(two.id).parent.is_dir()
    library.remove([two.id])
    assert not paths.sessions_dir().exists(), "an empty one could be the user's own, so uninstall would leave it"


def test_a_removal_that_was_cut_short_is_finished(home):
    session = sessions.everything(home)
    library.scan()
    directory = stored(session.id)
    paths.make_dir(paths.deleted_dir())
    paths.deleted_marker(session.id).touch()
    (directory / paths.RECORD_NAME).unlink()
    assert library.scan(wait_for_quiet=True).results == []
    assert rows() == [] and not directory.exists()


def test_what_cannot_be_deleted_is_reported_and_tried_again(home):
    session = sessions.small(home)
    library.scan()
    directory = stored(session.id)
    directory.chmod(0o500)
    problems = library.remove([session.id])
    assert list(problems) == [session.id] and "ermission" in problems[session.id]
    library.scan()
    assert len(rows()) == 1
    directory.chmod(0o700)
    library.scan()
    assert rows() == [] and not directory.exists()


def test_a_removed_session_can_come_back(home):
    session = sessions.small(home)
    library.scan()
    library.remove([session.id])
    session.main.prompt("And onions?")
    row = library.restore(session.id[:6])
    assert (row.id, row.prompts, library.removed()) == (session.id, 2, [])
    assert record.verify(stored(session.id)) == [] and rows() == [row]
    with pytest.raises(library.NotFound, match="no removed session"):
        library.restore(session.id)


def test_restore_does_not_trust_what_a_cut_off_removal_left(home):
    session = sessions.everything(home)
    library.scan()
    directory = stored(session.id)
    names = {path.name for path in (directory / "files").iterdir()}
    library.remove([])
    paths.make_dir(paths.deleted_dir())
    paths.deleted_marker(session.id).touch()
    shutil.rmtree(directory / "files")
    library.restore(session.id)
    assert {path.name for path in (directory / "files").iterdir()} == names and record.verify(directory) == []


def test_a_session_whose_transcript_is_gone_cannot_come_back(home):
    session = sessions.small(home)
    library.scan()
    library.remove([session.id])
    session.main.path.unlink()
    with pytest.raises(library.NotFound, match="no longer has its transcript"):
        library.restore(session.id)
    assert library.removed() == [session.id]


def test_a_session_whose_folder_is_away_comes_back_with_it(home):
    session = sessions.small(home)
    library.scan()
    library.remove([session.id])
    away = home.projects.rename(home.projects.with_name("unmounted"))
    with pytest.raises(library.NotFound, match=f"cannot come back: {home.projects} cannot be read"):
        library.restore(session.id)
    away.rename(home.projects)
    assert library.restore(session.id).id == session.id


# --- Summaries ---

def test_a_summary_reaches_the_index(home, monkeypatch):
    session = sessions.small(home)
    library.scan()
    data = write_summary(session.id)
    told = summarized(monkeypatch, "ok", data=data, calls=1)
    assert (told.state, told.hash, told.at, told.note, told.retry_at) == ("ok", "h1", data["at"], "", 0)
    for text in ("Counting seeds", "two kinds", "shed was searched", "peas fresh", "marrows", "Order onions"):
        assert [hit.kind for hit in library.index(db.search, text)] == ["summary"]
    session.main.prompt("And onions?")
    library.scan()
    row, = rows()
    assert row.summary.state == "stale" and library.index(db.search, "Counting seeds")
    assert "Counting seeds" in (stored(session.id) / paths.SUMMARY_NAME).read_text()


@pytest.mark.parametrize("state, options, retry", [
    ("transient", {"calls": 1}, gate.RETRY_DELAYS[0]), ("transient", {"calls": 0, "not_before": 50}, 50),
    ("transient", {"calls": 0, "not_before": math.inf}, math.inf), ("transient", {"calls": 0}, gate.RETRY_DELAYS[0]), ("refused", {"calls": 1}, math.inf), ("too_long", {"calls": 1}, math.inf),
    ("limit", {"not_before": 50}, None), ("cancelled", {"calls": 1}, None)])
def test_a_failed_summary_says_why_and_when_to_try_again(home, monkeypatch, state, options, retry):
    session = sessions.small(home)
    library.scan()
    if "not_before" in options:
        options = options | {"not_before": time.time() + options["not_before"]}
    told = summarized(monkeypatch, state, message="it did not work", **options)
    assert (told.state, told.note) == ("none", "it did not work")
    if retry is None:
        assert told.retry_at == 0
    else:
        assert told.retry_at == pytest.approx(time.time() + retry, abs=20)
    session.main.prompt("And onions?")
    library.scan()
    assert rows()[0].summary == db.Summary()


def test_a_call_that_a_crash_cut_off_is_no_failure_and_waits_for_the_user(home, monkeypatch):
    sessions.small(home)
    library.scan()
    told = summarized(monkeypatch, "lost", message="Chronicle stopped during this call")
    assert told == db.Summary(retry_at=math.inf)


def test_nothing_to_summarize(home, monkeypatch):
    home.session().main.note("mode", mode="default")
    library.scan()
    assert summarized(monkeypatch, "empty", message="nothing was asked").state == "empty"


def test_an_error_in_one_summary_is_its_outcome(home, monkeypatch):
    sessions.small(home)
    library.scan()

    def fail(directory, **options):
        raise record.Damaged("cut off")

    monkeypatch.setattr(summary, "write", fail)
    outcome = library.summarize(stored(rows()[0].id))
    assert (outcome.state, outcome.message, outcome.stops_all) == ("failed", "cut off", False)
    assert rows()[0].summary.retry_at > time.time() + 3600


def test_a_session_that_changed_while_claude_worked(home, monkeypatch):
    session = sessions.small(home)
    library.scan()

    def write(directory, **options):
        data = write_summary(session.id)
        facts = library.index(db.get_session, session.id).facts
        session.main.prompt("And onions?")
        library.scan()
        summary.refresh(directory, facts)  # as the end of a long call does
        return summary.Outcome("ok", data, calls=1)

    monkeypatch.setattr(summary, "write", write)
    library.summarize(stored(session.id))
    assert rows()[0].summary.state == "stale"
    assert "went on after this was written" in (stored(session.id) / paths.SUMMARY_NAME).read_text()


def test_a_session_removed_while_claude_worked(home, monkeypatch):
    session = sessions.small(home)
    library.scan()
    directory = stored(session.id)

    def write(directory, **options):
        library.remove([session.id])
        return summary.Outcome("deleted")

    monkeypatch.setattr(summary, "write", write)
    assert library.summarize(directory).state == "deleted"
    assert rows() == [] and not directory.exists()


# --- Taking turns ---

def test_a_signal_ends_the_wait_for_the_lock(home):
    sessions.small(home)
    with locks.work_lock():
        threading.Timer(0.3, claude_cli.stop).start()
        begun = time.monotonic()
        assert library.scan().stopped
        assert time.monotonic() - begun < 5
        with pytest.raises(library.Stopped):
            library.remove([sessions.small(home).id])
    assert rows() == []


def test_after_a_signal_how_a_summary_went_is_still_known(home, monkeypatch):
    session = sessions.small(home)
    library.scan()
    monkeypatch.setattr(summary, "write", lambda directory, **_: claude_cli.stop() or summary.Outcome("cancelled", calls=1))
    with locks.work_lock():
        assert library.summarize(stored(session.id)).calls == 1


def test_a_signal_ends_a_scan_between_two_sessions(home, monkeypatch):
    for _ in range(3):
        sessions.small(home)
    scan = library.scan(on_result=lambda _: claude_cli.stop())
    assert (scan.stopped, len(scan.results)) == (True, 1)
    monkeypatch.setattr(claude_cli, "_stopping", False)
    assert len(library.scan().results) == 2
