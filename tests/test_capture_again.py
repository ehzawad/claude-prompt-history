import gzip
import json
import os
import shutil
from dataclasses import replace

import pytest

from chronicle import paths, record, redact, sources
from tests.support import sessions
from tests.support.sessions import call, image, png


@pytest.fixture
def home(tmp_path):
    return sessions.Home(tmp_path)


@pytest.fixture
def out(tmp_path):
    return tmp_path / "out"


def capture(home, out, **options):
    session, = sources.discover(home.root, home.tasks)
    return record.capture(session, out, **options)


def loaded(out):
    assert record.verify(out) == []
    return record.load(out / paths.RECORD_NAME)


def prompts(out):
    """(text, is old) of each main transcript row, in stored order."""
    return [(event.row["message"]["content"], event.old) for event in loaded(out).events
            if isinstance(event.row, dict) and event.row.get("type") == "user"]


def rewrite(path, change):
    """Replace a file's lines, as a program that writes a new file does."""
    lines = change(path.read_bytes().splitlines(keepends=True))
    new = path.with_suffix(".new")
    new.write_bytes(b"".join(lines))
    os.replace(new, path)


def talk(home, *words):
    made = home.session()
    for word in words:
        made.main.prompt(word)
    return made


def test_nothing_new_writes_nothing(home, out):
    sessions.everything(home)
    first = capture(home, out)
    before = (out / paths.RECORD_NAME).stat()
    again = capture(home, out)
    assert (again.status, again.capture) == ("unchanged", first.capture)
    after = (out / paths.RECORD_NAME).stat()  # without the time it was read
    assert (after.st_ino, after.st_mtime_ns, after.st_size) == (before.st_ino, before.st_mtime_ns, before.st_size)
    assert capture(home, out, force=True).capture == 2


SIGNING = "q8Zt4Lw9Xv2K"


def spaced(lines):
    """The same rows as another program writes them."""
    return [json.dumps(json.loads(line)).encode() + b"\n" for line in lines]


def without(*words):
    return lambda lines: [line for line in lines if not any(word.encode() in line for word in words)]


def kept_secret(out, *secrets):
    stored = gzip.decompress((out / paths.RECORD_NAME).read_bytes()).decode()
    assert [secret for secret in secrets if secret in stored] == []
    return stored


@pytest.mark.parametrize("secret", [SIGNING, "q8Zt+4Lw9/Xv2K==", "ab-Zt4Lw9-Xv2K.77", 'q8Zt\\4Lw9"Xv2K'])
def test_a_value_stays_masked_when_the_transcript_that_told_of_it_is_gone(home, out, secret):
    made = sessions.small(home)
    helper = made.agent(made.main.reply(call("Agent", prompt="Look"))[0])
    looked, = helper.reply(call("Read", file_path="/work/.env"))
    helper.result(looked, f"SIGNING={secret}\nBEDS=north")
    helper.reply("Read.")
    made.main.prompt(f"It signs with {secret} now")
    capture(home, out)
    in_json = json.dumps(secret)[1:-1]
    assert "It signs with [redacted:sensitive-file] now" in kept_secret(out, secret, in_json)
    helper.path.unlink()
    made.main.prompt(f"Again: {secret}")
    wrote, = made.main.reply(call("Bash", command=f"sign <<EOF\n{secret}\nEOF"))
    made.main.result(wrote, json.dumps({"signed": f"with\n{secret}"}))
    capture(home, out)
    assert "Again: [redacted:sensitive-file]" in kept_secret(out, secret, in_json)
    rewrite(made.main.path, spaced)
    made.main.prompt(f"And again: {secret}, beds in rows")
    capture(home, out)
    assert "And again: [redacted:sensitive-file], beds in rows" in kept_secret(out, secret, in_json)


KEYS = [f"sk-ant-api03-{letter * 92}" for letter in "ab"]
LEAK = "/work/garden/.zshrc:1:export GARDEN_KEY='{}'\n/work/garden/.zshrc:2:export SHED_KEY='{}'"  # short once it is masked


def leak(transcript, text):
    shown, = transcript.reply(call("Bash", command="grep KEY .zshrc"))
    transcript.result(shown, text, structured={"stdout": text, "stderr": "", "interrupted": False, "isImage": False})


