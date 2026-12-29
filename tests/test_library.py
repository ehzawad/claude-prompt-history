"""library: what a scan captures and when, and what the index then knows."""
import math
import os
import shutil
import time

import pytest

from chronicle import __version__, db, deletions, library, model, page, paths, process, record, redact, settings, sources
from tests.support import sessions
from tests.support.library import age, home, rows, set_clock, stored  # noqa: F401
from tests.support.sessions import call

HOUR = 3600


def statuses(scan):
    return [result.status for result in scan.results]


def no_capture(monkeypatch):
    def refuse(*_):
        raise AssertionError("nothing had to be captured")
    monkeypatch.setattr(library.pipeline, "capture_session", refuse)


# --- A plain scan ---

def test_a_session_is_captured_and_indexed(home):
    session = home.session()
    session.main.prompt("Plant three rows of beans")
    made = session.main.reply("Looking.", call("Bash", command="dig --deep"))[0]
    session.main.result(made, "Exit code 1: frozen ground", error=True)
    session.main.reply("The ground is frozen.")
    told = []
    scan = library.scan(on_result=told.append)
    assert (scan.found, statuses(scan), scan.stopped) == (1, ["new"], False) and told == scan.results
    row = library.index(db.get_session, session.id)
    assert (row.id, row.project, row.cwd, row.title) == (session.id, "-work-garden", "/work/garden", "Plant three rows of beans")
    assert (row.prompts, row.replies, row.tool_calls, row.errors, row.open) == (1, 1, 1, 1, False)
    assert row.started_at < row.ended_at and row.facts["tools"] == [{"tool": "Bash", "calls": 1, "failed": 1}]
    directory = stored(session.id)
    assert row.record_sha256 in (directory / paths.DETAIL_NAME).read_text()
    assert "no summary yet" in (directory / paths.SUMMARY_NAME).read_text()
    assert f'<a href="{paths.SUMMARY_NAME}">' in (directory / paths.DETAIL_NAME).read_text()
    found = {text: library.index(db.search, text)[0] for text in ("three rows", "ground is frozen", "--deep", "Exit code 1")}
    assert [hit.kind for hit in found.values()] == ["prompt", "reply", "command", "error"]
    detail = (directory / paths.DETAIL_NAME).read_text()
    assert f'id="{found["three rows"].ref}"' in detail and f'id="{found["ground is frozen"].ref}"' in detail


def test_every_kind_of_text_is_found_once(home):
    sessions.everything(home)
    library.scan()

    def hits(text):
        return [(hit.kind, hit.in_session) for hit in library.index(db.search, text)][:1]

    assert hits("Garden work") == [("title", 1)]
    assert hits("Use the short rows please") == [("prompt", 1)]
    assert hits('"/model claude-test-1"') == [("prompt", 1)]
    assert hits("The shed is locked.") == [("reply", 1)]  # said by an agent
    assert hits("Paint the fence red") == [("prompt", 1)]  # rewound
    assert hits("Paint the fence green") == [("prompt", 1)]  # copied into a fork


def test_a_second_scan_opens_nothing(home, monkeypatch):
    sessions.small(home)
    library.scan()
    no_capture(monkeypatch)
    monkeypatch.setattr(sources, "open_file", None)
    scan = library.scan()
    assert (scan.found, scan.results) == (1, [])
    assert library.scan(wait_for_quiet=True).results == []


def test_new_times_without_new_content_are_looked_into_once(home, monkeypatch):
    sessions.small(home)
    library.scan()
    age(home, HOUR)
    assert library.scan().results == []
    no_capture(monkeypatch)
    assert library.scan().results == []


def test_a_grown_session_is_captured_again(home):
    session = sessions.small(home)
    library.scan()
    session.main.prompt("And onions?")
    assert statuses(library.scan()) == ["updated"]
    assert library.index(db.get_session, session.id).prompts == 2
    assert library.index(db.search, "onions")


def test_only_one_session(home):
    one, two = sessions.small(home), sessions.small(home)
    assert [result.id for result in library.scan(only=one.id).results] == [one.id]
    assert [result.id for result in library.scan().results] == [two.id]


def test_only_one_project(home):
    bed, shed = sessions.small(home), sessions.small(home, project="-work-shed")
    assert [result.id for result in library.scan(within="-work-shed").results] == [shed.id]
    assert [result.id for result in library.scan().results] == [bed.id]


def test_a_session_belongs_to_the_project_that_it_was_first_stored_in(home):
    """Also when Claude Code has it in another one by now."""
    session = sessions.small(home)
    library.scan()
    elsewhere = home.projects / "-work-shed"
    elsewhere.mkdir()
    for path in list(home.projects.glob(f"-work-garden/{session.id}*")):
        path.rename(elsewhere / path.name)
    assert library.scan(within="-work-shed").results == [] and library.scan(within="-work-garden").found == 1
    with open(elsewhere / f"{session.id}.jsonl", "a") as transcript:
        transcript.write('{"type":"mode","mode":"plan"}\n')
    assert library.scan(within="-work-shed").results == []
    assert [(result.id, result.project) for result in library.scan(within="-work-garden").results] == [(session.id, "-work-garden")]


