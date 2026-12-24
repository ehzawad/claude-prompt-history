"""What Chronicle remembers, and what it does when files, clocks, signals and Claude are not as usual."""
import contextlib
import errno
import fcntl
import json
import math
import os
import re
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from chronicle import cli, daemon, db, digest, facts, gate, insight, library, locks, model, paths, record, removing, settings, sources, story, summary
from chronicle.claude_cli import Outcome, Result
from tests.support import sessions
from tests.support.fake_claude import FakeClaude
from tests.support.library import age, home, rows, stored  # noqa: F401
from tests.support.sessions import call
from tests.support.shell import Shell, from_source
from tests.test_daemon import captured, is_alive, start, until  # noqa: F401
from tests.test_page_static import packed

HOUR = 3600
QUIET = 2 * library.QUIET_SECONDS
GARDEN = "-work-garden"


@pytest.fixture(autouse=True)
def fake(tmp_path, monkeypatch):
    fake = FakeClaude(tmp_path)
    monkeypatch.setenv("PATH", f"{fake.bin}:/usr/bin:/bin")
    monkeypatch.setattr(gate, "_tried", False)
    return fake


@pytest.fixture
def shell(tmp_path):
    (tmp_path / "pc").mkdir()
    shell = Shell(tmp_path / "pc")
    yield shell
    shell.shut_down()


def told(home, prompt="Which seeds do we have?", reply="Beans and peas.", hours=24, **options):
    """A session of one prompt and one reply that was last written to so long ago."""
    session = home.session(**options)
    session.main.prompt(prompt)
    session.main.reply(reply)
    age(home, hours * HOUR, session)
    return session


def renamed(home, session, name):
    """Give a session another id, everywhere Claude Code writes it."""
    for top in (home.root, home.tasks):
        for path in sorted(top.rglob("*"), reverse=True) if top.exists() else ():
            if path.is_file():
                path.write_bytes(path.read_bytes().replace(session.id.encode(), name.encode()))
            if session.id in path.name:
                path.rename(path.with_name(path.name.replace(session.id, name)))
    session.id, session.dir = name, session.dir.with_name(name)
    session.main.path = session.dir.with_suffix(".jsonl")
    return session


def states():
    return {row.id: row.summary.state for row in rows()}


def summarize(session, **options):
    return library.summarize(stored(session.id), **options)


def files(directory):
    return {path: path.read_bytes() for path in directory.rglob("*") if path.is_file()}


def asked_for(fake, text):
    """How many calls to Claude got this text."""
    return sum(text in one["prompt"] for one in fake.calls)


def kill(*pids):
    for pid in pids:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)


# --- One session is changed, the others are not ---

def test_deleting_sessions_one_by_one_takes_their_words_and_nothing_else(home):
    beds = [told(home, f"Dig bed number{place}") for place in range(5)]
    library.scan()
    while len(beds) > 1:
        gone = beds.pop(0)
        kept = [files(stored(bed.id)) for bed in beds]
        assert library.remove([gone.id]) == {}
        assert [files(stored(bed.id)) for bed in beds] == kept
        written = story.write(GARDEN).path.read_text()
        assert re.findall(r"\] Dig bed (number\d)", written) == [f"number{place}" for place in range(5 - len(beds), 5)]
        assert story.write(GARDEN).path.read_text() == written
        assert library.index(db.search, "number0") == []


def test_a_new_summary_changes_only_its_own_session(home):
    beds = [told(home, f"Dig bed number{place}") for place in range(3)]
    library.scan()
    for bed in beds:
        assert summarize(bed).state == "ok"
    kept = [files(stored(bed.id)) for bed in beds[1:]]
    for _ in range(3):
        assert summarize(beds[0], fresh=True).state == "ok"
    assert [files(stored(bed.id)) for bed in beds[1:]] == kept
    assert (stored(beds[0].id) / paths.SUMMARY_NAME).read_text().count("## What happened") == 1


@pytest.mark.parametrize("text", ["```\nnpm test\n```.", "```npm test``` passed after the fix.", "~~~", "<!-- not closed", "---"])
def test_an_unclosed_fence_from_claude_hides_nothing_after_it(home, fake, text):
    fake.answer = {"title": text, "outcome": text, "what_happened": [text], "decisions": [], "open_items": [text]}
    beds = [told(home, f"Dig bed number{place}") for place in range(3)]
    library.scan()
    for bed in beds:
        assert summarize(bed).state == "ok"
    for path in (*(stored(bed.id) / paths.SUMMARY_NAME for bed in beds), story.write(GARDEN).path):
        lines = path.read_text().splitlines()
        assert not [line for line in lines if re.match(r" *(```[^`]*$|~~~|<!--)", line)]
        assert {"## What happened", "## Still open"} <= set(lines) or "## All sessions" in lines
    kept = [files(stored(bed.id)) for bed in beds[1:]]
    library.remove([beds[0].id])
    assert [files(stored(bed.id)) for bed in beds[1:]] == kept and list(states().values()) == ["ok", "ok"]
    written = story.write(GARDEN).path.read_text()
    assert [bed.id in written for bed in beds] == [False, True, True]


def test_an_id_that_other_sessions_mention_or_share_the_start_of(home):
    one = told(home, "Dig the first bed")
    alike = renamed(home, told(home, f"{one.id[:8]} follow-up: rake it"), one.id[:8] + "-0000-4000-8000-000000000000")
    third = told(home, f"See {one.id} for the plan")
    library.scan()
    for session in (one, alike, third):
        summarize(session)
    with pytest.raises(library.Ambiguous):
        library.resolve(one.id[:8])
    kept = [files(stored(session.id)) for session in (alike, third)]
    library.remove([one.id])
    assert [files(stored(session.id)) for session in (alike, third)] == kept
    assert states() == {alike.id: "ok", third.id: "ok"} and library.resolve(one.id[:8]).id == alike.id
    assert {result.id for result in library.scan(force=True).results} <= {alike.id, third.id}