@pytest.mark.parametrize("lost", ["agent", "main"])
def test_the_number_of_masked_secrets_does_not_depend_on_what_was_lost(home, out, tmp_path, lost):
    made = talk(home, "Look for keys")
    helper = made.agent(made.main.reply(call("Agent", prompt="Search"))[0])
    leaks = LEAK.format(*KEYS), LEAK.format(*KEYS) + " and so on" * 20, f"export KEY='{KEYS[0]}'"
    for transcript in (made.main, helper):
        for text in leaks:
            leak(transcript, text)
        transcript.reply("The mark [redacted:anthropic-key] stands for a key.")
    first = capture(home, out).redactions
    assert first == {"anthropic-key": 2 + 2 + 2 * 2}  # a long text counts once, a short one wherever it stands
    path = made.dir / "subagents" if lost == "agent" else made.main.path
    for _ in range(2):
        path.rename(tmp_path / "away")
        assert capture(home, out).redactions == first
        (tmp_path / "away").rename(path)
        assert capture(home, out).redactions == first
    assert capture(home, out, force=True).redactions == loaded(out).redactions == first
    path.rename(tmp_path / "away")
    left = helper if lost == "main" else made.main
    for text in leaks[:2]:
        leak(left, text)  # which is known already
    leak(left, "export NEW='sk-ant-api03-" + "c" * 92 + "'\n" + "and so on\n" * 20)
    for returns in (False, True):
        if returns:
            (tmp_path / "away").rename(path)
        assert capture(home, out).redactions == {"anthropic-key": 9}
    assert capture(home, tmp_path / "from the start").redactions == {"anthropic-key": 9}


def test_what_a_call_showed_stays_masked_when_the_call_is_gone(home, out):
    made = home.session()
    made.main.prompt("Which pin is it?")
    shown, = made.main.reply(call("Bash", command="cat .env"))
    made.main.result(shown, "PIN=tulip")
    looked, = made.main.reply(call("Bash", command="grep -rn PIN ."))
    made.main.result(looked, ".env:3:PIN=tulip\nbeds.md:4:PIN the rows")
    saved, = made.main.reply(call("Bash", command="cat app/.env"))
    made.main.persisted(saved, "PIN=tulip\n" * 5000)
    made.main.row({"type": "user", "uuid": "in", "message": {"role": "user", "content": "<bash-input>cat .env</bash-input>"}})
    made.main.row({"type": "user", "uuid": "out", "message": {"role": "user", "content": "<bash-stdout>PIN=tulip</bash-stdout><bash-stderr></bash-stderr>"}})
    made.main.reply("Seen.")
    capture(home, out)
    kept_secret(out, "tulip")
    rewrite(made.main.path, without("cat .env", "grep -rn", "cat app/.env"))
    rewrite(made.main.path, spaced)
    for _, file in sorted((file.stat().st_size, file) for file in made.main.path.with_suffix("").rglob("*.txt")):
        file.write_text(file.read_text() + "PIN=tulip\n")
    capture(home, out)
    assert "beds.md:4:PIN the rows" in kept_secret(out, "tulip")


def test_a_record_does_not_hold_what_it_masks(home, out):
    made = home.session()
    shown, = made.main.reply(call("Read", file_path="/work/.env"))
    made.main.result(shown, f"SIGNING={SIGNING}")
    capture(home, out)
    kept_secret(out, SIGNING, "q8Zt")
    assert loaded(out).header["hidden"]["calls"] == {shown.id: "whole"}
    assert len(loaded(out).header["hidden"]["values"]) == 1


def test_the_rows_of_a_request_are_known_also_when_they_left_their_file(home, out):
    made = sessions.small(home)
    helper = made.agent(made.main.reply(call("Agent", prompt="Dig"))[0])
    helper.reply("Dug.")
    capture(home, out)

    def proofs():
        stored = loaded(out)
        known = {(event.source, event.h) for event in stored.events}
        assert all((source, h) in known for (source, _), proof in stored.proofs.items() for place in proof.sent for h in place)
        return [proof for _, proof in sorted(stored.proofs.items(), key=lambda one: one[1].request)]

    before = proofs()
    assert len(before) == 4 and all(all(proof.sent) for proof in before)
    helper.path.unlink()
    rewrite(made.main.path, lambda lines: lines[4:])
    for _ in range(2):
        capture(home, out)
        assert proofs() == before
        made.main.note("mode", mode="default")