@pytest.mark.parametrize("lost", ["row", "directory"])
def test_the_first_project_is_known_from_the_record_or_from_the_index(home, lost):
    """A capture was cut off before the index knew of it, or the directory was deleted. Claude Code moved the transcript since."""
    session = sessions.small(home)
    library.scan()
    if lost == "row":
        library.index(db.forget_session, session.id)
    else:
        shutil.rmtree(stored(session.id))
    (home.projects / "-work-garden").rename(home.projects / "-work-shed")
    assert library.scan(within="-work-shed").results == []
    assert [(result.id, result.project) for result in library.scan(within="-work-garden").results] == [(session.id, "-work-garden")]
    assert library.index(db.get_session, session.id).project == "-work-garden" and stored(session.id).parent.name == "garden"


def test_a_session_that_moves_while_the_scan_begins_is_still_the_one_that_was_asked_for(home, monkeypatch):
    session, refresh = sessions.small(home), sources.refresh

    def moved(found):
        if not (home.projects / "-work-shed").exists():
            (home.projects / "-work-garden").rename(home.projects / "-work-shed")
        return refresh(found)
    monkeypatch.setattr(sources, "refresh", moved)
    assert [(result.id, result.project) for result in library.scan(within="-work-garden").results] == [(session.id, "-work-garden")]


@pytest.mark.parametrize("before", ["nothing", "left out", "went on and left out", "deleted by Claude Code"])
@pytest.mark.parametrize("to", ["aaa", "-zzz"])
def test_a_directory_that_was_moved_by_hand_is_known_where_it_is(home, to, before):
    """As when the folder of a project was renamed below `sessions/` too. Of the session itself nothing has changed, nor its project."""
    session = sessions.small(home)
    library.scan()
    if "left out" in before:
        settings.save("skip_projects", ["garden"])
    if "went on" in before:
        session.main.prompt("And the leeks?")
        library.scan()
    if "deleted" in before:
        session.main.path.unlink()
    (paths.sessions_dir() / to).mkdir()
    stored(session.id).rename(paths.sessions_dir() / to / session.id)
    for _ in range(2):
        assert process.look(process.discover(), settings.load()) == ([], 0, "went on" in before)
        scan = library.scan()
        assert (scan.results, scan.left_out) == ([], "went on" in before) and library.resolve(session.id).project == "-work-garden"
        assert library.place(session.id, "-work-garden") == paths.sessions_dir() / to / session.id


@pytest.mark.parametrize("gone", [False, True])
def test_an_empty_directory_does_not_hide_a_session(home, gone):
    """As one that was left when directories were moved by hand. The session is used where its record is, also to make its page again."""
    session = sessions.small(home)
    library.scan()
    directory = stored(session.id)
    (paths.sessions_dir() / "-aaa" / session.id).mkdir(parents=True)
    if gone:
        session.main.path.unlink()
    assert library.scan().results == [] and library.place(session.id, "-work-garden") == directory
    (directory / paths.DETAIL_NAME).unlink()
    assert statuses(library.scan()) == ["page made"] and (directory / paths.DETAIL_NAME).exists() and library.scan().results == []


@pytest.mark.parametrize("part", ["only", "within"])
def test_a_scan_of_a_part_leaves_the_others_running_work_to_the_next_one(home, part):
    """An agent that ran when Claude Code deleted its session is shown as interrupted after a while."""
    bed, shed = sessions.small(home), sessions.small(home, project="-work-shed")
    library.scan()
    for session in (bed, shed):
        library.index(db.seen_unchanged, session.id, library.index(db.states)[session.id].fingerprint, 5.0)
    shutil.rmtree(home.projects)
    home.projects.mkdir()
    library.scan(**{part: {"only": shed.id, "within": "-work-shed"}[part]})
    assert {session: state.look_at for session, state in library.index(db.states).items()} == {bed.id: 5.0, shed.id: 0}


@pytest.mark.parametrize("part", ["only", "within"])
def test_a_deletion_that_was_cut_short_is_finished_whatever_a_scan_is_for(home, part):
    session, other = sessions.small(home), sessions.small(home, project="-work-shed")
    library.scan()
    deletions.mark(session.id)
    library.scan(**{part: {"only": other.id, "within": "-work-shed"}[part]})
    assert paths.find_session_dir(session.id) is None and [row.id for row in rows()] == [other.id]


def test_a_project_can_be_called_like_the_folder_of_background_output(home):
    session = sessions.everything(home, project="tmp")
    assert [(result.id, result.project) for result in library.scan(within="tmp").results] == [(session.id, "tmp")]


