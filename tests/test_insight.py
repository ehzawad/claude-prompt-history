"""insight.html: its numbers, what Claude may add to them, and the page in a browser."""
import base64
import hashlib
import json
import os
import re
import time
from collections import Counter
from datetime import date, timedelta
from html.parser import HTMLParser

import pytest

from chronicle import charts, claude_cli, db, gate, insight, paths, story
from chronicle.claude_cli import Outcome
from tests.browser.chrome import drive, needs_chrome
from tests.support.fake_claude import FakeClaude
from tests.support.notes import Project

PATH = os.environ["PATH"]
GARDEN, SHED = "-home-kim-garden", "-home-kim-shed"
HOSTILE = '</script></title><img src=x onerror="alert(1)">\'"><svg/onload=alert(2)> $title ${kept} <!-- &lt; \x07'
TAGS = set("""html head meta title style body main header section h1 h2 h3 p dl div dt dd ul li ol span b small details summary
    table thead tbody tr th td a code wbr svg rect line text script""".split())


@pytest.fixture(autouse=True)
def fake(tmp_path, monkeypatch):
    fake = FakeClaude(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CHRONICLE_HOME", str(tmp_path / "chronicle"))
    monkeypatch.setenv("PATH", f"{fake.bin}:/usr/bin:/bin")
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    monkeypatch.setattr(claude_cli, "_stopping", False)
    fake.plan("overloaded")
    yield fake
    monkeypatch.undo()
    time.tzset()


@pytest.fixture
def garden():
    return Project(GARDEN)


class Page(HTMLParser):
    """The page as text and tags, and its tables and rankings as data."""

    def __init__(self, path):
        super().__init__(convert_charrefs=True)
        self.source = path.read_text("utf-8")
        self.tags, self.lines, self.inside = [], [], []
        self.feed(self.source)
        self.text = " ".join(self.lines)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))
        self.inside.append(tag)

    def handle_endtag(self, tag):
        self.inside.append("")

    def handle_data(self, data):
        if data.strip() and self.inside[-1] not in ("script", "style"):
            self.lines.append(" ".join(data.split()))

    def tips(self):
        return [attrs["data-tip"] for _, attrs in self.tags if "data-tip" in attrs]

    def figure(self, name):
        return self.lines[self.lines.index(name) + 1]


def page(project=None):
    insight.write(project)
    return Page(paths.story_file(project).with_name("insight.html") if project else paths.insight_page())


def given(prompt):
    """The figures in a prompt: values by name, and ids by name."""
    figures = [json.loads(line) for line in prompt.partition("<figures>\n")[2].partition("</figures>")[0].splitlines()]
    return {one["name"]: one["value"] for one in figures}, {one["name"]: one["id"] for one in figures}


def observations(*sets):
    return {"observations": [{"title": title, "text": text, "figures": list(figures)} for title, text, figures in sets]}


# --- Numbers ---

def test_the_numbers_are_those_of_the_sessions(garden):
    garden.add(0, prompts=3, files=2, calls=10, failed=1, commits=[{"hash": "1"}], hours=2)
    garden.add(1, prompts=5, files=1, calls=1_000, failed=0, models={"claude-test-2": 100, "claude-test-1": 1}, hours=1)
    Project(SHED).add(3, prompts=1, files=0, calls=0, failed=0)
    shown = page()
    assert [shown.figure(name) for name in ("Sessions", "Prompts", "Claude worked", "Tool calls", "Files changed", "Commits",
                                            "Tokens written")] == ["3", "9", "2 h 00 min", "1,010", "2", "1", "28.2K"]
    assert "lines +15 −6" in shown.text and "1 March 2031 to 4 March 2031, active on 3 days" in shown.text
    assert "1 of 1,010 tool calls failed (0.1%)." in shown.text
    assert "95% of what Claude read came from the cache" in shown.text and "stimated cost" not in shown.text
    assert re.search(r"claude-test-2 100 900K 50K 1,000 20K claude-test-1 41 369K 20.5K 410 8,200", shown.text)
    assert re.search(r"garden 8 prompts 2 sessions, last on 2 March 2031, Claude worked 1 h 30 min shed 1 prompt 1 session", shown.text)
    assert re.search(r"bed0.py 2 changes garden, 2 sessions, lines \+10 −4 bed1.py 1 change garden, 1 session", shown.text)
    garden.add(3, calls=10, failed=1, denied_calls=2, tools=[{"tool": "Bash", "calls": 10, "failed": 3}])
    assert "2 of 1,020 tool calls failed (0.2%), 2 were denied." in page().text


