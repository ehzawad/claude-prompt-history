import contextlib
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from chronicle import claude_cli, paths
from chronicle.claude_cli import Outcome, call_claude, schema_problem
from tests.support.fake_claude import MODEL, RESETS_IN, FakeClaude

SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["title", "open_items"],
    "properties": {"title": {"type": "string"}, "open_items": {"type": "array", "items": {"type": "string"}}}}


@pytest.fixture
def fake(tmp_path, monkeypatch):
    fake = FakeClaude(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PATH", f"{fake.bin}:/usr/bin:/bin")
    monkeypatch.setattr(claude_cli, "_stopping", False)
    monkeypatch.setattr(claude_cli, "STOP_GRACE", 0.3)
    return fake


def call(prompt="Summarize: a function was renamed.", **options):
    return call_claude(prompt, SCHEMA, **{"model": "sonnet", "effort": "medium"} | options)


def gone(pid):
    for _ in range(100):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.02)
    return False


# --- outcomes ---

def test_answer(fake):
    fake.answer = {"title": "Renamed a function", "open_items": []}
    result = call()
    assert result.outcome is Outcome.OK
    assert result.answer == {"title": "Renamed a function", "open_items": []}
    assert result.model == MODEL
    assert (result.input_tokens, result.output_tokens, result.cost_estimate) == (2424, 153, 0.021)
    assert result.spent and result.in_plan and not result.limit_reached


@pytest.mark.parametrize("mode, outcome", [
    ("limit", Outcome.LIMIT), ("limit_without_time", Outcome.LIMIT),
    ("throttled", Outcome.TRANSIENT), ("overloaded", Outcome.TRANSIENT), ("offline", Outcome.TRANSIENT),
    ("signed_out", Outcome.AUTH), ("login_expired", Outcome.AUTH),
    ("bad_model", Outcome.CONFIG), ("no_credit", Outcome.CONFIG), ("bad_schema", Outcome.CONFIG),
    ("old_version", Outcome.CONFIG), ("startup_failure", Outcome.CONFIG),
    ("refusal", Outcome.REFUSED), ("quiet_refusal", Outcome.REFUSED),
    ("too_long", Outcome.TOO_LONG),
    ("crash", Outcome.TRANSIENT), ("broken_output", Outcome.TRANSIENT), ("terminated", Outcome.CANCELLED),
])
def test_failures(fake, mode, outcome):
    fake.plan(mode)
    result = call()
    assert result.outcome is outcome
    assert result.answer is None and not result.bad_answer
    assert result.message
    assert bool(result.hint) == (outcome in (Outcome.AUTH, Outcome.CONFIG))


@pytest.mark.parametrize("mode, spent", [
    ("offline", False), ("signed_out", False), ("bad_schema", False), ("startup_failure", False),
    ("overloaded", True), ("crash", True), ("no_answer", True), ("refusal", True)])
def test_whether_a_failed_call_can_have_cost_anything(fake, mode, spent):
    fake.plan(mode)
    assert call().spent == spent


@pytest.mark.parametrize("mode", ["empty", "blank", "invalid", "no_answer", "schema_enforcement", "schema_retries"])
def test_bad_answers_are_not_returned(fake, mode):
    fake.plan(mode)
    result = call()
    assert (result.outcome, result.bad_answer, result.answer) == (Outcome.TRANSIENT, True, None)


def test_text_followed_by_an_error_is_a_failure(fake):
    fake.plan("cut_off")
    result = call()
    assert (result.outcome, result.bad_answer) == (Outcome.TRANSIENT, False)
    assert result.message == "API Error: Connection lost mid-response"


def test_an_answer_may_quote_errors(fake):
    fake.answer = {"title": "Not logged in · Please run /login", "open_items": ["API Error: Prompt is too long"]}
    assert call().outcome is Outcome.OK


def test_the_reason_is_kept(fake):
    fake.plan("startup_failure")
    assert call().message == "The configuration file is not valid JSON"
    fake.plan("signed_out")
    assert call().message == "Not logged in · Please run /login"
    fake.plan("crash")
    assert call().message == "internal trouble"


@pytest.mark.parametrize("mode, says", [
    ("quiet_refusal", "Claude refused without saying why"), ("schema_enforcement", "Claude's answer did not have the form that was asked for; a later try may work"),
    ("quiet_failure", "Claude Code failed without saying why")])
def test_a_failure_without_words_gets_some(fake, mode, says):
    fake.plan(mode)
    assert call().message == says


