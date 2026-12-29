"""The command in a terminal, behind a pipe, without a terminal, interrupted, and where other characters are used."""
import contextlib
import fcntl
import json
import os
import re
import shlex
import signal
import subprocess
import time
import unicodedata

import pytest

from chronicle import claude_cli, db, removing
from tests.support.sessions import everything
from tests.support.shell import PACKED, PROGRAM, REPO, Shell

MENU = "请把茶馆的菜单翻译成英文，并检查价格是否正确，然后把结果写进文件里，谢谢你的帮助"


@pytest.fixture
def shell(tmp_path):
    shell = Shell(tmp_path)
    shell.settle(everything(shell.home), "/work/garden", 50)
    shell.session("/work/tea-house", MENU, "好的，菜单已经翻译完成。", hours=40)
    shell.session("/work/uploader", "Fix the retry loop in the uploader when the network goes away for more than a minute 🌱🌱", hours=30)
    yield shell
    shell.shut_down()


def columns(line: str) -> int:
    return sum(0 if unicodedata.combining(sign) else 2 if unicodedata.east_asian_width(sign) in "WF" else 1 for sign in line)


# --- Progress ---

def test_progress_is_one_line_that_goes_away(shell):
    shell.claude.plan("slow")
    done = shell.terminal("process")
    assert done.code == 0
    assert "\rSummaries: 0 of 3 done, now " in done.out and re.search(r"\rSummaries: 2 of 3 done, 2 s, now ", done.out)
    assert "\x1b[31m" not in done.out and not re.search(r"\x1b(?!\[K)", done.out)
    assert done.lines == [
        "Recording 3 sessions that are new or changed, then writing up to 3 summaries,", "one Claude call each.",
        "Recorded 3 sessions: 3 new.",
        "Writing 3 summaries with Claude (sonnet, effort medium), one call each, more", "only if a session is too long to be read at once.",
        "Wrote 3 summaries with 3 Claude calls.", "Saved in:",
        *(f"  {shell.chronicle}/sessions/{name}" for name in ("garden", "tea-house", "uploader")), ""]


def test_no_progress_line_where_nothing_can_be_written_again(shell):
    assert "\r" not in shell("process").out
    assert "\x1b" not in shell.terminal("process", "--force", env={"TERM": "dumb"}).out


# --- Width ---

@pytest.mark.parametrize("width", [80, 132])
def test_output_fits_the_terminal(shell, width):
    shell("process")
    for words in (["list"], ["process", "--dry-run", "--force"], ["search", "菜单"], ["search", "retry"], ["config"], ["service"],
                  ["prompts", "--all"],
                  ["show", "uploader"], ["show", "zeppelin"], ["show", "retry", "--diff", "garden"], ["process"],
                  ["restore"], ["doctor"], ["insight"]):
        done = shell.terminal(*words, columns=width)
        for line in done.lines:
            assert columns(line) <= width or "/" in line, (words, line)
    assert MENU[:12] in shell.terminal("list", columns=width).out


def test_80_columns_without_a_terminal(shell):
    shell("process", "--no-summaries")
    rows = shell("list").lines
    assert max(map(columns, rows)) == 80 and sum(row.endswith("…") for row in rows) == 2


def test_a_long_word_is_wrapped_in_a_moment(shell):
    shell.session("/work/paste", '{"bed":3},' * 200_000, hours=1)
    shell("process", "--no-summaries")
    began = time.monotonic()
    assert '{"bed":3},{"bed":3}' in shell.terminal("prompts", "paste").out and time.monotonic() - began < 10


def test_a_narrow_terminal_still_shows_titles(shell):
    shell("process", "--no-summaries")
    assert "Fix the retry loop" in shell.terminal("list", columns=30).out


# --- Without a terminal ---

