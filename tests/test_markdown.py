"""Text from a session as Markdown: it is shown as it was written, and nothing in it becomes Markdown of its own."""
import pytest

from chronicle.markdown import code, one_line, prose, sentence, unmarked


@pytest.mark.parametrize(("given", "shown"), [
    ("a_b -> c * d < e & f", "a_b -> c * d < e & f"), ("*a* _b_", r"\*a\* \_b\_"), ("`a_[b]` [c]", r"`a_[b]` \[c\]"), ("a ` b", r"a \` b"),
    ("Fix __init__.py", r"Fix \_\_init\_\_.py"), ("snake_case _x", r"snake_case \_x"),
    ("1. a", r"1\. a"), ("1.5 a", "1.5 a"), ("- a", r"\- a"), ("# a", r"\# a"), ("a\n\n# b", "a # b"), ("| a |", r"\| a |"),
    ("&amp; <b> &#60;", r"\&amp; \<b> \&#60;"), ("~~a~~ ~/b", r"\~\~a\~\~ ~/b"), ("~/b ~~~", r"~/b \~\~\~"), ("~~~", r"\~\~\~"),
    ("* a", r"\* a"), ("a *", r"a \*"), ("*`a`*_`b`_", r"\*`a`\*\_`b`\_"), ("``a` b", r"\`\`a\` b"), ("C #", r"C \#"), ("C#", "C#"),
    ("``a ` b`` c`", r"``a ` b`` c\`"), ("a \\ b\x1b[31m\u2028c", r"a \\ b \[31m c"), ("", "")])
def test_prose(given, shown):
    assert prose(given) == shown and unmarked(shown) == one_line(given)


# A reader that makes a link of a bare address takes a backslash for a part of it: "\~kim" leads to "%5C~kim".
@pytest.mark.parametrize(("given", "shown"), [
    ("https://example.com/a_b?x=1&y=2.", "https://example.com/a_b?x=1&y=2."), ("www.example.com/a_b", "www.example.com/a_b"),
    ("See https://example.com/~kim/notes.", "See <https://example.com/~kim/notes>."), ("HTTP://a.example/*", r"<HTTP://a.example/>\*"),
    ("(https://example.com/_next/static)", "(<https://example.com/_next/static>)"),
    ("https://example.com/wiki/_Bean_(plant), or not", "<https://example.com/wiki/_Bean_(plant)>, or not"),
    ("**https://example.com/a**: b", r"\*\*<https://example.com/a>\*\*: b"), ("<https://example.com/a>", r"\<<https://example.com/a>>"),
    ("https://example.com/`a`", "<https://example.com/>`a`"), ("`https://example.com/~kim`", "`https://example.com/~kim`"),
    ("https://example.com/~kim。待つ", "<https://example.com/~kim>。待つ"), ("https://_", r"<https://>\_"),
    ("https://example.com/**/x", "<https://example.com/**/x>"), ("https://e.test/a[1](2)", "<https://e.test/a[1](2)>"),
    ("www.example.com/~kim", r"www\.example.com/\~kim"), ("ahttps://_a", r"ahttps://\_a"), ("a_b@example.com", "a_b@example.com")])
def test_an_address_stays_whole(given, shown):
    assert prose(given) == shown and unmarked(shown) == given


@pytest.mark.parametrize("text", [
    "Wait.", "Wait!", "Wait...", "Wait…", "Why not?", "(Wait.)", 'Say "no."', "Say “no.”", "Wait.»", "Attendre ? »", "„Warte.“", "»Warte.«", "*Wait.*", "待つ。",
    "本当に？", "「待つ。」", "（はい！）", "待つ｡", "প্রতীক্ষা করো।", "रुको।", "रुको॥", "انتظر؟", "انتظار کرو۔", "Սպասիր։", "ጠብቅ።", "រង់ចាំ។", "စောင့်ပါ။", "སྒུག།"])
def test_a_sentence_with_an_end_gets_no_other(text):
    assert sentence(text) == text


@pytest.mark.parametrize("text", ["Wait", "Rows (long ones)", "Run `make.`", "a, b,", "§ 3", "", "Use `待つ`", "انتظر", "기다려"])
def test_a_text_without_an_end_gets_one(text):
    assert sentence(text) == f"{text}."


@pytest.mark.parametrize(("text", "end"), [
    ("短い畝にする", "。"), ("柵が短い", "。"), ("待つ", "。"), ("サーバー", "。"), ("等待", "。"), ("短い畝 (3)", "。"), ("`make` を使う `x`", "。"),
    ("छोटी कतारें", "।"), ("সোজা সারি", "।"), ("ปลูกแถวสั้น", ""), ("Սպասիր", "։"), ("ጠብቅ", "።"), ("រង់ចាំ", "។"), ("စောင့်ပါ", "။"),
    ("སྒུག", "།"), ("「待つ」", "。")])
def test_the_end_is_that_of_the_script(text, end):
    assert sentence(text) == text + end


@pytest.mark.parametrize(("text", "end"), [
    ("数据库改用 SQLite", "。"), ("改用SQLite", "。"), ("改用 pytest", "。"), ("运行 npm run build", "。"), ("数据库 (SQLite)", "。"), ("フレームワークは React", "。"),
    ("SQLite から PostgreSQL 16", "。"), ("Jest から vitest", "。"), ("React と redis", "。"), ("git push を禁止", "。"), ("ボタンは \"Wait\"", "。"),
    ("डेटाबेस SQLite", "।"), ("SQLite और PostgreSQL", "।"), ("npm install चलाएं", "।"), ("ডেটাবেস PostgreSQL", "।"),
    ("เปลี่ยนไปใช้ PostgreSQL", ""), ("SQLite ແທນ PostgreSQL", ""),
    ("Rename the button to 待つ", "."), ("Rename 待つ to wait", "."), ("the label 待つ was too long", "."), ("Name it “短い畝にする”", "."),
    ("Переименовать эту кнопку в 待つ", ".")])
def test_a_name_from_another_script_does_not_change_the_end(text, end):
    assert sentence(text) == text + end


@pytest.mark.parametrize(("given", "shown"), [
    ("a_b", "`a_b`"), ("a`b", "``a`b``"), ("`a``b", "``` `a``b ```"), ("a\n<b>", "`a <b>`")])
def test_code(given, shown):
    assert code(given) == shown and unmarked(shown, ticks=False) == one_line(given)