def test_sessions_stand_by_date_however_late_they_were_summarized(home):
    beds = [told(home, f"Dig bed number{place}", hours=9 - place) for place in range(3)]
    library.scan(only=beds[1].id)
    summarize(beds[1])
    library.scan()
    summarize(beds[2])
    summarize(beds[0])
    summarize(beds[0], fresh=True)
    assert [row.id for row in rows()] == [bed.id for bed in reversed(beds)]
    written = story.write(GARDEN).path.read_text().partition("## All sessions")[2]
    places = [written.index(f"[{bed.id[:8]}]") for bed in beds]
    assert places == sorted(places)


# --- What a session can look like ---

def exact_names(monkeypatch, top):
    """Make names differ by their letters' case, as on Linux, on any file system."""
    scandir = os.scandir

    def look(path="."):
        place = Path(path)
        for part in (place, *place.parents):
            if part != top and part.is_relative_to(top) and part.name not in os.listdir(part.parent):
                raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), str(path))
        return scandir(path)

    monkeypatch.setattr(os, "scandir", look)


def test_an_id_in_capital_letters_is_recorded_found_deleted_and_restored(home):
    session = sessions.small(home)
    name = renamed(home, session, session.id.upper()).id
    assert [result.status for result in library.scan().results] == ["new"]
    row = library.resolve(name[:8])
    assert library.summarize(stored(row.id)).state == "ok" and library.scan().results == []
    library.remove([row.id])
    assert rows() == [] and not list(paths.sessions_dir().glob("*/*")) and library.index(db.search, "seeds") == []
    assert library.scan(force=True).results == [] and rows() == []
    assert library.restore(name[:8]).id == row.id


def test_background_output_of_a_session_with_an_id_in_capital_letters(home, tmp_path, monkeypatch):
    session = sessions.small(home)
    session.task_output("b1", "forty beans were counted")
    renamed(home, session, session.id.upper())
    exact_names(monkeypatch, tmp_path)
    found, = sources.discover()
    assert "task-output" in {file.kind for file in found.files}


def test_an_agents_transcript_beside_the_main_one_is_no_session_of_its_own(home, fake):
    session = sessions.small(home)
    beside = session.main.path.with_name("agent-a1b2c3d4.jsonl")
    beside.write_bytes(session.main.path.read_bytes().replace(b"Which seeds do we have?", b"Only count the pots")
                       .replace(b'"isSidechain":false', b'"isSidechain":true'))
    age(home, HOUR)
    library.scan()
    assert [(row.id, row.title) for row in rows()] == [(session.id, "Which seeds do we have?")]
    assert summarize(session).state == "ok" and asked_for(fake, "Which seeds") == len(fake.calls) == 1


@pytest.mark.parametrize("stamp", [1790000000000, 1790000000, 1790000000.5, "yesterday", None, -1, 1e300, ["2026"]])
def test_strange_times_in_one_file_do_not_hold_up_the_others(home, fake, stamp):
    good = [told(home, f"Dig bed number{place}") for place in range(2)]
    odd = home.projects / GARDEN / "0d0d0d0d-0000-4000-8000-000000000000.jsonl"
    odd.write_text("".join(json.dumps({"type": kind, "timestamp": stamp, "level": "info", "msg": "started",
                                       "message": {"role": kind, "content": "Hello"}}) + "\n" for kind in ("user", "assistant")))
    age(home, HOUR)
    library.scan()
    for row in rows():
        assert library.summarize(paths.sessions_dir() / row.project / row.id).state in ("ok", "empty")
    assert {bed.id: "ok" for bed in good}.items() <= states().items()
    assert [asked_for(fake, f"number{place}") for place in range(2)] == [1, 1]
    for written in (story.write(GARDEN), insight.write(None)):
        assert written.path.exists()
    assert library.scan().results == []


@pytest.mark.parametrize("broken", [bytes(300), b'{"type":"mode","mode":"\xff\xfe"}', b"\x00{}\x00", b"[" * 100_000])
def test_broken_bytes_in_one_transcript_do_not_hold_up_the_others(home, broken):
    hurt, whole = told(home), told(home)
    with open(hurt.main.path, "ab") as file:
        file.write(broken + b"\n")
    hurt.main.prompt("What came after it?")
    age(home, HOUR)
    settings.save("summaries", True)
    library.scan(wait_for_quiet=True)
    assert {row.id: row.prompts for row in rows()} == {hurt.id: 2, whole.id: 1}
    for session in (hurt, whole):
        assert summarize(session, automatic=True).state == "ok"
    assert library.scan(wait_for_quiet=True).results == []


def test_carriage_returns_stay_as_they_were(home, capsys):
    typed, bar = "first line\rsecond line\rthird line", "10%\r55%\r100%\r\ndone\n"
    session = home.session()
    session.main.prompt(typed)
    made = session.main.reply(call("Bash", command="fetch"))[0]
    session.main.result(made, bar)
    session.main.reply("Fetched.")
    told(home)
    library.scan()
    for _ in range(2):  # writing a file again is where they were lost
        summarize(session, fresh=True)
    shown = json.dumps([nodes for _, nodes in packed((stored(session.id) / paths.DETAIL_NAME).read_text())])
    assert json.dumps(typed)[1:-1] in shown and json.dumps(bar)[1:-1] in shown
    known = model.derive(record.load(stored(session.id) / paths.RECORD_NAME))
    assert all(line in digest.build(known, facts.compute(known)).text for line in ("first line", "second line", "third line"))
    assert library.resolve(session.id).title == "first line second line third line"
    assert library.index(db.search, "third line")[0].kind == "prompt"