def test_a_touched_file_is_unchanged_but_one_changed_byte_is_not(home, out):
    made = talk(home, "one", "two")
    capture(home, out)
    made.main.path.touch()
    assert capture(home, out).status == "unchanged"
    data = made.main.path.read_bytes()
    made.main.path.write_bytes(data.replace(b'"two"', b'"tWo"'))
    assert capture(home, out).status == "written"
    assert prompts(out) == [("one", False), ("two", True), ("tWo", False)]


def test_appended_rows_are_added(home, out):
    made = sessions.small(home)
    before = capture(home, out)
    made.main.prompt("More?")
    made.main.reply("Yes.")
    after = capture(home, out)
    assert (after.capture, after.old, after.events - before.events) == (2, 0, 3)
    assert loaded(out).sources[0]["state"] == "present"
    assert after.proofs == {"verified": 3}


def test_a_torn_last_row_is_replaced_by_the_whole_one(home, out):
    made = talk(home, "one")
    whole = made.main.path.read_bytes().replace(b'"one"', b'"two"')
    with open(made.main.path, "ab") as file:
        file.write(whole[:80])
    assert len(loaded_rows := capture(home, out).sources[0]["bad_rows"]) == 1, loaded_rows
    with open(made.main.path, "ab") as file:
        file.write(whole[80:])
    result = capture(home, out)
    assert (result.events, result.old, result.sources[0]["bad_rows"]) == (2, 0, [])
    assert prompts(out) == [("one", False), ("two", False)]


def test_a_transcript_trimmed_from_the_head_keeps_its_head(home, out):
    made = talk(home, "one", "two", "three")
    capture(home, out)
    rewrite(made.main.path, lambda lines: lines[2:])
    made.main.prompt("four")
    result = capture(home, out)
    assert (result.rows, result.events, result.old, result.sources[0]["state"]) == (2, 4, 2, "rewritten")
    assert prompts(out) == [("one", True), ("two", True), ("three", False), ("four", False)]


def test_a_transcript_rewritten_in_the_middle_keeps_the_place_of_each_row(home, out):
    made = talk(home, "one", "two", "three", "four")
    capture(home, out)
    rewrite(made.main.path, lambda lines: [lines[0], lines[3]])
    capture(home, out)
    made.main.prompt("five")
    result = capture(home, out)
    assert prompts(out) == [("one", False), ("two", True), ("three", True), ("four", False), ("five", False)]
    assert (result.old, result.sources[0]["state"]) == (2, "rewritten")


def test_equal_rows_are_counted_not_merged(home, out):
    made = home.session()
    row = {"type": "mode", "mode": "plan"}
    for _ in range(3):
        made.main.row(row)
    capture(home, out)
    rewrite(made.main.path, lambda lines: lines[:1])
    assert (capture(home, out).events, loaded(out).events[-1].old) == (3, True)
    made.main.row(row)
    result = capture(home, out)
    assert (result.rows, result.events, result.old) == (2, 3, 1)


def test_rows_that_come_back_are_no_longer_old(home, out):
    made = talk(home, "one", "two", "three")
    whole = made.main.path.read_bytes()
    capture(home, out)
    rewrite(made.main.path, lambda lines: lines[:1])
    assert capture(home, out).old == 2
    made.main.path.write_bytes(whole)
    capture(home, out)
    assert prompts(out) == [("one", False), ("two", False), ("three", False)]


def test_a_torn_row_of_a_rewritten_transcript_is_replaced_too(home, out):
    made = talk(home, "one", "two")
    capture(home, out)
    rewrite(made.main.path, lambda lines: lines[1:])
    whole = made.main.path.read_bytes().replace(b'"two"', b'"three"')
    with open(made.main.path, "ab") as file:
        file.write(whole[:80])
    capture(home, out)
    with open(made.main.path, "ab") as file:
        file.write(whole[80:])
    assert capture(home, out).old == 1
    assert prompts(out) == [("one", True), ("two", False), ("three", False)]


def test_a_vanished_file_stays_in_every_later_record(home, out):
    made = sessions.everything(home)
    first = capture(home, out)
    shutil.rmtree(made.dir)
    shutil.rmtree(home.tasks)
    for number in (2, 3):
        result = capture(home, out, force=True)
        assert (result.capture, result.events, result.rows + result.old) == (number, first.events, first.events)
        assert (result.proofs, result.values) == (first.proofs, first.values)
    assert capture(home, out).status == "unchanged"
    states = [source["state"] for source in loaded(out).sources]
    assert states.count("present") == 1 and states.count("gone") == len(states) - 1


