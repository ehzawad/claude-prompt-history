"""One damaged file at a time: it is noticed, it hides nothing else, and it can be repaired."""
import pytest

from tests.scenarios.checks import is_quiet_failure, is_whole, rows, said


def cut(data: bytes) -> bytes:
    return data[:len(data) * 2 // 3]


def zeros(data: bytes) -> bytes:
    """What a power cut can leave of a file that was not flushed."""
    return bytes(len(data))


def one_byte(data: bytes) -> bytes:
    middle = len(data) // 2
    return data[:middle] + bytes([data[middle] ^ 0xFF]) + data[middle + 1:]


def nothing(data: bytes) -> bytes:
    return b""


HARM = pytest.mark.parametrize("harm", [cut, zeros, one_byte, nothing])


@pytest.fixture
def garden(person):
    """Two summarized sessions, of which the first is long enough to be damaged in its middle."""
    person.beans = person.works("Plant beans", " ".join(f"Row {number} is {number * number} long." for number in range(3000)))
    person.lawn = person.works("Mow the lawn", hours=48)
    assert person("process").code == 0
    return person


def test_settings_that_do_not_parse(garden):
    file = garden.chronicle / "config.json"
    broken = b'{"summaries": true, "model": "opus",\n  "skip_projects": ["secret-'
    file.write_bytes(broken)
    garden.goes_on(garden.beans, "And peas")
    calls = len(garden.claude.calls)
    for words in (("process",), ("process", "--no-summaries"), ("config",), ("config", "model", "sonnet")):
        done = garden(*words)
        assert done.code in (2, 3) and is_quiet_failure(done) and str(file) in done.err, (words, done)
    assert "Repair the file or delete it." in said(garden("process"))
    assert file.read_bytes() == broken and len(garden.claude.calls) == calls
    for words in (("list",), ("show", "beans"), ("search", "beans"), ("open", "beans")):
        assert garden(*words).code == 0, words
    sick = garden("doctor")
    assert sick.code == 1 and str(file) in sick.out.replace("\n", "") and "1 problem found." in sick.out

    file.write_text('{"skip_projects": ["cellar"], "something_new": 5}')
    done = garden("process")
    assert (done.code, done.err) == (0, "") and "Recorded 1 session: 1 changed." in done.out
    is_whole(garden, garden.beans)
    garden("config", "effort", "low")
    assert '"something_new": 5' in file.read_text()


def test_the_service_waits_for_repaired_settings(garden):
    """It does nothing that a broken file could have forbidden."""
    file = garden.chronicle / "config.json"
    file.write_text("{")
    cellar = garden.works("Something private", folder="/work/cellar")
    told = garden("service", "on")
    assert told.code == 3 and "records nothing" in told.out and "service is on" not in told.out
    assert (told.out + told.err).count(str(file)) == 1
    garden.wait_for(lambda: "Nothing is captured until this is repaired: " in garden.log(), 10)
    assert not garden.is_stored(cellar)
    file.write_text('{"skip_projects": ["cellar"]}')
    peas = garden.works("Plant peas")
    garden.wait_for(lambda: garden.is_stored(peas), 45)
    assert not garden.is_stored(cellar) and garden.log().count("Nothing is captured until this is repaired") == 1


@HARM
def test_damaged_record(garden, harm):
    """The transcript is still there, so nothing is lost."""
    file = garden.stored(garden.beans) / "record.jsonl.gz"
    file.write_bytes(harm(file.read_bytes()))
    for words in (("list",), ("show", "beans"), ("show", "lawn"), ("search", "beans")):
        assert garden(*words).code == 0, words
    sick = garden("doctor", "--verify")
    assert sick.code == 1 and garden.beans.id in sick.out.replace("\n", "") and garden.lawn.id not in sick.out
    done = garden("process", "--force", "--no-summaries")
    assert "Traceback" not in done.err and f"-work-garden/{garden.beans.id}" in done.out
    done = garden("process")
    assert (done.code, done.err) == (0, "")
    kept, = garden.stored(garden.beans).glob("damaged-*")
    kept.unlink()
    is_whole(garden, garden.beans)
    is_whole(garden, garden.lawn)
    assert garden("doctor", "--verify").code == 0


@HARM
def test_damaged_record_of_a_session_whose_transcript_is_gone(garden, harm):
    """Nothing can bring it back, but the page and the summary still tell of it."""
    page = garden.page(garden.beans)
    garden.beans.main.path.unlink()
    file = garden.stored(garden.beans) / "record.jsonl.gz"
    file.write_bytes(harm(file.read_bytes()))
    peas = garden.works("Plant peas")
    done = garden("process")
    assert "Traceback" not in done.err and "mistake in Chronicle" not in done.err and garden.is_stored(peas)
    assert garden.page(garden.beans) == page and "Plant beans" in garden("list").out
    assert "Plant beans" in garden("search", "beans").out and garden("show", garden.beans.id[:8]).code == 0
    sick = garden("doctor", "--verify")
    assert sick.code == 1 and garden.beans.id in sick.out.replace("\n", "")


@HARM
def test_damaged_page(garden, harm):
    whole = garden.page(garden.beans)
    file = garden.stored(garden.beans) / "detail.html"
    file.write_bytes(harm(file.read_bytes()))
    done = garden("process", "--force", "--no-summaries")
    assert (done.code, done.err) == (0, "")
    assert garden.page(garden.beans) == whole
    is_whole(garden, garden.beans)


def test_a_page_that_was_deleted(garden):
    whole = garden.page(garden.beans)
    (garden.stored(garden.beans) / "detail.html").unlink()
    missing = garden("open", "beans")
    again = "process", "--session", garden.beans.id[:8], "--no-summaries"
    assert missing.code == 1 and f"`chronicle {' '.join(again)}` makes it again." in said(missing)
    assert garden(*again).code == 0 and garden.page(garden.beans) == whole


@HARM
def test_damaged_database(garden, harm):
    listed = garden("list").out
    calls = len(garden.claude.calls)
    file = garden.chronicle / "chronicle.db"
    for name in ("chronicle.db-wal", "chronicle.db-shm"):
        (garden.chronicle / name).unlink(missing_ok=True)
    file.write_bytes(harm(file.read_bytes()))
    done = garden("list")
    assert done.code == 0 and done.out == listed, done
    if harm is not one_byte:  # which may lie where nothing is stored
        assert "the index is missing or was damaged. It is filled again from the stored sessions" in said(done)
    for words in (("show", "beans"), ("search", "beans"), ("process",)):
        again = garden(*words)
        assert (again.code, again.err) == (0, ""), words
    assert len(garden.claude.calls) == calls  # the summaries are found in the files
    is_whole(garden, garden.beans)
    is_whole(garden, garden.lawn)


def test_a_lost_database_loses_no_deletion(garden):
    garden("delete", garden.lawn.id[:8], "--yes")
    for file in garden.chronicle.glob("chronicle.db*"):
        file.unlink()
    assert "Mow the lawn" not in garden("list").out
    garden("process")
    assert not garden.is_stored(garden.lawn) and "Plant beans" in garden("list").out
    assert garden.lawn.id[:8] in garden("restore").out


def test_automatic_calls_wait_after_the_database_was_lost(garden):
    """How many were made today is forgotten with it."""
    for file in garden.chronicle.glob("chronicle.db*"):
        file.unlink()
    garden("config", "summaries", "on")
    garden.goes_on(garden.beans, "And peas")
    calls = len(garden.claude.calls)
    assert garden("service", "on").code == 0
    garden.wait_for(lambda: "Recorded" in garden("process", "--no-summaries").out or "updated: " in garden.log(), 30)
    assert "They wait until" in said(garden("service", "status")) and len(garden.claude.calls) == calls
    assert garden("process").code == 0 and len(garden.claude.calls) == calls + 1  # what a person asks for is done
    assert [one["automatic"] for one in rows(garden, "SELECT automatic FROM calls")] == [0]


def test_a_damaged_summary_file(garden):
    directory = garden.stored(garden.beans)
    (directory / "summary.json").write_text('{"schema": 1, "title": "Pl')
    assert garden("show", garden.beans.id[:8]).code == 0
    garden.claude_tells("The garden grows.", garden.lawn.id)
    done = garden("story", "garden")
    assert (done.code, done.err) == (0, "") and "1 of 2 sessions has no summary" in said(done), done
    assert "The garden grows." in (garden.chronicle / "stories/-work-garden/story.md").read_text()
    garden.claude_summarizes("Beans are planted.")
    done = garden("process", "--force")
    assert (done.code, done.err) == (0, "")
    is_whole(garden, garden.beans)