# --- Which projects ---

@pytest.mark.parametrize("project", ["-work-my-subagents", "-work-projects-sessions", "-work-chronicle-call-log"])
def test_a_project_named_like_something_of_our_own_is_recorded(home, project):
    session = told(home, project=project)
    library.scan()
    assert [(row.id, row.project) for row in rows()] == [(session.id, project)]


@pytest.mark.parametrize("folder, entry", [("/Users/dana/my_api", "my_api"), ("/Users/dana/my_api", "/Users/dana/my_api"),
                                          ("/work/secret notes", "secret notes"), ("/work/Cellar", "cellar")])
def test_a_project_is_left_out_by_the_name_a_person_sees(shell, folder, entry):
    shell.session(folder, "Our secret plan")
    shell.session("/work/garden", "Dig the bed")
    shell("config", "skip_projects", entry)
    assert "Not recorded: 1 session that the setting skip_projects leaves out." in shell("process").out
    for words in (("story", folder), ("insight",)):
        shell(*words)
    assert not asked_for(shell.claude, "secret plan") and "secret" not in shell("list").out and asked_for(shell.claude, "Dig the bed")


def test_an_entry_that_leaves_out_nothing_is_reported(shell):
    shell.session("/work/garden", "Dig the bed")
    said = shell("config", "skip_projects", "gardenn").out.partition("\n")[2]
    assert "gardenn" in said and "gardenn" in shell("doctor").out


def test_an_empty_name_among_the_projects_to_leave_out(shell):
    shell.chronicle.mkdir()
    (shell.chronicle / "config.json").write_text('{"skip_projects": ["", "cellar"]}')
    shell.session("/work/garden", "Dig the bed")
    shell.session("/work/cellar", "Count the wine")
    assert "Recorded 1 session" in shell("process").out
    assert [asked_for(shell.claude, text) for text in ("Dig the bed", "Count the wine")] == [1, 0]


def test_a_session_that_moved_out_of_a_project_to_leave_out(shell):
    shell("config", "skip_projects", "work-alpha")
    moved = shell.session("/work/beta", "Our secret plan for alpha")
    text = moved.main.path.read_text().replace('"cwd":"/work/beta"', '"cwd":"/work/alpha"')
    moved.main.path.write_text(text)
    moved.main.prompt("Now something for beta")
    shell.settle(moved, "/work/beta")
    assert '"cwd":"/work/alpha"' in moved.main.path.read_text() and '"cwd":"/work/beta"' in moved.main.path.read_text()
    shell("process")
    assert not asked_for(shell.claude, "secret plan")


@pytest.mark.parametrize("words", [("process", "--project", ""), ("list", "--project", ""), ("search", "beans", "--project", ""),
                                   ("story", ""), ("insight", ""), ("search", "")], ids=" ".join)
def test_an_empty_name_does_not_mean_everything(shell, words):
    shell.session("/work/garden", "Plant beans")
    shell("process", "--no-summaries")
    done = shell(*words)
    assert done.code != 0 and not shell.claude.calls and "Plant beans" not in done.out


@pytest.mark.parametrize("words", [("process", "--project", "gadren"), ("list", "--project", "gadren"), ("story", "gadren"),
                                   ("search", "beans", "--project", "gadren"), ("insight", "gadren")], ids=" ".join)
def test_a_mistyped_project_is_named_as_such(shell, words):
    shell.session("/work/garden", "Plant beans")
    shell("process", "--no-summaries")
    done = shell(*words)
    assert done.code == 2 and "gadren" in done.err and "garden" in done.err and not shell.claude.calls


# --- When there is something new ---

def test_the_end_of_a_turn_that_was_quiet_for_long(home, start, fake):
    session = home.session()
    session.main.prompt("Build the shed")
    made = session.main.reply("Building.", call("Bash", command="make shed"))[0]
    age(home, HOUR)
    settings.save("summaries", True)
    start()
    until(lambda: states() == {session.id: "ok"})
    session.main.result(made, "the roof is on")
    session.main.reply("The shed stands.")
    age(home, QUIET, session)
    until(lambda: len(fake.calls) == 2 and states() == {session.id: "ok"})
    assert "the roof is on" in fake.calls[1]["prompt"] and library.index(db.search, "shed stands")


NOTES = {
    "cost-state": lambda session: session.main.note("cost-state", totalCostUSD=0.5, totalDuration=90000, modelUsage={}),
    "last-prompt": lambda session: session.main.note("last-prompt", lastPrompt="Which seeds", leafUuid=session.main.parent),
    "mode": lambda session: session.main.note("mode", mode="plan"),
    "file-history-snapshot": lambda session: session.main.note(
        "file-history-snapshot", messageId=session.uuid(), snapshot={"trackedFileBackups": {}}, isSnapshotUpdate=False),
    "turn_duration": lambda session: session.main.linked("system", subtype="turn_duration", durationMs=61000, isMeta=False),
    "away_summary": lambda session: session.main.linked("system", subtype="away_summary", isMeta=False,
                                                        content="You asked for the seeds: there are beans and peas."),
}


@pytest.mark.parametrize("kind", NOTES)
def test_what_claude_code_notes_after_the_last_reply_buys_no_second_summary(home, fake, kind):
    session = told(home)
    library.scan()
    settings.save("summaries", True)
    assert summarize(session, automatic=True).state == "ok"
    NOTES[kind](session)
    age(home, QUIET, session)
    assert [result.status for result in library.scan().results] == ["updated"]
    assert (summarize(session, automatic=True).state, len(fake.calls), states()) == ("current", 1, {session.id: "ok"})


