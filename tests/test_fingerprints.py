import json
import time

import pytest

from chronicle.fingerprints import Finder, prints_of
from chronicle.redact import Redactor

VALUES = ["q8Zt4Lw9Xv2K", "q8Zt+4Lw9/Xv2K==", "/a-b.q8Zt4Lw9", "b\u00e9d8Zt4Lw9", "line one\nq8Zt4Lw9 " + "beds in rows " * 40]


@pytest.mark.parametrize("value", VALUES)
def test_a_value_is_found_in_text_and_in_json(value):
    prints = prints_of(VALUES + [json.dumps(value, ensure_ascii=False)[1:-1]], "garden")
    assert value not in str(prints)
    finder = Finder(prints, "garden")
    on_one_line = " ".join(value.split())
    assert on_one_line in finder.values_in(f"Again: {value}, he said")
    said = json.dumps({"text": f"with\n{value}", "more": f"\x1b[32m{value}\x1b[0m"}, ensure_ascii=False)
    assert list(finder.values_in(said)) == [on_one_line] * 2


@pytest.mark.parametrize("value", ['q8Zt"4Lw9"Xv2K', r"q8Zt\4Lw9Xv2K", "q8Zt'4Lw9'Xv2K", r"q8Zt\'4Lw9 \"Xv2K", '"q8Zt4Lw9"', r"\q8Zt4Lw9"])
def test_a_value_with_quotes_and_backslashes_is_found_however_often_it_is_put_into_json(value):
    finder = Finder(prints_of([value], "garden"), "garden")
    said = value
    for _ in range(4):
        known = set(finder.values_in(f"Again: {said}, he said"))
        assert known and "Lw9" not in Redactor(known).text(f"Again: {said}, he said")
        assert "Lw9" not in Redactor([value]).text(f"Again: {said}, he said") and Redactor([value]).suspicious(said)
        said = json.dumps(said)[1:-1]
    assert "Lw9" not in Redactor(finder.values_in(repr({"a": value}))).text(repr({"a": value}))


def test_other_words_and_other_keys_are_no_match():
    prints = prints_of(VALUES, "garden")
    text = "q8Zt4Lw9Xv2L xq8Zt4Lw9Xv2K q8Zt4Lw9Xv2 /a-c.q8Zt4Lw9 4Lw9/Xv2K=="
    assert list(Finder(prints, "garden").values_in(text)) == []
    assert list(Finder(prints, "shed").values_in(" ".join(VALUES))) == []
    assert list(Finder((), "garden").values_in(text)) == [] == list(prints_of(["", "--"], "garden"))


@pytest.mark.parametrize("text", ["q8Zt4Lw9 " * 200_000, "a" * 2_000_000, "\\n" * 500_000, "\\nq8Zt4Lw9Xv2K" * 100_000,
                                  "\\" * 1_000_000, '\\\\\\"' * 300_000, 'q8Zt\\\\\\"4Lw9' * 100_000, ("\\" * 5_000 + "a") * 200])
def test_no_text_is_slow(text):
    values = [*VALUES, '"q8Zt4Lw9"', r"\q8Zt4Lw9", 'q8Zt"4Lw9"Xv2K']
    finder = Finder(prints_of(values, "garden"), "garden")
    start = time.process_time()
    list(finder.values_in(text))
    Redactor(values).text(text)
    assert time.process_time() - start < 3