@pytest.mark.parametrize("part", ["only", "within"])
def test_a_scan_of_a_part_also_finishes_what_claude_code_no_longer_has(home, part):
    """And leaves all that it did not look at to the next whole one."""
    bed, shed = sessions.small(home), sessions.small(home, project="-work-shed")
    library.scan()
    looked = library.index(db.get_meta, library._CHECKED)
    library.index(db.set_meta, library._CHECKED, "long ago")
    pages = {session: stored(session.id) / paths.DETAIL_NAME for session in (bed, shed)}
    shutil.rmtree(home.projects)
    home.projects.mkdir()
    for page_of in pages.values():
        page_of.unlink()
    scan = library.scan(**{part: {"only": shed.id, "within": "-work-shed"}[part]})
    assert [result.id for result in scan.results] == [shed.id] and pages[shed].exists() and not pages[bed].exists()
    assert library.index(db.get_meta, library._CHECKED) == "long ago"
    assert [result.id for result in library.scan(wait_for_quiet=True).results] == [bed.id] and pages[bed].exists()
    assert library.index(db.get_meta, library._CHECKED) == looked


def test_the_newest_session_comes_first(home):
    ids = []
    for hours in (3, 1, 2):
        session = sessions.small(home)
        age(home, hours * HOUR, session)
        ids.append(session.id)
    assert [result.id for result in library.scan().results] == [ids[1], ids[2], ids[0]]


def test_projects_that_are_left_out(home):
    session = sessions.small(home)
    session.task_output("b1", "secret garden")
    settings.save("skip_projects", ["garden"])
    assert library.scan().results == [] and rows() == [] and not paths.sessions_dir().exists()
    settings.save("skip_projects", [])
    assert statuses(library.scan()) == ["new"]


def test_a_project_with_an_accent_is_left_out_without_being_read_again(home, monkeypatch):
    """Typed as one character or as two, which the index does not keep apart."""
    moved(home, "/work/cafe\u0301")
    for name in ("cafe\u0301", "caf\u00e9"):
        settings.save("skip_projects", [name])
        assert library.scan().left_out == 1
        with monkeypatch.context() as patch:
            no_capture(patch)
            assert library.scan().left_out == 1, ascii(name)


def moved(home, start, now="-work-garden"):
    """A session that began in a folder and went on in the project it is in now."""
    session = home.session(project=now)
    session.main.prompt("Our secret plan")
    session.main.path.write_text(session.main.path.read_text().replace('"cwd":"/work/garden"', f'"cwd":"{start}"'))
    session.main.prompt("Now something else")
    return session


def test_a_session_that_came_from_a_project_that_is_left_out(home, monkeypatch):
    session = moved(home, "/work/cellar")
    session.task_output("b1", "secret wine")
    settings.save("skip_projects", ["cellar"])
    for options in ({"wait_for_quiet": True}, {}, {"force": True}):
        assert library.scan(**options).results == [] and rows() == [] and not paths.sessions_dir().exists()
    session.main.prompt("And onions?")
    with monkeypatch.context() as patch:
        no_capture(patch)
        assert library.scan(wait_for_quiet=True).results == library.scan().results == []
    library.remove([session.id])
    with pytest.raises(library.LibraryError, match="skip_projects"):
        library.restore(session.id)
    assert library.removed() == [session.id]
    paths.deleted_marker(session.id).unlink()
    settings.save("skip_projects", ["attic"])
    assert statuses(library.scan(wait_for_quiet=True)) == ["new"]


def test_a_folder_inside_the_project_is_no_other_project(home):
    moved(home, "/work/garden/cellar", now="-work-orchard")
    session = sessions.small(home)
    session.main.path.write_text(session.main.path.read_text().replace('"cwd":"/work/garden"', '"cwd":"/work/garden/cellar"', 2)
                                 .replace('"cwd":"/work/garden/cellar"', '"cwd":"/work/garden"', 1))
    settings.save("skip_projects", ["cellar"])
    assert [result.id for result in library.scan().results] == [session.id]


def test_force_looks_into_what_seems_unchanged(home):
    session = sessions.small(home)
    library.scan()
    file = session.main.path
    info = file.stat()
    file.write_bytes(file.read_bytes().replace(b"Beans and peas.", b"Peas and beans."))
    os.utime(file, ns=(info.st_atime_ns, info.st_mtime_ns))
    assert library.scan().results == []
    assert statuses(library.scan(force=True)) == ["updated"]
    assert library.index(db.search, "Peas and beans")


@pytest.mark.parametrize("name", [paths.DETAIL_NAME, paths.RECORD_NAME])
def test_a_file_that_cannot_be_read_does_not_hold_up_other_sessions(home, name):
    old = home.session()
    old.main.prompt("Plant beans")
    library.scan()
    file = stored(old.id) / name
    file.chmod(0)
    if name == paths.RECORD_NAME:
        os.utime(file)  # as if it was written after the page
    session = home.session()
    session.main.prompt("Mow the lawn")
    results = {result.id: result.status for result in library.scan().results}
    assert results[session.id] == "new" and results.get(old.id) != "new"
    file.chmod(0o600)
    library.scan(force=True)
    assert file.exists() and library.scan().results == []