def test_words_that_come_while_claude_summarizes_are_in_the_next_summary(shell):
    session = shell.session("/work/garden")
    shell.claude.plan("slow", "ok")
    running = shell.start("process", stdout=subprocess.PIPE)
    until(lambda: shell.claude.calls)
    session.main.prompt("And onions?")
    session.main.reply("Onions too.")
    assert running.wait(30) == 0
    shell.settle(session)
    shell("process")
    assert [asked_for(shell.claude, text) for text in ("Which seeds", "And onions?")] == [2, 1]
    assert " yes " in shell("list").out and "Every session has its summary" in shell("process").out


# --- The daemon with many sessions ---

def test_finished_summaries_are_kept_while_a_later_call_hangs_and_after_a_hard_kill(home, start, fake):
    beds = [told(home, f"Dig bed number{place}") for place in range(4)]
    settings.save("summaries", True)
    fake.plan("ok", "ok", "hangs", "ok")
    running = start()
    until(lambda: len(fake.calls) == 3)
    assert [states()[bed.id] for bed in beds] == ["none", "none", "ok", "ok"]  # the newest come first
    told(home, "Dig one more bed")
    until(captured(5))
    kill(running.process.pid, *running.children(), fake.calls[2]["pid"])
    start()
    until(lambda: list(states().values()).count("ok") == 4)
    assert [asked_for(fake, f"number{place}") for place in range(4)] == [1, 1, 1, 1]


def test_a_session_whose_call_a_power_cut_ended_did_not_fail(home, start, fake, capsys):
    told(home)
    settings.save("summaries", True)
    fake.plan("hangs", "ok")
    running = start()
    until(lambda: fake.calls)
    kill(running.process.pid, *running.children(), fake.calls[0]["pid"])
    running.process.wait()
    running = start()
    until(lambda: "Chronicle stopped during this call" in running.said())
    assert cli.main(["process"]) == 0
    assert "could not summarize" not in capsys.readouterr().out and list(states().values()) == ["ok"]


def test_switching_summaries_off_ends_a_backlog(home, start, fake):
    for _ in range(4):
        told(home)
    settings.save("summaries", True)
    fake.plan("slow")
    start()
    until(lambda: fake.calls)
    settings.save("summaries", False)
    until(lambda: "ok" in states().values())
    time.sleep(1)
    assert len(fake.calls) == 1


def test_a_session_that_goes_on_while_it_waits_for_its_turn(home, start, fake):
    second, first = told(home, "Dig the bed"), told(home)  # the newest comes first
    settings.save("summaries", True)
    fake.plan("slow")
    start()
    until(lambda: fake.calls)
    second.main.prompt("And rake it")
    until(lambda: states()[first.id] == "ok")
    time.sleep(1)
    assert len(fake.calls) == 1
    age(home, QUIET, second)
    until(lambda: states()[second.id] == "ok")
    assert len(fake.calls) == 2 and "And rake it" in fake.calls[1]["prompt"]


def test_changed_settings_count_from_the_next_call(home, start, fake):
    told(home)
    settings.save("summaries", True)
    start()
    until(lambda: "ok" in states().values())
    settings.save("effort", "high")
    told(home, "Dig the bed")
    until(lambda: list(states().values()) == ["ok", "ok"])
    assert [one["args"][one["args"].index("--effort") + 1] for one in fake.calls] == ["medium", "high"]


def test_one_missing_login_is_met_once(home, start, fake):
    for _ in range(5):
        told(home)
    settings.save("summaries", True)
    fake.plan("signed_out")
    running = start("daemon.SCAN_SECONDS = 0.2")
    until(lambda: "summary auth" in running.said())
    size = paths.daemon_log().stat().st_size
    time.sleep(2)
    assert len(fake.calls) == 1 and paths.daemon_log().stat().st_size == size


FULL_DISK = """
import errno, os
write = library.paths.write_atomic
def write_atomic(path, data):
    if path.name == "summary.json" and os.path.exists({flag!r}):
        raise OSError(errno.ENOSPC, "No space left on device")
    write(path, data)
library.paths.write_atomic = write_atomic
library.RETRY_DELAYS = (0, 0.2, 0.2, 0.2)
daemon.SCAN_SECONDS = 0.2
"""


def test_a_summary_that_cannot_be_written_is_not_bought_again(home, start, fake, tmp_path):
    flag = tmp_path / "full"
    flag.touch()
    session = told(home)
    settings.save("summaries", True)
    running = start(FULL_DISK.format(flag=str(flag)))
    until(lambda: running.said().count("No space left on device") > 3)
    assert len(fake.calls) == 1 and states() == {session.id: "none"}
    flag.unlink()
    until(lambda: states() == {session.id: "ok"})
    assert len(fake.calls) == 1


def test_a_transcript_that_is_deleted_during_its_summary(home, start, fake):
    session = told(home)
    settings.save("summaries", True)
    fake.plan("slow")
    start()
    until(lambda: fake.calls)
    session.main.path.unlink()
    until(lambda: states() == {session.id: "ok"})
    assert summary.is_current(stored(session.id)) and len(fake.calls) == 1


def test_the_folder_the_daemon_was_started_in_is_deleted(home, start, fake, tmp_path):
    folder = tmp_path / "worktree"
    folder.mkdir()
    settings.save("summaries", True)
    running = start(f"import os; os.chdir({str(folder)!r})")
    until(lambda: "Started" in running.said())
    folder.rmdir()
    session = told(home)
    until(lambda: states() == {session.id: "ok"})
    assert Path(fake.calls[0]["cwd"]) != folder


SET_BACK = """
import os, time
now = time.time
time.time = lambda: now() + (0 if os.path.exists({flag!r}) else 6 * 3600)
"""


def test_the_clock_is_set_back_while_the_daemon_runs(home, start, tmp_path):
    flag = tmp_path / "corrected"
    told(home)
    start(SET_BACK.format(flag=str(flag)))
    until(captured(1))
    flag.touch()
    time.sleep(0.5)
    told(home)
    until(captured(2), seconds=8)


