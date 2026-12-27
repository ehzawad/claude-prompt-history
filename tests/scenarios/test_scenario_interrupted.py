"""Whatever cuts Chronicle short, what it had is still there, and the same command goes on afterwards."""
import contextlib
import os
import re
import signal
import subprocess
from pathlib import Path

import pytest

from chronicle import record
from tests.scenarios.checks import facts, is_whole, row, rows, said
from tests.scenarios.person import Person
from tests.support.sessions import image, png

MANY = 60
LONG = "The beds are ready. " * 50_000  # takes a moment to write


# --- Ctrl-C ---

def test_ctrl_c_during_capture_then_again(person):
    sessions = [person.works(f"Plant row {number}", hours=100 + number) for number in range(MANY)]
    done = person.terminal("process", interrupt=lambda out: re.search(r"Recording: [1-9]", out))
    assert done.code == 130 and "Traceback" not in done.out
    assert "Stopped before everything was recorded. The same command goes on where it stopped." in said(done)
    stored = [session for session in sessions if person.is_stored(session)]
    assert 0 < len(stored) < MANY and person.claude.calls == []
    for session in stored:
        is_whole(person, session)

    again = person("process", "--no-summaries")
    assert again.code == 0 and f"Recorded {MANY - len(stored)} sessions: {MANY - len(stored)} new." in again.out
    for session in sessions[::7]:
        is_whole(person, session)
    assert [one["n"] for one in rows(person, "SELECT count(*) AS n FROM sessions")] == [MANY]


def test_ctrl_c_during_summaries_then_again(person):
    sessions = [person.works(f"Plant row {number}", hours=100 + number) for number in range(5)]
    person.claude.plan("ok", "ok", "hangs")
    done = person.terminal("process", interrupt=lambda out: "Summaries: 2 of 5 done" in out and len(person.claude.calls) == 3)
    assert done.code == 130 and "Traceback" not in done.out
    assert "Not begun or not finished: 3 summaries. The same command goes on from there." in said(done)
    assert not any(map(is_alive, (call["pid"] for call in person.claude.calls)))
    assert len(person.summaries()) == 2

    person.claude.plan("ok")
    before = len(person.claude.calls)
    again = person("process")
    assert again.code == 0 and "Wrote 3 summaries with 3 Claude calls." in again.out
    assert len(person.claude.calls) == before + 3 and len(person.summaries()) == 5
    for session in sessions:
        is_whole(person, session)


# --- kill -9 ---

def test_kill_9_during_every_write_of_a_capture(person):
    """One session is recorded and goes on, another one is new. The third time nobody interrupts."""
    old, new = person.works("Plant beans"), person.works("Mow the lawn", hours=48)
    person("process", "--no-summaries")
    begun = list(facts(person, old))
    asked = 1
    for name in ("files/", "record.jsonl.gz", "detail.html", "summary.md", "chronicle.db"):
        for _ in range(40):
            asked += 1
            person.goes_on(old, [image(png(asked))])
            if killed_while_writing(person, name, person.stored(old), "process", "--no-summaries"):
                break
        else:
            raise AssertionError(f"never caught it writing {name}")
        assert record.verify(person.stored(old)) == [], name
        assert person.page(old).endswith("</html>\n") and "Plant beans" in person.page(old), name
        assert "Plant beans" in person("list").out, name
        done = person("process", "--no-summaries")
        assert (done.code, done.err) == (0, ""), name
        is_whole(person, old)
        assert row(person, old)["prompts"] == asked, name
    is_whole(person, new)
    assert list(facts(person, old)) == begun


@pytest.mark.parametrize("name", ["summary.json", "summary.md"])
def test_kill_9_while_a_summary_is_written(person, name):
    session = person.works("Plant beans")
    person.claude_summarizes(LONG)
    for turn in range(40):
        person("process", "--no-summaries")
        if killed_while_writing(person, name, person.stored(session), "process"):
            break
        person.goes_on(session, f"And bed {turn}")
    else:
        raise AssertionError(f"never caught it writing {name}")
    calls = len(person.claude.calls)
    done = person("process")
    assert (done.code, done.err) == (0, "") and " yes " in person("list").out
    assert len(person.claude.calls) == calls  # the answer was already paid for
    assert "The beds are ready." in (person.stored(session) / "summary.md").read_text()