@pytest.mark.parametrize("name", [paths.DETAIL_NAME, paths.RECORD_NAME])
def test_a_missing_file_is_made_again(home, name):
    session = sessions.small(home)
    library.scan()
    (stored(session.id) / name).unlink()
    library.scan(force=True)
    assert record.verify(stored(session.id)) == []
    row = library.index(db.get_session, session.id)
    assert page.is_current(stored(session.id) / paths.DETAIL_NAME, row.record_sha256)


# --- Waiting for quiet ---

def test_a_session_that_is_being_written_waits(home, monkeypatch):
    session = sessions.small(home)
    age(home, 10)
    first = library.scan(wait_for_quiet=True)
    assert statuses(first) == ["new"] and first.active == first.busy == [session.id]
    session.main.prompt("And onions?")
    age(home, 100)
    waiting = library.scan(wait_for_quiet=True)
    assert waiting.results == [] and waiting.busy == [session.id]
    assert waiting.look_again == pytest.approx(time.time() + library.QUIET_SECONDS - 100, abs=5)
    age(home, library.QUIET_SECONDS)
    quiet = library.scan(wait_for_quiet=True)
    assert statuses(quiet) == ["updated"] and quiet.busy == [] and quiet.active == [session.id]
    age(home, 2 * HOUR)
    assert library.scan(wait_for_quiet=True).active == []


@pytest.mark.parametrize("ago", [library.LONGEST_WAIT + 1, -6 * HOUR], ids=["half an hour ago", "by a clock that was ahead"])
def test_a_session_that_never_rests_is_captured_every_half_hour(home, ago):
    session = sessions.small(home)
    library.scan(wait_for_quiet=True)
    session.main.prompt("And onions?")
    waiting = library.scan(wait_for_quiet=True)
    assert waiting.results == []
    with db.connect() as conn:
        captured = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - ago))
        conn.execute("UPDATE sessions SET captured_at = ?", (captured,))
    assert statuses(library.scan(wait_for_quiet=True)) == ["updated"]


def test_files_dated_ahead_by_a_wrong_clock_do_not_hide_what_is_written_now(home):
    session = sessions.small(home)
    session.write("notes.txt", "one")
    age(home, -6 * HOUR)
    first = library.scan(wait_for_quiet=True)
    assert statuses(first) == ["new"] and first.busy == first.active == [] and first.look_again == math.inf
    session.main.prompt("And onions?")
    waiting = library.scan(wait_for_quiet=True)
    assert waiting.results == [] and waiting.busy == [session.id]
    assert waiting.look_again == pytest.approx(time.time() + library.QUIET_SECONDS, abs=5)


def test_output_of_background_commands_is_saved_before_it_vanishes(home):
    session = sessions.small(home)
    library.scan(wait_for_quiet=True)
    session.main.prompt("Water them")
    output = session.task_output("b1", "drip drip")
    assert library.scan(wait_for_quiet=True).results == []
    output.write_text("drip drip drop")
    library.scan(wait_for_quiet=True)
    shutil.rmtree(home.tasks)
    age(home, HOUR)
    assert statuses(library.scan(wait_for_quiet=True)) == ["updated"]
    kept = [event.row for event in record.load(stored(session.id) / paths.RECORD_NAME).events]
    assert "drip drip drop" in kept
    assert not (stored(session.id) / sources.STASH_NAME).exists()
    assert library.scan(wait_for_quiet=True).results == []


def test_output_that_cannot_be_copied_is_reported_and_does_not_stop_the_scan(home, monkeypatch):
    session, other = sessions.small(home), sessions.small(home)
    library.scan()
    session.main.prompt("Water them")
    other.main.prompt("Water them too")
    session.task_output("b1", "drip").chmod(0)
    age(home, 10)
    scan = library.scan(wait_for_quiet=True)
    result, = scan.results
    assert (result.id, result.status) == (session.id, "incomplete") and "background output" in result.error
    assert set(scan.busy) == {session.id, other.id}


def test_saved_output_stands_in_for_one_that_can_no_longer_be_read(home):
    session = sessions.small(home)
    library.scan()
    output = session.task_output("b1", "drip drip")
    library.scan(wait_for_quiet=True)
    output.chmod(0)
    for _ in range(4):
        library.scan()
        assert "drip drip" in [event.row for event in record.load(stored(session.id) / paths.RECORD_NAME).events]
    assert record.load(stored(session.id) / paths.RECORD_NAME).header["capture"] <= 3


def test_an_unfinished_workflow_is_looked_at_again_when_it_must_have_ended(home, monkeypatch):
    session = working(home)
    age(home, 600)
    assert statuses(library.scan(wait_for_quiet=True)) == ["new"] and states(session) == RUNNING
    assert library.scan(wait_for_quiet=True).look_again == (session.clock + HALF_AN_HOUR).timestamp()
    set_clock(monkeypatch, session.clock + HALF_AN_HOUR - MINUTE)
    assert library.scan(wait_for_quiet=True).results == []
    set_clock(monkeypatch, session.clock + HALF_AN_HOUR)
    assert statuses(library.scan(wait_for_quiet=True)) == ["updated"] and states(session) == INTERRUPTED
    assert record.load(stored(session.id) / paths.RECORD_NAME).header["capture"] == 2
    again = library.scan(wait_for_quiet=True)
    assert again.results == [] and again.look_again == math.inf