def test_a_session_written_while_the_clock_was_ahead(home, start):
    session = told(home, hours=-6)
    settings.save("summaries", True)
    start()
    until(captured(1))
    until(lambda: states() == {session.id: "ok"}, seconds=8)


def test_what_failed_while_the_clock_was_ahead_is_tried_when_it_is_right(home, start, fake):
    """Both the recording and the summary; the times that were noted then are days ahead."""
    first, second = told(home), told(home)
    library.scan()
    second.main.prompt("And peas?")
    age(home, 24 * HOUR, second)
    with db.connect() as conn:
        conn.execute("UPDATE sessions SET summary_note = 'failed', summary_retry_at = ? WHERE id = ?", (time.time() + 10 * 86400, first.id))
    library.index(db.set_aside, second.id, db.Aside("Permission denied", 1, time.time() + 10 * 86400))
    settings.save("summaries", True)
    start()
    until(lambda: states() == {first.id: "ok", second.id: "ok"} and library.index(db.asides) == {}, seconds=10)


# --- What is paid for is kept ---

def test_when_a_new_summary_cannot_be_written_the_old_one_stays(home, fake, monkeypatch):
    session = told(home)
    library.scan()
    summarize(session)
    before = files(stored(session.id))
    fake.answer = {"title": "Another title", "outcome": "Other words.", "what_happened": [], "decisions": [], "open_items": []}
    write = paths.write_atomic

    def full(path, data):
        if path.parent == stored(session.id):
            raise OSError(errno.ENOSPC, "No space left on device")
        write(path, data)

    monkeypatch.setattr(paths, "write_atomic", full)
    assert summarize(session, fresh=True).state == "failed"
    assert files(stored(session.id)) == before and states() == {session.id: "ok"}
    monkeypatch.undo()


def test_a_forced_summary_that_fails_leaves_the_session_as_it_was(shell):
    shell.session("/work/garden")
    shell("process")
    shell.claude.plan("too_long")
    assert shell("process", "--force").code == 1
    assert " yes " in shell("list").out
    calls = len(shell.claude.calls)
    done = shell("process")
    assert "Every session has its summary" in done.out and "could not summarize" not in done.out and len(shell.claude.calls) == calls
    assert "1 with an up-to-date summary" in shell("doctor").out


def test_after_a_try_by_hand_failures_count_from_the_beginning(home, fake):
    session = told(home)
    settings.save("summaries", True)
    library.scan()

    def later():
        with db.connect() as conn:
            conn.execute("UPDATE pauses SET until = until - 86400")
            conn.execute("UPDATE calls SET ended_at = ended_at - 86400, deadline = deadline - 86400")

    fake.plan("crash")
    while library.index(db.get_session, session.id).summary.retry_at < math.inf:
        summarize(session, automatic=True)
        later()
    given_up = len(fake.calls)
    fake.plan("overloaded", "ok")
    assert summarize(session, fresh=True).state == "transient"
    later()
    summarize(session, automatic=True)
    assert len(fake.calls) == given_up + 2 and states() == {session.id: "ok"}


def test_the_daemon_logs_one_line_for_a_failed_call_and_none_for_a_call_it_did_not_make(home, fake, monkeypatch):
    session = told(home)
    settings.save("summaries", True)
    library.scan()
    fake.plan("crash")
    said, waits = [], 0
    monkeypatch.setattr(daemon, "_say", said.append)
    while (again := daemon._summarize_one([])["next"]) < math.inf:
        if again:
            waits += 1
            with db.connect() as conn:
                conn.execute("UPDATE pauses SET noted = noted - ?1, until = until - ?1", (again - time.time() + 1,))
                conn.execute("UPDATE calls SET ended_at = ended_at - ?", (again - time.time() + 1,))
                conn.execute("UPDATE sessions SET summary_retry_at = 0 WHERE summary_retry_at < 9e99")
    lines = [line for line in said if "summary " in line]
    assert waits and len(fake.calls) == 1 + len(gate.RETRY_DELAYS) == len(lines), lines
    assert all(f"summary transient: {session.project}/{session.id}: " in line and "internal trouble" in line for line in lines)
    assert library.index(db.get_session, session.id).summary.given_up


def test_a_claude_that_could_not_be_started_for_a_moment_is_tried_again(home, fake, monkeypatch):
    session = told(home)
    settings.save("summaries", True)
    library.scan()
    monkeypatch.setattr(gate, "call_claude", lambda *_, **__: Result(Outcome.TRANSIENT, message="too many processes", called=False, spent=False))
    assert summarize(session, automatic=True).state == "transient"
    assert not library.index(db.get_session, session.id).summary.given_up


def test_a_locale_without_the_letters_of_a_title(shell):
    shell.claude.answer = {"title": "Сад — весной", "outcome": "Посажено.", "what_happened": ["Посев"], "decisions": [], "open_items": []}
    shell.session("/work/сад", "Посади бобы — сегодня")
    env = {"LC_ALL": "en_US.ISO8859-1", "LANG": None}
    assert shell("process", env=env).code == 0
    for words in (("process",), ("list",), ("story", "/work/сад"), ("search", "бобы")):
        done = shell(*words, env=env)
        assert done.code < 2 and not re.search("Traceback|mistake in Chronicle|codec", done.err)
        assert "сад" in done.out or words[0] in ("process", "story")
    assert asked_for(shell.claude, "Посади бобы") == 1
    summary_file, = shell.chronicle.glob("sessions/*/*/summary.md")
    assert "Сад — весной" in summary_file.read_text("utf-8")


