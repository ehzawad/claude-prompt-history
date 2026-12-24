"""The record of a finished page, damaged in one place at a time, and secrets that were not masked."""

from __future__ import annotations

import gzip
import hashlib
import json
import re

import pytest

import invented

from test_oracle import check, copied, correct, with_rows  # noqa: F401
from unmasked import FORMS

LETTERS = "aB3dE5gH7jK9mN2pQ4sT6vW8xY1zC0fL"
SECRETS = {"Anthropic key": "sk-ant-" + LETTERS, "OpenAI key": "sk-" + LETTERS, "GitHub token": "ghp_" + LETTERS + "qR5t",
           "Slack token": "xoxb-" + LETTERS, "AWS key": "AKIA" + "Q7RT2MZX9KLP4WVB", "Google key": "AIza" + LETTERS + "x-Z",
           "web token": f"eyJ{LETTERS}.eyJ{LETTERS}.{LETTERS}",
           "private key": f"-----BEGIN PRIVATE KEY-----\n{LETTERS * 2}\n-----END PRIVATE KEY-----",
           "password in an address": "postgres://somebody:" + "blue7kettle" + "@db.invalid/x",
           "bearer token": "Authorization: Bearer " + LETTERS}


def row_with(items: list[dict], words: str) -> dict:
    return next(item for item in items if item["k"] == "event" and words in json.dumps(item["row"]))


def value_with(items: list[dict], words: str) -> dict:
    return next(item for item in items if item["k"] == "value" and words in item.get("text", ""))


def without_a_row(items):
    items.remove(row_with(items, "Edit it and use"))
    items[-1]["events"] -= 1


def with_other_words(items):
    row_with(items, "Edit it and use")["row"]["message"]["content"] = "Edit it"


def without_a_field(items):
    del row_with(items, "Edit it and use")["row"]["origin"]


def with_a_field_more(items):
    row_with(items, "Edit it and use")["row"]["note"] = "Something"


def with_another_number(items):
    row_with(items, "output_tokens")["row"]["message"]["usage"]["output_tokens"] += 1


def with_a_field_left_out(items):
    row_with(items, "Edit it and use")["row"]["uuid"] = {"$omitted": "account label", "bytes": 36}


def with_a_wrong_size(items):
    left_out = '"$omitted": "thinking signature", "bytes": '
    items[:] = json.loads(json.dumps(items).replace(f"{left_out}3", f"{left_out}4", 1))


def with_another_long_text(items):
    value = value_with(items, "While you worked:")
    old, value["text"] = value["id"], value["text"] + "x"
    value["id"] = hashlib.sha256(value["text"].encode()).hexdigest()
    items[:] = json.loads(json.dumps(items).replace(old, value["id"]))


def with_a_long_text_under_another_hash(items):
    value_with(items, "While you worked:")["text"] += "x"


def without_a_long_text(items):
    items.remove(value_with(items, "While you worked:"))
    items[-1]["values"] -= 1


def with_rows_exchanged(items):
    one, other = row_with(items, "Edit it and use"), row_with(items, "Run the workflow")
    one["n"], other["n"] = other["n"], one["n"]


def with_a_sentence_masked(items):
    row_with(items, "Edit it and use")["row"]["message"]["content"] = "[redacted:named-secret]"


def with_fewer_rows_than_the_end_says(items):
    items[-1]["events"] += 1


def with_another_size_of_a_file(items):
    next(item for item in items if item["k"] == "source")["bytes"] += 1


def without_the_rows_that_cannot_be_read(items):
    next(item for item in items if item["k"] == "source")["bad_rows"] = []


def with_a_line_twice(items):
    items.insert(1, next(item for item in items if item["k"] == "source"))


def with_a_proof_twice(items):
    items.insert(-1, next(item for item in items if item["k"] == "proof"))


def with_the_name_of_another_session(items):
    items[0]["session"] = "somebody"


def with_a_picture_of_another_type(items):
    next(item for item in items if item.get("media") == "image/png")["media"] = "image/gif"


def with_a_doubt_about_a_proof(items):
    next(item for item in items if item["k"] == "proof")["why"] = "a message is missing"


def with_a_row_that_has_no_number(items):
    del row_with(items, "Edit it and use")["n"]


DAMAGES = {without_a_row: "record-row-missing", with_other_words: "record-row-changed",
           without_a_field: "record-row-changed", with_a_field_more: "record-row-changed",
           with_another_number: "record-row-changed", with_a_field_left_out: "record-row-changed",
           with_a_wrong_size: "record-row-changed", with_another_long_text: "record-row-changed",
           with_a_long_text_under_another_hash: "record-value", without_a_long_text: "record-row-changed",
           with_rows_exchanged: "record-row-number", with_a_sentence_masked: "over-redaction",
           with_fewer_rows_than_the_end_says: "record-count", with_another_size_of_a_file: "record-source",
           without_the_rows_that_cannot_be_read: "record-source", with_a_line_twice: "record-value",
           with_a_proof_twice: "record-value",
           with_the_name_of_another_session: "record-header", with_a_picture_of_another_type: "record-value",
           with_a_doubt_about_a_proof: "record-proof", with_a_row_that_has_no_number: "record-row-number"}


@pytest.mark.parametrize("damage", DAMAGES, ids=lambda damage: damage.__name__)
def test_damage_to_the_record(damage, copied):  # noqa: F811
    transcript, out = copied
    path = out / "record.jsonl.gz"
    items = [json.loads(line) for line in gzip.open(path)]
    damage(items)
    path.write_bytes(gzip.compress("".join(json.dumps(item) + "\n" for item in items).encode()))
    assert DAMAGES[damage] in check(transcript, out)["faults_by_code"]


def test_a_secret_that_was_not_masked(correct, tmp_path):  # noqa: F811
    assert SECRETS.keys() == {name for name, _ in FORMS.values()}
    said = "Look at these: " + "\n".join(SECRETS.values())
    last = re.findall(r'"uuid": "([^"]+)"', correct[0].read_text(errors="replace"))[-1]
    transcript, out = with_rows(correct, tmp_path, {**invented.Transcript().typed(said), "parentUuid": last})
    report = check(transcript, out)
    shown = {(fault["where"].split()[0], fault["form"]) for fault in report["faults"] if fault["code"] == "secret-shown"}
    assert shown == {(part, name) for part in ("record.jsonl.gz", "segment", "byte") for name in SECRETS}
    assert LETTERS not in json.dumps(report)