MINUTE = sessions.timedelta(minutes=1)
HALF_AN_HOUR = 30 * MINUTE
RUNNING, INTERRUPTED = ["completed", "running", "running"], ["completed", "interrupted", "interrupted"]


def working(home):
    """A session with an agent that is done, one at work and such a workflow. Its last row is some minutes old and has the time `clock`."""
    session = home.session()
    session.clock = sessions.datetime.now(sessions.UTC).replace(microsecond=0) - 6 * MINUTE
    session.main.prompt("Go")
    done, at_work = session.main.reply(call("Agent", prompt="Count the pots"), call("Agent", prompt="Weed the beds"))
    counting = session.agent(done)
    counting.reply("Twelve.")
    session.main.notification(counting.agent_id, result="Twelve.", tool_use_id=done.id)
    session.agent(at_work, finished=False).reply("Weeding.")
    session.workflow("sow", ["carrot", "leek"], status=None)
    return session


def states(session):
    """How the page says that the agents that Claude called and the workflows ended."""
    derived = model.derive(record.load(stored(session.id) / paths.RECORD_NAME))
    return [agent.outcome for agent in derived.agents if not agent.workflow] + [flow.status for flow in derived.workflows]


@pytest.mark.parametrize("waiting", [False, True])
@pytest.mark.parametrize("lost", ["the project", "its folder", "all projects", "the project and the index", "one after the other"])
def test_what_ran_in_a_session_that_was_deleted_is_interrupted_in_time(home, monkeypatch, capsys, waiting, lost):
    session = working(home)
    library.scan()
    assert states(session) == RUNNING
    if lost == "one after the other":
        shutil.rmtree(session.dir)
        library.scan()
    if lost == "its folder":
        shutil.rmtree(session.dir)
    else:
        shutil.rmtree(home.projects if lost == "all projects" else session.main.path.parent)
    library.scan()
    if lost == "the project and the index":
        paths.database().unlink()
    set_clock(monkeypatch, session.clock + HALF_AN_HOUR - MINUTE)
    library.scan(wait_for_quiet=waiting)
    assert states(session) == RUNNING
    set_clock(monkeypatch, session.clock + HALF_AN_HOUR)
    process.run(process.Wanted(limit=0), dry_run=True)
    assert "1 session would be recorded:" in capsys.readouterr().out
    assert statuses(library.scan(wait_for_quiet=waiting)) == ["updated"] and states(session) == INTERRUPTED
    assert not page.running_until(stored(session.id) / paths.DETAIL_NAME)
    assert library.scan(wait_for_quiet=waiting).results == library.scan().results == []


@pytest.mark.parametrize("left", ["an agent at work", "the output of a command"])
def test_nothing_is_announced_of_a_session_that_is_left_out_and_gone(home, monkeypatch, capsys, left):
    """What was still to be recorded of it when it was left out is recorded no more."""
    session = working(home) if left == "an agent at work" else sessions.small(home)
    sessions.small(home, project="-work-shed")
    library.scan()
    if left == "the output of a command":
        session.task_output("b1", "drip drip")
        sources.stash(next(one for one in library.discover() if one.id == session.id), stored(session.id))
    settings.save("skip_projects", ["garden"])
    shutil.rmtree(session.main.path.parent)
    set_clock(monkeypatch, sessions.datetime.now(sessions.UTC) + HALF_AN_HOUR)
    for _ in range(2):
        process.run(process.Wanted(limit=0), dry_run=True)
        assert " 0 sessions would be recorded." in capsys.readouterr().out
        process.run(process.Wanted(limit=0))
        assert capsys.readouterr().out == f"Nothing new: every session is recorded already (1).\nSaved in:\n  {paths.sessions_dir()}\n"
    (stored(session.id) / paths.DETAIL_NAME).unlink()
    process.run(process.Wanted(limit=0))
    assert "Made 1 detail page again." in capsys.readouterr().out and library.scan().results == []


