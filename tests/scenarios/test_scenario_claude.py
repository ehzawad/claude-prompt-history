"""What Claude, the plan, the sign-in and the network can do to summaries. Recording never minds."""
import json
import re
import time

import pytest

from tests.scenarios.checks import is_whole, listed, rows, said


@pytest.fixture
def busy(person):
    """Five sessions that were never recorded."""
    person.sessions = [person.works(f"Plant row {number}", hours=100 + number) for number in range(5)]
    return person


def later(person, hours: float) -> None:
    """Let the time that the gate wrote down lie so much further back."""
    seconds = hours * 3600
    rows(person, "UPDATE pauses SET until = until - ? RETURNING 1", seconds)
    rows(person, "UPDATE calls SET reserved_at = reserved_at - ?, ended_at = ended_at - ?, deadline = deadline - ? RETURNING 1", *[seconds] * 3)


def all_recorded(person, summaries: int) -> None:
    assert len(list(person.chronicle.glob("sessions/*/*/detail.html"))) == len(person.sessions)
    assert len(person.summaries()) == summaries
    for session in person.sessions:
        text = (person.stored(session) / "summary.md").read_text()
        assert ("There is no summary yet." in text) != (person.stored(session) / "summary.json").exists()


# --- The usage limit ---

def test_limit_reached_half_way_then_it_resets(busy):
    busy.claude.plan("ok", "ok", "limit")
    first = busy("process")
    assert first.code == 3 and "Recorded 5 sessions: 5 new." in first.out
    assert "The usage limit of your Claude plan is reached (You've hit your session limit · resets 3:45pm). Try again after" in said(first)
    assert "Left to write: 3 summaries. The same command goes on from there." in first.out
    all_recorded(busy, 2)

    calls = len(busy.claude.calls)
    second = busy("process")
    assert second.code == 3 and len(busy.claude.calls) == calls + 1  # the one trial that a person may make
    all_recorded(busy, 2)

    later(busy, hours=2)
    busy.claude.plan("ok")
    third = busy("process")
    assert third.code == 0 and "Wrote 3 summaries with 3 Claude calls." in third.out and "limit" not in third.out.partition("Saved in:")[0]
    all_recorded(busy, 5)


def test_buying_more_usage_before_the_reset(busy):
    busy.claude.plan("ok", "ok", "limit")
    assert busy("process").code == 3
    busy.claude.plan("extra_usage")
    done = busy("process")
    assert done.code == 0 and "Wrote 3 summaries with 3 Claude calls." in done.out
    assert "calls are billed as extra usage now" in said(done)
    all_recorded(busy, 5)


def test_a_refusal_while_more_usage_pays_concerns_one_session(busy):
    busy.claude.plan("overage_and_refusal", "extra_usage")
    first = busy("process")
    assert first.code == 1 and "Wrote 4 summaries with 5 Claude calls." in first.out and "can't help with this" in said(first)
    assert "calls are billed as extra usage now" in said(first) and "limit" not in said(first)
    all_recorded(busy, 4)
    assert busy("process").code == 0 and len(busy.claude.calls) == 5


def test_a_bigger_plan_before_the_reset(busy):
    busy.claude.plan("limit")
    assert busy("process").code == 3
    busy.claude.plan("ok")
    done = busy("process")
    assert done.code == 0 and "Wrote 5 summaries with 5 Claude calls." in done.out
    assert rows(busy, "SELECT * FROM pauses") == []