def test_limit_says_when_it_ends(fake):
    fake.plan("limit")
    result = call()
    assert abs(result.resets_at - time.time() - RESETS_IN) < 30
    assert result.limit_reached and not result.spent


def test_a_warning_is_not_a_limit(fake):
    fake.plan("warning")
    result = call()
    assert result.outcome is Outcome.OK and not result.limit_reached


@pytest.mark.parametrize("mode", ["extra_usage", "overage"])
def test_an_answer_paid_with_extra_usage_is_kept(fake, mode):
    fake.plan(mode)
    result = call()
    assert result.outcome is Outcome.OK and result.limit_reached and result.resets_at and not result.in_plan


# Messages from the Claude Code error reference, as -p reports them: exit 1, no tokens used.
@pytest.mark.parametrize("message, status, outcome", [
    ("Failed to authenticate. API Error: 401 OAuth access token has expired", 401, Outcome.AUTH),
    ("Failed to authenticate: OAuth token revoked. Please log in again or contact your administrator.", None, Outcome.AUTH),
    ("Invalid API key · Fix external API key", 401, Outcome.AUTH),
    ("This organization has been disabled", 400, Outcome.AUTH),
    ("Your organization has disabled Claude subscription access for Claude Code", 403, Outcome.AUTH),
    ("API Error: Request blocked before it reached Anthropic's API (HTTP 403)", 403, Outcome.CONFIG),
    ("API Error: Usage credits required for 1M context", 429, Outcome.CONFIG),
    ("API Error: 400 Invalid effort level", 400, Outcome.CONFIG),
    ("You've hit your weekly limit · resets Mon 12:00am", 429, Outcome.LIMIT),
    ("You've hit your team's shared budget · ask your admin to raise it", 429, Outcome.LIMIT),
    ("API Error: Request rejected (429) · this may be a temporary capacity issue.", 429, Outcome.TRANSIENT),
    ("API Error: 500 Internal server error", 500, Outcome.TRANSIENT),
    ("Request too large", 413, Outcome.TOO_LONG),
    ("Input is too long for requested model.", 400, Outcome.TOO_LONG),
    ("API Error: Claude's response exceeded the 64000 output token maximum.", None, Outcome.TOO_LONG),
    ("API Error: Example 5's safeguards flagged this message.", None, Outcome.REFUSED),
    ("API Error: Output blocked by content filtering policy", 400, Outcome.REFUSED),
])
def test_documented_messages(message, status, outcome):
    events = claude_cli._Events(-1)
    events.take(json.dumps({"type": "result", "subtype": "success", "is_error": True, "result": message,
                            "api_error_status": status, "modelUsage": {}}).encode())
    assert claude_cli.classify(events, 1, "", SCHEMA).outcome is outcome


@pytest.mark.parametrize("startup, message, outcome", [
    ("org_config_required_unavailable", "Claude Code couldn't reach Anthropic to load your organization's settings (could not connect). "
                                        "Example Garden requires them before a session can start.", Outcome.TRANSIENT),
    ("org_config_required_unavailable", "Claude Code couldn't load your organization's settings (Anthropic returned an error).", Outcome.TRANSIENT),
    ("remote_settings_required_unavailable", "Your organization requires remote managed settings to load, but they could not be loaded",
     Outcome.TRANSIENT),
    ("org_verify_failed", "The organization of your sign-in could not be checked.", Outcome.TRANSIENT),
    ("org_verify_failed", "OAuth token revoked", Outcome.AUTH),
    ("org_config_refused", "Your Claude session has expired. Sign in again to continue (claude auth login).", Outcome.AUTH),
    ("proxy_invalid", "HTTPS_PROXY is not a complete URL", Outcome.CONFIG),
])
def test_why_claude_code_did_not_start(startup, message, outcome):
    events = claude_cli._Events(-1)
    events.take(json.dumps({"type": "result", "subtype": "error_during_execution", "is_error": True, "errors": [message],
                            "startup_failure_reason": startup, "modelUsage": {}}).encode())
    result = claude_cli.classify(events, 1, "", SCHEMA)
    assert (result.outcome, result.spent, result.message) == (outcome, False, message)


