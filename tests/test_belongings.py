import json
import os
import sqlite3
import stat
import sys

import pytest

from chronicle import belongings, db, paths, service
from chronicle.belongings import OLD, PROGRAM, RECORDED

ID = "11111111-1111-4111-8111-111111111111"


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CHRONICLE_HOME", str(tmp_path / "home"))
    return tmp_path / "home"


def write(*files, text="{}"):
    for file in files:
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
    return list(files)


def files(directory):
    return {str(path.relative_to(directory)) for path in directory.rglob("*") if path.is_file()}


def session(directory):
    return write(*(directory / ID / name for name in (
        "record.jsonl.gz", "damaged-0a1b2c3d-record.jsonl.gz", "damaged-0a1b2c3d-detail.html", "damaged-0a1b2c3d-summary.md",
        "damaged-0a1b2c3d-summary.json", "detail.html", "summary.md", "summary.json", f"files/{'a' * 64}.png",
        "pending/tmp/-work-garden/x/tasks/b1.output", ".detail.html.4711.0a1b2c3d.tmp")))


STORY = f"# Garden\n\n{paths.WRITTEN_AGAIN}\n\nMy notes.\n"
INSIGHT = '<!doctype html><meta name="chronicle-sessions" content="x">'
OLD_SESSION = "# Dig the bed\n\n**Session**: 0a0a0a0a | **Date**: unknown\n"


def test_whole_directories_are_named_and_others_item_by_item(home):
    session(home / "sessions/-work-garden")
    write(home / "stories/insight.html", home / "stories/-work-garden/insight.html", text=INSIGHT)
    write(home / "stories/-work-garden/story.md", text=STORY)
    write(home / "stories/novel.md", home / "chronicle.db")
    write(home / "deleted" / ID, home / f"deleted/{ID}.restored", text="0123456789abcdef")
    write(home / "sessions/-work-garden/.DS_Store")
    assert belongings.found(RECORDED) == [home / name for name in (
        "chronicle.db", "deleted", "sessions", "stories/-work-garden", "stories/insight.html")]
    assert belongings.delete(home, RECORDED) == [] and files(home) == {"stories/novel.md"} and not (home / "sessions").exists()


def test_nothing_goes_for_the_folder_it_is_in(home):
    mine = write(*(home / name for name in (
        f"sessions/-work-garden/{ID}/my notes.md", f"sessions/{ID}/record.jsonl.gz", "sessions/-work-garden/notes.md", "deleted/letter",
        f"sessions/-work-garden/{ID}/files/photo.png", "projects/boat/plan.md", "projects/boat/sessions/friday.md", ".failed/exams.txt",
        "runtime/chronicle", "runtime/bin/build", "runtime.old/_internal/tool", "runtime/1.2.3/chronicle",
        ".notes.tmp", ".notes.2026.copy.tmp", "record.jsonl.gz")))
    (home / "runtime/current").symlink_to("bin")
    (home / "sessions/again").symlink_to(home)
    assert everything_stays(home) == len(mine) and (home / "runtime/current").is_symlink()


def everything_stays(home):
    before = set(home.rglob("*"))
    for layout in (RECORDED, OLD, PROGRAM):
        assert belongings.found(layout) == [] == belongings.delete(home, layout)
    assert set(home.rglob("*")) == before
    return len(files(home))


def test_nothing_goes_for_a_name_that_others_use_too(home):
    """All of these lie where Chronicle has files of the same name."""
    mine = write(*(home / name for name in (
        "stories/novel/story.md", "stories/novel/insight.html", "stories/insight.html", f"sessions/of the choir/{ID}/summary.md",
        f"sessions/of the choir/{ID}/summary.json", f"sessions/of the choir/{ID}/detail.html", f"sessions/of the choir/{ID}/pending/letter",
        "projects/shop/insight.html", "projects/shop/story.md", "projects/shop/chronicle.md", "projects/shop/sessions/2026-01-01_1000_yoga.md",
        ".processed/2026-01-01", ".failed/2026-01.json", "events.jsonl", "events.tmp", "config.tmp", "daemon.log", "daemon.pid", "hooked.json",
        "commands.lock", "chronicle.lock", "processing.lock", "hook-errors.log", "install-errors.log", f"deleted/{ID}")), text="# Mine")
    assert everything_stays(home) == len(mine)