@pytest.mark.parametrize("terminal", [False, True])
def test_when_nobody_reads_the_output_any_more(shell, terminal):
    for hours in range(8):
        shell.session("/work/garden", f"Dig bed number{hours}", hours=hours + 1)
    shell.claude.plan("ok", "ok", "slow")
    ours, theirs = os.openpty() if terminal else os.pipe()
    running = shell.start("process", stdout=theirs)
    os.close(theirs)
    seen = b""
    while not re.search(rb"Summaries: [1-7] of 8" if terminal else rb"summary ok", seen):
        part = os.read(ours, 1000)
        assert part, seen
        seen += part
    os.close(ours)
    running.wait(30)
    answered = len(shell.claude.calls)
    kept = len(list(shell.chronicle.glob("sessions/*/*/summary.json")))
    assert answered - kept <= 2  # two calls run at a time, and only those can be ended
    shell.claude.plan("ok")
    assert shell("process").code == 0
    assert len(shell.claude.calls) == 8 + answered - kept
    assert len(list(shell.chronicle.glob("sessions/*/*/summary.json"))) == 8


def large(shell, name, hours=24):
    """A session of more than 1 MB, of which Claude needs to see little."""
    session = shell.home.session(requests=False)
    session.main.prompt(f"Dig bed {name}")
    for part in range(40):
        made = session.main.reply(call("Bash", command=f"dig --part {part}"))[0]
        session.main.result(made, f"{part} stones\n" * 3000)
    session.main.reply("Dug.")
    return shell.settle(session, hours=hours)


def test_memory_does_not_grow_with_the_backlog(shell):
    peaks = []
    for count in (3, 15):
        for place in range(count):
            large(shell, f"{count}.{place}")
        running = shell.start("process", "--all", stdout=subprocess.DEVNULL)
        _, running.returncode, used = os.wait4(running.pid, 0)
        assert running.returncode == 0
        peaks.append(used.ru_maxrss)
    assert len(shell.claude.calls) == 18 and peaks[1] < 1.3 * peaks[0]


IMPATIENT = """#!{python} -I
import os, select, sys
if sys.argv[1] not in ("--version", "auth") and not select.select([0], [], [], 1)[0]:
    sys.exit("no stdin data received")
os.execv({answers!r}, [{answers!r}, *sys.argv[1:]])
"""


def test_every_call_of_a_backlog_gets_its_prompt_at_once(shell):
    for hours in range(6):
        large(shell, f"number{hours}", hours=hours + 1)
    command = shell.claude.command
    answers = command.rename(command.with_name("answers"))
    command.write_text(IMPATIENT.format(python=sys.executable, answers=str(answers)))
    command.chmod(0o755)
    done = shell("process")
    assert done.code == 0 and "Wrote 6 summaries with 6 Claude calls" in done.out


# --- Trying again, and what is said about it ---

def one_of_each(shell):
    """A session with a summary and a newer one that Claude cannot summarize."""
    shell.session("/work/garden", "Dig the bed", hours=2)
    shell("process")
    shell.claude.plan("too_long")
    shell.session("/work/garden", "Rake it", hours=1)
    assert shell("process").code == 1
    shell.claude.plan("ok")


def test_a_dry_run_tells_of_sessions_that_failed_before(shell):
    one_of_each(shell)
    skipped = "Skipped 1 session that Claude could not summarize before"
    assert skipped in shell("process").out
    assert skipped in shell("process", "--dry-run").out


def test_trying_failed_sessions_again_pays_for_no_others(shell):
    one_of_each(shell)
    advised = re.search(r"`(?:chronicle process )?(--[^`]+)` tries again", re.sub(r"\s+", " ", shell("process").out))
    before = len(shell.claude.calls)
    shell("process", *advised[1].split())
    assert asked_for(shell.claude, "Rake it") == 2
    assert len(shell.claude.calls) == before + 1


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read everything")
def test_a_failure_goes_when_its_transcript_does(shell):
    session = shell.session("/work/garden")
    session.main.path.chmod(0)
    shell("process")
    assert session.id in shell("doctor").out
    session.main.path.unlink()
    shell("process")
    assert session.id not in shell("doctor").out


# --- Files that are also somebody else's ---

def test_a_settings_file_that_is_a_link_stays_one(shell):
    shell.chronicle.mkdir()
    real = shell.root / "dotfiles.json"
    real.write_text('{"skip_projects": ["cellar"]}')
    (shell.chronicle / "config.json").symlink_to(real)
    assert shell("config", "effort", "high").code == 0
    assert (shell.chronicle / "config.json").is_symlink()
    assert json.loads(real.read_text()) == {"skip_projects": ["cellar"], "effort": "high"}


@from_source
@pytest.mark.parametrize("words", [("service", "on"), ("service", "off"), ("install-daemon",), ("uninstall-daemon",),
                                   ("config", "summaries", "on"), ("uninstall",)], ids=" ".join)
def test_no_command_replaces_settings_it_cannot_read(shell, words):
    shell.chronicle.mkdir()
    broken = '{"skip_projects": ["cellar"], "model": "opus",}'
    (shell.chronicle / "config.json").write_text(broken)
    shell.session("/work/cellar", "Count the wine")
    shell(*words)
    assert (shell.chronicle / "config.json").read_text() == broken
    assert not list(shell.chronicle.glob("sessions/*"))


@pytest.mark.parametrize("there", [True, False], ids=["to a file", "to nothing yet"])
@pytest.mark.parametrize("place", ["stories/-work-garden/story.md", "stories/insight.html"])
def test_a_page_that_is_a_link_is_written_where_it_leads(home, tmp_path, place, there):
    told(home)
    library.scan()
    vault = tmp_path / "vault"
    if there:
        vault.write_text("as it was")
    link = paths.home() / place
    link.parent.mkdir(parents=True)
    link.symlink_to(vault)
    written = story.write(GARDEN) if link.suffix == ".md" else insight.write(None)
    assert written.path and link.is_symlink() and ("The story of garden" if link.suffix == ".md" else "Prompts") in vault.read_text()