def test_a_page_of_one_project(garden):
    garden.add(0, "Plant beans", prompts=3)
    Project(SHED).add(3, "Paint the shed", prompts=1)
    shown = page(GARDEN)
    assert "garden: how it was worked on" in shown.lines and shown.figure("Prompts") == "3"
    assert "Paint" not in shown.text and "Projects" not in shown.lines and not re.search(r"\bshed\b", shown.text)


def test_the_page_names_every_session_that_it_was_made_from(garden):
    """`chronicle delete` finds by this what still tells of a session, also of one too short to be listed."""
    ids = [garden.add(0), garden.add(1, hours=0), Project(SHED).add(3)]
    for project, sessions in ((None, ids), (GARDEN, ids[:2])):
        name, = (attrs["content"] for _, attrs in page(project).tags if attrs.get("name") == "chronicle-sessions")
        assert name.split() == sessions


@pytest.mark.parametrize("project", [None, GARDEN])
def test_links_lead_to_files(garden, project):
    garden.add(0)
    story.write(GARDEN)
    shown = page(project)
    links = [attrs["href"] for tag, attrs in shown.tags if tag == "a"]
    base = paths.insight_page().parent if project is None else paths.story_file(project).parent
    assert len(links) == (2 if project is None else 1) and all((base / link).is_file() for link in links)


def test_charts_add_up(garden):
    garden.add(0, prompts=7, hours=100, failed=5, calls=20)
    garden.add(10, prompts=5)
    shown = page()
    by_day = [int(re.search(r": ([\d,]+) prompts?$", tip)[1]) for tip in shown.tips() if re.search(r" March 2031: [\d,]+ prompts?$", tip)]
    by_hour = [int(re.search(r": ([\d,]+) prompts?$", tip)[1]) for tip in shown.tips() if re.search(r":00 to \d\d:00: ", tip)]
    failures = [int(re.search(r": ([\d,]+) failures?$", tip)[1]) for tip in shown.tips() if re.search("failures?$", tip)]
    assert (sum(by_day), sum(by_hour), len(by_hour), sum(failures)) == (12, 12, 7 * 24, 6)
    assert len(by_day) == 5 and len(failures) > 2  # a prompt every 14 hours falls on four days, and the other session on one


def test_a_prompt_without_a_time_counts_where_the_session_began(garden):
    session = garden.add(0, prompts=3)
    with db.connect() as conn:
        conn.execute("DELETE FROM entries WHERE session_id = ? AND ref != 't-0'", (session,))
    assert "Saturday, 1 March 2031: 3 prompts" in page().tips()


def test_days_and_hours_are_those_of_the_reader(garden, monkeypatch):
    garden.add(0.375, prompts=1)  # 19:00 UTC
    monkeypatch.setenv("TZ", "Asia/Kolkata")
    time.tzset()
    assert {"Sunday, 2 March 2031: 1 prompt", "Sunday, 00:00 to 01:00: 1 prompt"} <= set(page().tips())


def test_files_are_named_from_the_project_and_a_server_counts_as_one_tool(garden, tmp_path):
    def file(path):
        return {"path": path, "state": "changed", "added": 1, "removed": 0, "exact": True, "calls": ["c-1"], "copies": []}
    garden.add(0, calls=5, failed=0, commits=[], directories=[
        "/home/kim/garden/.claude/worktrees/w1/lower", "/home/kim/garden/.claude/worktrees/w1"], tools=[
        {"tool": "mcp__plugin_weather__rain", "calls": 2, "failed": 0}, {"tool": "mcp__plugin_weather__wind", "calls": 3, "failed": 0}],
        pushes=[], missing={}, **{"files": 0})
    with db.connect() as conn:
        facts = json.loads(conn.execute("SELECT facts FROM sessions").fetchone()[0])
        facts["files"] = [file("/home/kim/garden/lower/a.py"), file(f"{tmp_path}/home/notes.md"), file("/etc/hosts")]
        conn.execute("UPDATE sessions SET facts = ?", (json.dumps(facts),))
    shown = page()
    assert re.search(r"weather \(MCP\) 5 ", shown.text)
    assert re.search(r"/ etc/ hosts 1 change .* lower/ a.py 1 change .* ~/ notes.md 1 change ", shown.text)