@pytest.mark.parametrize("left", ["an agent at work", "the output of a command", "everything"])
def test_a_summary_is_foreseen_where_something_is_still_recorded(home, monkeypatch, capsys, left):
    """What Claude could not summarize is another record then. Also if the page is to be made again, as after an update."""
    session = working(home) if left == "an agent at work" else sessions.small(home)
    library.scan()
    if left == "the output of a command":
        session.task_output("b1", "drip drip")
        sources.stash(library.discover()[0], stored(session.id))
        shutil.rmtree(session.main.path.parent)
        shutil.rmtree(home.tasks)
    library.index(db.save_summary, session.id, db.Summary(note="Too long.", retry_at=math.inf))
    detail = stored(session.id) / paths.DETAIL_NAME
    detail.write_bytes(detail.read_bytes().replace(f"Chronicle {__version__}".encode(), b"Chronicle 0.0.1", 1))
    if left == "everything":
        shutil.rmtree(detail.parent)
    monkeypatch.setattr(process.claude_cli, "find_claude", lambda: "claude")
    set_clock(monkeypatch, sessions.datetime.now(sessions.UTC) + HALF_AN_HOUR)
    process.run(process.Wanted(), dry_run=True)
    foreseen = " ".join(capsys.readouterr().out.split())
    assert " 1 session would be recorded: " in foreseen and " Then up to 1 summary would be written " in foreseen and "made again" not in foreseen
    assert statuses(library.scan()) == ["updated"] and not library.resolve(session.id).summary.failed


def test_a_lost_page_does_not_bring_back_what_ran(home, monkeypatch):
    session = working(home)
    library.scan()
    shutil.rmtree(session.main.path.parent)
    (stored(session.id) / paths.DETAIL_NAME).unlink()
    set_clock(monkeypatch, session.clock + 4 * HALF_AN_HOUR)
    assert statuses(library.scan()) == ["updated"] and states(session) == INTERRUPTED
    assert not page.running_until(stored(session.id) / paths.DETAIL_NAME)


# --- Trouble with one session ---

def test_a_session_that_cannot_be_read_does_not_stop_the_others(home):
    bad, good = sessions.small(home), sessions.small(home)
    age(home, HOUR)
    library.scan()
    bad.main.prompt("And onions?")
    good.main.prompt("And onions?")
    age(home, HOUR)
    bad.main.path.chmod(0)
    scan = library.scan()
    result = next(result for result in scan.results if result.id == bad.id)
    assert (len(scan.results), result.status) == (2, "incomplete") and bad.main.path.name in result.error
    assert library.index(db.search, "Which seeds")[0].in_session == 1  # what was stored is still there
    bad.main.path.chmod(0o600)
    assert [(result.id, result.status) for result in library.scan().results] == [(bad.id, "updated")]
    assert library.index(db.get_session, bad.id).prompts == 2
    assert library.index(db.asides) == {}


@pytest.mark.parametrize("ends", ["deleted", "left out"])
@pytest.mark.parametrize("asked", [lambda _: {}, lambda session: {"only": session.id}, lambda _: {"within": "-work-garden"}],
                         ids=["all", "session", "project"])
def test_a_failure_is_forgotten_when_nothing_can_be_tried_again(home, ends, asked):
    session, other = sessions.small(home), sessions.small(home)
    library.scan()
    session.main.prompt("And the gate")
    session.main.path.chmod(0)
    library.scan()
    assert set(library.index(db.asides)) == {session.id}
    if ends == "deleted":
        session.main.path.unlink()
    else:
        settings.save("skip_projects", ["garden"])
    library.scan(only=other.id)
    library.scan(within="-work-shed")
    assert set(library.index(db.asides)) == {session.id}
    library.scan(**asked(session))
    assert not any(aside.tries for aside in library.index(db.asides).values())


@pytest.mark.parametrize("lost, looks", [("directory", 0), ("page", 1), ("row", 1)])
def test_what_is_left_out_is_looked_into_only_while_something_can_be_done(home, lost, looks):
    """The directory was deleted by hand, or the page was, or a capture was cut off before the index knew of it."""
    session = sessions.small(home)
    library.scan()
    settings.save("skip_projects", ["garden"])
    library.scan()
    if lost == "row":
        with db.connect() as conn, db.writing(conn):
            conn.execute("UPDATE sessions SET record_sha256 = 'older'")
    elif lost == "page":
        (stored(session.id) / paths.DETAIL_NAME).unlink()
    else:
        shutil.rmtree(stored(session.id))
    for due in (looks, 0, 0):
        assert process.look(process.discover(), settings.load())[:2] == ([], due)
        assert statuses(library.scan()) == ["updated" if lost == "row" else library.PAGE_MADE] * due
    assert library.index(db.states)[session.id].record_sha256 != "older"


def test_a_failure_is_remembered_while_it_may_come_back_or_the_record_is_damaged(home):
    damaged = sessions.small(home)
    library.scan()
    damaged.main.path.unlink()
    file = stored(damaged.id) / paths.RECORD_NAME
    file.write_bytes(file.read_bytes()[:-100])
    paths.database().unlink()
    session = sessions.small(home)
    session.main.path.chmod(0)
    for _ in range(2):
        library.scan()
    assert set(library.index(db.asides)) == {session.id, damaged.id}
    projects = home.root / "projects"
    projects.rename(home.root / "away")
    library.scan()
    assert set(library.index(db.asides)) == {session.id, damaged.id}


