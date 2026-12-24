"""Two commands at once, a command beside the service, and sessions that were deleted and come back."""
import re
import subprocess

from tests.scenarios.checks import is_quiet_failure, is_whole, listed, row, rows, said
from tests.scenarios.person import Person
from tests.support.shell import Done


def at_once(person: Person, *commands: tuple[str, ...]) -> list[Done]:
    """What each of these commands said, all started at the same moment."""
    begun = [person.start(*words, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE) for words in commands]
    said = [process.communicate(timeout=100) for process in begun]
    return [Done(process.returncode, out.decode(), err.decode()) for process, (out, err) in zip(begun, said)]


def test_two_process_commands_at_once(person):
    sessions = [person.works(f"Plant row {number}", hours=100 + number) for number in range(12)]
    person.claude.plan("slow")
    both = at_once(person, ("process", "--all"), ("process", "--all"))
    assert [(done.err, "Traceback" in done.out) for done in both] == [("", False)] * 2
    recorded = [int(found) for done in both for found in re.findall(r"^Recorded (\d+) sessions?:", done.out, re.M)]
    assert sum(recorded) == 12
    assert len(person.claude.calls) == 12 and len(person.summaries()) == 12  # nothing is paid for twice
    for session in sessions:
        is_whole(person, session)
        assert person.record(session)[0]["capture"] == 1
    assert [done.code for done in both] == [0, 0], [done.out for done in both]  # what the other one does is no failure


def test_the_service_and_a_command_at_once(person):
    person("config", "summaries", "on")
    sessions = [person.works(f"Plant row {number}", hours=100 + number) for number in range(30)]
    assert person("service", "on").code == 0
    done = person("process", "--all")
    assert "Traceback" not in done.err and "mistake in Chronicle" not in done.err
    person.wait_for(lambda: len(person.summaries()) == 30, 60)
    keys = [one["key"] for one in rows(person, "SELECT key FROM calls")]
    assert len(person.claude.calls) == 30 == len(set(keys))
    for session in sessions[::4]:
        is_whole(person, session)
        assert person.record(session)[0]["capture"] == 1
    assert "Traceback" not in person.log() and "failed" not in person.log()
    assert person("process").code == 0 and person("service", "off").code == 0
    assert done.code == 0, done.out


def test_deleted_then_resumed(person):
    """A session the user deleted stays deleted when Claude Code goes on with it."""
    session, other = person.works("Plant beans"), person.works("Mow the lawn", hours=48)
    person("process")
    assert person("delete", session.id[:8], "--yes").code == 0
    person.goes_on(session, "And peas")
    done = person("process")
    assert (done.code, done.err) == (0, "") and not person.is_stored(session) and "beans" not in person("list").out

    assert person("service", "on").code == 0
    person.goes_on(session, "And onions")
    person.goes_on(other, "And the hedge")
    person.wait_for(lambda: row(person, other)["prompts"] == 2, 45)  # the service has been here
    assert not person.is_stored(session) and person("search", "onions").out.startswith("Nothing found")

    again = person("restore", session.id[:8])
    assert again.code == 0 and "Recorded again: " in again.out
    assert row(person, session)["prompts"] == 3 and " no " in listed(person, session)
    is_whole(person, session)
    person.goes_on(session, "And garlic")
    assert person("process").code == 0
    assert row(person, session)["prompts"] == 4 and " yes " in listed(person, session)


def test_restore_what_cannot_come_back(person):
    session = person.works("Plant beans")
    person("process", "--no-summaries")
    warned = person("delete", session.id[:8], input="no\n")
    assert "Nothing was deleted." in warned.out and "even if it goes on, until you type `chronicle restore ID`" in said(warned)
    person("delete", session.id[:8], "--yes")
    session.main.path.unlink()
    assert "cannot come back: Claude Code no longer has its transcript" in person("restore").out
    done = person("restore", session.id[:8])
    assert is_quiet_failure(done) and "Claude Code no longer has its transcript" in said(done)
    assert not person.is_stored(session)


def test_nothing_of_a_deleted_session_stays(person):
    """Not in a file, not in the index, not in the answers of Claude."""
    session = person.works("Plant the zanzibar beans", "The zanzibar beans are in.")
    person.works("Mow the lawn", hours=48)
    person.claude_summarizes("All zanzibar beans are ready.")
    person("process", "--limit", 1)
    person.claude_tells("The zanzibar bed.", session.id)
    person("story", "garden")
    person.claude_observes("Mostly zanzibar beans.")
    person("insight")
    done = person("delete", session.id[:8], "--yes")
    told = said(done)
    assert done.code == 0 and "stories/-work-garden/story.md" in told.replace(" ", "") and "Delete this file, or write it again" in told
    for path in person.chronicle.rglob("stories/**/*.*"):
        path.unlink()
    left = [path for path in person.chronicle.rglob("*") if path.is_file() and "runtime" not in path.parts and b"zanzibar" in path.read_bytes()]
    assert left == []