def test_a_summary_that_is_a_link_stays_one_and_deleting_names_the_file_behind_it(shell):
    session = shell.session("/work/garden")
    shell("process")
    page, = shell.chronicle.rglob("summary.md")
    vault = shell.root / "vault.md"
    page.rename(vault)
    page.symlink_to(vault)
    before = vault.read_text()
    vault.write_text(before + "\nMy own note.\n")
    session.main.prompt("And onions?")
    session.main.reply("Onions too.")
    shell.settle(session)
    shell("process")
    assert page.is_symlink() and vault.read_text().endswith("\nMy own note.\n") and before not in vault.read_text()
    said = " ".join(shell("delete", session.id, "--yes").out.split())
    assert "What you wrote" not in said and vault.read_text().endswith("\nMy own note.\n")
    assert f"Still tells of what you deleted: {vault.resolve()} Chronicle only had a link to it. Delete it yourself." in said


@pytest.mark.parametrize("formatted", [False, True], ids=["as_written", "formatted_by_the_editor"])
@pytest.mark.parametrize("name", ["story.md", "summary.md"])
def test_words_a_user_added_to_a_page_stay(shell, name, formatted):
    session = shell.session("/work/garden")
    shell("process")
    shell("story", "/work/garden")
    page, = shell.chronicle.rglob(name)
    before = page.read_text()
    page.write_text((re.sub(r"^\*(Chronicle .*)\*$", r"_\1_", before, flags=re.M) if formatted else before)
                    + "\nMy own note: buy more string.\n")
    session.main.prompt("And onions?")
    session.main.reply("Onions too.")
    shell.settle(session)
    shell("process")
    shell("story", "/work/garden")
    told, _, below = page.read_text().partition("\n*Chronicle writes everything above this line again. What you write below it stays.*\n")
    assert below == "\nMy own note: buy more string.\n" and told not in before
    said = " ".join(shell("delete", session.id, input="n\n").out.split())
    assert (f"What you wrote below the summary of {session.id[:8]} is deleted too" in said) == (name == "summary.md")


def test_the_lock_files_of_an_editor(shell):
    session = shell.session("/work/garden")
    other = shell.session("/work/garden", "Dig the bed")
    shell("process")
    shell("story", "/work/garden")
    shell("insight")
    for page in [*shell.chronicle.rglob("*.md"), *shell.chronicle.rglob("*.html"), shell.chronicle / "config.json"]:
        page.with_name(f".#{page.name}").symlink_to("someone@computer.1234:1790000000")
    calls = len(shell.claude.calls)
    for words in (("process",), ("process", "--force", "--no-summaries"), ("list",), ("search", "seeds"), ("show", session.id),
                  ("story", "/work/garden"), ("insight",), ("doctor", "--verify"), ("delete", other.id, "--yes")):
        done = shell(*words)
        assert "No such file" not in done.out + done.err and "mistake in Chronicle" not in done.err, words
    assert not any("summary of a Claude Code session" in one["prompt"] for one in shell.claude.calls[calls:])


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("encoding", ["latin-1", "mac-roman", "utf-8-sig", "utf-16", "utf-16-le", "utf-16-be", "utf-32"])
def test_a_story_that_an_editor_saved_in_another_encoding(home, fake, encoding, newline):
    """It stays when Claude cannot write a new one, and deleting a session that it names tells of it."""
    session = told(home)
    library.scan()
    summarize(session)
    path = paths.story_file(GARDEN)
    path.parent.mkdir(parents=True)
    saved = f"# Der Garten im März\n\n{session.id}\n\n{story.BY_CLAUDE}".replace("\n", newline).encode(encoding)
    path.write_bytes(saved)
    fake.plan("overloaded")
    assert story.write(GARDEN).path == path and path.read_bytes() == saved
    assert [str(path) in line for line in removing._still_told([library.resolve(session.id)], {})] == [True]
    told(home, "Mow the lawn")
    library.scan()
    library.remove([session.id])
    assert story.write(GARDEN).path == path and session.id not in path.read_text()


def test_deleting_names_every_page_that_still_tells_of_it(shell):
    session = shell.home.session()
    session.main.prompt("Prepare the acme merger")
    made = session.main.reply(call("Write", file_path="/work/garden/acme-merger.md", content="secret\n"))[0]
    session.main.result(made, "File created successfully", structured={
        "type": "create", "filePath": "/work/garden/acme-merger.md", "content": "secret\n", "structuredPatch": [], "originalFile": None})
    session.main.reply("Prepared.")
    shell.settle(session)
    shell.session("/work/garden")
    shell("process", "--no-summaries")
    shell("story", "/work/garden")
    shell("insight")
    telling = [path for path in (shell.chronicle / "stories").rglob("*.*") if "merger" in re.sub("<wbr>", "", path.read_text())]
    assert len(telling) == 2
    said = re.sub(r"\s+", "", shell("delete", session.id, "--yes").out)
    assert [path.name for path in telling if str(path) not in said] == []


# --- Locks ---

def test_a_dry_run_waits_for_nobody(shell):
    shell.session("/work/garden")
    shell("process", "--no-summaries")
    with open(shell.chronicle / "chronicle.lock", "rb+") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        begun = time.monotonic()
        done = shell("process", "--dry-run")
        assert done.code == 0 and "up to 1 summary" in done.out and time.monotonic() - begun < 5


@pytest.mark.parametrize("number", [errno.ENOLCK, errno.ENOSYS, errno.ENOTSUP])
def test_without_locks_nothing_is_done(home, fake, monkeypatch, capsys, number):
    told(home)

    def flock(*_):
        raise OSError(number, os.strerror(number))

    monkeypatch.setattr(fcntl, "flock", flock)
    assert cli.main(["process"]) == 1 and os.strerror(number) in capsys.readouterr().err
    assert daemon.run() == 1 and os.strerror(number) in capsys.readouterr().err
    assert not fake.calls


