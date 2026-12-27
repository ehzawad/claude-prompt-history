import json
import math
import multiprocessing
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from chronicle import claude_cli, db, gate, paths, settings
from chronicle.claude_cli import Outcome
from tests.support.fake_claude import RESETS_IN, FakeClaude

SCHEMA = {"type": "object", "properties": {"title": {"type": "string"}}, "required": ["title"]}
SESSION = "11111111-1111-4111-8111-111111111111"
HOUR = 3600
spawn = multiprocessing.get_context("spawn")


@pytest.fixture(autouse=True)
def fake(tmp_path, monkeypatch):
    fake = FakeClaude(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CHRONICLE_HOME", str(tmp_path / "chronicle"))
    monkeypatch.setenv("PATH", f"{fake.bin}:/usr/bin:/bin")
    monkeypatch.setattr(claude_cli, "_stopping", False)
    monkeypatch.setattr(claude_cli, "STOP_GRACE", 0.3)
    monkeypatch.setattr(gate, "_tried", False)
    monkeypatch.setattr(gate, "_unwritten", {})
    return fake


def ask(prompt="Summarize: a function was renamed.", **options):
    return gate.ask(prompt, SCHEMA, **{"purpose": "summary", "session_id": SESSION} | options)


def auto(prompt="Summarize: a function was renamed.", **options):
    return ask(prompt, automatic=True, **options)


def rows():
    with db.connect() as conn:
        return [dict(row) for row in conn.execute("SELECT * FROM calls ORDER BY id")]


def pauses():
    return {pause.kind: pause for pause in gate.status().pauses}


def forget_pauses():
    with db.connect() as conn:
        conn.execute("DELETE FROM pauses")


def pass_time(seconds):
    """Move everything written down into the past."""
    with db.connect() as conn:
        conn.execute("UPDATE pauses SET noted = noted - ?, until = until - ?", (seconds, seconds))
        conn.execute("UPDATE calls SET ended_at = ended_at - ?, deadline = deadline - ?", (seconds, seconds))


# --- the ordinary call ---

def test_a_call_is_written_down(fake):
    fake.answer = {"title": "Renamed"}
    settings.save("model", "opus")
    settings.save("effort", "high")
    reply = ask()
    assert (reply.outcome, reply.answer, reply.called) == (Outcome.OK, {"title": "Renamed"}, True)
    args = fake.calls[0]["args"]
    assert args[args.index("--model") + 1] == "opus" and args[args.index("--effort") + 1] == "high"
    row, = rows()
    assert (row["outcome"], row["session_id"], row["purpose"], row["automatic"], row["asked_model"], row["model"]) == (
        "ok", SESSION, "summary", 0, "opus", "claude-example-5")
    assert row["cost_estimate"] == 0.021 and row["input_tokens"] and row["output_tokens"] and row["ended_at"] >= row["reserved_at"]


def test_the_same_question_is_paid_once(fake):
    first = ask()
    again = auto()
    assert again.answer == first.answer and not again.called and again.model == first.model and again.at == rows()[0]["ended_at"]
    assert ask(fresh=True).called and ask("Summarize: something else.").called
    settings.save("effort", "low")
    assert ask().called
    assert len(fake.calls) == 4


def test_an_answer_survives_trouble_with_the_database(fake, monkeypatch):
    connect, opened = db.connect, []

    def fail_after_reserving():
        opened.append(1)
        if len(opened) > 1:
            raise db.sqlite3.OperationalError("database or disk is full")
        return connect()

    monkeypatch.setattr(db, "connect", fail_after_reserving)
    assert ask().outcome is Outcome.OK


@pytest.fixture
def full_disk(monkeypatch):
    """While True, no answer can be written down, though a new call can."""
    state = {"full": True}

    class Full(db._Connection):
        def execute(self, sql, *given):
            if state["full"] and "INTO calls" in sql and "answer" in sql:
                raise db.sqlite3.OperationalError("database or disk is full")
            return super().execute(sql, *given)

    monkeypatch.setattr(db, "_Connection", Full)
    return state


def test_a_call_whose_end_cannot_be_written_down_is_not_waited_for(fake, full_disk):
    fake.plan("invalid", "ok")
    begun = time.monotonic()
    assert ask().outcome is Outcome.OK and len(fake.calls) == 2
    assert ask(fresh=True).called
    assert time.monotonic() - begun < 15


def test_what_could_not_be_written_down_at_once_is_written_later(fake, full_disk):
    fake.plan("ok", "limit")
    answer = ask().answer
    ask("Another.")
    full_disk["full"] = False
    again = ask()
    assert again.answer == answer and not again.called and len(fake.calls) == 2
    assert [row["outcome"] for row in rows()] == ["ok", "limit"] and "limit" in pauses()


@pytest.mark.parametrize("full", [False, True], ids=["at once", "later"])
def test_the_answer_about_a_session_that_is_deleted_during_the_call_is_not_kept(fake, full_disk, full):
    full_disk["full"] = full
    reply = ask(gone=lambda: bool(fake.calls))
    full_disk["full"] = False
    ask("Another.")
    assert (reply.outcome, reply.answer, reply.calls) == (Outcome.CANCELLED, None, 1) and "deleted" in reply.message
    assert [row["answer"] is None for row in rows()] == [True, False]


def test_an_answer_belongs_to_its_question_also_when_the_database_was_built_again_since(fake, monkeypatch):
    """The first call of the new database would have the number of the first one of the old."""
    begin, asked = gate.call_claude, []

    def meanwhile(prompt, *given, **options):
        asked.append(prompt)
        if len(asked) == 1:
            paths.database().unlink()
            fake.answer = {"title": "Second"}
            assert ask("Second.").answer == {"title": "Second"}
            fake.answer = {"title": "First"}
        return begin(prompt, *given, **options)

    monkeypatch.setattr(gate, "call_claude", meanwhile)
    ask("First.")
    assert [json.loads(row["answer"])["title"] for row in rows()] == ["First", "Second"]
    assert [ask(prompt).answer["title"] for prompt in ("First.", "Second.")] == ["First", "Second"] and len(asked) == 2


def test_the_same_words_about_another_session_are_another_question(fake):
    ask()
    assert ask(session_id="22222222-2222-4222-8222-222222222222").called and not ask().called


# --- failures and repeats ---

def test_a_bad_answer_is_tried_once_more(fake):
    fake.plan("schema_enforcement", "ok")
    assert ask().outcome is Outcome.OK
    fake.plan("empty")
    reply = ask("Summarize: something else.")
    assert reply.outcome is Outcome.TRANSIENT and reply.answer is None
    assert len(fake.calls) == 4
    assert [row["answer"] is None for row in rows()] == [True, False, True, True]
    assert reply.calls == 2 and gate.status().automatic_today == 0


def test_every_call_that_was_started_counts(fake):
    settings.save("daily_cap", 4)
    fake.plan("invalid", "ok", "signed_out", "ok")
    assert (auto().calls, auto().calls, auto("Another.").calls) == (2, 0, 1)
    forget_pauses()
    assert auto("Another.").calls == 1 and gate.status().automatic_today == 4
    assert auto("One more.").outcome is Outcome.LIMIT and len(fake.calls) == 4


@pytest.mark.parametrize("mode", ["overloaded", "refusal", "crash", "limit"])
def test_other_failures_are_not_repeated_at_once(fake, mode):
    fake.plan(mode)
    ask()
    assert len(fake.calls) == 1


def test_a_call_counts_although_its_repetition_was_stopped_before_it_began(fake, monkeypatch):
    fake.plan("invalid")
    begin = gate.call_claude
    monkeypatch.setattr(gate, "call_claude", lambda *given, **options: (begin(*given, **options), claude_cli.stop())[0])
    reply = ask()
    assert (reply.outcome, reply.called, len(fake.calls)) == (Outcome.CANCELLED, True, 1)


@pytest.mark.parametrize("mode", ["refusal", "too_long"])
def test_what_claude_will_refuse_again_is_not_repeated_automatically(fake, mode):
    fake.plan(mode)
    first = auto()
    pass_time(100 * HOUR)
    second = auto()
    assert second.outcome is first.outcome and not second.called
    assert len(fake.calls) == 1
    ask()
    assert len(fake.calls) == 2


def test_a_failed_call_is_repeated_later_and_less_and_less(fake):
    fake.plan("crash")
    waits = []
    while auto().called:
        reply = auto()
        assert not reply.called and reply.outcome is Outcome.TRANSIENT
        if reply.not_before == math.inf:
            break
        waits.append(round(reply.not_before - time.time(), -1))
        pass_time(waits[-1] - 60)
        assert not auto().called
        pass_time(120)
    assert waits == list(gate.RETRY_DELAYS)
    pass_time(100 * HOUR)
    assert not auto().called and ask().called


@pytest.mark.parametrize("mode", ["offline", "organization_out_of_reach"])
def test_being_offline_never_gives_up(fake, mode):
    fake.plan(mode)
    for _ in range(8):
        assert auto().called
        assert "transient" in pauses()
        assert not auto("Summarize: something else.").called
        pass_time(HOUR)  # the longest that a question waits after the network came back
    fake.plan("ok")
    assert auto().outcome is Outcome.OK


def test_a_day_without_a_network_does_not_use_up_the_daily_cap(fake):
    fake.plan("offline")
    hours = 0
    while hours < 24:
        assert auto(f"Question at {hours}.").called
        wait = pauses()["transient"].until - time.time()
        assert wait <= HOUR
        hours += wait / HOUR
        pass_time(wait + 1)
    assert len(fake.calls) == gate.status().automatic_today < settings.load()["daily_cap"] * 3 / 4
    fake.plan("ok", "offline")
    assert auto().called and auto("Another.").called and pauses()["transient"].until < time.time() + gate.TROUBLE_PAUSE + 1


@pytest.mark.parametrize("mode, kind", [("offline", "transient"), ("limit", "limit"), ("bad_model", "config"), ("overloaded", "")])
def test_what_was_noted_while_the_clock_was_ahead_stops_nothing(fake, mode, kind):
    fake.plan(mode)
    auto()
    assert "".join(pauses()) == kind
    pass_time(-10 * 24 * HOUR)  # as if it had been ten days fast
    assert not pauses()
    fake.plan("ok", "offline")
    assert auto().outcome is Outcome.OK
    assert auto("Another.").called and set(pauses()) == {"transient"} and pauses()["transient"].until < time.time() + HOUR
    assert not auto("A third.").called


@pytest.fixture
def clock(monkeypatch):
    """How many seconds the clock of this computer is ahead. Claude's is always right."""
    state, real = {"ahead": 0}, time.time
    monkeypatch.setattr(gate.time, "time", lambda: real() + state["ahead"])
    return state


@pytest.mark.parametrize("ahead", [HOUR / 2, 6 * HOUR, 48 * HOUR])
def test_a_limit_met_while_the_clock_was_ahead_lasts_until_it_ends_once_the_clock_is_right(fake, clock, ahead):
    clock["ahead"] = ahead
    fake.plan("limit")
    assert auto().outcome is Outcome.LIMIT
    clock["ahead"] = 0
    if pauses():
        assert pauses()["limit"].until < time.time() + RESETS_IN + 30
    assert auto("Another.").outcome is Outcome.LIMIT
    assert abs(pauses()["limit"].until - time.time() - RESETS_IN) < 30
    fake.plan("ok")
    pass_time(RESETS_IN + 60)
    assert auto("Another.").outcome is Outcome.OK and not pauses()


@pytest.mark.parametrize("mode, kind", [("limit", "limit"), ("extra_usage", "extra"), ("bad_model", "config"), ("offline", "transient")])
def test_no_pause_that_was_noted_while_the_clock_was_ahead_comes_back(fake, clock, mode, kind):
    clock["ahead"] = 48 * HOUR
    fake.plan(mode)
    auto()
    assert list(pauses()) == [kind]
    clock["ahead"] = 0
    assert not pauses() and gate.blocked(automatic=True) is None
    fake.plan("ok")
    assert auto("Another.").outcome is Outcome.OK
    clock["ahead"] = 48 * HOUR + 60
    assert not pauses()


def test_a_limit_costs_few_calls_while_the_clock_is_ahead(fake, clock):
    """By this clock it ended hours ago, whenever it is asked."""
    fake.plan("limit")
    clock["ahead"] = 6 * HOUR
    for _ in range(48):  # every minute
        auto()
        clock["ahead"] += 60
    assert len(fake.calls) == 1


def test_a_claude_that_did_not_start_made_no_call(fake):
    fake.command.write_text("#!/no/such/interpreter\n")
    reply = auto()
    assert (reply.outcome, reply.calls, rows()) == (Outcome.CONFIG, 0, []) and "config" in pauses()


def test_a_cancelled_call_is_not_a_failure(fake, monkeypatch):
    claude_cli.stop()
    reply = auto()
    assert (reply.outcome, reply.called, fake.calls) == (Outcome.CANCELLED, False, [])
    monkeypatch.setattr(claude_cli, "_stopping", False)
    fake.plan("terminated", "ok")
    assert auto().outcome is Outcome.CANCELLED
    assert auto().outcome is Outcome.OK
    assert [row["outcome"] for row in rows()] == ["cancelled", "ok"], "without the one that was not begun"


# --- pauses ---

def test_a_limit_stops_every_call_until_it_ends(fake):
    fake.plan("limit", "ok")
    reply = auto()
    assert reply.outcome is Outcome.LIMIT and reply.called
    for blocked in (ask("Another."), auto("Another."), gate.blocked(), gate.blocked(automatic=True)):
        assert blocked.outcome is Outcome.LIMIT and not blocked.called
        assert abs(blocked.not_before - time.time() - RESETS_IN) < 30
        assert "session limit" in blocked.message
    assert len(fake.calls) == 1
    pass_time(RESETS_IN + 60)
    assert gate.blocked(automatic=True) is None
    assert auto("Another.").outcome is Outcome.OK


@pytest.fixture
def limited(fake, monkeypatch):
    """A limit that another process met."""
    fake.plan("limit")
    auto("The one that met the limit.")
    monkeypatch.setattr(gate, "_tried", False)
    fake.plan("ok")
    return pauses()["limit"].until


def test_a_command_tries_once_during_a_limit_and_success_ends_it(fake, limited):
    assert not auto().called and gate.blocked(automatic=True) and gate.blocked() is None
    assert ask().outcome is Outcome.OK
    assert "limit" not in pauses()
    assert ask("Another.").called and auto("A third.").called


def test_a_second_limit_answer_ends_the_trying_and_counts_from_now(fake, limited):
    pass_time(600)
    fake.plan("limit")
    reply = ask()
    assert reply.called and reply.outcome is Outcome.LIMIT
    assert abs(pauses()["limit"].until - time.time() - RESETS_IN) < 30
    assert gate.blocked().outcome is Outcome.LIMIT
    assert not ask("Another.").called and not auto("Another.").called
    assert len(fake.calls) == 2


def test_a_trial_that_ends_sooner_than_known_shortens_the_pause(fake, limited):
    with db.connect() as conn:
        conn.execute("UPDATE pauses SET until = until + 86400")
    fake.plan("limit")
    ask()
    assert abs(pauses()["limit"].until - time.time() - RESETS_IN) < 30


@pytest.mark.parametrize("mode", ["limit_without_time", "offline", "terminated"])
def test_a_trial_that_says_nothing_new_leaves_the_pause(fake, limited, mode):
    fake.plan(mode)
    assert ask().called
    assert pauses()["limit"].until == pytest.approx(limited, abs=30) and not pauses()["limit"].guessed
    assert not ask("Another.").called


@pytest.mark.parametrize("mode", ["refusal", "empty"])
def test_any_answer_to_a_trial_shows_that_the_limit_is_over(fake, limited, mode):
    fake.plan(mode, "ok")
    ask()
    assert "limit" not in pauses()


def test_a_trial_paid_with_extra_usage_frees_only_what_was_asked_for(fake, limited):
    fake.plan("extra_usage")
    assert ask().outcome is Outcome.OK
    assert ask("Another.").called and not auto("A third.").called


@pytest.mark.parametrize("mode, calls", [("slow", 4), ("limit", 1)])
def test_the_rest_of_a_batch_waits_for_the_trial(fake, limited, mode, calls):
    fake.plan(mode)
    before, replies = len(fake.calls), []
    batch = [threading.Thread(target=lambda n=n: replies.append(ask(f"Question {n}."))) for n in range(4)]
    for thread in batch:
        thread.start()
    while len(fake.calls) == before:
        time.sleep(0.02)
    stopped = gate.blocked()
    for thread in batch:
        thread.join()
    assert len(fake.calls) - before == calls
    assert (stopped is None) == (mode == "slow")
    entries = sorted(call["at"] for call in fake.calls[before:])
    assert all(at - entries[0] > 0.9 for at in entries[1:])
    assert {reply.outcome for reply in replies} == {Outcome.OK if mode == "slow" else Outcome.LIMIT}


def test_a_batch_that_met_the_limit_itself_does_not_try_again(fake):
    fake.plan("limit")
    ask()
    assert not ask("Another.").called and len(fake.calls) == 1


def test_a_limit_without_a_time_pauses_for_an_hour_and_is_marked_as_a_guess(fake):
    fake.plan("limit_without_time", "limit", "limit_without_time")
    auto()
    assert abs(pauses()["limit"].until - time.time() - HOUR) < 30 and pauses()["limit"].guessed
    for guessed in (False, True):
        pass_time(HOUR + 60)
        assert auto().called and pauses()["limit"].guessed == guessed


def test_a_warning_does_not_pause(fake):
    fake.plan("warning")
    assert auto().outcome is Outcome.OK and pauses() == {}


@pytest.mark.parametrize("mode", ["extra_usage", "overage"])
def test_extra_usage_is_never_spent_automatically(fake, mode):
    fake.plan(mode)
    assert auto().outcome is Outcome.OK
    reply = auto("Another.")
    assert (reply.outcome, reply.called) == (Outcome.LIMIT, False) and "extra usage" in reply.message
    assert ask("Another.").outcome is Outcome.OK and len(fake.calls) == 2


def test_automatic_calls_go_on_when_an_answer_was_not_billed_as_extra_usage(fake):
    """The user has a bigger plan now, long before the limit of the old one would have ended."""
    fake.plan("extra_usage", "ok")
    ask()
    assert "extra" in pauses() and ask("Another.").outcome is Outcome.OK and not pauses()
    assert auto("A third.").called


def test_an_answer_to_a_call_that_began_before_the_plan_was_used_up_tells_nothing_new(fake):
    fake.plan("waits", "extra_usage")
    first = threading.Thread(target=ask)
    first.start()
    _until(lambda: fake.calls)
    ask("Another.")
    (fake.state / "go").touch()
    first.join()
    assert [row["outcome"] for row in rows()] == ["ok", "ok"] and list(pauses()) == ["extra"]


def test_a_bad_answer_that_cost_extra_is_not_asked_for_again_automatically(fake):
    fake.plan("overage_and_invalid")
    assert auto().called and not auto("Another.").called and len(fake.calls) == 1
    assert ask("Another.").outcome is Outcome.TRANSIENT and len(fake.calls) == 3


def test_what_goes_wrong_while_extra_usage_pays_is_no_limit(fake):
    fake.plan("overage_and_refusal", "ok")
    assert ask().outcome is Outcome.REFUSED and list(pauses()) == ["extra"]
    assert ask("Another.").outcome is Outcome.OK


def test_a_limit_wins_over_what_else_is_wrong_with_the_answer(fake):
    fake.plan("limit_and_invalid")
    for question in ("One.", "Two."):
        assert auto(question).outcome is Outcome.LIMIT
    assert len(fake.calls) == 1 and pauses()["limit"].message == "the usage limit is reached"


@pytest.mark.parametrize("mode, outcome", [("signed_out", Outcome.AUTH), ("bad_model", Outcome.CONFIG)])
def test_setup_problems_stop_automatic_calls_until_one_succeeds(fake, mode, outcome):
    fake.plan(mode, mode, "ok")
    first = auto()
    assert first.outcome is outcome and first.hint
    waiting = auto("Another.")
    assert (waiting.outcome, waiting.hint, waiting.called) == (outcome, first.hint, False)
    assert ask("Another.").called
    assert not auto("Another.").called
    assert ask("Another.").outcome is Outcome.OK
    assert auto("A third.").called
    assert gate.status().automatic_today == 2  # also the one that failed


@pytest.mark.parametrize("before", ["login_expired", "bad_model", "offline"])
@pytest.mark.parametrize("mode", ["refusal", "empty"])
def test_any_answer_by_hand_shows_that_claude_can_be_used_again(fake, before, mode):
    fake.plan(before, mode)
    auto()
    assert pauses()
    ask("Another.")
    assert not pauses() and gate.failed() is None


def days_pass(days):
    """The daemon asks again whenever it is time to, for questions that were not asked before."""
    for number in range(int(days * 24 * HOUR / gate.LOGIN_LOOK)):
        blocked = gate.blocked(automatic=True)
        assert blocked is None or blocked.not_before > time.time(), "or the daemon would never rest"
        auto(f"Day {number}.")
        pass_time(gate.LOGIN_LOOK + 1)


@pytest.mark.parametrize("after, tries", [({"yes": False}, 0), ({"loginExpiresAt": "2030-01-01T00:00:00Z"}, 3)],
                         ids=["signed out", "login refused"])
def test_nothing_of_a_session_is_sent_until_the_user_has_signed_in_again(fake, after, tries):
    fake.signed_in(**after)
    fake.plan("signed_out")
    assert auto().outcome is Outcome.AUTH
    days_pass(1)
    assert [call["prompt"] for call in fake.calls[1:]] == [gate._TRY] * tries and list(pauses()) == ["auth"]
    fake.signed_in(loginExpiresAt="2031-01-01T00:00:00Z")
    fake.plan("ok")
    pass_time(gate.LOGIN_LOOK + 1)
    assert gate.blocked(automatic=True) is None and auto().outcome is Outcome.OK and not pauses()


@pytest.mark.parametrize("ahead", [HOUR, 72 * HOUR])
def test_a_login_that_failed_while_the_clock_was_ahead_is_not_tried_more_often(fake, ahead):
    fake.plan("login_expired")
    auto()
    pass_time(-ahead)  # the clock was set right
    days_pass(2)
    assert [call["prompt"] for call in fake.calls[1:]] == [gate._TRY] * 8 and list(pauses()) == ["auth"]
    fake.plan("ok")
    pass_time(gate.SETUP_PAUSE + 1)
    assert auto().outcome is Outcome.OK and not pauses()


@pytest.mark.parametrize("ahead, days", [(24 * HOUR, 3), (72 * HOUR, 4)])
def test_after_days_with_the_clock_ahead_a_login_that_works_again_is_noticed_within_hours(fake, ahead, days):
    fake.plan("login_expired")
    auto()
    days_pass(days)
    pass_time(-ahead)  # the clock was set right: some of the tries are past, others seem still to come
    before = len(fake.calls)
    days_pass(1)
    assert [call["prompt"] for call in fake.calls[before:]] == [gate._TRY] * 4
    fake.plan("ok")
    pass_time(gate.SETUP_PAUSE + 1)
    assert auto().outcome is Outcome.OK and not pauses()


def test_after_another_login_that_failed_nothing_is_sent_also_when_the_clock_was_ahead_before(fake):
    fake.plan("login_expired")
    auto()
    pass_time(-72 * HOUR)
    fake.signed_in(loginExpiresAt="2031-01-01T00:00:00Z")
    assert ask().called
    assert auto("Another.").outcome is Outcome.AUTH and len(fake.calls) == 2


@pytest.mark.parametrize("name, method", [("CLAUDE_CODE_OAUTH_TOKEN", "oauth_token"), ("ANTHROPIC_API_KEY", "api_key")])
def test_a_new_token_in_the_environment_is_noticed(fake, monkeypatch, name, method):
    """`claude auth status` tells nothing about it."""
    fake.signed_in(authMethod=method)
    settings.save("api_key_billing", method == "api_key")
    monkeypatch.setenv(name, "invented-1")
    fake.plan("login_expired", "ok")
    assert auto().outcome is Outcome.AUTH
    monkeypatch.setenv(name, "invented-2")
    assert not auto().called
    pass_time(gate.LOGIN_LOOK + 1)
    assert gate.blocked(automatic=True) is None and auto().outcome is Outcome.OK
    assert len(fake.calls) == 2 and not pauses()


def test_a_login_that_looks_the_same_is_tried_with_nothing_of_a_session(fake):
    fake.plan("login_expired", "ok")
    assert auto().outcome is Outcome.AUTH
    pass_time(gate.SETUP_PAUSE + 1)
    assert gate.blocked(automatic=True) is None and len(fake.calls) == 1, "only a question that waits is a reason to try"
    assert auto().outcome is Outcome.OK and not pauses()
    assert ["renamed" in call["prompt"] for call in fake.calls] == [True, False, True]
    assert gate.status().automatic_today == 3


@pytest.mark.parametrize("mode, again", [("offline", HOUR), ("crash", gate.SETUP_PAUSE), ("limit", RESETS_IN), ("bad_model", gate.SETUP_PAUSE)])
def test_a_try_of_the_login_that_tells_nothing_is_made_again_later(fake, mode, again):
    fake.plan("login_expired", mode, "ok")
    auto()
    pass_time(gate.SETUP_PAUSE + 1)
    assert not auto().called and not auto().called and len(fake.calls) == 2
    assert gate.blocked(automatic=True).not_before > time.time()
    pass_time(again + 1)
    assert auto().outcome is Outcome.OK and not pauses()


def test_a_login_is_not_tried_when_no_automatic_call_may_be_made(fake):
    fake.plan("login_expired", "ok")
    auto()
    pass_time(gate.SETUP_PAUSE + 1)
    assert auto(unwanted=lambda: "they were turned off").outcome is Outcome.CANCELLED
    settings.save("daily_cap", 1)
    assert not auto().called and "daily cap" in gate.blocked(automatic=True).message
    assert len(fake.calls) == 1


def test_a_call_by_hand_ends_the_wait_for_a_login_that_looks_the_same(fake):
    fake.plan("login_expired", "login_expired", "ok")
    assert auto().outcome is Outcome.AUTH and not auto().called
    assert ask().called and not auto("Another.").called
    assert ask().outcome is Outcome.OK and auto("Another.").called


def test_a_key_that_would_be_billed_is_met_once_and_used_when_the_user_agrees(fake):
    fake.signed_in(authMethod="api_key")
    fake.plan("api_key")
    assert auto().outcome is Outcome.AUTH
    days_pass(1)
    assert len(fake.calls) == 1
    settings.save("api_key_billing", True)
    pass_time(gate.LOGIN_LOOK + 1)
    assert auto().outcome is Outcome.OK


@pytest.mark.parametrize("mode", ["crash", "invalid"])
def test_when_every_question_fails_automatic_calls_stop_and_say_what_to_do(fake, mode):
    """Whatever it is, it is not about one question."""
    fake.plan(mode)
    for number in range(gate.GENERAL):
        assert auto(f"Question {number}.").called
    before = len(fake.calls)
    reply = auto("One more.")
    assert not reply.called and "claude -p hello" in reply.hint and reply.not_before > time.time() + 5 * HOUR
    fake.plan("offline")
    assert ask("By hand.").called and "claude -p hello" in pauses()["transient"].hint, "the longer pause stays as it was"
    fake.plan(mode)
    pass_time(7 * HOUR)
    assert auto("One more.").called and not auto("Yet another.").called
    assert len(fake.calls) <= before + 3
    fake.plan("ok")
    assert ask("Asked for.").outcome is Outcome.OK
    assert auto("Yet another.").called


def test_failures_of_single_questions_or_of_the_network_do_not_stop_the_others(fake):
    fake.plan("crash", "crash", "crash", "ok", "crash", "offline")
    for number in range(5):
        assert auto(f"Question {number}.").called
    for number in range(gate.GENERAL):
        ask(f"Offline {number}.")
    assert pauses()["transient"].until < time.time() + HOUR
    pass_time(HOUR)
    assert auto("One more.").called


def test_changing_the_model_lifts_the_pause_it_caused(fake):
    fake.plan("bad_model", "ok")
    auto()
    settings.save("model", "haiku")
    assert auto().outcome is Outcome.OK


def test_an_answer_with_the_model_before_does_not_lift_the_pause_of_the_new_one(fake):
    fake.plan("waits", "bad_model")
    replies = []
    first = threading.Thread(target=lambda: replies.append(ask("With the old model.")))
    first.start()
    _until(lambda: fake.calls)
    settings.save("model", "haiku")
    ask("With the new model.")
    (fake.state / "go").touch()
    first.join()
    assert replies[0].called and "config" in pauses() and not auto("Again.").called


@pytest.mark.parametrize("mode, stays", [("bad_model", []), ("limit", ["limit"]), ("signed_out", ["auth"]), ("offline", ["transient"])])
def test_a_daemon_that_starts_tries_again_only_what_its_environment_can_change(fake, mode, stays):
    fake.plan(mode)
    auto()
    gate.set_up_anew()
    assert list(pauses()) == stays


# --- the daily cap ---

def test_daily_cap_counts_automatic_calls_only(fake):
    settings.save("daily_cap", 2)
    ask("Asked for.")
    assert auto("One.").called and auto("Two.").called
    reply = auto("Three.")
    assert reply.outcome is Outcome.LIMIT and not reply.called and "daily_cap" in reply.hint
    assert reply.not_before == db.tomorrow() and reply.message == "the daily cap of 2 automatic calls is reached"
    settings.save("daily_cap", 1)
    assert auto("Three.").message == "the daily cap of 1 automatic call is reached"
    settings.save("daily_cap", 2)
    assert auto("One.").outcome is Outcome.OK  # its answer is known
    assert ask("Three.").called
    with db.connect() as conn:
        conn.execute("UPDATE calls SET day = '2020-01-01'")
    assert auto("Four.").called


def test_a_rebuilt_database_waits_a_day(fake):
    ask()
    paths.make_dir(paths.sessions_dir() / "-work-demo" / SESSION)
    paths.database().unlink()
    reply = auto()
    assert reply.outcome is Outcome.LIMIT and reply.not_before == db.tomorrow()
    assert ask().called
    assert "rebuilt" in pauses()


# --- several processes ---

def _ask_when_told(start, prompt, options, results):
    start.wait()
    reply = gate.ask(prompt, SCHEMA, purpose="summary", **options)
    results.put((str(reply.outcome), reply.called))


def _together(prompts, **options):
    start, results = spawn.Barrier(len(prompts)), spawn.Queue()
    workers = [spawn.Process(target=_ask_when_told, args=(start, prompt, options, results)) for prompt in prompts]
    for worker in workers:
        worker.start()
    answers = [results.get(timeout=60) for _ in workers]
    for worker in workers:
        worker.join(20)
    return answers


def test_processes_share_the_daily_cap(fake):
    settings.save("daily_cap", 3)
    answers = _together([f"Question {n}." for n in range(8)], automatic=True)
    assert sorted(answers) == [("limit", False)] * 5 + [("ok", True)] * 3
    assert len(fake.calls) == 3


@pytest.mark.parametrize("options", [{}, {"automatic": True}, {"fresh": True}])
def test_processes_do_not_ask_the_same_thing_twice(fake, options):
    """The others wait for the answer, which is as good as one of their own."""
    ask("The same question.")
    if not options.get("fresh"):
        with db.connect() as conn:
            conn.execute("DELETE FROM calls")
    before = len(fake.calls)
    fake.plan("slow")
    answers = _together(["The same question."] * 5, **options)
    assert len(fake.calls) == before + 1
    assert sorted(answers) == [("ok", False)] * 4 + [("ok", True)]


def test_a_question_that_fails_elsewhere_is_asked_here(fake):
    fake.plan("invalid", "invalid", "ok")
    answers = _together(["The same question."] * 2)
    assert ("ok", True) in answers and len(fake.calls) == 3


def test_waiting_for_another_process_can_be_stopped(fake):
    fake.plan("hangs")
    process = _asks(fake)
    threading.Timer(0.5, claude_cli.stop).start()
    reply = gate.ask("Summarize: a function was renamed.", {"type": "object"}, purpose="summary")
    assert (reply.outcome, reply.called, len(fake.calls)) == (Outcome.CANCELLED, False, 1)
    _kill(fake, process)


@pytest.mark.parametrize("session_id", [SESSION, None], ids=["summary", "story"])
def test_a_question_about_what_was_deleted_meanwhile_is_not_asked_again(fake, monkeypatch, session_id):
    fake.plan("waits")
    answers = []
    first, second = (threading.Thread(target=lambda: answers.append(ask(session_id=session_id))) for _ in range(2))
    first.start()
    _until(lambda: fake.calls)
    second.start()
    monkeypatch.setattr(gate, "POLL", 1.5)
    time.sleep(0.5)  # the second waits now, and looks again after the deletion
    (fake.state / "go").touch()
    first.join()
    with db.connect() as conn:
        db.forget_session(conn, SESSION)
    second.join()
    assert len(fake.calls) == 1 and [answer.outcome for answer in answers] == [Outcome.OK, Outcome.CANCELLED]
    assert ask(session_id=session_id).called, "after it was restored"


def test_what_is_gone_or_not_wanted_any_more_is_not_asked(fake):
    for automatic in (True, False):
        for reply in (ask(automatic=automatic, gone=lambda: True), ask(automatic=automatic, unwanted=lambda: "they were turned off")):
            assert (reply.outcome, reply.calls) == (Outcome.CANCELLED, 0)
        assert reply.message == "they were turned off"
    assert fake.calls == []


def test_a_bad_answer_is_not_asked_for_again_when_it_is_not_wanted_any_more(fake):
    fake.plan("invalid", "ok")
    reply = auto(unwanted=lambda: "they were turned off" if fake.calls else "")
    assert (reply.outcome, reply.calls, len(fake.calls)) == (Outcome.TRANSIENT, 1, 1)


def _until(condition):
    deadline = time.monotonic() + 20
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.02)