@pytest.mark.parametrize("known, says", [([], ""), (["bed1.py"], ", lines +5 −2 or more")])
def test_lines_that_nobody_counted_are_not_told_as_none(garden, fake, known, says):
    def file(name, added, removed, exact):
        return {"path": f"/home/kim/garden/{name}", "state": "changed", "added": added, "removed": removed, "exact": exact, "calls": ["c-1"]}
    garden.add(0, files=[file("beds.ipynb", 0, 0, False), *(file(name, 5, 2, True) for name in known)])
    shown = page(GARDEN)
    assert re.search(r"beds.ipynb 1 change 1 session(?!,)", shown.text) and "+0 −0" not in shown.text
    assert ("lines +5 −2 or more" in shown.text) is bool(known)
    assert given(fake.calls[0]["prompt"])[0].get("Lines added and removed", "") == says.removeprefix(", lines ")


def test_what_0_12_kept_is_only_mentioned(garden):
    garden.add(0)
    garden.add_old(-20)
    assert "1 session that only Chronicle 0.12 stored is left out" in page().text


def test_nothing_to_show(garden, fake):
    assert insight.write().path is None and insight.write(GARDEN).path is None
    garden.add(0, prompts=0, calls=0, models={"claude-test-1": 0})
    assert insight.write().path is None and not fake.calls and not paths.stories_dir().exists()


def test_a_session_in_which_only_a_command_was_run_is_none(garden, fake):
    only_opened = {"prompts": 1, "turns": {"command": 1}, "calls": 0, "failed": 0, "files": 0, "models": {"claude-test-1": 0}}
    garden.add(0, notes=None, **only_opened)
    assert "with anything in it to write about" in insight.write(GARDEN).message and not fake.calls
    garden.add(1)
    assert page().figure("Sessions") == "1" and len(fake.calls) == 1


def test_one_session_with_one_prompt_and_no_answer(garden):
    garden.add(0, prompts=1, calls=0, failed=0, files=0, hours=0, models={"claude-test-1": 0})
    shown = page()
    assert shown.figure("Prompts") == "1" and "Tools and errors" not in shown.lines and "Longest sessions" not in shown.lines


def test_one_of_a_thing_is_not_told_as_several(garden, fake):
    """In the page and in what Claude gets."""
    one = {"input_tokens": 1, "output_tokens": 1, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "thinking_tokens": 0}
    garden.add(0, prompts=1, calls=1, failed=1, models={"claude-test-1": 1, "claude-test-2": 0}, usage=one, denied_calls=1,
               api_errors=1, recorded_cost_usd=.5)
    garden.add(0, prompts=1, calls=0, failed=0, files=0, models={"claude-test-1": 0}, usage=dict.fromkeys(one, 0))
    garden.add_old(-1)
    fake.plan("ok")
    fake.answer = observations(("A step", "It was one step.", ["f1"]))
    shown = page()
    told, _ = given(fake.calls[0]["prompt"])
    assert told["Model claude-test-1"].startswith("1 step, 200 output tokens, ")
    assert "by Claude Code's own estimate, recorded for 1 of 2 sessions" in told["Estimated cost"]
    for text in (*shown.lines, *shown.tips(), *told.values()):
        assert not re.search(r"\b1 (?:output |tool )?(?:calls|changes|days|lines|prompts|sessions|steps|times|tokens)\b", text), text


