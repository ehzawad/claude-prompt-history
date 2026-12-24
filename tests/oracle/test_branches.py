"""Which rows of a transcript the user went back from. Each row is written `name kind above`."""

from __future__ import annotations

import json

import pytest

import invented
from invented import text
from rawsession import Session, inventory

BEGIN = ["1 prompt -", "2 reply 1", "3 prompt 2", "4 reply 3"]


def as_row(name: str, kind: str, above: str) -> dict:
    row = {"uuid": name, "parentUuid": None if above == "-" else above, "timestamp": "2030-01-02T03:04:05.000Z"}
    if kind == "prompt":
        return {**row, "type": "user", "promptSource": "typed", "message": {"role": "user", "content": f"Prompt {name}"}}
    if kind == "result":
        result = {"type": "tool_result", "tool_use_id": f"toolu_{above}", "content": "Done"}
        return {**row, "type": "user", "message": {"role": "user", "content": [result]}}
    if kind == "remark":
        return {**row, "type": "system", "subtype": "informational", "content": "A remark", "level": "info"}
    if kind == "noted":
        return {"type": "last-prompt", "lastPrompt": "Any", "leafUuid": above}
    message, _, block = kind.partition("/")
    said = {"type": "tool_use", "id": f"toolu_{name}", "name": "Bash", "input": {}} if block == "call" else text("Said")
    return {**row, "type": "assistant", "message": {
        "id": f"msg_{name}" if message == "reply" else message, "role": "assistant", "content": [said]}}


@pytest.mark.parametrize("rows, left", [
    ([], ""),
    (["5 prompt 2", "6 reply 5"], "3 4"),
    (["5 prompt 2", "6 reply 5", "7 remark 4"], "3 4 7"),
    (["5 prompt 2", "6 reply 5", "7 remark 1"], "3 4"),
    (["5 reply 3"], "4"),
    (["5 reply 3", "6 remark 4", "7 prompt 5"], "4 6"),
    (["5 prompt 2", "6 reply 5", "- noted 4"], "5 6"),
    (["5 prompt 2", "6 reply 5", "- noted 4", "7 prompt 4"], "5 6"),
    (["5 prompt 2", "6 reply 5", "- noted 2"], "3 4"),
    (["- noted 2", "5 prompt 4"], ""),
    (["5 prompt -", "6 reply 5"], "1 2 3 4"),
    (["5 m/call 4", "6 m/call 5", "7 result 5", "8 result 6", "9 reply 8"], ""),
    (["5 m/call 4", "6 m/call 5", "7 result 5", "8 result 6", "9 prompt 2"], "3 4 5 6 7 8"),
    (["5 m 4", "6 m/call 5", "7 prompt 5", "8 reply 7"], "6"),
    (["5 prompt 2", "6 reply 5", "7 prompt 4", "8 reply 7"], "5 6"),
    (["5 prompt 2", "6 reply 5", "7 prompt 4", "- noted 7"], "5 6"),
    (["5 remark 2", "6 prompt 5", "7 reply 4"], "6"),
    (["5 prompt 2", "- noted 3"], "5"),
    (["5 prompt lost", "6 reply 5"], ""),
    (["5 prompt lost", "6 reply 5", "7 prompt 4"], ""),
    (["5 remark 3", "6 remark lost"], ""),
], ids=str)
def test_what_the_user_went_back_from(rows, left, tmp_path):
    path = tmp_path / "project" / f"{invented.SESSION}.jsonl"
    path.parent.mkdir()
    path.write_text("".join(json.dumps(as_row(*row.split())) + "\n" for row in BEGIN + rows))
    [source] = Session(inventory([path])).sources.values()
    assert " ".join(row.uuid for row in source.rows if row.branch == "rewound") == left
