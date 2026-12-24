import json
import time

import pytest

from chronicle.fingerprints import Finder, prints_of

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


def test_other_words_and_other_keys_are_no_match():
    prints = prints_of(VALUES, "garden")
    text = "q8Zt4Lw9Xv2L xq8Zt4Lw9Xv2K q8Zt4Lw9Xv2 /a-c.q8Zt4Lw9 4Lw9/Xv2K=="
    assert list(Finder(prints, "garden").values_in(text)) == []
    assert list(Finder(prints, "shed").values_in(" ".join(VALUES))) == []
    assert list(Finder((), "garden").values_in(text)) == [] == list(prints_of(["", "--"], "garden"))


@pytest.mark.parametrize("text", ["q8Zt4Lw9 " * 200_000, "a" * 2_000_000, "\\n" * 500_000, "\\nq8Zt4Lw9Xv2K" * 100_000])
def test_no_text_is_slow(text):
    finder = Finder(prints_of(VALUES, "garden"), "garden")
    start = time.process_time()
    list(finder.values_in(text))
    assert time.process_time() - start < 3