def test_hundreds_of_sessions_over_years(garden):
    others = [Project(f"-home-kim-{number}") for number in range(80)]
    for number in range(400):
        (others[number % 80] if number % 2 else garden).add(number * 2.5, f"Bed {number}", files=number % 9, models={f"m-{number % 7}": 5})
    begun = time.monotonic()
    shown = page()
    assert time.monotonic() - begun < 5 and len(shown.source) < 1_000_000
    assert shown.figure("Sessions") == "400" and "Prompts by month" in shown.lines and "Others" in shown.lines
    assert "and 340 more" in shown.text  # sessions
    assert sum(int(tip.rsplit(" ", 2)[1]) for tip in shown.tips() if re.fullmatch(r"\w+ 203\d: \d+ prompts?", tip)) == 1_200


# --- What Claude adds ---

def test_observations_with_the_figures_they_rest_on(garden, fake):
    garden.add(0, prompts=3)
    insight.write()
    values, ids = given(fake.calls[0]["prompt"])
    assert values["Prompts"] == "3" and values["Failed or denied tool calls"] == "1, which is 10% of all"
    assert values["File bed0.py of garden"] == "1 change in 1 session"
    fake.plan("ok")
    fake.answer = observations(
        ("One day", "All 3 prompts came on 1 March 2031.", [ids["Prompts"], ids["First day"]]),
        ("Invented", "You asked 4 times.", [ids["Prompts"]]),
        ("Not cited", "10% failed.", [ids["Prompts"]]),
        ("Unknown 3", "Something.", ["f999"]),
        ("Empty", " ", [ids["Prompts"]]))
    done = insight.write()
    assert (done.outcome, done.message) == (Outcome.OK, "")
    shown = Page(done.path)
    assert "All 3 prompts came on 1 March 2031. Prompts 3 First day 1 March 2031 Written by Claude (claude-example-5) on " in shown.text
    assert not {"Invented", "Not cited", "Unknown 3", "Empty"} & set(shown.lines)


def test_a_stored_answer_keeps_the_day_it_was_given(garden, fake, monkeypatch):
    garden.add(0)
    fake.plan("ok")
    fake.answer = observations(("Bean days", "You worked on 1 session.", ["f1"]))
    today, now = charts.long_date(date.today()), time.time()
    assert today in page().text
    monkeypatch.setattr(time, "time", lambda: now + 40 * 86400)
    monkeypatch.setattr(insight, "date", type("Later", (date,), {"today": classmethod(lambda cls: date.today() + timedelta(days=40))}))
    assert f"on {today} from the figures" in page().text and len(fake.calls) == 1


def test_only_useless_observations(garden, fake):
    garden.add(0)
    fake.plan("ok")
    fake.answer = observations(("Many", "You asked 4,000 times.", ["f1"]))
    done = insight.write()
    assert done.outcome is Outcome.TRANSIENT and len(fake.calls) == 2 and "You asked" not in Page(done.path).text


FAILURES = [
    ("limit", Outcome.LIMIT), ("signed_out", Outcome.AUTH), ("bad_model", Outcome.CONFIG), ("refusal", Outcome.REFUSED),
    ("too_long", Outcome.TOO_LONG), ("overloaded", Outcome.TRANSIENT), ("invalid", Outcome.TRANSIENT), ("blank", Outcome.TRANSIENT),
    ("terminated", Outcome.CANCELLED)]


@pytest.mark.parametrize(("mode", "outcome"), FAILURES)
def test_every_failure_keeps_the_numbers_new_and_the_observations(garden, fake, mode, outcome):
    garden.add(0, prompts=3)
    fake.plan(mode)
    first = insight.write()
    assert first.outcome is outcome and first.message.startswith("Claude did not write observations: ")
    assert Page(first.path).figure("Prompts") == "3" and "Claude did not write observations: " in Page(first.path).text

    with db.connect() as conn:
        conn.execute("DELETE FROM pauses")
    _, ids = given(fake.calls[0]["prompt"])
    fake.plan("ok")
    fake.answer = observations(("Few", "There were 3 prompts.", [ids["Prompts"]]))
    assert insight.write().outcome is Outcome.OK

    garden.add(1, prompts=4)
    fake.plan(mode)
    failed = insight.write()
    shown = Page(failed.path)
    assert failed.outcome is outcome and failed.message.startswith("Claude did not write new observations: ")
    assert shown.figure("Prompts") == "7"
    assert "There were 3 prompts. Prompts 3 Written by Claude (claude-example-5) on " in shown.text and "from the figures of that day" in shown.text