@pytest.mark.parametrize("name, text", [("daemon.pid", "4711"), ("daemon.pid", "4711\n"), ("processing.lock", ""), ("daemon.log", ""), (
    "daemon.log", "2026-01-01 10:00:00 Listening on port 80\n")])
def test_numbers_locks_and_logs_of_another_daemon_stay(home, name, text):
    write(home / name, text=text)
    write(home / "runtime/chronicle", home / ".processed/2026-01-01")
    assert everything_stays(home) == 3


def cut_short(file):
    with sqlite3.connect(file) as conn:
        conn.execute("CREATE TABLE beans (kind)")
    conn.close()
    file.write_bytes(file.read_bytes()[:4096])


@pytest.mark.parametrize("make", [
    lambda file: file.write_text("beans=3\n" * 1000), lambda file: file.write_bytes(b"\0" * 8192), lambda file: file.touch(),
    lambda file: file.mkdir(), cut_short, lambda file: (file.write_text("beans"), file.chmod(0))],
    ids=["text", "zeros", "empty", "folder", "cut short", "closed"])
def test_a_chronicle_db_that_is_no_database_of_chronicle_stays(home, make):
    """Such as a file in the format of another program."""
    home.mkdir()
    make(home / "chronicle.db")
    assert everything_stays(home) == (home / "chronicle.db").is_file()


@pytest.mark.parametrize("log", ["wal", "delete"])
def test_a_database_of_another_program_stays(home, log):
    home.mkdir()
    with sqlite3.connect(home / "chronicle.db") as conn:
        conn.execute(f"PRAGMA journal_mode = {log}")
        conn.execute("CREATE TABLE meta (key, value)")
        conn.commit()
        before = files(home)
        assert everything_stays(home) == len(before)
    conn.close()


def test_what_the_daemon_wrote_goes(home):
    with db.connect():
        pass
    write(home / "chronicle.lock", text="")
    write(home / "daemon.pid", text="4711\nworking\n")
    said = service.log_line("Working again.")
    for text in (f"{said}cannot load a library\n", f"[chronicle] daemon stopped\n{said}", f"cut in the middle of a line\n{said}", "", "\n",
                 "chronicle: a file in the way\n"):
        write(home / "daemon.log", text=text)
        assert belongings.found(OLD) == [] and home / "daemon.log" in belongings.found(RECORDED)
    assert belongings.delete(home, RECORDED) == [] and list(home.iterdir()) == []


@pytest.mark.parametrize("name", ["sessions/novel", "stories/novel", "projects/novel/sessions", "deleted", "runtime"])
def test_an_empty_folder_of_the_user_stays(home, name):
    (home / name).mkdir(parents=True)
    write(home / "stories/-work-garden/story.md", text=STORY)
    session(home / "sessions/-work-garden")
    assert not [path for layout in (RECORDED, OLD, PROGRAM) for path in belongings.found(layout) if (home / name).is_relative_to(path)]
    for layout in (RECORDED, OLD, PROGRAM):
        assert belongings.delete(home, layout) == []
    assert (home / name).is_dir() and files(home) == set()


def test_pages_are_known_by_what_is_in_them(home):
    """Also those that lost what lay beside them."""
    place = home / "sessions/-work-garden" / ID
    write(place / "summary.md", text=STORY)
    write(place / "summary.json", text=json.dumps({"schema": 1, "record_sha256": "0"}))
    write(place / "detail.html", text='<meta name="chronicle-record" content="0">')
    assert belongings.found(RECORDED) == [home / "sessions"]


