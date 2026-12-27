"""Damage to what is stored: it is made good from Claude Code's files, and never at the cost of what only Chronicle still has."""
import gzip
import json
import os
import re
import shutil
import zlib

import pytest

from chronicle import db, doctor, library, page, paths, process, record, remains, settings
from tests.support.library import home, rows, stored  # noqa: F401
from tests.support.sessions import call, image, png


def in_the_head(data):
    """The list of the sources can be read, but not whether it is the right one."""
    head = zlib.decompressobj(wbits=31)
    head.decompress(data)
    end = len(data) - len(head.unused_data)
    return data[:end - 6] + bytes([data[end - 6] ^ 0xFF]) + data[end - 5:]


def before_the_first_row(data):
    return gzip.compress(gzip.decompress(data).partition(b'{"k":"event"')[0])


HARM = {
    "cut": lambda data: data[:len(data) * 2 // 3],
    "head": in_the_head,
    "no row": before_the_first_row,
    "one byte": lambda data: data[:len(data) // 2] + bytes([data[len(data) // 2] ^ 0xFF]) + data[len(data) // 2 + 1:],
    "zeros": lambda data: bytes(len(data)),
    "empty": lambda data: b"",
    "missing": lambda data: None,
}


def damage(file, harm="one byte"):
    data = HARM[harm](file.read_bytes())
    if data is None:
        file.unlink()
    else:
        file.write_bytes(data)


@pytest.fixture
def garden(home):  # noqa: F811
    """A recorded session with one agent."""
    session = home.session()
    session.main.prompt("Plant beans")
    made, = session.main.reply(call("Agent", prompt="Dig the north bed"))
    session.digger = session.agent(made)
    session.digger.reply("Dug.")
    session.main.reply("Planted.")
    library.scan()
    return session


def files(directory):
    return {path.name: path.read_bytes() for path in directory.iterdir() if path.is_file()}


def found(words):
    return [hit.kind for hit in library.index(db.search, words)]


@pytest.mark.parametrize("gone", ["main", "digger"])
@pytest.mark.parametrize("harm", HARM)
def test_a_damaged_record_is_not_replaced_by_one_that_holds_less(garden, harm, gone):
    getattr(garden, gone).path.unlink()
    library.scan()
    directory, before = stored(garden.id), rows()
    damage(directory / paths.RECORD_NAME, harm)
    kept = files(directory)
    for force in (True, True, False):
        result, = library.scan(force=force).results or [None]
        assert result is None or result.status == "failed" and "still shows everything" in result.error
        assert files(directory) == kept and rows() == before
    assert "Plant beans" in kept["detail.html"].decode() and found("Plant beans") == found("Plant bea") == ["title", "prompt"][-1:]
    # The index is lost too: then nothing asks for force.
    paths.database().unlink()
    assert [result.status for result in library.scan().results] == ["failed"] and files(directory) == kept


@pytest.mark.parametrize("harm", HARM)
def test_a_damaged_record_is_made_again_when_its_transcripts_are_all_there(garden, harm):
    directory = stored(garden.id)
    whole = record.load(directory / paths.RECORD_NAME)
    damage(directory / paths.RECORD_NAME, harm)
    damaged = files(directory)
    assert not any(result.error for result in library.scan(force=True).results)
    again = record.load(directory / paths.RECORD_NAME)
    assert (again.events, again.proofs) == (whole.events, whole.proofs) and record.verify(directory) == []
    aside = {path.read_bytes() for path in directory.glob("damaged-*")}
    assert aside == ({damaged["record.jsonl.gz"]} if harm != "missing" else set())
    assert library.scan(force=True).results == library.scan().results == []


def test_what_a_session_goes_on_with_is_recorded_beside_the_page_from_before(garden):
    """The new rows may be nowhere else soon, and the old ones already are."""
    garden.digger.path.unlink()
    library.scan()
    directory = stored(garden.id)
    damage(directory / paths.RECORD_NAME)
    before = files(directory)
    garden.main.prompt("Water them")
    result, = library.scan().results
    assert result.status == "incomplete" and "as long as Claude Code's files do not hold all of" in result.error
    older, = record.earlier_pages(directory)
    assert older.read_bytes() == before["detail.html"] and older.name in result.error
    assert before["record.jsonl.gz"] in {path.read_bytes() for path in directory.glob("damaged-*")}
    shown = (directory / paths.DETAIL_NAME).read_text()
    assert "Water them" in shown and f'<a href="{older.name}">' in shown

    garden.main.prompt("And weed")
    assert [result.status for result in library.scan().results] == ["updated"]
    for _ in range(2):
        assert found("Dug.") and len(found("Plant beans")) == 1
        assert {"Dug.", "Dig the north bed"} <= {part.get("text") for node in library.every_node(directory)
                                                for part in node.get("body") or node.get("blocks") or ()}
        assert older.name in (directory / paths.DETAIL_NAME).read_text()
        paths.database().unlink()


@pytest.mark.parametrize("gone", [False, True])
def test_a_proof_that_names_no_row_is_no_damage(garden, home, gone):  # noqa: F811
    """The first builds of this version wrote them so."""
    file = stored(garden.id) / paths.RECORD_NAME
    lines = [json.loads(line) for line in gzip.decompress(file.read_bytes()).splitlines()]
    for line in lines:
        if line["k"] == "proof":
            del line["s"], line["h"]
    file.write_bytes(gzip.compress(b"".join(json.dumps(line).encode() + b"\n" for line in lines)))
    before = record.load(file)
    assert before.events and not before.proofs and record.verify(file.parent) == []
    if gone:
        garden.main.path.unlink()
        garden.write("tool-results/new.txt", "new")
    else:
        garden.main.prompt("More")
    assert [result.status for result in library.scan().results] == ["updated"]
    assert record.verify(file.parent) == [] and not list(file.parent.glob("damaged-*"))
    assert {event.h for event in before.events} <= {event.h for event in record.load(file).events}


def test_an_image_that_no_transcript_holds_any_more_is_no_reason_to_write_the_record_again(garden, home):  # noqa: F811
    garden.main.prompt([image()])
    garden.digger.prompt([image(png(5))], origin="coordinator")
    library.scan()
    garden.digger.path.unlink()
    library.scan()
    directory = stored(garden.id)
    kept, before = files(directory), rows()
    pictures = {path.read_bytes(): path for path in (directory / "files").iterdir()}
    for picture in pictures.values():
        damage(picture)
    for _ in range(3):
        result, = library.scan(force=True).results
        lost = pictures[png(5)]
        assert result.status == "incomplete" and result.error == f"files/{lost.name} is damaged, and no transcript in reach holds it"
        assert pictures[png()].read_bytes() == png() and files(directory) == kept
        assert [(row.record_sha256, row.prompts) for row in rows()] == [(row.record_sha256, row.prompts) for row in before]
    assert library.scan().results == []


def test_without_a_page_what_can_be_read_of_a_damaged_record_is_better_than_nothing(garden):
    for _ in range(300):
        garden.main.note("mode", mode=garden.name(150))  # so that the damage comes behind what was said
    library.scan()
    garden.digger.path.unlink()
    library.scan()
    directory = stored(garden.id)
    damage(directory / paths.RECORD_NAME, "cut")
    damaged = (directory / paths.RECORD_NAME).read_bytes()
    garden.main.path.unlink()
    (directory / paths.DETAIL_NAME).unlink()
    assert [result.status for result in library.scan(force=True).results] == ["incomplete"]
    assert record.verify(directory) == [] and "Plant beans" in (directory / paths.DETAIL_NAME).read_text() and found("Plant beans")
    assert damaged in {path.read_bytes() for path in directory.glob("damaged-*")}


@pytest.mark.parametrize("harm", ["cut", "zeros"])
@pytest.mark.parametrize("all_gone", [True, False])
def test_with_a_damaged_page_too_everything_stays_as_it_is(garden, harm, all_gone):
    garden.main.path.unlink()
    if all_gone:
        garden.digger.path.unlink()
        for path in garden.dir.rglob("*.json"):
            path.unlink()
    library.scan()
    directory = stored(garden.id)
    damage(directory / paths.RECORD_NAME, harm)
    damage(directory / paths.DETAIL_NAME)
    before = files(directory)
    result, = library.scan(force=True).results
    assert result.status == "failed" and "shows everything" not in result.error and files(directory) == before
    assert found("Plant beans")


def problems():
    return [one.text for one in doctor._records() if one.state == doctor.PROBLEM]


@pytest.mark.parametrize("harm", HARM)
@pytest.mark.parametrize("page_harm", ["none", "cut", "missing"])
@pytest.mark.parametrize("gone", ["nothing", "main", "digger", "everything"])
def test_doctor_promises_a_repair_exactly_where_one_happens(garden, harm, page_harm, gone):
    if gone == "everything":
        garden.main.path.unlink()
        shutil.rmtree(garden.dir)
    elif gone != "nothing":
        getattr(garden, gone).path.unlink()
    library.scan()
    directory = stored(garden.id)
    damage(directory / paths.RECORD_NAME, harm)
    if page_harm != "none":
        damage(directory / paths.DETAIL_NAME, page_harm)
    before, (told,) = files(directory), problems()
    library.scan(force=True)
    if "--force" in told:
        assert files(directory) != before and problems() == []
        return
    assert files(directory) == before and problems() == [told] and "cannot be recorded again" in told
    if page_harm == "missing" and gone == "everything":
        assert told.endswith(f" If no other folder of Claude Code's does, `chronicle delete {garden.id}` removes what is left of it.")
        assert not library.remove([garden.id]) and problems() == []
        return
    assert "delete" not in told and ("still shows everything" in told) == (page_harm == "none")


@pytest.fixture(params=["moved", "closed", "elsewhere"])
def away(request, monkeypatch):
    """Takes the transcripts of all sessions out of reach, or brings them back."""
    root = paths.claude_root()
    folder, aside = root / "projects", root / "unmounted"

    def move(back=False):
        if request.param == "moved":
            (aside if back else folder).rename(folder if back else aside)
        elif request.param == "closed":
            folder.chmod(0o755 if back else 0)
        else:
            monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(root if back else root / "another"))

    yield move
    if request.param == "closed":
        folder.chmod(0o755)


@pytest.mark.parametrize("harm", HARM)
@pytest.mark.parametrize("page_harm", ["none", "cut", "missing"])
@pytest.mark.parametrize("tried", [False, True])
def test_transcripts_that_are_out_of_reach_are_not_taken_for_lost(garden, away, harm, page_harm, tried):
    """The folder may be on a disk that is not mounted. What the user is told then must not cost what comes back with it."""
    directory = stored(garden.id)
    whole = record.load(directory / paths.RECORD_NAME)
    damage(directory / paths.RECORD_NAME, harm)
    if page_harm != "none":
        damage(directory / paths.DETAIL_NAME, page_harm)
    away()
    told, = problems()
    folder = paths.claude_root() / "projects"
    assert f"{folder} cannot be read, so Claude Code's files are out of reach. Once they are back, `chronicle process --force" in told
    assert "delete" not in told and ("Until then detail.html still shows everything." in told) == (page_harm == "none")
    if tried:
        before = files(directory)
        library.scan(force=True)
        assert set(before.values()) <= {path.read_bytes() for path in directory.iterdir() if path.is_file()}
    away(back=True)
    library.scan(force=True)
    again = record.load(directory / paths.RECORD_NAME)
    assert problems() == [] and {event.h for event in again.events} == {event.h for event in whole.events}
    assert found("Dug.") and (directory / paths.DETAIL_NAME).exists()


def test_a_picture_whose_transcript_is_out_of_reach_is_not_called_lost(garden, away):
    garden.main.prompt([image()])
    library.scan()
    picture, = (stored(garden.id) / "files").iterdir()
    damage(picture)
    away()
    told, = problems()
    assert "out of reach. Once they are back" in told and not re.search("still shows everything|No transcript|delete", told)
    away(back=True)
    library.scan(force=True)
    assert picture.read_bytes() == png() and problems() == []


def test_what_can_be_done_from_the_record_alone_needs_no_transcript(garden, away):
    damage(stored(garden.id) / paths.DETAIL_NAME)
    away()
    told, = problems()
    assert told.endswith("detail.html is damaged or missing. `chronicle process --force --no-summaries` repairs it.")
    library.scan(force=True)
    assert problems() == []


@pytest.mark.parametrize("page_harm", ["none", "missing"])
@pytest.mark.parametrize("harm", HARM)
def test_no_repair_is_promised_for_a_session_that_is_left_out_and_gone(garden, harm, page_harm):
    settings.save("skip_projects", [garden.project])
    garden.main.path.unlink()
    shutil.rmtree(garden.dir)
    directory = stored(garden.id)
    damage(directory / paths.RECORD_NAME, harm)
    if page_harm != "none":
        damage(directory / paths.DETAIL_NAME, page_harm)
    before, (told,) = files(directory), problems()
    assert told.endswith("The setting skip_projects leaves this session out, so it is not repaired.")
    library.scan(force=True)
    assert files(directory) == before


@pytest.mark.parametrize("harm", HARM)
def test_a_damaged_record_of_a_session_that_is_left_out_fails_no_run_while_its_page_is_whole(garden, harm):
    settings.save("skip_projects", [garden.project])
    directory = stored(garden.id)
    damage(directory / paths.RECORD_NAME, harm)
    before = files(directory)
    for force in (False, True, False):
        assert process.look(process.discover(), settings.load(), force) == ([], 0, 0)
        assert library.scan(force=force).results == [] and files(directory) == before
    told, = problems()
    assert told.endswith("The setting skip_projects leaves this session out, so it is not repaired.")
    (directory / paths.DETAIL_NAME).unlink()
    assert [result.status for result in library.scan().results] == (["failed"] if harm != "missing" else [])


@pytest.mark.parametrize("gone", [False, True])
@pytest.mark.parametrize("harm", ["cut", "one byte", "missing", "older"])
def test_the_page_of_a_session_that_is_left_out_is_repaired_as_doctor_says(garden, harm, gone):
    """`older` is what a capture leaves that was cut off when it had written only the record."""
    directory = stored(garden.id)
    kept, detail = directory / paths.RECORD_NAME, directory / paths.DETAIL_NAME
    older, known = detail.read_bytes(), record.sha256(directory)
    garden.main.prompt("Water them")
    library.scan()
    whole, recorded = detail.read_bytes(), kept.read_bytes()
    if harm != "older":
        damage(detail, harm)
    else:
        detail.write_bytes(older)
        os.utime(detail, (kept.stat().st_mtime - 1,) * 2)
        with db.connect() as conn, db.writing(conn):
            conn.execute("UPDATE sessions SET record_sha256 = ?", (known,))
    settings.save("skip_projects", [garden.project])
    if gone:
        garden.main.path.unlink()
        shutil.rmtree(garden.dir)
    told, = problems()
    assert told.endswith("`chronicle process --force --no-summaries` repairs it.")
    library.scan(force=True)
    assert problems() == [] and (detail.read_bytes(), kept.read_bytes()) == (whole, recorded)


@pytest.mark.parametrize("harm", ["zeros", "empty", "missing"])
@pytest.mark.parametrize("page_harm", ["zeros", "no index", "missing"])
@pytest.mark.parametrize("force", [True, False])
def test_when_nothing_says_what_there_was_it_is_all_kept_beside_the_new_record(garden, harm, page_harm, force):
    garden.main.path.unlink()
    library.scan()
    directory, detail = stored(garden.id), stored(garden.id) / paths.DETAIL_NAME
    damage(directory / paths.RECORD_NAME, harm)
    if page_harm == "no index":  # what stands before it still shows what was said
        detail.write_bytes(detail.read_bytes().partition(b'id="index"')[0])
        assert b"Plant beans" in detail.read_bytes()
    else:
        damage(detail, page_harm)
    before = files(directory)
    assert remains.only_here(rows()[0]) == "some"
    result, = library.scan(force=force).results
    assert result.status == "incomplete" and "nothing says any more what it held. Beside the new one are damaged-" in result.error
    assert set(before.values()) <= {path.read_bytes() for path in directory.glob("damaged-*")}
    assert record.verify(directory) == [] and library.scan(force=True).results == library.scan().results == []


def test_a_page_says_what_its_record_was_made_from(garden):
    detail = stored(garden.id) / paths.DETAIL_NAME
    assert page.sources(detail) == record.load(detail.with_name(paths.RECORD_NAME)).sources
    assert {node["id"] for _, node in page.nodes(detail)} > {hit.ref for hit in library.index(db.search, "beans")}
    whole = detail.read_bytes()
    place = whole.index(b"data-seg=") + 200
    detail.write_bytes(whole[:place] + b"??" + whole[place + 2:])
    assert page.sources(detail) and next(page.nodes(detail))[0] != "main"  # each block can be read on its own
    place = whole.index(b'id="index"') + 200
    detail.write_bytes(whole[:place] + b"??" + whole[place + 2:])
    assert page.sources(detail) is None and next(page.nodes(detail))[0] == "main"
    assert page.sources(detail.with_name("other.html")) is None