def test_an_observation_goes_when_what_it_is_about_is_gone(garden, fake):
    garden.add(0)
    gone = Project(SHED).add(1)
    insight.write()
    _, ids = given(fake.calls[0]["prompt"])
    fake.plan("ok")
    fake.answer = observations(("The shed", "The shed has 3 prompts.", [ids["Project shed"]]), ("Both", "There are 6 prompts.", [ids["Prompts"]]))
    insight.write()
    with db.connect() as conn:
        db.forget_session(conn, gone)
    fake.plan("overloaded")
    assert "There are 6 prompts." in (text := page().text) and not re.search(r"\bshed\b", text)


@pytest.mark.parametrize("content", ["", "<html>", insight._KEPT_IN + "{", insight._KEPT_IN + "null</script>", insight._KEPT_IN + '{"on": 1}</script>',
                                     "\x00", insight._KEPT_IN + '{"on": "", "model": "", "observations": []}</script>'])
def test_a_damaged_page_is_replaced(garden, content):
    garden.add(0)
    paths.make_dir(paths.stories_dir())
    paths.insight_page().write_text(content)
    assert page().figure("Prompts") == "3"


@pytest.mark.parametrize(("text", "numbers"), [
    ("1,234 of 5", {"1234", "5"}), ("4.5M, or 07:00.", {"4.5", "7", ""}), ("2 h 05 min", {"2", "5"}), ("none", set()), ("claude-opus-9-1", {"9", "1"})])
def test_numbers_in_a_text(text, numbers):
    assert insight._numbers(text) == numbers


# --- The page itself ---

def hostile(garden, fake):
    """A page with hostile text in every place that takes text."""
    garden.directory = f"/home/{HOSTILE}"
    garden.add(0, HOSTILE, notes=None, models={HOSTILE: 5}, files=2, tools=[{"tool": HOSTILE, "calls": 10, "failed": 2}], calls=10, failed=2)
    insight.write()
    _, ids = given(fake.calls[-1]["prompt"])
    fake.plan("ok")
    fake.answer = observations((HOSTILE, HOSTILE, [ids["Prompts"], *(name for title, name in ids.items() if "script" in title)]))
    return insight.write()


def test_hostile_text_stays_text(garden, fake):
    done = hostile(garden, fake)
    assert fake.calls[0]["prompt"].count("</figures>") == 1
    shown = Page(done.path)
    assert done.outcome is Outcome.OK and {tag for tag, _ in shown.tags} <= TAGS
    assert shown.text.count('onerror="alert(1)"') >= 6 and "$title ${kept}" in shown.text
    assert not [name for _, attrs in shown.tags for name in attrs if name.startswith("on") or name == "style"]
    assert [attrs.get("type") for tag, attrs in shown.tags if tag == "script"] == ["application/json", None]
    fake.plan("overloaded")
    garden.add(1)
    kept = page()
    assert [line for line in kept.lines if "onerror" in line][:2] == [line for line in shown.lines if "onerror" in line][:2]
    assert "Claude did not write new observations" in kept.text and {tag for tag, _ in kept.tags} <= TAGS


def test_the_policy_allows_this_style_and_script_only(garden):
    garden.add(0)
    shown = page()
    policy = next(attrs["content"] for tag, attrs in shown.tags if attrs.get("http-equiv"))
    style, script = (re.search(pattern, shown.source, re.S)[1] for pattern in (r"<style>(.*?)</style>", r"<script>(.*?)</script>"))
    for name, text in (("style", style), ("script", script)):
        assert f"{name}-src 'sha256-{base64.b64encode(hashlib.sha256(text.encode()).digest()).decode()}';" in policy
    assert policy.startswith("default-src 'none'; ") and policy.endswith("img-src file: data:; base-uri 'none'; form-action 'none'")
    assert not re.search(r"(?:src|href)=\"?(?:https?:)?//|@import|url\(", shown.source)