def test_a_vanished_file_still_tells_which_rows_were_taken_out_of_it_before(home, out):
    made = talk(home, "one", "two", "three")
    made.write("tool-results/x.txt", "kept words")
    capture(home, out)
    rewrite(made.main.path, lambda lines: lines[:1] + lines[2:])
    capture(home, out)
    whole = made.main.path.read_bytes()
    made.main.path.unlink()
    for _ in range(2):
        assert capture(home, out, force=True).old == 3
        assert prompts(out) == [("one", False), ("two", True), ("three", False)]
    made.main.path.write_bytes(b"".join(whole.splitlines(keepends=True)[:1]))
    assert capture(home, out).old == 2
    assert prompts(out) == [("one", False), ("two", True), ("three", True)]


def test_a_session_whose_files_are_all_gone_keeps_its_record(home, out):
    made = sessions.small(home)
    first = capture(home, out)
    session, = sources.discover(home.root, home.tasks)
    made.main.path.unlink()
    result = record.capture(sources.refresh(session), out)
    assert (result.status, result.rows, result.old) == ("written", 0, first.events)
    assert record.capture(sources.refresh(session), out).status == "unchanged"


def test_images_of_vanished_files_stay(home, out):
    made = home.session()
    made.main.prompt("x")
    made.write("subagents/agent-a1.jsonl", json.dumps({"type": "user", "message": {"content": [image()]}}) + "\n")
    capture(home, out)
    shutil.rmtree(made.dir)
    capture(home, out)
    kept = loaded(out).events[-1]
    assert (out / kept.row["message"]["content"][0]["source"]["data"].name).read_bytes() == png()


def test_a_file_that_returns_is_present_again(home, out, tmp_path):
    made = sessions.everything(home)
    first = capture(home, out)
    shutil.move(made.dir, tmp_path / "away")
    capture(home, out)
    shutil.move(tmp_path / "away", made.dir)
    result = capture(home, out)
    assert (result.events, result.old) == (first.events, 0)
    assert {source["state"] for source in result.sources} == {"present"}


def test_a_session_moved_to_another_project_is_the_same_session(home, out):
    made = sessions.everything(home)
    first = capture(home, out)
    moved = home.projects / "-work-shed"
    moved.mkdir()
    shutil.move(made.main.path, moved)
    shutil.move(made.dir, moved)
    result = capture(home, out)
    assert (result.status, result.events, result.old, len(result.sources)) == (
        "written", first.events, 0, len(first.sources))
    assert loaded(out).header["project"] == "-work-shed"


def test_background_output_that_vanished_between_captures_is_kept(home, out):
    made = sessions.small(home)
    capture(home, out)
    output = made.task_output("b7", "from the background\n")
    sources.stash(sources.discover(home.root, home.tasks)[0], out)
    output.unlink()
    assert capture(home, out).status == "written"
    assert not (out / sources.STASH_NAME).exists()
    assert [event.row for event in loaded(out).events][-1] == "from the background\n"
    result = capture(home, out)
    assert result.events == len(loaded(out).events) and loaded(out).events[-1].row == "from the background\n"


def test_a_new_redaction_version_masks_what_is_already_stored(home, out, monkeypatch):
    made = home.session()
    made.main.prompt("a code word: marigold " + "and more words " * 30)
    made.main.prompt("short marigold")
    capture(home, out)
    made.main.path.write_text("")
    monkeypatch.setattr(redact, "VERSION", 2)
    collect = record.sensitive.collect
    monkeypatch.setattr(record.sensitive, "collect", lambda *given: replace(collect(*given), values={"marigold"}))
    result = capture(home, out)
    assert (result.status, result.old) == ("written", 2)
    assert b"marigold" not in gzip.decompress((out / paths.RECORD_NAME).read_bytes())
    assert result.redactions == {"sensitive-file": 2}
    monkeypatch.undo()
    assert capture(home, out, force=True).redactions == {"sensitive-file": 2}


def test_escaped_keys_survive_being_copied_from_record_to_record(home, out):
    made = home.session()
    rows = [{"$v": "a" * 64}, {"$$v": "b"}, {"x": {"$omitted": "x", "bytes": 1}}, {"x": [{"$v": "words " * 60}]}]
    for row in rows:
        made.main.row(row)
    capture(home, out)
    made.main.path.unlink()
    session = sources.Session(made.id, made.project, (), home.root, home.tasks)
    for _ in range(3):
        record.capture(session, out, force=True)
        assert [event.row for event in loaded(out).events] == rows


