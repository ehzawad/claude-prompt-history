"""library: killed, or out of disk space, at every step of a capture, an index and a removal; several processes at once.

Every process here is a real one. A helper process forks a child for each step, because pytest has threads.
"""
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

import pytest

from chronicle import db, library, page, paths, record, sources
from tests.support import sessions
from tests.support.library import age, home, rows, stored  # noqa: F401
from tests.support.sessions import Home, image, png

REPO = Path(__file__).parents[1]


def python(code, *args, **options):
    """Run code of this module in a new process."""
    command = [sys.executable, "-c", f"import sys; from tests.test_library_crash import *; {code}", *map(str, args)]
    return subprocess.Popen(command, cwd=REPO, env=os.environ | {"PYTHONPATH": str(REPO)}, text=True, **options)


def output(process):
    text, _ = process.communicate(timeout=100)
    assert process.returncode == 0
    return text


# --- Every step ---

class Steps:
    """Counts what changes a file or the database, and runs `act` instead of the chosen one."""

    def __init__(self, act_at=None, act=None):
        self.act_at, self.act, self.names = act_at, act, []
        for name in ("replace", "unlink", "rmdir", "mkdir", "fsync", "utime"):
            setattr(os, name, self.wrap(name, getattr(os, name)))
        for name in ("save_session", "seen_unchanged", "set_aside", "forget_session", "set_meta"):
            setattr(db, name, self.wrap(name, getattr(db, name)))
        execute = db._Connection.execute

        def commit(conn, sql, *rest):
            if sql in ("COMMIT", "PRAGMA wal_checkpoint(TRUNCATE)"):
                self.step(sql.split("(")[0])
            return execute(conn, sql, *rest)
        db._Connection.execute = commit

    def step(self, name):
        self.names.append(name)
        if len(self.names) - 1 == self.act_at:
            self.act()

    def wrap(self, name, real):
        def call(*args, **options):
            self.step(name)
            return real(*args, **options)
        return call


def arrange(directory):
    """A stored session with more to capture (rows, an image, saved output) and one that was never captured."""
    directory.mkdir()
    os.environ["CHRONICLE_HOME"] = str(directory / "chronicle")
    os.environ["CLAUDE_CONFIG_DIR"] = str(directory / "claude")
    os.environ["CLAUDE_CODE_TMPDIR"] = str(directory / "tmp")
    home = Home(directory)
    home.tasks = directory / "tmp" / f"claude-{os.getuid()}"
    first = sessions.small(home)
    output = first.task_output("b1", "background words")
    age(home, 7200)
    library.scan()
    first.main.prompt("An unmistakable heirloom")
    library.scan(wait_for_quiet=True)  # saves the output only
    output.unlink()
    first.main.prompt([image(), image(png(5))])
    age(home, 7200, first)
    second = sessions.small(home)
    age(home, 3600, second)
    return first.id, second.id


def is_whole(session_id):
    """The record, the page, the summary page and the index row of a session belong together."""
    directory = stored(session_id)
    row = library.index(db.get_session, session_id)
    assert record.verify(directory) == []
    assert row.record_sha256 == record.sha256(directory)
    assert page.is_current(directory / paths.DETAIL_NAME, row.record_sha256)
    assert (directory / paths.SUMMARY_NAME).is_file()
    assert not [path for path in directory.rglob("*") if path.name.startswith(".") or path.is_file() and sources.STASH_NAME in path.parts]


def texts(session_id):
    return Counter(repr(event.row) for event in record.load(stored(session_id) / paths.RECORD_NAME).events)


def check_captured(ids):
    for result in library.scan().results:
        assert result.status != "failed", result
    for session_id in ids:
        is_whole(session_id)
    assert repr("background words") in texts(ids[0]) and max(texts(ids[0]).values()) == 1
    assert library.index(db.search, "heirloom")[0].session_id == ids[0]
    assert library.scan().results == [] and library.index(db.asides) == {}


def check_removed(ids):
    library.scan()
    assert library.removed() == [ids[0]] and not list(paths.sessions_dir().glob(f"*/{ids[0]}"))
    assert [row.id for row in rows()] == [ids[1]] and library.index(db.search, "heirloom") == []
    is_whole(ids[1])


def full(*_):
    raise OSError(28, "No space left on device")


def killed():
    os.kill(os.getpid(), signal.SIGKILL)


def check_vanished(ids):
    """Claude Code deletes the transcripts before Chronicle runs again. The record may have what page and index lack."""
    for root in (paths.claude_root() / "projects", paths.task_output_root()):
        for path in root.rglob(f"*{ids[0]}*"):
            path.unlink() if path.is_file() else shutil.rmtree(path)
    library.scan()
    is_whole(ids[0])
    kept = any("heirloom" in text for text in texts(ids[0]))
    assert kept == bool(library.index(db.search, "heirloom")) == ("heirloom" in (stored(ids[0]) / paths.DETAIL_NAME).read_text())
    assert repr("background words") in texts(ids[0])
    assert library.scan(force=True).results == [] and library.index(db.asides) == {}


