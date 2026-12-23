import json

import pytest

from chronicle import rows
from chronicle.prompts import Prover
from tests.support import sessions
from tests.support.sessions import call, image, text


def prove(path, sent=None):
    """(result, why) of each request in a file; `sent` gets the rows of each message a request added."""
    found, numbers = [], {}
    with open(path, "rb") as handle, open(path, "rb") as again:
        def read_row(offset):
            again.seek(offset)
            return rows.parse(again.readline().rstrip(b"\n"))[0]

        prover = Prover(read_row)
        for number, (start, _, line) in enumerate(rows.lines(handle, path.stat().st_size), 1):
            numbers[start] = number
            row, _ = rows.parse(line)
            proof = prover.row(row, start, len(line)) if isinstance(row, dict) else None
            if proof:
                found.append(proof[1:])
                places = prover.sent(row)
                if sent is not None:
                    sent.append([place and [numbers[offset] for offset in place] for place in places])
    return found


def edit(path, change):
    """Rewrite a transcript with `change` applied to each row; None drops the row."""
    kept = [change(json.loads(line)) for line in path.read_bytes().splitlines()]
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in kept if row is not None))


@pytest.fixture
def session(tmp_path):
    return sessions.Home(tmp_path).session()


def long_talk(session):
    main = session.main
    main.prompt("First")
    main.reply(call("Bash", command="ls", wire={"command": "ls "}), call("Bash", command="pwd"))
    for made in (row for row in list(main.rows) if isinstance(row, dict) and row["type"] == "assistant"):
        block = made["message"]["content"][0]
        main.result(sessions.Call(block["name"], {}, id=block["id"], row_uuid=made["uuid"]), f"out {block['id']}")
    main.midturn("Also this")
    main.reply("Done.")
    main.prompt([image(), text("and this")])
    main.reply("Fine é \U0001f331 \u2028.")
    return main.path


def test_every_shape_of_prompt_is_verified(tmp_path):
    session = sessions.everything(sessions.Home(tmp_path))
    transcripts = [p for p in session.home.projects.rglob("*.jsonl") if p.name != "journal.jsonl"]
    results = [result for path in transcripts for result in prove(path)]
    assert len(results) > 30 and set(results) == {("verified", "")}


def test_each_message_sent_is_traced_to_its_rows(session):
    main = session.main

    def rows_of(*wanted):
        return [number for number, row in enumerate(main.rows, 1) if any(row is one for one in wanted)]

    first = main.prompt("Go on")
    made = main.reply("Looking.", call("Bash", command="ls"), call("Bash", command="pwd"))
    answer = main.rows[-3:]
    results = [main.result(one, one.id) for one in reversed(made)]
    note = main.reminder("Keep it short")
    main.reply("Done.")
    blob = next(row for row in main.rows if row["type"] == "api-request-blob")
    done, again = main.rows[-1], main.prompt("Go on")
    main.reply("Done.")
    twice, third = main.rows[-1], main.prompt("Go on")
    main.last = None
    main.reply("All sent anew.")
    sent = []
    assert prove(main.path, sent) == [("verified", "")] * 4
    assert note["uuid"] and sent == [
        [rows_of(first)],
        [rows_of(*answer), rows_of(*results), rows_of(blob)],
        [rows_of(done), rows_of(again)],
        [rows_of(first), rows_of(*answer), rows_of(*results), rows_of(blob), rows_of(done), rows_of(again),
         rows_of(twice), rows_of(third)]]


def test_a_message_said_before_a_compaction_is_not_taken_for_a_later_one(session):
    main = session.main
    main.prompt("Go on")
    main.reply("One.")
    main.compact("The story so far")
    main.context[:] = [{"role": "user", "content": [text("The story so far, retold")]}]
    again = main.prompt("Go on")
    main.reply("Two.")
    sent = []
    assert prove(main.path, sent) == [("verified", "")] * 2
    assert sent[1][1] == [main.rows.index(again) + 1]


