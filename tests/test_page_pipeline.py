"""capture_session: record, then page, whatever happened before."""
import hashlib
import os
import shutil

import pytest

from chronicle import page, paths, pipeline, record, sources
from tests.support import sessions
from tests.support.sessions import call, image

SETTINGS = {"skip_projects": []}


@pytest.fixture
def home(tmp_path):
    return sessions.Home(tmp_path)


@pytest.fixture
def chronicle(tmp_path):
    return tmp_path / "chronicle"


def capture(home, chronicle, check=False, **settings):
    found, = sources.discover(home.root, home.tasks)
    return pipeline.capture_session(found, chronicle, SETTINGS | settings, check)


def digest(directory):
    return hashlib.sha256((directory / paths.RECORD_NAME).read_bytes()).hexdigest()


def test_a_session_gets_a_record_and_a_page_that_names_it(home, chronicle):
    session = sessions.small(home)
    made = capture(home, chronicle)
    assert (made.status, made.directory) == ("written", chronicle / "sessions" / "-work-garden" / session.id)
    assert made.record_sha256 == digest(made.directory) == made.result.sha256
    assert made.record_sha256 in (made.directory / "detail.html").read_text()
    assert (made.session.id, made.facts["prompts"]) == (session.id, 1)
    assert sorted(path.name for path in made.directory.iterdir()) == ["detail.html", "files", "record.jsonl.gz"]
    assert (made.directory / "detail.html").stat().st_mode & 0o777 == 0o600
    assert made.directory.stat().st_mode & 0o777 == 0o700


def test_nothing_is_written_when_nothing_changed(home, chronicle):
    sessions.small(home)
    first = capture(home, chronicle)
    before = {path: path.stat().st_mtime_ns for path in first.directory.iterdir()}
    again = capture(home, chronicle)
    assert (again.status, again.session, again.record_sha256) == ("unchanged", None, first.record_sha256)
    assert {path: path.stat().st_mtime_ns for path in first.directory.iterdir()} == before


def test_a_grown_session_gets_a_new_page(home, chronicle):
    session = sessions.small(home)
    first = capture(home, chronicle)
    session.main.prompt("And onions?")
    again = capture(home, chronicle)
    assert again.record_sha256 != first.record_sha256
    assert "And onions?" in (again.directory / "detail.html").read_text()


@pytest.mark.parametrize("harm", ["missing", "of another record", "cut at the start", "cut at the end"])
def test_a_page_that_does_not_fit_its_record_is_made_again(home, chronicle, harm):
    sessions.small(home)
    detail = capture(home, chronicle).directory / "detail.html"
    good = detail.read_bytes()
    if harm == "missing":
        detail.unlink()
    elif harm == "of another record":
        detail.write_bytes(good.replace(digest(detail.parent).encode(), b"0" * 64))
    else:
        detail.write_bytes(good[:200] if harm == "cut at the start" else good[:-1])
    made = capture(home, chronicle)
    assert made.status == "unchanged" and made.session
    assert detail.read_bytes() == good


