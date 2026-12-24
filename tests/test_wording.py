"""Numbers in sentences."""
import pytest

from chronicle.wording import many


@pytest.mark.parametrize("count, words, said", [
    (0, ["step"], "0 steps"), (1, ["step"], "1 step"), (2, ["step"], "2 steps"), (1_200, ["tool call"], "1,200 tool calls"),
    (1, ["summary", "summaries"], "1 summary"), (3, ["summary", "summaries"], "3 summaries")])
def test_many(count, words, said):
    assert many(count, *words) == said