@needs_chrome
def test_in_a_browser(garden, fake, monkeypatch):
    for number in range(60):
        garden.add(number * 7, f"Bed {number} " + "long" * 30, files=3, hours=30, models={"claude-test-1": 9, "claude-test-2": 4})
    hostile(garden, fake)
    monkeypatch.setenv("PATH", PATH)
    address = paths.insight_page().as_uri()
    overflow = "document.documentElement.scrollWidth - document.documentElement.clientWidth"
    chart = "document.querySelectorAll('.bars > svg')[1]"
    results, log = drive(
        {"open": address}, {"run": overflow}, {"run": "scrollY"},
        {"run": "document.querySelector('.tip').hidden"},
        # The focus scrolls the chart into view, and the event of that comes after the key.
        {"run": f"{chart}.focus(); {chart}.dispatchEvent(new KeyboardEvent('keydown', {{key: 'ArrowLeft', bubbles: true}}))"},
        {"run": "new Promise(done => setTimeout(() => done(scrollY), 100))"},
        {"run": "document.querySelector('.tip').textContent"},
        {"run": "(b => b.left >= 0 && b.right <= innerWidth && b.height > 0)(document.querySelector('.tip').getBoundingClientRect())"},
        {"press": "Escape"}, {"run": "document.querySelector('.tip').hidden"},
        {"click": ".map .target:nth-of-type(8)"}, {"run": "document.querySelector('.tip').textContent"},
        {"view": {"width": 390, "height": 800, "touch": True, "dark": True}}, {"open": address}, {"run": overflow},
        {"view": {"width": 320, "height": 700, "touch": True}}, {"open": address},
        {"run": "document.querySelectorAll('details').forEach(one => { one.open = true; })"}, {"run": overflow},
        {"view": {"scripts": False}}, {"open": address}, {"run": "document.querySelectorAll('svg rect').length > 100"})
    assert log == []
    assert results[2] == 0 < results[5]
    assert (results[1], results[3], results[9], results[14], results[18], results[21]) == (0, True, True, 0, 0, True)
    assert re.fullmatch(r"Week of \d+ \w+ 2032: [\d,]+ output tokens\nclaude-test-1: [\d,]+\nclaude-test-2: [\d,]+", results[6]) and results[7]
    assert re.fullmatch(r"\w+, \d+ \w+ 203[12]: \d+ prompts?", results[11])


# --- Charts ---

@pytest.mark.parametrize(("days", "unit", "count"), [
    (0, "day", 28), (27, "day", 28), (44, "day", 45), (45, "week", 26), (200, "week", 30), (412, "week", 60), (440, "month", 24), (3000, "month", 99)])
def test_an_axis_covers_the_time(days, unit, count):
    first, last = date(2031, 3, 1), date(2031, 3, 1) + timedelta(days)
    axis = charts.Axis.over(first, last)
    assert (axis.unit, len(axis.starts)) == (unit, count) and axis.starts[0] <= first and axis.starts[-1] <= last
    assert sum(axis.sums(Counter([first, last, first]))) == 3 and axis.sums(Counter([last]))[-1] == 1


def test_numbers_as_people_read_them():
    assert [charts.compact(value) for value in (0, 9_999, 10_000, 12_345, 1_000_000, 2_345_678_901)] == ["0", "9,999", "10K", "12.3K", "1M", "2.3B"]
    assert [charts.share(*pair) for pair in ((0, 0), (0, 5), (1, 1_000), (1, 3), (5, 5))] == ["0%", "0%", "0.1%", "33%", "100%"]
    assert [charts.duration(minutes * 60_000) for minutes in (0, 59, 60, 125, 6_030)] == ["0 min", "59 min", "1 h 00 min", "2 h 05 min", "100 h"]
    assert [charts._round_up(value) for value in (0, 1, 3, 7, 11, 99, 101, 4_321)] == [1, 1, 4, 8, 12, 100, 120, 5_000]