WORK = {"capture": (lambda ids: library.scan(), check_captured), "vanished": (lambda ids: library.scan(), check_vanished), "wait": (lambda ids: library.scan(wait_for_quiet=True), check_captured),
        "remove": (lambda ids: library.remove(ids[:1]), check_removed)}


def in_child(work):
    """Run work() in a fork. Returns how it ended and what it returned."""
    reader, writer = os.pipe()
    pid = os.fork()
    if pid == 0:
        try:
            os.write(writer, json.dumps(work()).encode())
        except BaseException:
            import traceback
            traceback.print_exc()
            os._exit(1)
        os._exit(0)
    os.close(writer)
    with os.fdopen(reader) as pipe:
        said = pipe.read()
    return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), json.loads(said) if said else None


def every_step(what, act, base, part, parts):
    """Do `what` once for each of its steps, let `act` strike there, then do it again and check."""
    base = Path(base)
    work, check = WORK[what]

    def go(at=None):
        ids = arrange(base / f"{part}-{at}")
        steps = Steps(at, act)
        try:
            work(ids)
        except (OSError, sqlite3.OperationalError):
            assert act is full
        return steps.names

    code, names = in_child(go)
    assert code == 0 and "COMMIT" in names and "fsync" in names
    for at in range(int(part), len(names), int(parts)):
        code, _ = in_child(lambda: go(at))
        assert code == (-signal.SIGKILL if act is killed else 0), (at, names[at], code)

        def after():
            os.environ["CHRONICLE_HOME"] = str(base / f"{part}-{at}" / "chronicle")
            os.environ["CLAUDE_CONFIG_DIR"] = str(base / f"{part}-{at}" / "claude")
            os.environ["CLAUDE_CODE_TMPDIR"] = str(base / f"{part}-{at}" / "tmp")
            ids = [path.stem for path in sorted((base / f"{part}-{at}" / "claude").rglob("*.jsonl"), key=lambda p: p.stat().st_mtime)]
            if what == "remove" and not paths.deleted_marker(ids[0]).exists():
                assert at <= names.index("replace")  # nothing was deleted without a marker
                library.remove(ids[:1])
            check(ids)
        code, _ = in_child(after)
        assert code == 0, (at, names[at])
    print(len(names))


@pytest.mark.parametrize("act", ["killed", "full"])
@pytest.mark.parametrize("what", list(WORK))
def test_at_every_step(tmp_path, what, act):
    parts = 4
    runs = [python(f"every_step({what!r}, {act}, sys.argv[1], sys.argv[2], sys.argv[3])", tmp_path, part, parts,
                   stdout=subprocess.PIPE) for part in range(parts)]
    counts = {output(run).strip() for run in runs}
    assert len(counts) == 1 and int(counts.pop()) > 15


# --- Several processes ---

def scan_when_told(waiting):
    sys.stdin.readline()
    scan = library.scan(wait_for_quiet=waiting == "waiting")
    print(json.dumps([[result.id, result.status] for result in scan.results]))


@pytest.mark.parametrize("waiting", [("command", "command"), ("waiting", "command"), ("waiting", "waiting", "command", "command")])
def test_scans_at_the_same_time_share_the_work(home, waiting):
    ids = {sessions.small(home).id for _ in range(12)}
    age(home, 7200)
    runs = [python("scan_when_told(sys.argv[1])", kind, stdin=subprocess.PIPE, stdout=subprocess.PIPE) for kind in waiting]
    time.sleep(0.5)
    for run in runs:
        run.stdin.write("go\n")
        run.stdin.flush()
    done = [tuple(result) for run in runs for result in json.loads(output(run))]
    assert sorted(done) == sorted((session_id, "new") for session_id in ids)
    for session_id in ids:
        is_whole(session_id)
        assert record.load(stored(session_id) / paths.RECORD_NAME).header["capture"] == 1


def test_a_removal_during_scans_wins(home):
    made = [sessions.small(home) for _ in range(8)]
    age(home, 7200)
    library.scan()
    for session in made:
        session.main.prompt("And onions?")
    runs = [python("library.scan(force=True); library.scan(force=True)") for _ in range(2)]
    gone = [session.id for session in made[::2]]
    time.sleep(0.2)
    assert library.remove(gone) == {}
    for run in runs:
        output(run)
    assert {row.id for row in rows()} == {session.id for session in made[1::2]}
    assert {path.name for path in paths.sessions_dir().glob("*/*")} == {session.id for session in made[1::2]}


def test_several_processes_fill_a_lost_index_together(home):
    ids = {sessions.small(home).id for _ in range(6)}
    library.scan()
    paths.database().unlink()
    runs = [python("print(len(rows()))", stdout=subprocess.PIPE) for _ in range(4)]
    assert [output(run).strip() for run in runs] == ["6"] * 4
    assert {row.id for row in rows()} == ids