def test_a_changed_message_is_a_mismatch_and_a_missing_one_unresolved(session):
    path = long_talk(session)
    assert prove(path) == [("verified", "")] * 3

    def other_digest(row):
        return {**row, "requestDigest": "0" * 64} if row.get("keep") else row

    original = path.read_bytes()
    edit(path, other_digest)
    assert prove(path) == [("verified", "")] + [("mismatch", "the rebuilt prompt has another digest")] * 2

    path.write_bytes(original)
    edit(path, lambda row: None if row["type"] == "api-request-blob" else row)
    assert prove(path) == [("verified", ""), ("unresolved", "1 of 4 messages are not in the transcript"),
                           ("unresolved", "1 of 6 messages are not in the transcript")]


def test_a_request_without_its_base_or_shape_is_unresolved(session):
    path = long_talk(session)
    original = path.read_bytes()
    first = next(json.loads(line)["id"] for line in original.splitlines() if b'"api-request"' in line)
    edit(path, lambda row: None if row.get("id") == first else row)
    assert [why for _, why in prove(path)] == ["the request it continues is not in the transcript"] * 2
    path.write_bytes(original)
    edit(path, lambda row: None if row["type"] == "api-request-shape" else row)
    assert {why for _, why in prove(path)} == {"the system prompt and tools are not in the transcript"}


def test_a_blob_whose_hash_is_of_the_listed_form_is_accepted(session):
    path = long_talk(session)

    def unlist(row):
        if row["type"] == "api-request-blob":
            row["message"]["content"] = row["message"]["content"][0]["text"]
        return row

    edit(path, unlist)
    assert prove(path) == [("verified", "")] * 3


def test_a_blob_with_a_wrong_hash_is_not_trusted(session):
    path = long_talk(session)

    def tamper(row):
        if row["type"] == "api-request-blob":
            row["message"]["content"][0]["text"] = "other words"
        return row

    edit(path, tamper)
    assert [result for result, _ in prove(path)] == ["verified", "unresolved", "unresolved"]


def test_messages_are_read_again_when_they_no_longer_fit_in_memory(session, monkeypatch):
    path = long_talk(session)
    monkeypatch.setattr("chronicle.prompts._CACHE_BYTES", 1)
    assert prove(path) == [("verified", "")] * 3


def test_a_retried_request_and_a_new_start(session):
    main = session.main
    main.prompt("One")
    main.reply(answered=False)
    main.reply("Answer.")
    main.prompt("Two")
    main.last = None
    main.reply("Again.", effort="high")
    main.prompt("Three")
    main.reply("Changed effort only.", effort="low")
    assert prove(main.path) == [("verified", "")] * 4


@pytest.mark.parametrize("row", [
    {}, {"id": 5}, {"id": [], "params": {}, "shapeHash": "x"}, {"id": "a", "params": 3, "shapeHash": None, "tail": 1},
    {"id": "a", "params": {}, "tail": [], "keep": -1, "base": "b", "cacheControl": None, "requestDigest": "x"}])
def test_a_malformed_request_is_unresolved_and_does_no_harm(session, row):
    session.main.prompt("One")
    session.main.reply("Answer.")
    session.main.row({"type": "api-request", **row})
    session.main.prompt("Two")
    session.main.reply("Answer.")
    results = prove(session.main.path)
    assert [result for result, _ in results] == ["verified", "unresolved", "verified"]


def test_marks_that_point_nowhere_are_unresolved(session):
    session.main.prompt("One")
    session.main.reply("Answer.")

    def move(row):
        if row["type"] == "api-request":
            row["cacheControl"][-1]["path"] = ["messages", 0, "content", 7]
        return row

    edit(session.main.path, move)
    assert prove(session.main.path) == [("unresolved", "the request row has an unknown form")]


def test_a_transcript_without_requests_has_nothing_to_prove(tmp_path):
    session = sessions.everything(sessions.Home(tmp_path), requests=False)
    assert prove(session.main.path) == []


@pytest.mark.parametrize("odd", [[], {}, 5, None])
def test_a_row_with_an_odd_id_does_no_harm(session, odd):
    main = session.main
    main.linked("assistant", message={"id": odd, "role": "assistant", "content": [text("Hm")]})
    main.rows[-1]["uuid"] = odd
    main.path.write_text(json.dumps(main.rows[-1]) + "\n")
    main.prompt("Plant")
    main.reply("Planted.")
    assert prove(main.path) == [("verified", "")]