ASK = """
from chronicle import gate
gate.ask("Summarize: a function was renamed.", {"type": "object"}, purpose="summary", automatic=True)
"""


def _asks(fake, script=ASK):
    """Another process in the middle of its call."""
    process = subprocess.Popen([sys.executable, "-c", script], cwd=Path(__file__).parents[1])
    while not fake.calls:
        assert process.poll() is None
        time.sleep(0.02)
    assert [row["outcome"] for row in rows()] == [None]
    return process


def _kill(fake, process):
    process.send_signal(signal.SIGKILL)
    process.wait()
    os.kill(fake.calls[0]["pid"], signal.SIGKILL)


def _killed_during_a_call(fake):
    fake.plan("hangs")
    _kill(fake, _asks(fake))
    fake.plan("ok")


def test_a_call_cut_off_by_a_crash_counts_and_is_not_repeated(fake):
    _killed_during_a_call(fake)
    settings.save("daily_cap", 2)
    question = {"schema": {"type": "object"}, "purpose": "summary"}
    reply = gate.ask("Summarize: a function was renamed.", automatic=True, **question)
    assert (reply.outcome, reply.called) == (Outcome.LOST, False) and "not repeated automatically" in reply.message
    row, = rows()
    assert (row["outcome"], row["spent"]) == ("lost", 1)
    assert gate.status().automatic_today == 1
    assert auto("Another.").called and not auto("A third.").called
    fake.answer = {"title": "Renamed"}
    assert gate.ask("Summarize: a function was renamed.", **question).outcome is Outcome.OK