def flip(path):
    data = bytearray(path.read_bytes())
    data[len(data) // 2] ^= 0xFF
    path.write_bytes(data)


def test_a_check_looks_at_every_byte_and_repairs_the_damage(home, chronicle):
    session = home.session()
    session.main.prompt([image()])
    session.main.reply("Seen. " * 500)
    directory = capture(home, chronicle).directory
    detail, stored, (picture,) = directory / "detail.html", directory / "record.jsonl.gz", (directory / "files").iterdir()
    good, seen = detail.read_bytes(), picture.read_bytes()
    assert capture(home, chronicle, check=True).session is None

    flip(detail)
    assert page.is_current(detail, digest(directory)) and not page.is_whole(detail)
    assert capture(home, chronicle).session is None
    assert capture(home, chronicle, check=True).status == "unchanged" and detail.read_bytes() == good

    flip(picture)
    assert capture(home, chronicle, check=True).status == "unchanged" and picture.read_bytes() == seen
    assert not list(directory.glob("damaged-*"))

    flip(stored)
    damaged = stored.read_bytes()
    made = capture(home, chronicle, check=True)
    assert made.status == "written" and made.result.problems == ()  # the transcript has everything
    aside, = directory.glob("damaged-*")
    assert aside.read_bytes() == damaged
    assert record.verify(directory) == [] and page.is_whole(detail)
    assert capture(home, chronicle, check=True).status == "unchanged"


def test_a_damaged_record_is_replaced_when_the_page_does_not_know_it(home, chronicle):
    """Then the damage is seen without a check, and the transcript still has everything."""
    sessions.small(home)
    directory = capture(home, chronicle).directory
    stored = directory / "record.jsonl.gz"
    stored.write_bytes(stored.read_bytes()[:-20])
    assert capture(home, chronicle).status == "written" and record.verify(directory) == []


def test_a_crash_between_record_and_page_is_made_good(home, chronicle, monkeypatch):
    sessions.small(home)
    monkeypatch.setattr(paths, "write_atomic", _failing(paths.write_atomic, paths.DETAIL_NAME))
    with pytest.raises(OSError):
        capture(home, chronicle)
    directory, = chronicle.glob("sessions/*/*")
    assert (directory / paths.RECORD_NAME).exists() and not (directory / "detail.html").exists()
    monkeypatch.undo()
    assert capture(home, chronicle).status == "unchanged"
    assert digest(directory) in (directory / "detail.html").read_text()


def _failing(write, name):
    def fail(path, data):
        if path.name == name:
            raise OSError("disk full")
        write(path, data)
    return fail


def test_a_session_that_moved_keeps_its_directory(home, chronicle):
    session = sessions.small(home)
    first = capture(home, chronicle)
    moved = home.projects / "-work-orchard"
    moved.mkdir()
    shutil.move(session.main.path, moved / session.main.path.name)
    again = capture(home, chronicle)
    assert again.directory == first.directory
    assert len(list(chronicle.glob("sessions/*/*"))) == 1


def test_deleted_and_skipped_sessions_are_left_alone(home, chronicle):
    session = sessions.small(home)
    assert capture(home, chronicle, skip_projects=["garden"]).status == "skipped"
    assert capture(home, chronicle, skip_projects=["meadow"]).status == "written"
    shutil.rmtree(chronicle / "sessions")
    (chronicle / "deleted").mkdir()
    (chronicle / "deleted" / session.id).touch()
    assert capture(home, chronicle).status == "deleted"
    assert not (chronicle / "sessions").exists()


def test_a_page_stays_while_its_transcript_cannot_be_read(home, chronicle, monkeypatch):
    sessions.small(home)
    capture(home, chronicle)
    monkeypatch.setattr(pipeline.record, "capture", lambda *_, **__: pipeline.record.Result("busy"))
    made = capture(home, chronicle)
    assert (made.status, made.record_sha256) == ("busy", digest(made.directory))


def test_what_ran_at_the_last_capture_is_interrupted_once_it_was_idle_for_long(home, chronicle):
    session = home.session()
    session.main.prompt("Go")
    session.workflow("sow", ["carrot"], status=None)
    first = capture(home, chronicle)
    detail = first.directory / "detail.html"
    # The invented times lie in the future, so only the files can say how long nothing was written.
    assert page.shows_running(detail)
    assert capture(home, chronicle).status == "unchanged"
    long_ago = detail.stat().st_mtime - pipeline.IDLE_SECONDS - 60
    for path in home.root.rglob("*"):
        os.utime(path, (long_ago, long_ago))
    os.utime(detail, (long_ago + 300, long_ago + 300))
    again = capture(home, chronicle)
    assert (again.status, again.result.capture) == ("written", 2)
    assert capture(home, chronicle).status == "unchanged"


def test_a_page_without_anything_running_says_so(home, chronicle):
    session = sessions.small(home)
    session.main.prompt('What does <meta name="chronicle-running" content="yes"> mean?')
    session.main.reply(call("Bash", command="ls"))
    assert not page.shows_running(capture(home, chronicle).directory / "detail.html")
