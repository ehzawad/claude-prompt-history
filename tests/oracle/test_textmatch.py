"""What a marker stands for, and whether it hides more than a secret."""

from __future__ import annotations

import pytest

from textmatch import hidden, hidden_in, too_much


@pytest.mark.parametrize("shown, source, expected", [
    ("same", "same", []),
    ("same", "other", None),
    ("a [redacted:key] c", "a bb c", [("key", "bb", False)]),
    ("a [redacted:key] c", "a bb d", None),
    ("a [redacted:key]", "a bb c", [("key", "bb c", False)]),
    ("[redacted:key] and [redacted:url]", "x and y and z", [("key", "x", False), ("url", "y and z", False)]),
    ("[redacted:key]", "[redacted:key]", []),
    ("ab[redacted:key]ba", "aba", None),
    ("cut", "cut short", None),
    ("lone \ufffd", "lone \ud800", []),
])
def test_text_comparison(shown, source, expected):
    spans = hidden(shown, source)
    assert (spans and [span[:3] for span in spans]) == expected


def test_value_comparison():
    assert hidden_in({"password": "[redacted:name]"}, {"password": 1234}) == [("name", "1234", True, "1234")]
    assert hidden_in({"a": [1, True]}, {"a": [1, 1]}) is None
    assert hidden_in({"a": 1}, {"a": 1, "b": 2}) is None
    assert hidden_in(["x"], ["x", "y"]) is None


NOTES = "ALPHA=one\nBETA=two words\nGAMMA=three quiet words of it"


@pytest.mark.parametrize("masked, before, after, right", [
    ("-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----", "", "", True),
    (NOTES, "", "", True), ("two words", "ALPHA=one\nBETA=", "\nGAMMA=three quiet words of it", True),
    ("BETA=two words", "It says ", "", False), ("GAMMA=three quiet words of it", "It says ", "", True),
    ("one", "", "", False), ("one", "It says ", " again", False), ("one", "echo ", " >> .env", True),
    ("one\ntwo", "echo ", " >> .env", False), ("three quiet words", "password: ", "", True),
    ("some quiet words", "I heard ", "", False), ("one\ntwo", "password: ", "", False),
    ("a whole reply of words", "", "", False), ("Yes.", "", "", False), ("production", "", "", False),
    ("sk-1234567890", "", "", True)])
def test_a_mask_hides_a_secret_and_nothing_else(masked, before, after, right):
    [span] = hidden(f"{before}[redacted:x]{after}", before + masked + after)
    assert too_much(span, {NOTES}) is not right


@pytest.mark.parametrize("before, named", [
    ('password = "', True), ("--token ", True), ("postgres://me:", True), ('{\\"api_key\\": \\"', True),
    ('os.environ["API_KEY"] == "', True), ('api_key: str = "', True), ("Authorization: Bearer ", True),
    ("the author said ", False), ("password\nand then ", False), ("I ", False)])
def test_what_stands_before_a_mask_may_name_a_secret(before, named):
    [span] = hidden(f"{before}[redacted:x] on", f"{before}something on")
    assert span == ("x", "something", named, f"{before}something on")