def test_an_unexpected_error_names_its_place(home, monkeypatch):
    bad, good = sessions.small(home), sessions.small(home)
    age(home, HOUR, bad)
    real = library.pipeline.capture_session

    def capture(session, *rest):
        if session.id == bad.id:
            raise KeyError("odd")
        return real(session, *rest)

    monkeypatch.setattr(library.pipeline, "capture_session", capture)
    scan = library.scan()
    assert statuses(scan) == ["new", "failed"]
    assert scan.results[1].error.startswith("KeyError: 'odd' (test_library.py, line ")
    assert library.index(db.asides)[bad.id].why == scan.results[1].error


def test_a_waiting_scan_tries_a_failing_session_less_and_less(home, monkeypatch):
    session = sessions.small(home)
    age(home, HOUR)
    tries = []

    def fail(*_):
        tries.append(1)
        raise OSError("a bad disk")

    monkeypatch.setattr(library.pipeline, "capture_session", fail)
    waits, skipped, clock = [], [0], time.time
    monkeypatch.setattr(time, "time", lambda: clock() + skipped[0])
    for _ in range(5):
        assert statuses(library.scan(wait_for_quiet=True)) == ["failed"]
        until = library.index(db.asides)[session.id].until
        waits.append(round(until - time.time(), -1))
        if waits[-1] > 0:
            scan = library.scan(wait_for_quiet=True)
            assert scan.results == [] and scan.look_again == until
        skipped[0] += max(0, waits[-1]) + 1
    assert waits == [0, 600, 3600, 6 * 3600, 6 * 3600] and len(tries) == 5
    skipped[0] = 0
    assert statuses(library.scan()) == ["failed"]  # a command always tries


def test_a_session_that_ends_the_process_every_time_is_left_for_later(home, monkeypatch):
    session = sessions.small(home)

    class Killed(BaseException):
        pass

    def die(*_):
        raise Killed

    with monkeypatch.context() as patch:
        patch.setattr(library.pipeline, "capture_session", die)
        for _ in range(2):
            with pytest.raises(Killed):
                library.scan(wait_for_quiet=True)
        assert library.scan(wait_for_quiet=True).results == []
    aside = library.index(db.asides)[session.id]
    assert aside.tries == 2 and "stopped while" in aside.why
    assert statuses(library.scan()) == ["new"]



def test_unusable_settings_are_raised(home):
    paths.make_dir(paths.home())
    paths.config_file().write_text("{")
    with pytest.raises(settings.SettingsError):
        library.scan()


# --- Sessions that move and vanish ---

def test_a_session_that_moves_to_another_project_keeps_its_place(home):
    session = sessions.small(home)
    library.scan()
    place = stored(session.id)
    moved = home.projects / "-work-orchard"
    moved.mkdir()
    shutil.move(session.main.path, moved / session.main.path.name)
    library.scan()
    assert stored(session.id) == place and library.index(db.get_session, session.id).project == "-work-garden"
    session.main.path = moved / session.main.path.name
    session.main.prompt("And onions?")
    assert statuses(library.scan()) == ["updated"]
    row, = rows()
    assert (row.project, row.prompts) == ("-work-garden", 2)


def test_a_session_deleted_at_the_source_stays(home, monkeypatch):
    session, other = sessions.small(home), sessions.small(home)
    library.scan()
    before = {path: path.read_bytes() for path in stored(session.id).rglob("*") if path.is_file()}
    session.main.path.unlink()
    with monkeypatch.context() as patch:
        no_capture(patch)
        assert library.scan().found == 1
    assert {path: path.read_bytes() for path in before} == before
    indexed = library.index(db.get_session, session.id)
    assert {row.id for row in rows()} == {session.id, other.id}
    (stored(session.id) / paths.DETAIL_NAME).unlink()  # as after an upgrade, which writes every page again
    assert [result.id for result in library.scan().results] == [session.id]
    assert {path: path.read_bytes() for path in before if path.name != paths.DETAIL_NAME} \
        == {path: data for path, data in before.items() if path.name != paths.DETAIL_NAME}
    assert "Which seeds do we have?" in (stored(session.id) / paths.DETAIL_NAME).read_text()
    after = library.index(db.get_session, session.id)
    assert (after.prompts, after.replies, after.facts) == (indexed.prompts, indexed.replies, indexed.facts)
    assert after.prompts and library.scan().results == []


def test_a_new_way_of_masking_reaches_a_session_without_source(home, monkeypatch):
    session = sessions.small(home)
    session.main.prompt("The word is marigold")
    library.scan()
    session.main.path.unlink()
    library.scan()
    monkeypatch.setattr(redact, "VERSION", redact.VERSION + 1)
    monkeypatch.setattr(redact, "_spans", lambda text, *_: iter([
        (at, at + 8, "named-secret") for at in [text.find("marigold")] if at >= 0]))
    assert statuses(library.scan()) == ["updated"]
    record_now = record.load(stored(session.id) / paths.RECORD_NAME)
    assert (record_now.header["redaction"], record_now.redactions) == (redact.VERSION, {"named-secret": 1})
    assert library.scan().results == []