@pytest.mark.parametrize("message, says", [
    ("error: unknown option '--safe-mode'", "`claude update`"),
    ("API Error: 400 Claude Code 2.1.219 does not support this model; version 2.1.255 or newer is required.", "`claude update`"),
    ("Claude Code 2.1.200 is older than the minimum version required by your organization's policy", "`claude update`"),
    ("There's an issue with the selected model (nope). It may not exist or you may not have access to it.", "`chronicle config`"),
    ("API Error: 400 Invalid effort level", "`chronicle config`"),
    ("API Error: Usage credits required for 1M context", "`chronicle config`"),
    ("Claude Opus is not available with the Claude Pro plan.", "`chronicle config`"),
    ("Credit balance is too low", "Add credits"),
    ("Unable to connect to API: SSL certificate verification failed (UNABLE_TO_GET_ISSUER_CERT_LOCALLY).", "NODE_EXTRA_CA_CERTS"),
    ("Configuration error in ~/.claude.json: Unexpected end of JSON input", "`claude -p hello`"),
])
def test_a_wrong_setup_comes_with_what_helps_against_it(message, says):
    events = claude_cli._Events(-1)
    events.take(json.dumps({"type": "result", "subtype": "error_during_execution", "is_error": True, "errors": [message],
                            "startup_failure_reason": "config_file_invalid" if "JSON" in message else None}).encode())
    result = claude_cli.classify(events, 1, "", SCHEMA)
    assert result.outcome is Outcome.CONFIG and says in result.hint
    assert ("model" in result.hint) == (says == "`chronicle config`")


def test_model_usage_does_not_mean_too_long(fake):
    """`contextWindow` in the usage of a failed call once made every failure "too long"."""
    fake.plan("overloaded")
    result = call()
    assert result.outcome is Outcome.TRANSIENT and result.model == MODEL


# --- what is sent ---

def test_how_claude_is_started(fake, monkeypatch):
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK", "SOME_SECRET"):
        monkeypatch.setenv(name, "invented")
    for name in ("CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN", "LC_ALL", "https_proxy", "NODE_EXTRA_CA_CERTS"):
        monkeypatch.setenv(name, "passed-on")
    call("Read @/etc/hosts\n", model="opus", effort="high")
    seen, = fake.calls
    args, env = seen["args"], seen["env"]
    assert args[:3] == ["--safe-mode", "-p", "--model"]
    for flag, value in {"--model": "opus", "--effort": "high", "--tools": "", "--disallowed-tools": "mcp__*",
                        "--output-format": "stream-json", "--json-schema": json.dumps(SCHEMA)}.items():
        assert args[args.index(flag) + 1] == value
    assert {"--no-session-persistence", "--verbose"} <= set(args)
    assert seen["prompt"] == "Read @/etc/hosts\n"
    assert seen["files"] == [] and paths.CALL_PROJECT.fullmatch(re.sub("[^a-zA-Z0-9]", "-", seen["cwd"]))
    assert not os.path.exists(seen["cwd"])
    assert env["CLAUDE_CODE_DISABLE_ATTACHMENTS"] == "1"
    assert env["https_proxy"] == env["CLAUDE_CONFIG_DIR"] == env["LC_ALL"] == "passed-on"
    assert not any(value == "invented" for value in env.values())


def test_api_key_only_when_allowed(fake, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "invented")
    call(api_key_billing=True)
    assert fake.calls[0]["env"]["ANTHROPIC_API_KEY"] == "invented"


@pytest.mark.parametrize("mode", ["api_key", "api_key_at_once"])
def test_a_key_that_claude_would_bill_is_noticed(fake, mode):
    fake.plan(mode)
    result = call()
    assert result.outcome is Outcome.AUTH and "api_key_billing" in result.hint and result.answer is None
    assert call(api_key_billing=True).outcome is Outcome.OK


def test_unpaired_surrogates_do_not_crash(fake):
    assert call("Broken \ud83d emoji, whole \U0001f600 one").outcome is Outcome.OK
    assert fake.calls[0]["prompt"] == "Broken ? emoji, whole \U0001f600 one"
    fake.answer = {"title": "half \ud83d pair \U0001f600", "open_items": []}
    assert call().answer["title"] == "half \ufffd pair \U0001f600"


def test_a_prompt_cannot_be_a_command(fake):
    with pytest.raises(ValueError):
        call("\n/clear")
    assert fake.calls == []


def test_paths_ids_and_code_count_for_more_than_prose():
    def characters_to_a_token(text):
        return len(text) / claude_cli.estimate_tokens(text)

    assert characters_to_a_token("The user wanted beans along the fence, and they are planted now. " * 50) > 3
    assert characters_to_a_token("| Bash: grep -n 'BED_ID' src/Beds.py → 12:BED_ID = \"c-88dt2CoM\"\n" * 50) < 2.1
    assert characters_to_a_token("\u4f60" * 50) < 1


