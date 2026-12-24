"""What earlier versions got wrong around the calls to Claude, tried again: the same actions, the same kinds of input.

A test that needs another `claude` than tests/support/fake_claude.py makes it here with `says` or `with_settings`.
"""
import contextlib
import errno
import html
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest

from chronicle import claude_cli, daemon, db, gate, hook, insight, library, listing, paths, settings, story, summary
from chronicle.claude_cli import Outcome
from tests.support import sessions
from tests.support.fake_claude import FakeClaude
from tests.support.notes import Project, made_up
from tests.support.shell import Shell

HOUR = 3600
GARDEN = "-home-kim-garden"
SCHEMA = {"type": "object", "additionalProperties": False, "required": ["title"], "properties": {"title": {"type": "string"}}}
ANSWER = {
    "title": "Beans along the fence", "outcome": "The user wanted beans. They are planted.", "what_happened": ["Claude planted beans."],
    "decisions": [{"what": "Plant short rows", "why": "The fence is short", "alternatives": ["Long rows"], "evidence": []}],
    "open_items": ["Water the beans."]}


@pytest.fixture
def fake(tmp_path, monkeypatch):
    """The `claude` that this process finds, and an empty Chronicle."""
    fake = FakeClaude(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CHRONICLE_HOME", str(tmp_path / "chronicle"))
    monkeypatch.setenv("PATH", f"{fake.bin}:/usr/bin:/bin")
    monkeypatch.setattr(claude_cli, "_stopping", False)
    monkeypatch.setattr(claude_cli, "STOP_GRACE", 0.3)
    monkeypatch.setattr(gate, "_tried", False)
    fake.answer = ANSWER
    return fake


@pytest.fixture
def home(fake, tmp_path, monkeypatch):
    home = sessions.Home(tmp_path)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home.root))
    monkeypatch.setenv("CLAUDE_CODE_TMPDIR", str(tmp_path / "tmp"))
    return home


@pytest.fixture
def capture(home):
    """Records every session and gives their directories, oldest first."""
    def capture():
        library.scan()
        return [paths.session_dir(row.id, row.project) for row in reversed(library.index(db.list_sessions))]
    return capture


@pytest.fixture
def garden(fake):
    return Project(GARDEN)


@pytest.fixture
def shell(tmp_path):
    shell = Shell(tmp_path)
    shell.claude.answer = ANSWER
    yield shell
    shell.shut_down()


def call(**options):
    return claude_cli.call_claude("Summarize: beans were planted.", SCHEMA, **{"model": "sonnet", "effort": "low"} | options)


def ended(text="", **fields):
    """The last event of a call, by default one that used no tokens."""
    return {"type": "result", "subtype": "success", "is_error": False, "result": text, "stop_reason": "end_turn",
            "terminal_reason": "completed", "api_error_status": None, "modelUsage": {}, "total_cost_usd": 0} | fields


def says(claude, *events, code=0, stderr=""):
    """From now on this `claude` prints these events, whatever it is asked, and ends so."""
    told, trouble = claude.state / "told", claude.state / "trouble"
    told.write_text("".join(f"{json.dumps(event)}\n" for event in events))
    trouble.write_text(stderr)
    claude.command.write_text(f"#!/bin/sh\ncat > /dev/null\necho >> {claude.state}/asked\ncat {told}\ncat {trouble} >&2\nexit {code}\n")


def asked(claude):
    """How often a `claude` made by `says` was called."""
    return len((claude.state / "asked").read_text())


def pass_time(seconds):
    """Move all calls and pauses into the past, and the calls out of today's count."""
    with db.connect() as conn:
        conn.execute("UPDATE pauses SET until = until - ?", (seconds,))
        conn.execute("UPDATE calls SET ended_at = ended_at - ?, deadline = deadline - ?, day = '2030-01-01'", (seconds, seconds))
        conn.execute("UPDATE sessions SET summary_retry_at = summary_retry_at - ?", (seconds,))


def headings(markdown):
    return [line for line in markdown.splitlines() if re.match("#+ ", line)]


def seen(markdown):
    """The words that a Markdown reader shows for a line of prose: markup is gone, and what is escaped stays."""
    kept = []

    def keep(text):
        kept.append(text)
        return f"\0{len(kept) - 1}\0"

    text = re.sub(r"(?<![\\`])(`+)(?!`)(.+?)(?<!`)\1(?!`)", lambda code: keep(code[2]), markdown)
    text = re.sub(r"(?<!\\)<(https?://[^\s<>]*)>", lambda address: keep(address[1]), text)
    text = re.sub(r"\\([!-/:-@\[-`{-~])", lambda escaped: keep(escaped[1]), text)
    text = re.sub(r"!?\[([^]]*)\]\([^)]*\)|</?[A-Za-z][^>]*>|<!--.*?-->", r"\1", text)
    text = re.sub(r"(?<!\w)(\*\*|__|\*|_)(?=\S)(.+?)(?<=\S)\1(?!\w)", r"\2", html.unescape(text))
    text = re.sub(r"~~(?=\S)(.+?)(?<=\S)~~", r"\1", text)
    return re.sub("\0(\\d+)\0", lambda place: kept[int(place[1])], text)


def test_what_a_markdown_reader_shows():
    assert seen(r"a \*b\* **c** `<d>&lt;` \_\_e\_\_ ~~f~~ &lt;g&gt; <pre> [h](i) \<j>") == "a *b* c <d>&lt; __e__ f <g>  h <j>"
    assert seen("Fix __init__.py, a_b_c, 2 * 3 * 4") == "Fix init.py, a_b_c, 2 * 3 * 4"