def test_temporary_files_are_left_over_only_when_nobody_else_uses_the_home(home):
    """Before that somebody may still write them."""
    name = f".chronicle.db.{os.getpid()}.0a1b2c3d.tmp"
    write(home / name, home / f"{name}-wal", home / "stories/-work-garden/.story.md.4711.0a1b2c3d.tmp")
    assert belongings.ours(home, RECORDED) == []
    assert belongings.delete(home, RECORDED) == [] and list(home.iterdir()) == []


def test_what_old_versions_wrote(home):
    write(*(home / name for name in (
        "projects/work-garden/chronicle.md", "projects/work-garden/story.md", "projects/work-garden/insight.html", "projects/work-garden/chronicle.md.tmp",
        ".processed/0123456789abcdef", ".processed/0123456789abcdef.attempts", ".failed/0123456789abcdef.json")))
    write(home / "processing.lock", text="")
    write(home / "daemon.pid", text="4711")
    write(home / "daemon.log", text="Traceback (most recent call last):\n")
    write(home / "hook-errors.log", text="cut off\n\n--- 2026-01-01T10:00:00Z ---\nTraceback (most recent call last):\n")
    write(home / "install-errors.log", text="Thu Jan  1 10:00:00 UTC 2026: chronicle-hook: rebuild lock held too long\n")
    write(home / "projects/work-garden/sessions/2026-01-01_1000_0a0a0a0a_dig-the-bed.md", home / "projects/-old/sessions/unknown_0a0a0a0a.md",
          text=OLD_SESSION)
    write(home / "events.jsonl", text='{"hook_event_name": "Stop", "chronicle_timestamp": "2026-01-01T10:00:00Z"}\n')
    write(home / "events.offset", home / "events.tmp", text="84")
    assert belongings.found(RECORDED) == [] and len(belongings.found(OLD)) == 11
    assert belongings.delete(home, OLD) == [] and list(home.iterdir()) == []


def test_a_project_of_which_0_12_deleted_the_last_session(home):
    folder = home / "projects/work-garden"
    write(folder / "chronicle.md", text="# Chronicle: garden\n\n| Date | Session | Decisions | Summary |\n<!-- /timeline -->\n\n<!-- details -->\n")
    write(folder / "story.md", folder / "insight.html", text="# Written by Claude")
    (folder / "sessions").mkdir()
    write(home / "projects/shop/sessions/yoga.md", home / "projects/shop/chronicle.md", home / "projects/shop/story.md", text="# Mine")
    assert belongings.found(OLD) == [folder]
    assert belongings.delete(home, OLD) == [] and not folder.exists() and len(files(home)) == 3


@pytest.mark.parametrize("content, whose", [
    ("{}", RECORDED), (json.dumps({"summaries": True}), RECORDED), (json.dumps({"summaries": True, "processing_mode": "foreground"}), OLD),
    (json.dumps({"summaries": True, "port": 80}), None), ("[1]", None), ("{", None)])
def test_settings_belong_to_whom_they_were_written_by(home, content, whose):
    write(home / "config.json", text=content)
    assert [layout for layout in (RECORDED, OLD) if belongings.found(layout)] == ([whose] if whose else [])


def test_programs_of_every_age(home):
    for place in ("runtime/1.0.0-aB3xYz", "runtime/1.0.1rc1-aB3xYz", "runtime", "runtime.new", "runtime.old"):
        write(home / place / "chronicle", home / place / "_internal/lib/library")
    (home / "runtime/current").symlink_to("1.0.0-aB3xYz")
    assert belongings.found(PROGRAM) == [home / "runtime", home / "runtime.new", home / "runtime.old"]
    write(home / "runtime/mine")
    assert belongings.delete(home, PROGRAM) == [] and files(home) == {"runtime/mine"}


