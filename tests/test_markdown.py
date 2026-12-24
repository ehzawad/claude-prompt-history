"""Text from a session as Markdown: it is shown as it was written, and nothing in it becomes Markdown of its own."""
import pytest

from chronicle.markdown import code, prose


@pytest.mark.parametrize(("given", "shown"), [
    ("a_b -> c * d < e & f", "a_b -> c * d < e & f"), ("*a* _b_", r"\*a\* \_b\_"), ("`a_[b]` [c]", r"`a_[b]` \[c\]"), ("a ` b", r"a \` b"),
    ("Fix __init__.py", r"Fix \_\_init\_\_.py"), ("snake_case _x", r"snake_case \_x"),
    ("1. a", r"1\. a"), ("1.5 a", "1.5 a"), ("- a", r"\- a"), ("# a", r"\# a"), ("a\n\n# b", "a # b"), ("| a |", r"\| a |"),
    ("&amp; <b> &#60;", r"\&amp; \<b> \&#60;"), ("~~a~~ ~/b", r"\~\~a\~\~ ~/b"), ("~/b ~~~", r"~/b \~\~\~"), ("~~~", r"\~\~\~"),
    ("``a ` b`` c`", r"``a ` b`` c\`"), ("a \\ b\x1b[31m\u2028c", r"a \\ b \[31m c"), ("", "")])
def test_prose(given, shown):
    assert prose(given) == shown


@pytest.mark.parametrize(("given", "shown"), [
    ("a_b", "`a_b`"), ("a`b", "``a`b``"), ("`a``b", "``` `a``b ```"), ("a\n<b>", "`a <b>`")])
def test_code(given, shown):
    assert code(given) == shown