def test_a_stored_session_without_row_or_source_gets_its_row(home):
    session = sessions.small(home)
    library.scan()
    row, = rows()
    session.main.path.unlink()
    with db.connect() as conn:  # as if Chronicle had been killed just before the row
        db.forget_session(conn, session.id)
    (stored_dir := library.place(session.id, row.project)).joinpath(sources.STASH_NAME).mkdir(exist_ok=True)
    assert [result.status for result in library.scan().results] == ["new"]
    assert [(again.id, again.prompts) for again in rows()] == [(row.id, row.prompts)]
    assert not any(event.old for event in record.load(stored_dir / paths.RECORD_NAME).events)


def _counts():
    row, = rows()
    return row.prompts, row.replies, row.tool_calls


def test_a_session_counts_what_was_said_in_a_transcript_that_is_gone(home):
    session = sessions.everything(home)
    library.scan()
    before = _counts()
    session.main.path.unlink()  # the files of its agents stay
    session.write("tool-results/late.txt", "one more file")
    assert statuses(library.scan()) == ["updated"]
    assert _counts() == before and before[0] and library.index(db.search, "short rows")


def test_a_transcript_that_cannot_be_read_takes_nothing_away(home):
    session = home.session()
    session.main.prompt("Plant beans")
    helper = session.agent(session.main.reply(call("Agent", prompt="Dig"))[0])
    library.scan()
    before = _counts()
    helper.reply("Dug.")
    helper.path.chmod(0)
    for prompts in (2, 3):  # also while the session goes on
        session.main.prompt("And peas")
        result, = library.scan().results
        assert result.status == "incomplete" and "Permission denied" in result.error
        assert _counts() == (prompts, *before[1:])
    session.main.prompt("Hidden for now")
    session.main.path.chmod(0)
    result, = library.scan().results
    assert result.status == "incomplete" and _counts() == (3, *before[1:]) and library.index(db.search, "Plant beans")
    session.main.path.chmod(0o600)
    helper.path.chmod(0o600)
    assert statuses(library.scan(force=True)) == ["updated"]
    assert _counts()[0] == 4 and library.index(db.search, "Dug")


def test_a_file_that_stays_unreadable_is_reported_every_time_but_recorded_once(home):
    session = home.session()
    session.main.prompt("Plant beans")
    helper = session.agent(session.main.reply(call("Agent", prompt="Dig"))[0])
    helper.reply("Dug.")
    helper.path.chmod(0)
    for lost in (False, False, True):
        if lost:
            paths.database().unlink()
            assert "Permission denied" in library.index(db.asides)[session.id].why  # doctor lists these
        result, = library.scan().results
        assert result.status == "incomplete" and result.error.endswith(f"{helper.path.name}: Permission denied")
        assert record.load(stored(session.id) / paths.RECORD_NAME).header["capture"] == 1
    assert f"{helper.path.name}: Permission denied" in (stored(session.id) / paths.DETAIL_NAME).read_text()
    helper.path.chmod(0o600)
    assert statuses(library.scan()) == ["updated"] and library.index(db.search, "Dug")
    assert "Permission denied" not in (stored(session.id) / paths.DETAIL_NAME).read_text() and library.scan().results == []


def test_a_session_that_vanished_before_its_first_capture_is_not_lost_with_its_output(home):
    session = sessions.small(home)
    session.task_output("b1", "drip drip")
    found, = sources.discover()
    directory = library.place(session.id, found.project)
    sources.stash(found, directory)
    session.main.path.unlink()
    shutil.rmtree(home.tasks)
    assert record.capture(sources.refresh(found), directory).status == "written"
    assert [event.row for event in record.load(directory / paths.RECORD_NAME).events] == ["drip drip"]
    assert not (directory / sources.STASH_NAME).exists()


def test_saved_output_of_a_session_that_vanished_still_gets_into_the_record(home):
    session = sessions.small(home)
    library.scan()
    session.main.prompt("Water them")
    session.task_output("b1", "drip drip")
    library.scan(wait_for_quiet=True)
    before = _counts()
    session.main.path.unlink()
    shutil.rmtree(home.tasks)
    library.scan()
    assert _counts() == before and before[0]
    loaded = record.load(stored(session.id) / paths.RECORD_NAME)
    assert "drip drip" in [event.row for event in loaded.events]
    assert not (stored(session.id) / sources.STASH_NAME).exists()


def test_sessions_out_of_reach_are_not_taken_for_deleted(home, monkeypatch):
    session = sessions.small(home)
    library.scan()
    kept, detail = (stored(session.id) / name for name in (paths.RECORD_NAME, paths.DETAIL_NAME))
    before = kept.read_bytes()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home.root / "elsewhere"))
    assert library.scan(force=True).results == []
    detail.unlink()  # which the record is enough for
    assert statuses(library.scan()) == [library.PAGE_MADE] and detail.exists()
    assert kept.read_bytes() == before and record.load(kept).sources[0]["state"] == "present"