def test_what_was_moved_away_is_deleted_there(home, tmp_path):
    disk = tmp_path / "disk"
    session(disk / "sessions/-work-garden")
    session(disk / "one project")
    write(disk / "sessions/mine", disk / "database", disk / "settings.json")
    home.mkdir()
    (home / "sessions").symlink_to(disk / "sessions")
    (disk / "sessions/-work-shed").symlink_to(disk / "one project")
    (home / "chronicle.db").symlink_to(disk / "database")
    (home / "config.json").symlink_to(disk / "settings.json")
    assert belongings.delete(home, RECORDED) == []
    assert files(disk) == {"sessions/mine", "settings.json"}, "these settings are in a folder of the user's own"
    assert os.listdir(home) == ["sessions"] and os.listdir(disk / "sessions") == ["mine"]
    (disk / "sessions/mine").unlink()
    session(disk / "sessions/-work-garden")
    assert belongings.delete(home, RECORDED) == [] and os.listdir(home) == [] and (disk / "sessions").is_dir()


def test_a_directory_that_cannot_be_read_is_reported(home):
    closed = home / "sessions/-work-garden"
    session(closed)
    closed.chmod(0)
    try:
        if os.access(closed, os.R_OK):
            pytest.skip("this user can read anything")
        assert belongings.found(RECORDED) == [home / "sessions"]
        problem, = belongings.delete(home, RECORDED)
        assert str(closed) in problem and paths.home().is_dir()
    finally:
        closed.chmod(0o700)


def test_what_is_in_the_way_is_known_before(home, tmp_path):
    session(home / "sessions/-work-garden")
    session(tmp_path / "disk/shed")
    (home / "sessions/-work-shed").symlink_to(tmp_path / "disk/shed")
    write(home / "sessions/-work-garden/mine/notes.md", home / "runtime/1.0.0-aB3xYz/chronicle", home / "runtime/1.0.0-aB3xYz/_internal/lib/library")
    write(tmp_path / "disk/database")
    (home / "chronicle.db").symlink_to(tmp_path / "disk/database")
    assert not [why for layout in (RECORDED, OLD, PROGRAM) for why in belongings.obstacles(home, layout)] and belongings.obstacles(home / "none", OLD) == []
    if os.access("/", os.W_OK):
        pytest.skip("this user can write anything")
    for layout, name in ((RECORDED, ""), (RECORDED, "sessions"), (RECORDED, "sessions/-work-garden"), (RECORDED, f"sessions/-work-garden/{ID}/files"),
                         (RECORDED, f"sessions/-work-garden/{ID}/pending/tmp/-work-garden"), (RECORDED, f"sessions/-work-shed/{ID}"),
                         (RECORDED, "../disk"), (RECORDED, "../disk/shed"), (PROGRAM, "runtime"), (PROGRAM, "runtime/1.0.0-aB3xYz/_internal/lib")):
        folder = home / name
        for mode in (0o500, 0):
            folder.chmod(mode)
            found = belongings.obstacles(home, layout)
            folder.chmod(0o700)
            assert found and all(os.path.realpath(why.split(": ")[0].split(" ", 3)[-1]).startswith(str(folder.resolve())) for why in found), (name, mode, found)
    (home / "sessions/-work-garden/mine").chmod(0o500)
    assert belongings.obstacles(home, RECORDED) == [], "nothing in there goes"
    (home / "sessions/-work-garden/mine").chmod(0o700)


@pytest.mark.skipif(sys.platform != "darwin", reason="files are locked like this on a Mac")
def test_what_the_finder_locked_is_known_before(home):
    session(home / "sessions/-work-garden")
    write(home / "runtime/1.0.0-aB3xYz/chronicle", home / "runtime/1.0.0-aB3xYz/_internal/lib/library")
    for layout, name in ((RECORDED, f"sessions/-work-garden/{ID}/summary.md"), (RECORDED, "sessions/-work-garden"),
                         (PROGRAM, "runtime/1.0.0-aB3xYz/_internal/lib/library")):
        os.chflags(home / name, stat.UF_IMMUTABLE)
        try:
            found = belongings.obstacles(home, layout)
        finally:
            os.chflags(home / name, 0)
        assert f"{home / name} is locked" in found and belongings.obstacles(home, layout) == []