def test_kill_9_during_a_claude_call(person):
    session = person.works("Plant beans")
    person.claude.plan("hangs", "ok")
    process = person.start("process", stdout=subprocess.PIPE)
    person.wait_for(lambda: person.claude.calls)
    os.kill(process.pid, signal.SIGKILL)
    process.communicate()
    os.kill(person.claude.calls[0]["pid"], signal.SIGKILL)  # what the user's computer would do sooner or later
    assert " no " in person("list").out
    done = person("process")
    assert done.code == 0 and "Wrote 1 summary with 1 Claude call." in done.out
    is_whole(person, session)
    assert [one["outcome"] for one in rows(person, "SELECT outcome FROM calls ORDER BY id")] == ["lost", "ok"]


@pytest.mark.parametrize("words, place", [
    (("story", "garden"), "stories/-work-garden/story.md"), (("insight",), "stories/insight.html"), (("config", "model", "opus"), "config.json")])
def test_kill_9_while_another_file_is_written(person, words, place):
    session, file = person.works("Plant beans"), person.chronicle / place
    person("process")
    person.claude_tells(LONG, session.id) if words[0] == "story" else person.claude_observes(LONG)
    assert person(*words).code == 0
    whole = file.read_bytes()
    for _ in range(40):
        if killed_while_writing(person, file.name, file.parent, *words):
            break
    else:
        raise AssertionError(f"never caught it writing {file.name}")
    assert len(file.read_bytes()) == len(whole)
    done = person(*words)
    assert (done.code, done.err) == (0, "") and len(file.read_bytes()) == len(whole)


def test_what_a_killed_command_had_begun_to_write_does_not_stay(person):
    """It holds words of the session, and `chronicle delete` does not know of it."""
    session = person.works("Plant beans")
    person("process", "--no-summaries")
    person.claude_summarizes(LONG)
    assert any(killed_while_writing(person, "summary.json", person.stored(session), "process", "--force") for _ in range(40))
    assert person("process").code == 0
    person.claude_tells(LONG, session.id)
    (person.chronicle / "stories/-work-garden").mkdir(parents=True)
    assert any(killed_while_writing(person, "story.md", person.chronicle / "stories/-work-garden", "story", "garden") for _ in range(40))
    assert person("story", "garden").code == 0
    assert person("process", "--force", "--no-summaries").code == 0
    assert [str(path.relative_to(person.chronicle)) for path in person.chronicle.rglob(".*.tmp")] == []


def test_kill_9_while_deleting(person):
    sessions = [person.works(f"Plant row {number}", hours=100 + number) for number in range(30)]
    person("process", "--no-summaries")
    gone = [session.id for session in sessions[:25]]
    process = person.start("delete", *gone, "--yes", stdout=subprocess.DEVNULL)
    while len(list(person.chronicle.glob("deleted/[0-9a-f]*"))) < 5 and process.poll() is None:
        pass
    os.kill(process.pid, signal.SIGKILL)
    process.wait()
    marked = {path.name for path in person.chronicle.glob("deleted/[0-9a-f]*")}
    assert 5 <= len(marked) < 25
    assert person("process", "--no-summaries").code == 0
    left = {path.name for path in person.chronicle.glob("sessions/*/*")}
    assert left == {session.id for session in sessions} - marked
    assert {one["id"] for one in rows(person, "SELECT id FROM sessions")} == left
    assert person("delete", *(name for name in gone if name not in marked), "--yes").code == 0
    assert len(list(person.chronicle.glob("sessions/*/*"))) == 5


def killed_while_writing(person: Person, name: str, directory: Path, *words: str) -> bool:
    """Run a command and kill it as soon as it has begun to write a file of this name into the directory.

    `files/` stands for any file there, chronicle.db for the row that is written after the page. False when it was too fast.
    """
    database = person.chronicle / "chronicle.db-wal"
    if name == "files/":
        name, directory = "", directory / name
    before = (directory / "detail.html").stat().st_ino if name == "chronicle.db" else 0

    def writes() -> bool:
        with contextlib.suppress(FileNotFoundError):
            if before:
                return (directory / "detail.html").stat().st_ino != before and database.stat().st_size > 0
            return any(entry.name.startswith(f".{name}") for entry in os.scandir(directory))
        return False

    process = person.start(*words, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    while process.poll() is None:
        if writes():
            os.kill(process.pid, signal.SIGKILL)
            process.wait()
            return bool(before) or writes()
    return False


def is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True