def test_the_service_waits_for_the_reset_and_then_goes_on(busy):
    busy.claude_says(
        {"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "resetsAt": int(time.time()) + 5, "rateLimitType": "five_hour"}},
        {"type": "assistant", "error": "rate_limit", "message": {"content": [{"type": "text", "text": "You've hit your session limit"}]}},
        {"type": "result", "subtype": "success", "is_error": True, "api_error_status": 429, "result": "You've hit your session limit",
         "modelUsage": {}}, code=1)
    busy("config", "summaries", "on")
    assert busy("service", "on").code == 0
    busy.wait_for(lambda: "summary limit: " in busy.log(), 30)
    all_recorded(busy, 0)
    busy.has_claude()
    assert busy("service", "off").code == 0

    later(busy, hours=45 / 3600)  # the gate waits for a minute at least
    assert busy("service", "on").code == 0
    ends = rows(busy, "SELECT until FROM pauses WHERE kind = 'limit'")[0]["until"]
    busy.wait_for(lambda: busy.claude.calls, 60)
    assert busy.claude.calls[0]["at"] >= ends and busy.calls_of_other_claude() == 1
    shown = [busy.stored(session) / "summary.md" for session in busy.sessions]  # written after summary.json
    busy.wait_for(lambda: not any("There is no summary yet." in file.read_text() for file in shown), 30)
    assert len(busy.claude.calls) == 5
    all_recorded(busy, 5)


# --- Signing in ---

@pytest.mark.parametrize("mode", ["signed_out", "login_expired"])
def test_signed_out_then_signed_in(busy, mode):
    busy.claude.plan(mode)
    busy.claude.signed_in(False)
    first = busy("process")
    assert first.code == 3 and "Recorded 5 sessions: 5 new." in first.out
    assert "Claude Code's sign-in does not work" in said(first) and "Sign in with `claude auth login`" in said(first)
    assert len(busy.claude.calls) <= 2
    all_recorded(busy, 0)
    assert "Claude Code is not signed in, which summaries need. Sign in with `claude auth login`" in said(busy("doctor"))

    busy.claude.plan("ok")
    busy.claude.signed_in()
    done = busy("process")
    assert done.code == 0 and "Wrote 5 summaries with 5 Claude calls." in done.out
    all_recorded(busy, 5)
    healthy = busy("doctor")
    assert healthy.code == 0 and "signed in (claude.ai)" in healthy.out and "wait until" not in healthy.out


# --- Another claude, or none ---

def test_claude_is_missing(busy):
    busy.without_claude()
    done = busy("process")
    assert done.code == 3 and "Recorded 5 sessions: 5 new." in done.out
    assert "because Claude Code's `claude` command was not found. Install Claude Code or put `claude` on your PATH." in said(done)
    all_recorded(busy, 0)
    assert busy("process", "--no-summaries").code == 0
    assert "the `claude` command was not found. Summaries need it, recording does not." in said(busy("doctor"))
    busy.has_claude()
    assert "Wrote 5 summaries" in busy("process").out


ANSWER = {"title": "Rows", "outcome": "Planted.", "what_happened": ["Rows."], "decisions": [], "open_items": []}
UNKNOWN_FORMATS = {
    "plain text": (["Hello! I read the session and here is what I think of it."], 0),
    "other events": ([{"kind": "start", "v": 3}, {"kind": "final", "payload": {"answer": ANSWER}}], 0),
    "other fields": ([{"type": "result", "subtype": "done", "output": ANSWER}], 0),
    "the answer elsewhere": ([{"type": "result", "subtype": "success", "is_error": False, "result": "", "outputs": [ANSWER], "modelUsage": {}}], 0),
    "other types": ([{"type": "result", "subtype": "success", "is_error": False, "result": [1], "structured_output": "Planted.",
                      "modelUsage": ["x"], "stop_reason": {}, "terminal_reason": 7, "api_error_status": "none"}], 0),
    "nothing": ([], 0),
    "a dropped option": (["error: unknown option '--safe-mode'"], 1),
}


@pytest.mark.parametrize("name", UNKNOWN_FORMATS)
def test_claude_is_updated_to_one_that_answers_in_an_unknown_format(busy, name):
    lines, code = UNKNOWN_FORMATS[name]
    busy.claude_says(*lines, code=code)
    done = busy("process")
    assert "Traceback" not in done.out + done.err and "mistake in Chronicle" not in done.err, done
    assert "Recorded 5 sessions: 5 new." in done.out
    # The plan is not used up on answers nobody can read.
    if code:
        assert done.code == 3 and "Claude cannot be used now: error: unknown option '--safe-mode'." in said(done)
        assert busy.calls_of_other_claude() <= 2, "as many as were begun together"
    else:
        assert done.code == 1 and "5 summaries could not be written: " in said(done)
        assert busy.calls_of_other_claude() <= 10
    all_recorded(busy, 0)
    shown = said(busy("show", "row 0"))
    assert "There is no summary yet." in shown and "Plant row 0" in shown
    busy.has_claude()
    again = busy("process")
    assert again.code == 0 and "Wrote 5 summaries" in again.out
    all_recorded(busy, 5)


# --- Answers that cannot be used ---

@pytest.mark.parametrize("mode, says", [
    ("empty", "unusable answer"), ("blank", "unusable answer"), ("invalid", "unusable answer"), ("no_answer", "unusable answer"),
    ("cut_off", "API Error: Connection lost mid-response"), ("refusal", "can't help with this"), ("quiet_refusal", "refused without saying why"),
    ("too_long", "Prompt is too long"), ("crash", "internal trouble"), ("broken_output", "")])
def test_an_answer_that_cannot_be_used_never_replaces_a_summary(person, mode, says):
    session = person.works("Plant beans")
    person.sessions = [session]
    person.claude_summarizes("The beds are ready.")
    assert person("process").code == 0
    good = (person.stored(session) / "summary.json").read_bytes()
    person.goes_on(session, "And peas")
    person.claude.plan(mode)
    calls = len(person.claude.calls)
    done = person("process")
    assert done.code == 1 and "1 summary could not be written" in said(done) and says in said(done), done
    assert len(person.claude.calls) - calls <= 2  # at most one more try
    text = (person.stored(session) / "summary.md").read_text()
    assert "The beds are ready." in text and "The session went on after this was written" in text
    assert json.loads(good)["outcome"] in person("show", session.id[:8]).out
    assert (person.stored(session) / "summary.json").read_bytes() == good
    assert re.search(r" (failed|older) ", listed(person, session))

    person.claude.plan("ok")
    person.claude_summarizes("Beans and peas stand in the beds.")
    assert person("process", "--force").code == 0
    assert "Beans and peas stand in the beds." in person("show", session.id[:8]).out
    is_whole(person, session)


def test_no_network(busy):
    busy.claude.plan("offline")
    done = busy("process")
    assert done.code == 1 and "Recorded 5 sessions: 5 new." in done.out
    assert "Unable to connect to API (ENOTFOUND)" in said(done) and len(busy.claude.calls) <= 5
    all_recorded(busy, 0)
    for words in (("list",), ("show", "row 1"), ("search", "row"), ("open", "row 1")):
        assert busy(*words).code == 0, words
    busy.claude.plan("ok")
    assert "Wrote 5 summaries" in busy("process").out
    all_recorded(busy, 5)