def test_nobody_to_ask(shell):
    shell("process", "--no-summaries")
    shell("list")
    done = shell.start("delete", 1, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
    assert "There was nobody to ask; `--yes` deletes without asking." in done.communicate()[0].decode() and done.returncode == 2
    assert "Recorded" not in shell("restore").out


@pytest.mark.parametrize("closing", ["<&-", ">&-", "2>&-", "<&- >&- 2>&-"])
def test_closed_streams(shell, closing):
    for words, code in (("list", 0), ("process --no-summaries", 0), ("lst", 2), ("show 77", 2), ("-h", 0), ("delete 1", 2)):
        done = in_shell(shell, f"chronicle {words} {closing}")
        assert done.returncode == code and b"Traceback" not in done.stderr, (words, done.stderr)


def in_shell(shell, line, **env):
    return subprocess.run(["bash", "-c", "set -o pipefail; " + line.replace("chronicle", shlex.join(PROGRAM))], cwd=shell.root,
                          env={name: value for name, value in (shell.env | env).items() if value is not None}, capture_output=True, timeout=60)


# --- Pipes ---

@pytest.mark.parametrize("line", ["chronicle | head -1", "chronicle -h | true", "chronicle list -h | true", "chronicle list | head -1",
                                  "chronicle show garden | true", "chronicle search e | true", "chronicle prompts --all | head -1", "chronicle doctor | true",
                                  "chronicle config | true"])
def test_head_ends_a_command_quietly(shell, line):
    shell("process", "--no-summaries")
    done = in_shell(shell, line)
    assert (done.returncode, done.stderr) == (0, b"")


def test_process_that_lost_its_reader_says_with_130_that_it_did_not_finish(shell):
    for hour in range(100):
        shell.session("/work/many", hours=100 + hour)
    done = in_shell(shell, "chronicle process | head -3")
    assert (done.returncode, done.stderr, done.stdout.count(b"\n")) == (130, b"", 3)
    assert shell("process", "--no-summaries").code == 0


# --- Ctrl-C ---

def interrupted(done) -> bool:
    return done.code == 130 and "Traceback" not in done.out and "KeyboardInterrupt" not in done.out


def test_ctrl_c_while_recording(shell):
    for hour in range(150):
        shell.session("/work/many", hours=100 + hour)
    done = shell.terminal("process", interrupt=lambda out: re.search(r"Recording: [1-9]", out))
    assert interrupted(done) and "Stopped before everything was recorded. The same command goes on" in done.out
    recorded = int(re.search(r"Recorded (\d+) sessions?: ", done.out)[1])
    assert 0 < recorded < 153 and "Writing" not in done.out
    forced = shell.terminal("process", "--force", "--no-summaries", interrupt=lambda out: re.search(r"sessions: [1-9]\d* changed", out))
    assert interrupted(forced) and "Stopped before everything was recorded." in forced.out
    assert "The same command" not in forced.out, "which begins with the newest again"
    recorded += int(re.search(r"Recorded (\d+) sessions?: ", forced.out)[1])
    assert f"Recorded {153 - recorded} sessions: {153 - recorded} new." in shell("process", "--no-summaries").out


def test_ctrl_c_during_summaries(shell):
    shell.claude.plan("ok", "ok", "hangs")
    began = time.monotonic()
    done = shell.terminal("process", interrupt=lambda out: "Summaries: 2 of 3 done" in out and len(shell.claude.calls) > 2)
    assert interrupted(done) and time.monotonic() - began < 15
    assert "Wrote 2 summaries with 3 Claude calls." in done.out
    assert "Not begun or not finished: 1 summary. The same command goes on from there." in done.out
    assert all(not alive(call["pid"]) for call in shell.claude.calls)
    assert "failed" not in shell("list").out
    shell.claude.plan("ok")
    assert "Wrote 1 summary" in shell("process").out


def test_a_second_ctrl_c_waits_for_nothing(shell):
    """Not even for another process, such as the service, that is recording a big session when the first one stops a summary."""
    shell("process", "--no-summaries")
    shell.claude.plan("hangs")
    with open(shell.chronicle / "chronicle.lock") as lock:
        done = shell.terminal("process", interrupt=lambda out: len(shell.claude.calls) == 2 and not fcntl.flock(lock, fcntl.LOCK_EX),
                              again=lambda out: "Ctrl-C again does not wait" in out, patience=20)
    assert interrupted(done) and done.lines[-1] == "", done
    until = time.monotonic() + 5
    while any(alive(call["pid"]) for call in shell.claude.calls):
        assert time.monotonic() < until
        time.sleep(0.02)
    shell.claude.plan("ok")
    assert "Wrote 3 summaries with 3 Claude calls." in shell("process").out


@pytest.mark.parametrize("times", [1, 2, 5])
def test_ctrl_c_right_after_the_daemon_began(shell, times):
    """The terminal sends it to the daemon and to the process that scans, which the daemon stops as well."""
    for _ in range(3):
        with shell.start("daemon", stdin=subprocess.DEVNULL, stderr=subprocess.PIPE) as process:
            said = process.stderr.readline()
            assert b"Started" in said
            for _ in range(times):
                with contextlib.suppress(ProcessLookupError, PermissionError):  # it has ended
                    os.killpg(process.pid, signal.SIGINT)
                time.sleep(0.02)
            said += process.stderr.read()
        assert process.returncode == 0 and b"Interrupt" not in said and said.endswith(b"Stopped.\n"), said


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.mark.parametrize("words, when", [
    (["story", "garden"], "Waiting for Claude"), (["insight"], "Waiting for Claude"), (["delete", "garden"], "Type yes"),
    (["uninstall", "--purge"], "Type yes")])
def test_ctrl_c_while_waiting(shell, words, when):
    shell("process")
    shell.claude.plan("hangs")
    done = shell.terminal(*words, interrupt=lambda out: when in out and (when != "Waiting for Claude" or len(shell.claude.calls) > 3))
    assert interrupted(done)
    assert all(not alive(call["pid"]) for call in shell.claude.calls)
    assert len(shell("list").lines) == 5


@pytest.mark.parametrize("words", [["search", "--full", "zeppelin"], ["doctor", "--verify"]])
def test_ctrl_c_while_reading_every_record(shell, words):
    shell("process", "--no-summaries")
    record = next((shell.chronicle / "sessions/tea-house").glob("*/record.jsonl.gz"))
    record.unlink()
    os.mkfifo(record)  # takes for ever to read
    assert interrupted(shell.terminal(*words, interrupt=lambda out: re.search(r"(session|record) \d of 3", out)))


@pytest.mark.parametrize("words", [["process"], ["delete", "retry", "--yes"], ["restore", "GONE"]])
def test_ctrl_c_while_another_process_records(shell, words):
    gone = shell.session("/work/gone", "Which beds are free?")
    shell("process", "--no-summaries")
    shell("delete", gone.id, "--yes")
    shell.session("/work/new")
    before = shell("list").out
    with open(shell.chronicle / "chronicle.lock") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        words = [gone.id if word == "GONE" else word for word in words]
        assert interrupted(shell.terminal(*words, interrupt=lambda out: "This one waits for" in " ".join(out.split())))
    assert shell("list").out == before and gone.id[:8] in shell("restore").out


def test_a_signal_ends_deleting_between_two_sessions(monkeypatch):
    begun = []
    left = removing._until_stopped([db.Stored("a", "p"), db.Stored("b", "p")], begun)
    assert next(left) == "a"
    monkeypatch.setattr(claude_cli, "_stopping", True)
    assert list(left) == [] and [one.id for one in begun] == ["a"]


def test_ctrl_c_as_the_program_loads(shell):
    codes = set()
    for delay in (0.02, 0.04, 0.06, 0.08, 0.1, 0.12):
        process = shell.start("list", stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        time.sleep(delay)
        process.send_signal(signal.SIGINT)
        _, err = process.communicate(timeout=20)
        # While Python itself starts, before any line of Chronicle, it ends by the signal or with this error.
        if process.returncode != -signal.SIGINT and b"Fatal Python error: init_import_site" not in err:
            codes.add(process.returncode)
        assert b"chronicle/cli.py" not in err
    assert codes <= {0, 130}


def test_sigterm_ends_process_like_ctrl_c(shell):
    shell.claude.plan("hangs")
    process = shell.start("process", stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    end = time.monotonic() + 30
    while not shell.claude.calls:
        assert process.poll() is None and time.monotonic() < end
        time.sleep(0.05)
    process.send_signal(signal.SIGTERM)
    out, err = process.communicate(timeout=30)
    assert (process.returncode, err) == (130, b"") and b"Not begun or not finished: 3 summaries." in out


# --- Characters ---

@pytest.mark.parametrize("env", [
    {"LC_ALL": "C"}, {"LC_ALL": "POSIX"}, {"LANG": None}, {"LC_ALL": "en_US.ISO8859-1"}, {"LC_ALL": "xx_YY"},
    {"LC_ALL": "tr_TR.UTF-8"}, {"PYTHONIOENCODING": "ascii"}], ids=str)
def test_other_locales(shell, env):
    for words in (["process"], ["list"], ["show", "uploader"], ["search", "菜单"], ["prompts", "--all"], ["doctor"], ["show", "没有"]):
        done = shell(*words, env=env)
        assert done.code == (2 if "没有" in words else 0) and "Traceback" not in done.err and "mistake in Chronicle" not in done.err, words
    if "ascii" not in str(env):
        assert MENU[:12] in shell("list", env=env).out
    assert "tea-house" in shell("list", env=env).out


@pytest.mark.skipif(bool(PACKED), reason="the start of a packed program refuses them itself, with exit code 255")
def test_words_that_are_not_text(shell):
    shell("process", "--no-summaries")
    for command, code in (("search", 0), ("show", 2), ("list --project", 2), ("story", 2), ("delete", 2), ("nonsense", 2)):
        done = in_shell(shell, f"chronicle {command} $'\\xff\\xfe'")
        assert done.returncode == code and b"Traceback" not in done.stderr and b"mistake in" not in done.stderr, command


def test_what_a_session_holds_cannot_move_the_cursor(shell):
    evil = "\x1b[2J\x1b]0;owned\x07Water \u202eeht\u202c beans\r now"
    shell.session("/work/evil", evil, evil, hours=1)
    shell("process", "--no-summaries")
    for words in (["list"], ["show", "beans"], ["search", "beans"], ["process", "--dry-run", "--force"], ["search", "--full", "beans"],
                  ["prompts", "--all"]):
        done = shell(*words)
        assert "Water" in done.out and not re.search("[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e]", done.out + done.err), words


def test_the_name_of_a_folder_cannot_move_the_cursor(shell):
    session = shell.home.session(project="-work-evil")
    session.main.prompt("Plant them")
    shell.settle(session, json.dumps("/work/\x1b[2Jbeans\u202e")[1:-1])
    shell("process", "--no-summaries")
    for done in (shell("list", "--project", "nowhere"), shell.terminal("list", "--project", "nowhere")):
        assert done.code == 2 and "beans" in done.out + done.err and not re.search("\x1b|\u202e", done.out + done.err)


def test_the_repository_itself_is_not_needed_as_current_folder(shell):
    assert REPO != shell.root and shell("doctor", "--json", cwd="/").code == 0
    assert json.loads(shell("doctor", "--json", cwd="/").out)["ok"]