# --- Files that change while they are read ---

def during_reading(monkeypatch, action, times=1):
    """Run `action` after the files are read and before they are looked at again."""
    real, left = record._Capture.read_all, [times]

    def read_all(self):
        real(self)
        if left[0]:
            left[0] -= 1
            action()

    monkeypatch.setattr(record._Capture, "read_all", read_all)


def test_a_file_that_grows_once_is_read_again(home, out, monkeypatch):
    made = talk(home, "one")
    during_reading(monkeypatch, lambda: made.main.prompt("two"))
    result = capture(home, out)
    assert (result.open, result.events) == (False, 2)


def test_a_file_that_keeps_growing_is_stored_as_open(home, out, monkeypatch):
    made = talk(home, "one")
    during_reading(monkeypatch, lambda: made.main.prompt("more"), times=99)
    result = capture(home, out)
    assert (result.status, result.open, result.events) == ("written", True, record.TRIES)
    monkeypatch.undo()
    assert capture(home, out).open is False


def test_a_slow_read_of_a_growing_file_is_not_repeated(home, out, monkeypatch):
    made = talk(home, "one")
    monkeypatch.setattr(record, "SLOW_SECONDS", -1)
    during_reading(monkeypatch, lambda: made.main.prompt("more"), times=99)
    assert (capture(home, out).events, capture(home, out).open) == (1, True)


def test_a_file_rewritten_during_every_try_leaves_the_last_record(home, out, monkeypatch):
    made = talk(home, "one", "two", "three")
    capture(home, out)
    before = (out / paths.RECORD_NAME).read_bytes()
    made.main.prompt("four")
    during_reading(monkeypatch, lambda: rewrite(made.main.path, lambda lines: lines[1:] + lines[:1]), times=99)
    assert capture(home, out).status == "busy"
    assert (out / paths.RECORD_NAME).read_bytes() == before
    assert [path.name for path in out.iterdir() if path.name.startswith(".")] == []
    monkeypatch.undo()
    assert capture(home, out).events == 4


def test_a_file_that_vanishes_during_the_capture(home, out, monkeypatch):
    made = sessions.everything(home)
    first = capture(home, out)
    made.main.prompt("more")
    during_reading(monkeypatch, lambda: shutil.rmtree(made.dir))
    result = capture(home, out)
    assert (result.status, result.open, result.events) == ("written", False, first.events + 1)


def test_a_file_that_cannot_be_read_is_reported_and_its_rows_stay(home, out):
    made = sessions.small(home)
    extra = made.write("tool-results/x.txt", "kept words")
    capture(home, out)
    extra.chmod(0)
    made.main.prompt("more")
    result = capture(home, out)
    assert result.status == "written" and "Permission denied" in result.problems[0]
    assert "kept words" in [event.row for event in loaded(out).events]


# --- A damaged record ---

def test_a_record_cut_in_the_middle_is_set_aside_and_what_it_says_is_kept(home, out):
    made = home.session()
    # Enough different text that the rows are spread over the whole file.
    for number in range(400):
        made.main.prompt(made.name(700))
    made.main.prompt("last")
    first = capture(home, out)
    path = out / paths.RECORD_NAME
    data = path.read_bytes()
    path.write_bytes(data[: len(data) // 2])
    made.main.path.write_text("")
    result = capture(home, out)
    assert result.status == "written" and result.problems
    assert 0 < result.old < first.events
    saved, = out.glob("damaged-*")
    assert saved.read_bytes() == data[: len(data) // 2] and saved.stat().st_mode & 0o777 == 0o600
    assert loaded(out).events[0].old


@pytest.mark.parametrize("content", [b"", b"text", gzip.compress(b"[]\n"), gzip.compress(b'{"k":"header"}\n{"k":"end"}\n')])
def test_a_record_that_makes_no_sense_is_replaced(home, out, content):
    sessions.small(home)
    first = capture(home, out)
    (out / paths.RECORD_NAME).write_bytes(content)
    result = capture(home, out)
    assert (result.status, result.events) == ("written", first.events)
    assert record.verify(out) == []


def test_a_deleted_file_store_is_filled_again(home, out):
    talk(home).main.prompt([image()])
    capture(home, out)
    shutil.rmtree(out / "files")
    capture(home, out, force=True)
    assert record.verify(out) == []