def test_long_prompts_are_not_sent(fake):
    assert call("a" * 460_000).outcome is Outcome.TOO_LONG
    assert call("\u4f60" * 160_000).outcome is Outcome.TOO_LONG
    assert fake.calls == []
    assert call("a" * 450_000).outcome is Outcome.OK


# --- finding claude ---

def test_a_version_manager_link_is_run_by_its_own_name(fake, tmp_path, monkeypatch):
    manager = tmp_path / "manager"
    manager.write_text(f'#!/bin/sh\n[ "$(basename "$0")" = claude ] || exit 2\nexec {fake.command} "$@"\n')
    manager.chmod(0o755)
    shims = tmp_path / "shims"
    shims.mkdir()
    (shims / "claude").symlink_to(manager)
    monkeypatch.setenv("PATH", f"{shims}:/usr/bin:/bin")
    assert claude_cli.find_claude() == str(shims / "claude")
    assert call().outcome is Outcome.OK


def test_claude_is_found_without_a_useful_path(fake, tmp_path, monkeypatch):
    usual = tmp_path / "home" / ".local" / "bin"
    usual.mkdir(parents=True)
    (usual / "claude").symlink_to(fake.command)
    monkeypatch.setenv("PATH", ".:relative/bin:/usr/bin:/bin")
    assert claude_cli.find_claude() == str(usual / "claude")


def test_missing_or_broken_claude(fake, monkeypatch):
    fake.command.write_text("#!/no/such/interpreter\n")
    result = call()
    assert result.outcome is Outcome.CONFIG and result.hint and not result.spent
    monkeypatch.setattr(claude_cli, "find_claude", lambda: None)
    assert call().outcome is Outcome.CONFIG


# --- stopping ---

def test_stop_ends_the_call_and_what_it_started(fake):
    fake.plan("stubborn")
    child = fake.state / "child"

    def stop_when_running():
        while not (child.exists() and child.read_text()):
            time.sleep(0.02)
        claude_cli.stop()

    threading.Thread(target=stop_when_running).start()
    started = time.monotonic()
    result = call()
    assert result.outcome is Outcome.CANCELLED
    assert time.monotonic() - started < 10
    assert gone(fake.calls[0]["pid"]) and gone(int(child.read_text()))


def test_no_call_starts_after_stop(fake):
    claude_cli.stop()
    result = call()
    assert result.outcome is Outcome.CANCELLED and not result.called and not result.spent
    assert fake.calls == []


def test_time_limit(fake):
    fake.plan("stubborn")
    result = call(time_limit=1.0)
    assert result.outcome is Outcome.TRANSIENT and "no answer within" in result.message
    assert gone(fake.calls[0]["pid"]) and gone(int((fake.state / "child").read_text()))


def test_a_finished_answer_does_not_wait_for_the_process(fake, monkeypatch):
    monkeypatch.setattr(claude_cli, "LINGER", 0.2)
    fake.plan("lingers")
    started = time.monotonic()
    assert call().outcome is Outcome.OK
    assert time.monotonic() - started < 10
    assert gone(fake.calls[0]["pid"])


SCRIPT = """
import sys
from chronicle import claude_cli
result = claude_cli.call_claude("Summarize.", {"type": "object"}, model="sonnet", effort="low")
print(result.outcome, claude_cli.stopping(), flush=True)
"""


@pytest.mark.parametrize("numbers", [[signal.SIGINT], [signal.SIGTERM], [signal.SIGHUP], [signal.SIGHUP, signal.SIGHUP]],
                         ids=["ctrl-c", "kill", "terminal closed", "terminal with zsh closed"])
def test_signals_to_chronicle_reach_the_child(fake, numbers):
    fake.plan("stubborn")
    process = subprocess.Popen([sys.executable, "-c", SCRIPT], cwd=Path(__file__).parents[1], stdout=subprocess.PIPE, text=True)
    child = fake.state / "child"
    while not (child.exists() and child.read_text()):
        assert process.poll() is None
        time.sleep(0.02)
    for number in numbers:
        process.send_signal(number)
        time.sleep(0.05)
    assert process.communicate(timeout=20)[0].split() == ["cancelled", "True"]
    assert gone(fake.calls[0]["pid"]) and gone(int(child.read_text()))


WAITS_FOR_EVER = """
import threading
from chronicle import claude_cli
taken = threading.Lock()
taken.acquire()
threading.Thread(target=taken.acquire).start()
claude_cli.STOP_GRACE = 60
"""
SLOW_START = """
import subprocess, time
class Slow(subprocess.Popen):
    def __init__(self, command, **options):
        super().__init__(command, **options)
        time.sleep(2)
subprocess.Popen = Slow
"""
SLOW_END = """
import shutil, sys, time
rmtree = shutil.rmtree
def slowly(directory, **options):
    if sys._getframe(1).f_code.co_name == "_run":
        time.sleep(60)
    rmtree(directory, **options)
shutil.rmtree = slowly
"""