def test_what_the_user_broke_off_may_be_asked_automatically_later(fake):
    """Ctrl-C twice ends Chronicle in the middle of a call that is not automatic."""
    fake.plan("hangs", "ok")
    fake.answer = {"title": "Renamed"}
    _kill(fake, _asks(fake, ASK.replace(", automatic=True", "")))
    assert gate.ask("Summarize: a function was renamed.", {"type": "object"}, purpose="summary", automatic=True).called
    assert [row["outcome"] for row in rows()] == ["lost", "ok"]


def test_a_reused_process_id_does_not_hold_a_call_for_ever(fake):
    _killed_during_a_call(fake)
    fake.answer = {"title": "Renamed"}
    for left, waits in ((1, 0.9), (gate.LONGEST_CALL + 60, 0)):  # the second is from before the computer started again
        with db.connect() as conn:
            conn.execute("UPDATE calls SET outcome = NULL, answer = NULL, pid = ?, deadline = ?", (os.getpid(), time.monotonic() + left))
        begun = time.monotonic()
        assert gate.ask("Summarize: a function was renamed.", {"type": "object"}, purpose="summary").called
        assert waits <= time.monotonic() - begun < waits + 10


def test_a_question_that_is_still_asked_after_the_computer_slept_is_not_asked_twice(fake, monkeypatch):
    """The time of day went on meanwhile, beyond the end of the time that a call may take, and the call did not."""
    fake.plan("waits")
    fake.answer = {"title": "Renamed"}
    process = _asks(fake)
    now = time.time
    monkeypatch.setattr(time, "time", lambda: now() + 8 * HOUR)
    threading.Timer(1, (fake.state / "go").touch).start()
    reply = gate.ask("Summarize: a function was renamed.", {"type": "object"}, purpose="summary")
    assert (reply.outcome, reply.called, len(fake.calls)) == (Outcome.OK, False, 1)
    assert process.wait(20) == 0 and [row["outcome"] for row in rows()] == ["ok"]


def test_a_command_that_was_suspended_holds_up_the_others_only_as_long_as_a_call_may_take(fake):
    """Ctrl-Z while Claude works. The answer still counts when the command goes on."""
    fake.plan("waits", "ok")
    fake.answer = {"title": "Renamed"}
    process = _asks(fake)
    process.send_signal(signal.SIGSTOP)
    pass_time(gate.LONGEST_CALL - 1)
    begun = time.monotonic()
    same = {"schema": {"type": "object"}, "purpose": "summary"}
    reply = gate.ask("Summarize: a function was renamed.", automatic=True, **same)
    assert (reply.outcome, reply.called) == (Outcome.LOST, False) and time.monotonic() - begun < 10
    assert auto("Another.").called and gate.ask("Summarize: a function was renamed.", **same).called
    (fake.state / "go").touch()
    process.send_signal(signal.SIGCONT)
    assert process.wait(20) == 0 and [row["outcome"] for row in rows()] == ["ok"] * 3


def test_what_is_kept_of_a_question(fake):
    """The database holds a hash of the prompt, not the prompt."""
    ask("An unmistakable prompt.")
    assert all("unmistakable" not in json.dumps(row) for row in rows())