@pytest.fixture
def network_home(monkeypatch):
    """flock(2) on NFS: an exclusive lock needs a file that is open for writing."""
    flock = fcntl.flock

    def strict(file, mode):
        reads_only = fcntl.fcntl(file, fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDONLY
        if mode & fcntl.LOCK_EX and reads_only and stat.S_ISREG(os.fstat(file).st_mode):
            raise OSError(errno.EBADF, os.strerror(errno.EBADF))
        flock(file, mode)

    monkeypatch.setattr(fcntl, "flock", strict)


def test_a_dead_daemon_does_not_seem_to_run_on_a_network_drive(home, network_home):
    bystander = subprocess.Popen(["/bin/sleep", "60"])
    try:
        paths.make_dir(paths.home())
        paths.daemon_pid().write_text(f"{bystander.pid}\n")
        assert locks.running_daemon() is None
        told(home)
        assert [result.status for result in library.scan().results] == ["new"]
        lock = locks.DaemonLock.acquire()
        assert lock and locks.running_daemon() == os.getpid()
        lock.release()
        assert locks.running_daemon() is None and bystander.poll() is None
    finally:
        bystander.kill()
        bystander.wait()


# --- The background service beside a command ---

def background(shell):
    """The background service with automatic summaries, and its process."""
    shell("config", "summaries", "on")
    done = shell("service", "on")
    assert done.code == 0, done
    return json.loads((shell.manager / "job.json").read_text())["pid"]


@from_source
@pytest.mark.parametrize("signals", [[signal.SIGHUP], [signal.SIGTERM], [signal.SIGINT], [signal.SIGINT, signal.SIGINT]],
                         ids=["terminal closed", "kill", "ctrl-c", "ctrl-c twice"])
def test_ending_a_command_leaves_the_service_running(shell, signals):
    service = background(shell)
    until(lambda: "Started" in (shell.chronicle / "daemon.log").read_text())
    shell.claude.plan("hangs")
    shell.session("/work/garden")
    running = shell.start("process", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    until(lambda: shell.claude.calls)
    for number in signals:
        running.send_signal(number)
        time.sleep(0.05)
    assert running.wait(30) != 0
    until(lambda: not is_alive(shell.claude.calls[0]["pid"]))
    assert is_alive(service) and f"on (process {service})" in shell("service").out


@from_source
def test_a_command_leaves_the_calls_of_the_service_alone(shell, monkeypatch):
    monkeypatch.setenv("CHRONICLE_HOME", str(shell.chronicle))
    for hours in range(3):
        shell.session("/work/garden", f"Dig bed number{hours}", hours=hours + 1)
    shell.claude.plan("slow")
    service = background(shell)
    until(lambda: shell.claude.calls)
    first = shell.claude.calls[0]["prompt"]
    shell("process")
    until(lambda: list(states().values()) == ["ok"] * 3)
    assert is_alive(service) and [one["prompt"] for one in shell.claude.calls].count(first) == 1
    assert len(shell.claude.calls) == 3


def test_a_summary_that_another_process_writes_is_no_failure(shell):
    shell.session("/work/garden")
    shell.claude.plan("slow")
    other = shell.start("process", stdout=subprocess.DEVNULL)
    until(lambda: shell.claude.calls)
    done = shell("process")
    assert other.wait(30) == 0 and len(shell.claude.calls) == 1
    assert done.code == 0 and "could not be written" not in done.out


def test_a_session_that_is_deleted_while_two_commands_summarize_it_is_sent_once(shell):
    """The answer that the second one waits for goes with the session."""
    session = shell.session("/work/garden")
    shell.claude.plan("waits")
    both = [shell.start("process", stdout=subprocess.PIPE)]
    until(lambda: shell.claude.calls)
    both.append(shell.start("process", stdout=subprocess.PIPE))
    time.sleep(2)  # until it waits
    assert shell("delete", session.id, "--yes").code == 0
    (shell.claude.state / "go").touch()
    said = [one.communicate(timeout=30)[0] for one in both]
    assert len(shell.claude.calls) == 1 and [one.returncode for one in both] == [0, 0], said


def test_a_call_that_another_process_did_not_finish_is_made_again(shell):
    shell.session("/work/garden")
    shell.claude.plan("hangs", "ok")
    other = shell.start("process", stdout=subprocess.DEVNULL)
    until(lambda: shell.claude.calls)
    beside = shell.start("process", stdout=subprocess.DEVNULL)
    with pytest.raises(subprocess.TimeoutExpired):
        beside.wait(3)
    assert len(shell.claude.calls) == 1, "the second waits for the answer of the first"
    kill(other.pid, shell.claude.calls[0]["pid"])
    other.wait()
    assert beside.wait(30) == 0 and len(shell.claude.calls) == 2 and " yes " in shell("list").out


@from_source
def test_starting_a_daemon_that_runs_already(shell):
    first = shell("daemon", "--bg")
    second = shell("daemon", "--bg")
    pid = json.loads((shell.manager / "job.json").read_text())["pid"]
    assert (first.code, second.code) == (0, 0) and f"process {pid}" in re.sub(r"\s+", " ", second.out) and is_alive(pid)
    assert "Automatic summaries are off" in re.sub(r"\s+", " ", second.out)
    shell.session("/work/garden")
    assert f"on (process {pid})" in shell("daemon", "--status").out


@from_source
def test_a_daemon_that_no_manager_can_start(shell):
    (shell.manager / "no-manager").touch()
    done = shell("daemon", "--bg")
    assert done.code == 1 and "chronicle process" in re.sub(r"\s+", " ", done.err)