@pytest.mark.parametrize("number, plan, slowly", [
    (signal.SIGINT, "stubborn", ""), (signal.SIGTERM, "stubborn", ""), (signal.SIGINT, "stubborn", SLOW_START), (signal.SIGINT, "hangs", SLOW_END)],
    ids=["ctrl-c", "kill", "while the child is started", "while its directory is removed"])
def test_a_second_signal_ends_chronicle_and_the_child(fake, tmp_path, number, plan, slowly):
    """Whatever its threads wait for, and nothing of the call is left."""
    fake.plan(plan)
    (temporary := tmp_path / "temporary").mkdir()
    process = subprocess.Popen([sys.executable, "-c", WAITS_FOR_EVER + slowly + SCRIPT], cwd=Path(__file__).parents[1],
                               env=os.environ | {"TMPDIR": str(temporary)}, stdout=subprocess.PIPE, text=True)
    child = fake.state / "child"
    while not (fake.calls and (plan == "hangs" or child.exists() and child.read_text())):
        assert process.poll() is None
        time.sleep(0.02)
    assert len(list(temporary.iterdir())) == 1
    for wait in (0.3, 10, 10):  # the third in case the first two came as one, because the process was held up
        process.send_signal(number)
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(wait)
            break
    assert (process.communicate(timeout=1)[0], process.returncode) == ("", 130)
    assert gone(fake.calls[0]["pid"]) and (plan == "hangs" or gone(int(child.read_text()))) and not list(temporary.iterdir())


def test_a_second_signal_leaves_the_work_a_moment_and_foreign_handlers_stay(monkeypatch):
    ended = []
    monkeypatch.setattr(claude_cli.os, "_exit", ended.append)
    monkeypatch.setattr(claude_cli, "_stopping", False)
    monkeypatch.setattr(claude_cli, "END_GRACE", 60)
    before = signal.getsignal(signal.SIGINT)
    mine = lambda number, frame: None
    signal.signal(signal.SIGTERM, mine)
    try:
        with claude_cli.stop_on_signals():
            assert signal.getsignal(signal.SIGTERM) is mine
            signal.raise_signal(signal.SIGINT)
            assert claude_cli.stopping()
            signal.raise_signal(signal.SIGINT)
            assert 0 < signal.getitimer(signal.ITIMER_REAL)[0] <= 60
        assert signal.getitimer(signal.ITIMER_REAL)[0] == 0 and not ended  # it was done in time
        monkeypatch.setattr(claude_cli, "END_GRACE", 0.05)
        with claude_cli.stop_on_signals():
            signal.raise_signal(signal.SIGINT)
            until = time.monotonic() + 20
            while not ended and time.monotonic() < until:
                time.sleep(0.01)
        assert ended == [130] and signal.getsignal(signal.SIGINT) is before
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_DFL)


# --- the schema check ---

@pytest.mark.parametrize("value, schema, good", [
    ("a", {"type": "string", "minLength": 1}, True),
    ("  ", {"type": "string", "minLength": 1}, False),
    (None, {"anyOf": [{"type": "string"}, {"type": "null"}]}, True),
    (3, {"anyOf": [{"type": "string"}, {"type": "null"}]}, False),
    (True, {"type": "integer"}, False),
    (None, {"type": ["string", "null"]}, True),
    ("b", {"enum": ["a"]}, False),
    ([1, "x"], {"type": "array", "items": {"type": "integer"}}, False),
    ([], {"type": "array", "minItems": 1}, False),
    ([1, 2], {"type": "array", "maxItems": 1}, False),
    ({}, {"type": "object", "required": ["a"]}, False),
    ({"a": 1}, {"type": "object", "properties": {}, "additionalProperties": False}, False),
    ({"a": {"b": 1}}, {"type": "object", "properties": {"a": {"type": "object", "properties": {"b": {"type": "string"}}}}}, False),
])
def test_schema_problem(value, schema, good):
    assert (schema_problem(value, schema) is None) == good


def test_what_a_list_of_the_wrong_length_is_called():
    assert schema_problem([1], {"type": "array", "minItems": 2}, "notes") == "notes has 1 item"
    assert schema_problem([1, 2], {"type": "array", "maxItems": 1}, "notes") == "notes has 2 items"