# --- Whose account pays, and with what effort ---

OUTRANKS_THE_LOGIN = [
    "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY", "CLAUDE_CODE_USE_MANTLE", "CLAUDE_CODE_USE_ANTHROPIC_AWS",
    "ANTHROPIC_PROFILE", "ANTHROPIC_FEDERATION_RULE_ID", "ANTHROPIC_ORGANIZATION_ID", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL", "ANTHROPIC_CUSTOM_HEADERS", "CLAUDE_CODE_API_KEY_FILE_DESCRIPTOR"]
CHANGES_THE_CALL = ["CLAUDE_CODE_EFFORT_LEVEL", "MAX_THINKING_TOKENS", "ANTHROPIC_MODEL", "CLAUDE_CODE_MAX_TURNS", "CLAUDE_CODE_RETRY_WATCHDOG"]


def test_nothing_from_the_shell_decides_who_pays_or_how_hard_claude_thinks(fake, monkeypatch):
    for name in OUTRANKS_THE_LOGIN + CHANGES_THE_CALL:
        monkeypatch.setenv(name, "1")
    settings.save("effort", "low")
    fake.answer = {"title": "Beans"}
    gate.ask("Summarize: beans were planted.", SCHEMA, purpose="summary")
    seen, = fake.calls
    assert not seen["env"].keys() & {*OUTRANKS_THE_LOGIN, *CHANGES_THE_CALL}
    assert seen["args"][seen["args"].index("--effort") + 1] == "low"


@pytest.mark.parametrize("method", ["api_key_helper", "third_party"])
def test_doctor_warns_when_the_calls_would_not_use_the_login_to_claude(shell, method):
    """`claude auth status` says "loggedIn" for these too. A call that would bill the key of a helper is refused."""
    shell.claude.signed_in(authMethod=method)
    login, = (check for check in json.loads(shell("doctor", "--json").out)["checks"] if check["name"] == "login")
    assert login["state"] == "note" and "`claude auth login`" in login["text"], login


def test_doctor_accepts_an_api_key_that_the_user_agreed_to(shell):
    shell.claude.signed_in(authMethod="api_key")
    shell("config", "api_key_billing", "on")
    assert re.search(r"^ok +login +signed in \(api_key\)$", shell("doctor").out, re.M)


def with_settings(shell, **settings):
    """Writes the user's settings.json, and has the pretend `claude` apply its `env` as Claude Code does at its start: over
    what the shell exported and below what --settings says, unless --setting-sources leaves the user's settings out."""
    (shell.home.root / "settings.json").write_text(json.dumps(settings))
    inner = shell.claude.command.rename(shell.claude.state / "inner")
    shell.claude.command.write_text(f"""#!{sys.executable} -I
import json, os, sys
from pathlib import Path
def given(name, default):
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else default
found = []
if "user" in given("--setting-sources", "user,project,local").split(","):
    found.append(json.loads(Path(os.environ["CLAUDE_CONFIG_DIR"], "settings.json").read_text()))
found.append(json.loads(given("--settings", "{{}}")))
for one in found:
    os.environ.update(one.get("env", {{}}))
    if "apiKeyHelper" in one:
        os.environ["USED_HELPER"] = one["apiKeyHelper"]
os.execv({str(inner)!r}, [{str(inner)!r}, *sys.argv[1:]])
""")
    shell.claude.command.chmod(0o755)


def test_a_gateway_in_the_users_claude_settings_is_not_used(shell):
    """Summaries go to Claude itself with the user's own login. doctor names what is set and not used."""
    shell.session("/work/garden")
    with_settings(shell, env={"ANTHROPIC_BASE_URL": "https://gateway.example.test", "ANTHROPIC_AUTH_TOKEN": "invented"},
                  apiKeyHelper="print-a-key")
    assert shell("process").code == 0
    sent, = shell.claude.calls
    assert not sent["env"].keys() & {"ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "USED_HELPER"}
    assert "Summaries cannot use a gateway" in " ".join(shell("doctor").out.split())


def test_what_the_users_claude_settings_say_about_the_way_to_claude_holds_for_the_calls_too(shell):
    """Their `env` goes before what the shell exported. A key is used only when the user agreed."""
    shell.session("/work/garden")
    with_settings(shell, env={"HTTPS_PROXY": "http://proxy.example.test", "CLAUDE_CODE_OAUTH_TOKEN": "invented", "ANTHROPIC_API_KEY": "key",
                              "DISABLE_TELEMETRY": "1", "LANG": 5}, apiKeyHelper="print-a-key")
    shell.env["HTTPS_PROXY"] = "http://old.example.test"
    assert shell("process").code == 0
    shell("config", "api_key_billing", "on")
    assert shell("process", "--force").code == 0
    plan, billed = (one["env"] for one in shell.claude.calls)
    for env in (plan, billed):
        assert (env["HTTPS_PROXY"], env["CLAUDE_CODE_OAUTH_TOKEN"], env["DISABLE_TELEMETRY"]) == ("http://proxy.example.test", "invented", "1")
    assert not plan.keys() & {"ANTHROPIC_API_KEY", "USED_HELPER"}
    assert (billed["ANTHROPIC_API_KEY"], billed["USED_HELPER"]) == ("key", "print-a-key")


@pytest.mark.parametrize("words", [("process",), ("story", "garden"), ("insight",)], ids=lambda words: words[0])
def test_calls_that_cost_extra_are_named_once(shell, words):
    """After the first that did, and before the next. By hand they go on, automatic ones do not."""
    shell.session("/work/garden")
    assert shell("process").code == 0
    shell.claude.plan("overage")
    shell.session("/work/garden", "And onions?")
    note = "calls are billed as extra usage"
    first = " ".join(shell(*words, *(("--force",) if words == ("process",) else ())).out.split())
    assert first.count(note) == 1, first
    before = len(shell.claude.calls)
    again = " ".join(shell(*words, *(("--force",) if words == ("process",) else ())).out.split())
    assert again.count(note) == 1 and re.search("(Asking|Writing) [^.]+[.] Note: ", again), again
    shell("process", "--force")
    assert len(shell.claude.calls) > before
    shell("config", "summaries", "on")
    assert "would be billed as extra usage" in " ".join(shell("doctor").out.split())


def test_what_is_not_billed_as_extra_usage_any_more_is_not_called_so(shell):
    """The user moved to a bigger plan."""
    for number in range(3):
        shell.session("/work/garden", f"Bed {number}, please", hours=number + 1)
    shell.claude.plan("extra_usage", "ok")
    said = [" ".join(shell("process", "--limit", 1).out.split()) for _ in range(3)]
    assert "so calls are billed as extra usage now" in said[0]
    assert "at the last call the usage of your plan was used up" in said[1] and "billed as extra usage now" not in said[1]
    assert "extra usage" not in said[2] and "Wrote 1 summary" in said[2]
    shell("config", "summaries", "on")
    assert "wait until" not in shell("service").out + shell("doctor").out


@pytest.mark.parametrize("content", ["", "not json", "[1]", '{"env": [1]}'])
def test_claude_settings_that_nobody_can_read_do_not_stop_the_calls(home, capture, fake, content):
    sessions.small(home)
    (home.root / "settings.json").write_text(content)
    assert summary.write(*capture()).state == "ok"


def test_the_chosen_effort_is_not_changed_by_the_users_claude_settings(shell):
    shell.session("/work/garden")
    with_settings(shell, env={"CLAUDE_CODE_EFFORT_LEVEL": "max"})
    shell("config", "effort", "low")
    assert shell("process").code == 0
    sent, = shell.claude.calls
    assert "CLAUDE_CODE_EFFORT_LEVEL" not in sent["env"] and sent["args"][sent["args"].index("--effort") + 1] == "low"


def test_a_word_in_a_session_does_not_make_claude_think_harder_about_the_summary(home, capture, fake):
    """Claude Code looks for "ultrathink" anywhere in a prompt."""
    session = home.session()
    session.main.prompt("ultrathink about where to plant the beans")
    session.main.reply("Along the fence.")
    summary.write(*capture())
    sent, = fake.calls
    assert "ultrathink about" in sent["prompt"] and sent["env"]["CLAUDE_CODE_DISABLE_ULTRATHINK"] == "1"


# --- Starting and stopping ---

def test_an_update_of_claude_counts_from_the_next_call(tmp_path, fake, monkeypatch):
    """The launcher moves to the new version, and the old one stays on the disk."""
    versions = [tmp_path / name for name in ("1", "2")]
    for version in versions:
        version.write_text(f'#!/bin/sh\necho {version.name} >> {tmp_path}/used\nexec {fake.command} "$@"\n')
        version.chmod(0o755)
    launcher = tmp_path / "local/claude"
    launcher.parent.mkdir()
    monkeypatch.setenv("PATH", f"{launcher.parent}:/usr/bin:/bin")
    fake.answer = {"title": "Beans"}
    for version in versions:
        launcher.unlink(missing_ok=True)
        launcher.symlink_to(version)
        assert call().outcome is Outcome.OK
    assert (tmp_path / "used").read_text() == "1\n2\n"


BROKEN = {"cut off at its beginning": b"\xcf\xfa\xed\xfe", "empty": b"", "not a program": b"garbage\0\0\0",
          "cut off after the header": b"\xca\xfe\xba\xbe\x00\x00\x00\x02"}


@pytest.mark.parametrize("content", BROKEN.values(), ids=BROKEN)
def test_a_claude_that_cannot_run_is_something_for_the_user_to_repair(fake, content):
    """Such as a file that an interrupted update left behind. The words of the system differ: macOS has some of its own."""
    fake.command.write_bytes(content)
    result = call()
    assert (result.outcome, result.spent) == (Outcome.CONFIG, False), result.message
    assert str(fake.command) in result.message and "claude --version" in result.hint


@pytest.mark.parametrize("number", [errno.EAGAIN, errno.ENOMEM, errno.EMFILE, errno.ENOSPC, errno.ETXTBSY], ids=errno.errorcode.get)
def test_a_computer_that_is_short_of_something_needs_no_repair_of_claude(fake, monkeypatch, number):
    def start(*given, **options):
        raise OSError(number, os.strerror(number))

    monkeypatch.setattr(subprocess, "Popen", start)
    result = call()
    assert (result.outcome, result.spent, result.hint) == (Outcome.TRANSIENT, False, "")
    full = f"the disk is full, so nothing can be stored in {tempfile.gettempdir()} (No space left on device). Make room, then try again."
    assert result.message.endswith(full) == (number == errno.ENOSPC)


def test_every_command_says_so_when_claude_cannot_run(shell):
    shell.session("/work/garden")
    assert shell("process").code == 0
    shell.session("/work/garden", "And onions?")
    shell.claude.command.write_bytes(b"garbage\0\0\0")
    for words in (("process",), ("story", "garden"), ("insight",)):
        done = shell(*words)
        assert done.code != 0 and "Traceback" not in done.err and "cannot run" in " ".join((done.out + done.err).split()), (words, done)
    doctor = shell("doctor")
    assert "does not work" in " ".join(doctor.out.split()) and "Traceback" not in doctor.err


@pytest.mark.parametrize("words", [("process", "--all"), ("daemon",)], ids=lambda words: words[0])
def test_after_a_stop_no_waiting_session_starts_a_call(shell, words):
    for number in range(9):
        shell.session("/work/garden", f"Bed {number}, please")
    shell("config", "summaries", "on")
    shell.claude.plan("hangs")
    process = shell.start(*words)
    try:
        deadline = time.monotonic() + 30
        while not shell.claude.calls and time.monotonic() < deadline:
            time.sleep(0.05)
        time.sleep(0.5)  # for those that start together
        begun = len(shell.claude.calls)
        assert 0 < begun < 9
        process.send_signal(signal.SIGTERM)
        process.wait(15)
    finally:
        process.kill()
        for one in shell.claude.calls:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(one["pid"], signal.SIGKILL)
    assert len(shell.claude.calls) == begun


# --- What Claude answered ---

@pytest.mark.parametrize("text", [
    "{}", '{"error": "the transcript was cut off"}', json.dumps(ANSWER), f"```json\n{json.dumps(ANSWER)}\n```",
    "I can't summarize this session.", ""], ids=["{}", "an error", "a summary", "a fenced summary", "prose", "nothing"])
def test_text_is_never_taken_for_the_answer_nor_asked_for_without_end(capture, home, fake, text):
    """Only the structured answer counts. When it is missing, a good summary stays and the service soon gives up."""
    sessions.small(home)
    directory, = capture()
    summary.write(directory)
    good = [(directory / name).read_bytes() for name in (paths.SUMMARY_NAME, paths.SUMMARY_DATA_NAME)]
    says(fake, ended(text, modelUsage={"claude-example-5": {"inputTokens": 9, "outputTokens": 9, "contextWindow": 200000}}))
    assert summary.write(directory, fresh=True).state == "transient"
    assert [(directory / name).read_bytes() for name in (paths.SUMMARY_NAME, paths.SUMMARY_DATA_NAME)] == good

    home.session().main.prompt("And onions?")
    onions = capture()[-1]
    before = asked(fake)
    settings.save("summaries", True)
    for _ in range(20):
        library.summarize(onions, automatic=True)
        pass_time(7 * HOUR)
    assert summary.read(onions) is None and 0 < asked(fake) - before <= 5


def test_the_calls_are_counted_as_they_were_started(shell):
    shell.session("/work/garden")
    shell.claude.plan("schema_enforcement", "ok")
    assert "Wrote 1 summary with 2 Claude calls." in shell("process").out and len(shell.claude.calls) == 2


@pytest.mark.parametrize("mode", ["no_answer", "quiet_refusal"])
def test_prose_never_replaces_a_story_or_the_observations(garden, fake, mode):
    beans = garden.add(1)
    fake.answer = {"overview": "A garden with beans.", "turning_points": [], "still_open": [],
                   "chapters": [{"title": "The beds", "paragraphs": [{"text": "Dug by hand.", "sessions": [beans[:8]]}]}]}
    told = story.write(GARDEN)
    fake.answer = {"observations": [{"title": "Few prompts", "text": "You wrote little.", "figures": ["f1"]}]}
    charts = insight.write()
    assert told.outcome is charts.outcome is Outcome.OK
    good = told.path.read_text()
    garden.add(2, "Water the beans")
    fake.plan(mode)
    assert story.write(GARDEN).outcome is not Outcome.OK and told.path.read_text() == good
    assert insight.write().outcome is not Outcome.OK and "You wrote little." in charts.path.read_text()


def test_an_answer_with_more_than_was_asked_for_is_not_saved_without_it(home, capture, fake):
    sessions.small(home)
    directory, = capture()
    decision = ANSWER["decisions"][0]
    for more in ({"goals": {"first": "Plant"}}, {"messages": [{"text": "Hello"}]}, {"decisions": [decision | {"impact": "480 ms to 170 ms"}]}):
        fake.answer = ANSWER | more
        outcome = summary.write(directory, fresh=True)
        assert outcome.state == "transient" and "unusable answer" in outcome.message
        assert summary.read(directory) is None


def test_every_field_of_an_answer_reaches_the_page(home, capture, fake):
    sessions.small(home)
    directory, = capture()
    summary.write(directory)
    shown = re.findall(r"\[(t-\w+)\]", fake.calls[0]["prompt"])[0]
    fake.answer = {"title": "One title", "outcome": "Two outcome", "what_happened": ["Three point"], "open_items": ["Four open"],
                   "decisions": [{"what": "Five choice", "why": "Six reason", "alternatives": ["Seven option"], "evidence": [shown]}]}
    summary.write(directory, fresh=True)
    page = (directory / paths.SUMMARY_NAME).read_text()
    for text in ("One title", "Two outcome", "Three point", "Four open", "Five choice", "Six reason", "Seven option", f"(detail.html#{shown})"):
        assert text in page, text


def test_an_answer_that_was_paid_for_is_kept_when_claude_cannot_save_its_own_files(home, capture, fake):
    sessions.small(home)
    directory, = capture()
    says(fake, ended(json.dumps(ANSWER), structured_output=ANSWER, stop_reason="tool_use",
                     modelUsage={"claude-example-5": {"inputTokens": 9, "outputTokens": 9, "contextWindow": 200000}}),
         code=1, stderr="Error: Claude Code could not save changes to ~/.claude.json because the disk is full (ENOSPC)")
    assert summary.write(directory).state == "ok" and "Beans along the fence" in (directory / paths.SUMMARY_NAME).read_text()


def test_an_answer_that_a_fallback_took_back_is_asked_for_again(home, capture, fake):
    sessions.small(home)
    directory, = capture()
    works = fake.command.read_text()
    says(fake, ended(None, subtype="error_max_structured_output_retries", is_error=True, errors=[
        "Structured output was retracted by a model fallback and no retry produced a valid result"]), code=1)
    settings.save("summaries", True)
    assert library.summarize(directory, automatic=True).state == "transient"
    fake.command.write_text(works)
    pass_time(7 * HOUR)
    assert library.summarize(directory, automatic=True).state == "ok"


def test_a_disk_that_fills_up_costs_neither_the_old_story_nor_the_old_charts(garden, fake, monkeypatch):
    garden.add(1)
    fake.plan("overloaded")
    written = [story.write(GARDEN).path, insight.write().path]
    good = [path.read_text() for path in written]
    assert "Plant beans" in good[0]
    garden.add(2, "Water the beans")

    def full(out, temp, path):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(paths, "commit", full)
    for write in (lambda: story.write(GARDEN), insight.write):
        with pytest.raises(OSError):
            write()
    assert [path.read_text() for path in written] == good
    assert not [left for path in written for left in path.parent.glob(".*.tmp")]


def test_half_an_emoji_does_not_keep_a_session_from_its_summary(shell):
    session = shell.session("/work/garden", "Plant HALF beans", "Done HALF.")
    session.title("Beans HALF")
    file = session.main.path
    file.write_text(file.read_text().replace("HALF", "\\ud83d"))
    shell.settle(session)
    shell.claude.answer = ANSWER | {"outcome": "Beans \ud83d are planted."}
    done = shell("process")
    assert (done.code, done.err) == (0, "") and len(shell.claude.calls) == 1
    page, = shell.chronicle.glob("sessions/*/*/summary.md")
    assert "Beans \ufffd are planted." in page.read_text()
    assert not any("Traceback" in shell(*words).err for words in (("story", "garden"), ("insight",)))


# --- Why a call failed ---

SETUP = {Outcome.AUTH, Outcome.CONFIG}
DOCUMENTED = [  # in the words of Claude Code's documentation, some cut short; the last three come from other servers
    ("Failed to authenticate: OAuth session expired and could not be refreshed", None, SETUP),
    ("Failed to authenticate. API Error: 401 OAuth access token has expired", None, SETUP),
    ("Your account is on hold and can't use Claude Code. View details or appeal: https://claude.ai/restricted", None, SETUP),
    ("Your organization has disabled Claude subscription access", None, SETUP),
    ("Your account does not have access to Claude. Please login again or contact your administrator.", None, SETUP),
    ("There's an issue with the selected model (nope). It may not exist or you may not have access to it.", None, SETUP),
    ("Claude Opus is not available with the Claude Pro plan. If you have updated your subscription plan recently, run /logout and "
     "/login for the plan to take effect.", None, SETUP),
    ("Claude Code 2.1.205 does not support this model; version 2.1.300 or newer is required", None, SETUP),
    ("API Error: Can't reach the API server — check your internet or DNS (ENOTFOUND)", None, {Outcome.TRANSIENT}),
    ("API Error: Connection refused — a firewall or proxy may be blocking it (ConnectionRefused)", None, {Outcome.TRANSIENT}),
    ("API Error: Repeated 529 Overloaded errors", 529, {Outcome.TRANSIENT}),
    ("API Error: Output blocked by content filtering policy", 400, {Outcome.REFUSED}),
    ("API Error: Example 5's safeguards flagged this message. Send feedback with /feedback or learn more.", None, {Outcome.REFUSED}),
    ("API Error: Example 5 has safety measures that flagged this message for a cybersecurity topic. To learn more, visit our help center:",
     None, {Outcome.REFUSED}),
    ("API Error: 429 Too many tokens, please wait before trying again.", 429, {Outcome.TRANSIENT}),
    ("API Error: 504 context deadline exceeded", 504, {Outcome.TRANSIENT}),
    ("API Error: 429 Number of input tokens has exceeded your per-minute rate limit", 429, {Outcome.TRANSIENT})]
PASSING = [  # without a status, with nothing sent or read
    "Unable to connect to API (ECONNREFUSED)", "No internet route — check your connection or VPN (EHOSTUNREACH)", "Request timed out",
    "Couldn't connect through your proxy (ERR_PROXY_TUNNEL) — the proxy refused the tunnel", "Connection dropped (ECONNRESET)",
    "Stream idle timeout - no chunks received", "Server error mid-response. The response above may be incomplete.",
    "Your computer went to sleep mid-response", "Opus is experiencing high load", "Server is temporarily limiting requests",
    "Request rejected (429)", "502 Bad Gateway", "API returned an empty or malformed response",
    "Failed to refresh OAuth token: another Claude Code process is refreshing it or exited mid-refresh. This is usually transient; "
    "retry in a minute, and if it persists close other Claude Code processes or sign in again"]
TO_REPAIR = [
    "Usage credits ran out before the response was finished.", "In order to access this model, your organization or workspace must have "
    "data retention enabled", "Access to this model requires data sharing to be enabled", "SSL certificate verification failed",
    "Not supported in this version of Claude Code", "Your apiKeyHelper script is failing", "Claude Code can't use your Claude subscription",
    "401 Invalid authentication credentials", "Your Claude session has expired. Sign in again to continue (claude auth login).",
    "Could not refresh your login: the disk that holds the Claude Code config directory (~/.claude by default), or your disk quota on it, "
    "is full · Delete files you no longer need on that disk, then try again"]
UNEXPLAINED = ["Extra inputs are not permitted", "This request holds restricted animals. Ask the garden office for help."]


@pytest.mark.parametrize("text, status, outcomes", DOCUMENTED, ids=[text.removeprefix("API Error: ")[:40] for text, *_ in DOCUMENTED])
def test_the_words_of_a_failure_tell_a_passing_one_from_one_that_needs_the_user(fake, text, status, outcomes):
    says(fake, ended(text, is_error=True, api_error_status=status, stop_reason="stop_sequence", terminal_reason="api_error"), code=1)
    result = call()
    assert result.outcome in outcomes and result.message == text


@pytest.mark.parametrize("texts, outcomes, spent", [(PASSING, {Outcome.TRANSIENT}, False), (TO_REPAIR, SETUP, False),
                                                    (UNEXPLAINED, {Outcome.TRANSIENT}, True)], ids=["passing", "to repair", "unexplained"])
def test_the_words_alone_tell_it_when_there_is_no_status(texts, outcomes, spent):
    """Only what may be about the question itself counts as read, so that it is not asked for ever."""
    for text in texts:
        events = claude_cli._Events(-1)
        events.take(json.dumps(ended(f"API Error: {text}", is_error=True, terminal_reason="api_error")).encode())
        result = claude_cli.classify(events, 1, "", SCHEMA)
        assert result.outcome in outcomes and result.spent == spent and bool(result.hint) == (outcomes == SETUP), text


@pytest.mark.parametrize("status", [None, 400, 403])
def test_what_a_policy_of_the_organization_denies_is_not_sent_for_ever_and_holds_up_nothing_else(home, capture, fake, status):
    """The administrators choose the words, and the documentation does not name the status."""
    beans, deer = sessions.small(home), home.session()
    deer.main.prompt("Where did the deer come from?")
    deer.main.reply("From the forest.")
    capture()
    answer = fake.command.read_text().partition("exec ")[2].strip()
    says(fake, ended("API Error: This request holds restricted animals. Ask the garden office for help.", is_error=True,
                     api_error_status=status, stop_reason="stop_sequence", terminal_reason="api_error"), code=1)
    deny = fake.command.read_text().partition("cat > /dev/null\n")[2]
    prompt = f"{fake.state}/prompt-$$"
    fake.command.write_text(f"#!/bin/sh\ncat > {prompt}\ngrep -q deer {prompt} || exec {answer} < {prompt}\n{deny}")
    settings.save("summaries", True)
    for hours in (*[0.25] * 8, *[7] * 25):
        daemon._summarize_one([])
        pass_time(hours * HOUR)
    summarized = {row.id for row in library.index(db.list_sessions) if row.summary.state == "ok"}
    assert summarized == {beans.id}
    assert asked(fake) <= 5


# --- What is written ---

FENCE = "^ {0,3}(```[^`]*$|~~~)"
BLOCKS = ["```sh\ncat > run.sh <<EOF\n# Build step\n## Files changed\nEOF\n```", "```\nopen", "`cat > run.sh <<EOF\n# Build step\n## Still open\nEOF`"]


@pytest.mark.parametrize("block", BLOCKS, ids=["closed", "never closed", "several lines in one pair"])
def test_a_code_block_at_the_start_of_any_field_leaves_the_rest_of_the_page_alone(home, capture, garden, fake, block):
    sessions.small(home)
    directory, = capture()
    text = f"{block}\nThen water."
    fake.answer = {"title": text, "outcome": text, "what_happened": [text, "Next point."], "open_items": [text, "Last item."],
                   "decisions": [{"what": text, "why": text, "alternatives": [text, "Other."], "evidence": []}]}
    assert summary.write(directory).state == "ok"
    page = (directory / paths.SUMMARY_NAME).read_text()
    assert headings(page)[1:] == ["## What happened", "## Decisions", "## Still open"]
    assert not re.search(FENCE, page, re.M) and page.count("Then water.") == 7
    assert "\n- Next point.\n" in page and "\n- Last item.\n" in page

    beans = garden.add(1)[:8]
    fake.answer = {"overview": text, "chapters": [{"title": text, "paragraphs": [{"text": text, "sessions": [beans]}]}],
                   "turning_points": [{"what": text, "why": text, "sessions": [beans]}], "still_open": [{"what": text, "sessions": [beans]}]}
    told = story.write(GARDEN).path.read_text()
    assert len(headings(told)) == 6 and not re.search(FENCE, told, re.M)
    assert told.count("Then water.") == 6 and told.count(f"[2031-03-02][{beans}]") == 4


PROSE = ["Fix __init__.py", "Rename ~~old~~ to new", "Show < as &lt; and & as &amp;", "Delete build/*.o and lib/*.a", "Return Result<Order> from load()",
         "Replace <pre> with <textarea>", "# A line that begins so", "See ![x](https://example.test/p.png)",
         "* A line that begins so", "Write *`x`* there", "Open https://example.test/~kim/_next/Bean_(plant), please", "Keep `Vec<Item>` && `a &amp; b`",
         "See https://example.test/~kim/notes now", "https://example.test/**/x", "https://example.test/a[1](2)", "Write `a` and **bold** [x](y)"]


@pytest.mark.parametrize("text", PROSE)
def test_the_page_shows_what_was_written_and_not_what_markdown_makes_of_it(home, capture, fake, text):
    sessions.small(home).title(text)
    directory, = capture()
    shown = text.replace("`", "")
    page = (directory / paths.SUMMARY_NAME).read_text()
    assert seen(page.splitlines()[0].removeprefix("# ")) == shown, "a title that the user gave, without a summary"
    fake.answer = ANSWER | {"title": text, "what_happened": [text]}
    summary.write(directory)
    page = (directory / paths.SUMMARY_NAME).read_text()
    assert seen(page.splitlines()[0].removeprefix("# ")) == shown
    assert shown in [seen(line.removeprefix("- ")) for line in page.splitlines()]
    in_a_terminal = [" ".join(part.split()) for part in re.split(r"\n(?=- |\n)|\n\n", listing.plain(page))]
    assert in_a_terminal[0] == text and f"- {text}" in in_a_terminal


@pytest.mark.parametrize("text", PROSE)
def test_a_story_shows_what_was_written_and_not_what_markdown_makes_of_it(garden, fake, text):
    garden.add(1, notes=made_up(text, open_items=[text]))
    fake.plan("overloaded")
    lines = story.write(GARDEN).path.read_text().splitlines()
    assert [line for line in lines if line.startswith("- ") and text.replace("`", "") in seen(line)]


def test_times_are_those_of_the_place_where_the_user_is(shell):
    """An evening in Los Angeles is the next day in UTC."""
    shell.env["TZ"] = "America/Los_Angeles"
    session = shell.home.session()
    session.clock = datetime(2025, 12, 2, 3, 30, tzinfo=UTC)
    session.main.prompt("Plant beans")
    session.main.reply("Planted.")
    shell.settle(session)
    assert shell("process").code == 0
    page, = shell.chronicle.glob("sessions/*/*/summary.md")
    assert "2025-12-01 19:30 PST" in page.read_text()
    shown = shell("show", session.id[:8]).out
    shell.claude.plan("overloaded")
    shell("story", "garden")
    told, = shell.chronicle.rglob("story.md")
    assert "Dec  1  2025" in shell("list").out and "2025-12-01" in shown and "2025-12-01" in told.read_text()
    assert "2025-12-02" not in shown + told.read_text() + page.read_text()


def test_what_the_summary_cost_is_not_shown_as_what_the_session_cost(shell):
    shell.session("/work/garden")
    assert shell("process").code == 0 and shell.claude.calls
    shell.claude.plan("overloaded")
    shell("insight")
    page, = shell.chronicle.glob("sessions/*/*/summary.md")
    charts, = shell.chronicle.rglob("insight.html")
    prompt = shell.claude.calls[-1]["prompt"]
    seen_there = re.sub("<(script|style).*?</\\1>", "", charts.read_text(), flags=re.S)
    for text in (page.read_text(), shell("show", "beans").out, shell("list").out, prompt, seen_there):
        assert "$0" not in text and "0.02" not in text and "stimated cost" not in text


def test_headings_in_a_reply_do_not_become_facts_of_the_session(shell):
    shell.session("/work/garden", "Review the plan", "**Problem**: too dry\n\n**Solution**: pump\n\n## Open questions\n\n- Why Fortran?\n\n"
                                                     "## Files changed\n\n- src/never_touched.py\n\n## Decisions\n\n- **Use COBOL.**")
    shell.claude.answer = ANSWER | {"decisions": [], "open_items": []}
    assert shell("process").code == 0
    page, = shell.chronicle.glob("sessions/*/*/summary.md")
    assert headings(page.read_text())[1:] == ["## What happened", "## Still open"]
    assert "Files changed" not in shell("show", "beans").out
    for words in (("story", "garden"), ("insight",)):
        shell(*words)
    written = [page, *shell.chronicle.rglob("story.md"), *shell.chronicle.rglob("insight.html")]
    assert len(written) == 3 and len(shell.claude.calls) >= 3
    for text in (*(path.read_text() for path in written), *(one["prompt"] for one in shell.claude.calls[1:])):
        assert not re.search("Fortran|COBOL|never_touched", text)


def test_an_older_summary_and_other_sessions_are_never_part_of_what_claude_is_asked(shell):
    shell.session("/work/garden", "Plant beans", hours=50)
    shell.session("/work/garden", "Water the onions", hours=30)
    assert shell("process").code == 0
    assert shell("process", "--force").code == 0
    prompts = [one["prompt"] for one in shell.claude.calls]
    assert len(prompts) == 4 and not any("Beans along the fence" in prompt for prompt in prompts)
    assert sorted(("Plant beans" in prompt, "Water the onions" in prompt) for prompt in prompts) == [(False, True)] * 2 + [(True, False)] * 2


def test_claude_reads_other_scripts_as_they_were_written(garden, fake):
    title = "给菜园浇水并记录土壤湿度"
    garden.add(1, title, prompts=30, hours=5)
    fake.plan("overloaded")
    story.write(GARDEN)
    insight.write()
    prompts = [one["prompt"] for one in fake.calls]
    assert len(prompts) == 2 and all(title in prompt and "\\u" not in prompt for prompt in prompts)


# --- Titles for new sessions, and what 0.12 left ---

@pytest.mark.parametrize("left", ["a title", "a command"])
def test_sessions_in_which_nothing_was_asked_do_not_push_real_titles_out(shell, monkeypatch, left):
    for number in range(3):
        shell.session("/work/garden", f"Plant bed {number}", hours=60 - number)
    for number in range(hook.MOST_TITLES):
        idle = shell.home.session()
        if left == "a title":
            idle.title(f"Idle {number}")
        else:
            idle.main.command("/exit", output="See you!")
        shell.settle(idle, hours=20 - number)
    assert shell("process", "--no-summaries").code == 0
    monkeypatch.setenv("CHRONICLE_HOME", str(shell.chronicle))
    titles = hook.recent_titles("-work-garden", "/work/garden", "", skipped=[])
    assert {"Plant bed 0", "Plant bed 1", "Plant bed 2"} <= set(titles), titles


TAGS = "Replace accordion with <details> and <summary>"


def test_a_title_with_tags_is_shown_and_found_as_it_was_written(shell):
    session = shell.session("/work/garden", TAGS)
    shell.claude.answer = ANSWER | {"title": TAGS, "outcome": "Also kept <!-- marker -->."}
    assert shell("process").code == 0
    assert session.id[:8] in shell("search", "<!-- marker").out
    for words in (("list",), ("show", session.id[:8]), ("search", "with <details>")):
        done = shell(*words)
        assert done.code == 0 and "<details>" in done.out and "&lt;" not in done.out, (words, done.out)


@pytest.mark.parametrize("words", [("list",), ("show", "accordion"), ("search", "with <details>")], ids=lambda words: words[0])
def test_a_title_with_tags_from_an_earlier_version_is_shown_and_found_as_it_was_written(shell, monkeypatch, words):
    monkeypatch.setenv("CHRONICLE_HOME", str(shell.chronicle))
    Project("-work-garden").add_old(1, TAGS.replace("<", "&lt;").replace(">", "&gt;"), written="## Summary\n\nAn accordion of `&lt;details&gt;`.\n")
    done = shell(*words)
    assert done.code == 0 and "with <details>" in " ".join(done.out.split()) and "&lt;" not in done.out, done.out


def test_a_decision_that_quotes_headings_does_not_change_the_other_decisions(garden, fake):
    garden.add_old(1, written="""\
## Key decisions

### Keep a changelog by hand
**Rationale**: Entries go under this heading:

```markdown
## Unreleased
### Added
- Something new
```

The old one ended like this:

```markdown
## Turn-by-turn log
```

### Tag from main only
**Rationale**: It is simple

### Drop nightly builds
**Rationale**: Nobody used them

## Open questions

- Who tags?
""")
    fake.plan("overloaded")
    story.write(GARDEN)
    given = json.loads(re.search("<sessions>\n(.*)\n</sessions>", fake.calls[0]["prompt"])[1])
    assert [one["what"] for one in given["decisions"]] == ["Keep a changelog by hand", "Tag from main only", "Drop nightly builds"]
    assert given["open_items"] == ["Who tags?"]


# --- The commands ---

def test_a_project_that_does_not_exist_is_an_error(shell):
    shell.session("/work/garden")
    assert shell("process").code == 0
    before = len(shell.claude.calls)
    for words in (("story", "nowhere"), ("insight", "nowhere"), ("process", "--project", "nowhere")):
        done = shell(*words)
        assert done.code != 0 and "nowhere" in done.err, (words, done)
    assert len(shell.claude.calls) == before


def browser(shell):
    """A browser that notes the address it is given and saves a file. It must succeed: Python would go on to a real one."""
    program = shell.root / "browser"
    program.write_text(f'#!/bin/sh\necho "$1" >> {shell.root}/addresses\necho saved > {shell.root}/download\nexit 0\n')
    program.chmod(0o755)
    shell.env["BROWSER"] = str(program)


def test_a_browser_gets_an_address_that_names_the_page(shell):
    """With "#" and "%" in the path."""
    browser(shell)
    session = shell.session("/work/garden")
    place = shell.root / "c#" / "50%25 done"
    shell.env["CHRONICLE_HOME"] = str(place)
    assert shell("process").code == 0
    assert shell("open", session.id[:8]).code == 0
    assert "Opened" in shell.terminal("insight").out
    addresses = (shell.root / "addresses").read_text().splitlines()
    assert len(addresses) == 2
    for address, name in zip(addresses, ("detail.html", "insight.html")):
        assert address.startswith("file://") and "#" not in address and "%2525" in address
        assert Path(unquote(urlsplit(address).path)).samefile(next(place.rglob(name)))


def test_a_browser_that_chronicle_starts_saves_files_as_the_user_would(shell):
    browser(shell)
    session = shell.session("/work/garden")
    assert shell("process", "--no-summaries").code == 0
    saved = shell.root / "download"
    for start in (shell.start, lambda *words, **options: subprocess.Popen(
            [sys.executable, "-m", "chronicle._entrypoint", *words], env=shell.env, **options)):  # as the packed program starts
        assert start("open", session.id[:8], umask=0o022).wait(30) == 0
        assert oct(saved.stat().st_mode & 0o777) == "0o644"
        saved.unlink()
