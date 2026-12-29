"""`chronicle process`: what it announces, what it does, what it says at the end, and its exit codes."""
import contextlib
import fcntl
import os
import re
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path

import pytest

from chronicle import __version__, deletions, locks
from tests.support.library import age
from tests.support.shell import Shell


@pytest.fixture
def shell(tmp_path):
    shell = Shell(tmp_path)
    for name, hours in (("garden", 50), ("api", 40), ("shed", 30)):
        shell.session(f"/work/{name}", f"Work on the {name}", hours=hours)
    empty = shell.home.session(project="-work-empty")
    empty.bookkeeping()
    shell.settle(empty, "/work/empty", 20)
    return shell


def said(done) -> str:
    return " ".join(done.out.split())


def test_records_everything_then_summarizes_and_says_so(shell):
    done = shell("process")
    assert (done.code, done.err) == (0, "")
    first, *rest = done.out.split("\nnew: ", 1)
    assert " ".join(first.split()) == "Recording 4 sessions that are new or changed, then writing up to 4 summaries, one Claude call each."
    assert "Recorded 4 sessions: 4 new." in done.out
    assert "Writing 3 summaries with Claude (sonnet, effort medium), one call each, more only if" in said(done)
    assert len(re.findall(r"^summary ok: \w+/[-0-9a-f]{36}: An invented sentence\.$", done.out, re.M)) == 3
    assert done.out.endswith("Wrote 3 summaries with 3 Claude calls.\nSkipped 1 session in which nothing was asked or done.\nSaved in:\n"
                             + "".join(f"  {shell.chronicle}/sessions/{name}\n" for name in ("api", "empty", "garden", "shed")))
    assert len(shell.claude.calls) == 3
    again = shell("process")
    assert again.code == 0 and again.out == ("Nothing new: every session is recorded already (4).\nEvery session has its summary.\n"
                                             "Skipped 1 session in which nothing was asked or done.\n"
                                             f"Saved in:\n  {shell.chronicle}/sessions\n")
    assert len(shell.claude.calls) == 3


def test_the_newest_first_up_to_the_limit(shell):
    done = shell("process", "--limit", 1)
    assert "then writing up to 1 summary, one Claude call." in said(done) and "Wrote 1 summary with 1 Claude call." in done.out
    assert "summary ok: shed/" in done.out
    assert "Skipped 2 sessions without an up-to-date summary, to stay within the limit of 1. `chronicle process --all` summarizes them too" in said(done)
    assert "to stay within the limit of 1. `chronicle process --all` summarizes it too, one Claude call" in said(shell("process", "--limit", 1))
    assert "Wrote 1 summary with 1 Claude call." in shell("process", "--all").out


def test_ten_summaries_unless_told_otherwise(shell):
    for hour in range(9):
        shell.session("/work/many", hours=100 + hour)
    assert "Wrote 10 summaries with 10 Claude calls." in shell("process").out
    assert "limit of 10" not in shell("process").out


def test_no_summaries_needs_no_claude(shell):
    shell.without_claude()
    done = shell("process", "--no-summaries")
    assert done.code == 0 and "summar" not in done.out.partition("Saved in:")[0] and "Recorded 4 sessions: 4 new.\nSaved in:\n" in done.out


def test_without_claude_it_records_and_says_what_is_missing(shell):
    shell.without_claude()
    preview = shell("process", "--dry-run")
    assert preview.code == 0 and "4 summaries could not be written, because Claude Code's `claude` command was not found" in said(preview)
    done = shell("process")
    assert done.code == 3 and "Recorded 4 sessions: 4 new." in done.out and "Claude call" not in done.out
    assert "3 summaries could not be written, because Claude Code's `claude` command was not found. Install Claude Code or put" in said(done)
    assert shell("process", "--no-summaries").code == 0


@pytest.mark.parametrize("mode, code, says", [
    ("signed_out", 3, "Claude Code's sign-in does not work (Not logged in · Please run /login). Sign in with `claude auth login`"),
    ("limit", 3, "The usage limit of your Claude plan is reached (You've hit your session limit · resets 3:45pm). Try again after "),
    ("bad_model", 3, "Claude cannot be used now: There's an issue with the selected model"),
    ("old_version", 3, "Claude cannot be used now: error: unknown option '--safe-mode'. Update Claude Code with `claude update`."),
    ("offline", 1, "3 summaries could not be written: API Error: Unable to connect to API (ENOTFOUND)"),
    ("refusal", 1, "3 summaries could not be written: API Error: Example 5 can't help with this."),
    ("invalid", 1, "3 summaries could not be written: unusable answer"),
    ("schema_enforcement", 1, "3 summaries could not be written: Claude's answer did not have the form that was asked for; a later try may work"),
    ("extra_usage", 0, "Note: the usage of your plan is used up, so calls are billed as extra usage now."),
])
def test_when_claude_cannot_help(shell, mode, code, says):
    shell.claude.plan(mode)
    done = shell("process")
    assert done.code == code and says in said(done) and done.err == ""
    assert "Recorded 4 sessions: 4 new." in done.out
    if code == 3:
        assert len(shell.claude.calls) <= 2 and "Left to write: 3 summaries. The same command goes on from there." in done.out
    shell.claude.plan("ok")
    after = shell("process")
    if mode == "refusal":
        assert after.code == 0 and "Skipped 3 sessions that Claude could not summarize before." in said(after)
        after = shell("process", "--force")
    assert after.code == 0 and ("Wrote 3 summaries" in after.out) == (mode != "extra_usage")


def test_one_call_is_tried_during_a_limit(shell):
    shell.claude.plan("limit")
    shell("process")
    before = len(shell.claude.calls)
    done = shell("process")
    assert done.code == 3 and "One call is tried all the same" in said(done) and "with 1 Claude call." in done.out
    assert len(shell.claude.calls) == before + 1


def test_a_limit_without_an_end_is_not_given_one(shell):
    shell.claude.plan("limit_without_time")
    first, second, insight = said(shell("process")), said(shell("process")), said(shell("insight"))
    wait = r"It is not known when it ends\. Automatic calls wait until \w+ \d+ \d\d:\d\d, the next command tries at once\."
    assert all(re.search(wait, one) and "Try again after" not in one for one in (first, second, insight))
    assert "was reached before, and it is not known when it ends. One call is tried all the same" in second
    assert re.search(r"calls to Claude wait until [^.]+ settings\. It is not known when it ends\.", said(shell("doctor")))


def test_gives_up_after_a_few_failures_in_a_row(shell):
    for hour in range(8):
        shell.session("/work/many", hours=100 + hour)
    shell.claude.plan("offline")
    done = shell("process", "--all")
    assert done.code == 1 and len(shell.claude.calls) in (4, 5)
    assert re.search(r"Left to write: [67] summaries\. The same command goes on from there\.", done.out)


def test_dry_run_changes_nothing(shell):
    done = shell("process", "--dry-run")
    assert done.code == 0 and "Claude Code has 4 sessions here. 4 sessions would be recorded:" in done.out
    assert len(re.findall(r"^  [0-9a-f]{8}  .{12}  (garden|api|shed|empty) \(new\)$", done.out, re.M)) == 4
    assert "Then up to 4 summaries would be written with Claude (sonnet, effort medium), one call each" in said(done)
    assert not (shell.chronicle / "sessions").exists() and not shell.claude.calls
    shell("process")
    assert shell("process", "--dry-run").out.endswith("0 sessions would be recorded.\nNo summary would be written.\n")
    forced = said(shell("process", "--force", "--no-summaries", "--dry-run"))
    assert "4 sessions would be looked into, changed or not:" in forced and "recorded" not in forced


def test_what_goes_on_waits_unless_forced(shell):
    shell("process")
    now = shell.session("/work/now", "Work on this now", hours=0)
    done = shell("process")
    assert done.code == 0 and "Recorded 1 session: 1 new.\nNo summary to write.\nSkipped 1 session written to in the last 5 minutes" in done.out
    assert f"because it may still go on. `chronicle process --session {now.id[:8]}` does not wait." in said(done)
    assert f"summary ok: now/{now.id}" in shell("process", "--session", now.id[:8]).out and len(shell.claude.calls) == 4
    for name in ("one", "two"):
        shell.session(f"/work/{name}", f"Work on {name} now", hours=0)
    assert "because they may still go on. `chronicle process --session ID` does not wait." in said(shell("process"))


def test_one_session_can_be_named(shell):
    shell("process", "--no-summaries")
    assert "Then up to 1 summary would be written" in said(shell("process", "--session", "on the api", "--dry-run"))
    shell.claude.plan("refusal", "ok")
    assert shell("process", "--session", "on the api").code == 1
    again = shell("process", "--session", "on the api")
    assert again.code == 0 and "summary ok: api/" in again.out and "Wrote 1 summary with 1 Claude call.\n" in again.out
    nothing = shell("process", "--session", "on the api")
    assert nothing.code == 0 and "\nThe session has its summary.\nSaved in:\n" in nothing.out and len(shell.claude.calls) == 2
    assert "Wrote 1 summary with 1 Claude call.\n" in shell("process", "--session", "on the api", "--force").out
    empty = next((shell.chronicle / "sessions/empty").iterdir()).name
    assert shell("process", "--session", empty).out.partition("Saved in:")[0].endswith(
        "No summary to write.\nSkipped 1 session in which nothing was asked or done.\n")
    for words, says in ((["cellar"], "no recorded session fits 'cellar'"), (["on the"], "fits 3 sessions"), (["on the api", "--limit", 2], "not allowed with argument")):
        done = shell("process", "--session", *words)
        assert done.code == 2 and says in done.err and "Record" not in done.out, words
    assert len(shell.claude.calls) == 3


def test_a_named_session_of_a_project_that_is_left_out(shell):
    shell("process", "--no-summaries")
    shell("config", "skip_projects", "api")
    done = shell("process", "--session", "on the api")
    assert "The setting skip_projects leaves out api." in said(done) and "because you named it" in said(done) and "Wrote 1 summary" in done.out


def test_force_looks_into_everything_again(shell):
    shell("process")
    done = shell("process", "--force", "--limit", 1)
    assert said(done).startswith("Looking into 4 sessions, changed or not, then writing up to 1 summary, one Claude call. "
                                 "Nothing new: every session is recorded already (4). Writing 1 summary")
    assert done.code == 0 and "Wrote 1 summary with 1 Claude call." in done.out
    assert "Skipped 2 sessions to stay within the limit of 1. `chronicle process --force --all` summarizes all 3 again, one Claude call each." in said(done)
    assert "without an up-to-date summary" not in said(done) and "Wrote 3 summaries" in shell("process", "--force", "--all").out


def test_only_what_failed_is_tried_again(shell):
    shell.claude.plan("too_long")
    assert "3 summaries could not be written" in said(shell("process"))
    shell.claude.plan("ok")
    shell.session("/work/yard", "Sweep the yard")
    skipped = said(shell("process", "--project", "api"))
    assert "`chronicle process --project api --failed` tries again." in skipped
    foreseen = shell("process", "--failed", "--dry-run")
    assert "Then up to 3 summaries would be written" in said(foreseen)
    calls = len(shell.claude.calls)
    done = shell("process", "--failed", "--limit", 1)
    assert done.code == 0 and "summary ok: shed/" in done.out and len(shell.claude.calls) == calls + 1
    assert "`chronicle process --failed --all` summarizes them too" in said(done)
    assert "Wrote 2 summaries with 2 Claude calls.\n" in shell("process", "--failed", "--all").out
    nothing = shell("process", "--failed")
    assert nothing.code == 0 and "\nNo summary to write.\nSaved in:\n" in nothing.out and len(shell.claude.calls) == calls + 3


def test_what_the_list_calls_failed_is_tried_again(shell):
    """Also what plain `chronicle process` would try by itself."""
    shell.claude.plan("offline")
    shell("process")
    assert shell("list").out.count("  failed  ") == 3
    shell.session("/work/yard", "Sweep the yard")
    shell.claude.plan("ok")
    done = shell("process", "--failed")
    assert done.code == 0 and "Wrote 3 summaries with 3 Claude calls." in done.out and "yard/" not in done.out.partition("Writing")[2]
    assert "failed" not in shell("list").out


def test_a_changed_session_gets_a_new_summary(shell):
    session = shell.session("/work/yard", "Sweep the yard")
    shell("process")
    session.main.prompt("And the gate")
    session.main.reply("Swept.")
    age(shell.home, 7200)
    assert " older " in [shell("process", "--no-summaries"), shell("list")][1].out
    done = shell("process", "--project", "yard")
    assert done.code == 0 and "Wrote 1 summary" in done.out


def test_a_summary_that_needs_no_change_is_not_announced_as_a_call(shell):
    session = shell.session("/work/garden")
    shell("process")
    paid = len(shell.claude.calls)
    session.main.note("mode", mode="plan")
    shell.settle(session, "/work/garden", 1)
    done = shell("process")
    assert "with Claude (" not in said(done) and "Wrote no summary; 1 needed no change." in done.out and len(shell.claude.calls) == paid


def pages(shell) -> set[str]:
    """The folders of the projects of which a page is there."""
    return {page.parent.parent.name for page in shell.chronicle.glob("sessions/*/*/detail.html")}


def test_only_the_project_that_is_named_is_recorded_and_summarized(shell):
    second = shell.session("/work/api", "Name the endpoints")
    foreseen = said(shell("process", "--project", "api", "--dry-run"))
    assert foreseen.startswith("Claude Code has 2 sessions of api. 2 sessions would be recorded: ") and "up to 2 summaries" in foreseen
    done = shell("process", "--project", "api", "--limit", 1)
    assert done.code == 0 and "Recorded 2 sessions: 2 new." in done.out and pages(shell) == {"api"}
    assert f"summary ok: api/{second.id}" in done.out and len(shell.claude.calls) == 1
    others = "3 other sessions are new or changed. `chronicle record` records them too."
    assert others in said(done)
    assert said(shell("process", "--project", "api")).startswith(f"Nothing new: every session of api is recorded already (2). {others} ")
    assert "Recorded 3 sessions: 3 new." in shell("process", "--no-summaries").out and len(pages(shell)) == 4
    assert said(shell("process", "--project", "api")) == (
        f"Nothing new: every session of api is recorded already (2). Every session of api has its summary. Saved in: {shell.chronicle}/sessions/api")
    unknown = shell("process", "--project", "cellar")
    assert unknown.code == 2 and "no project fits 'cellar'. Projects: " in unknown.err


def test_only_the_session_that_is_named_is_recorded(shell):
    transcript, = shell.home.projects.glob("-work-api/*.jsonl")
    short, words = transcript.stem[:8], ("process", "--session", transcript.stem[:8], "--no-summaries")
    assert said(shell(*words, "--dry-run")).startswith(f"1 session would be recorded: {short} ")
    done = shell(*words)
    assert done.code == 0 and "Recorded 1 session: 1 new." in done.out and pages(shell) == {"api"} and not shell.claude.calls
    assert "3 other sessions are new or changed." in said(done)
    shell("process", "--no-summaries")
    page, = shell.chronicle.glob("sessions/api/*/detail.html")
    whole = page.read_bytes()
    page.write_bytes(whole.replace(b"Beans and peas.", b"Beans and pears", 1))  # which only --force looks for
    assert "Made 1 detail page again." in shell(*words, "--force").out and page.read_bytes() == whole
    assert said(shell(*words)) == f"Nothing new: the session is recorded already. Saved in: {shell.chronicle}/sessions/api/{transcript.stem}"


def test_a_session_that_claude_code_deleted_can_still_be_named(shell):
    shell("process", "--no-summaries")
    for path in list(shell.home.projects.glob("-work-api/*")):
        shutil.rmtree(path) if path.is_dir() else path.unlink()
    done = shell("process", "--session", "on the api")
    assert done.code == 0 and re.match(r"Claude Code no longer has session \w{8}\. Writing 1 summary ", said(done))
    of_project = shell("process", "--project", "api")
    assert said(of_project) == (f"Claude Code has no sessions of api in {shell.home.projects}. Every session of api has its summary. "
                                f"Saved in: {shell.chronicle}/sessions/api")


def test_a_page_that_is_missing_is_foreseen_and_made_again(shell):
    """Also when Claude Code no longer has the session, and when nothing new of it may be recorded."""
    shell("process", "--no-summaries")
    transcript, = shell.home.projects.glob("-work-api/*.jsonl")
    page, = shell.chronicle.glob("sessions/api/*/detail.html")
    whole, words = page.read_bytes(), ("record", "--session", transcript.stem[:8])

    def made_again() -> str:
        page.unlink()
        assert f"`{' '.join(('chronicle', *words))}` makes it again" in " ".join(shell("open", transcript.stem).err.split())
        why = "again, because it is missing, damaged or from another version of Chronicle."
        assert said(shell(*words, "--dry-run")).startswith(f"0 sessions would be recorded. 1 detail page would be made {why} ")
        done = shell(*words)
        assert done.code == 0 and f"Making 1 detail page {why} page made: " in said(done) and "Made 1 detail page again." in done.out
        assert "Record" not in done.out and page.read_bytes() == whole
        text, _, where = said(done).partition(" Saved in: ")
        assert where == str(page.parent)
        return text

    assert "Not recorded" not in made_again()
    shell("config", "skip_projects", "api")
    assert "Not recorded" not in made_again()
    with open(transcript, "a") as file:
        file.write('{"type":"mode","mode":"plan"}\n')
    for _ in range(2):  # the first notes that the session is left out
        assert made_again().endswith("Not recorded: 1 session that the setting skip_projects leaves out.")
    transcript.unlink()
    assert made_again().startswith("Claude Code no longer has session ")
    assert said(shell("process", "--no-summaries")).startswith("Nothing new: every session is recorded already (3). Saved in: ")


@pytest.mark.parametrize("gone", [False, True])
def test_the_folder_of_a_project_was_renamed_below_sessions(shell, gone):
    """Its sessions are found at once, the project can also be named by its new folder, and `doctor` does not take them for lost."""
    shell("process", "--no-summaries")
    transcript, = shell.home.projects.glob("-work-api/*.jsonl")
    if gone:
        transcript.unlink()
    folder = (shell.chronicle / "sessions/api").rename(shell.chronicle / "sessions/plot")
    assert "4 of 4 records complete and undamaged" in said(shell("doctor", "--verify"))
    assert shell("open", transcript.stem).out == f"Opened {folder}/{transcript.stem}/detail.html\n"
    done = said(shell("process", "--project", "plot", "--no-summaries"))
    assert done.endswith(f" Saved in: {folder}") and "Recorded" not in done and "api" in shell("list", "--project", "plot").out
    shell.session("/work/api", "Work in the renamed folder")
    assert "Recorded 1 session: 1 new." in shell("process", "--project", "api", "--no-summaries").out and len(list(folder.iterdir())) == 2
    folder = folder.rename(folder.with_name("flower bed"))
    assert shell("process", "--project", "flower bed", "--dry-run").code == 0
    folder.rename(folder.with_name("row"))
    assert shell("process", "--project", "row", "--no-summaries").code == 0 and shell("open", transcript.stem).code == 0


def test_the_folder_that_process_tells_of_names_the_project(shell):
    where = said(shell("process", "--project", "api", "--no-summaries")).partition("Saved in: ")[2]
    listed = shell("list", "--project", "api").out
    session, = Path(where).iterdir()
    for words, cwd in ((["--project", where], None), (["--project"], where), (["--project"], session), ([f"--project={session}"], None)):
        assert shell("list", *words, cwd=cwd or shell.root).out == listed, words
    moved = shell.chronicle.rename(shell.root / "other disk")
    shell.chronicle.symlink_to(moved)
    assert shell("list", "--project", cwd=where).out == listed


@pytest.mark.parametrize("words", [[], ["--project", "api"], ["--session", "on the api"], ["--force"], ["--dry-run"], ["--project", "api", "--dry-run"]])
def test_record_is_process_without_summaries(shell, words):
    """Before and after there is something recorded, and also where there is no Claude."""
    shell.without_claude()
    if words[:1] == ["--session"]:
        shell("record")
    before = shell("process", *words, "--no-summaries", "--dry-run").out
    assert shell("record", *words, *([] if "--dry-run" in words else ["--dry-run"])).out == before
    done = shell("record", *words)
    assert (done.code, done.err) == (0, "") and not shell.claude.calls
    if "--dry-run" not in words:
        assert "Saved in:" in done.out and shell("record", *words).out == shell("process", *words, "--no-summaries").out


def test_record_has_no_options_for_summaries(shell):
    for option in ("--all", "--failed", "--no-summaries", "--limit=2"):
        done = shell("record", option)
        assert done.code == 2 and "unrecognized arguments" in done.err, option
    assert "without using Claude" in shell("-h").out and "--session ID" in shell("record", "-h").out


def test_the_folders_are_told_of_last_and_as_they_are_then(shell):
    """Also when something is deleted or renamed while Claude writes, and when a question finds out whether Claude can be used again."""
    shell.claude.plan("slow")
    process = shell.start("process", "--limit", 1, stdout=subprocess.PIPE, text=True)
    while not shell.claude.calls:
        time.sleep(0.05)
    shell("delete", "on the api", "--yes")
    (shell.chronicle / "sessions/garden").rename(shell.chronicle / "sessions/plot")
    told = process.communicate(timeout=30)[0].partition("Saved in:\n")[2].split()
    assert [Path(folder).name for folder in told] == ["empty", "plot", "shed"]
    shell.claude.plan("signed_out")
    shell("process", "--project", "plot")
    shell.claude.plan("ok")
    done = shell("process", "--project", "shed")
    assert "Claude can be used again." in done.out and done.out.endswith(f"\nSaved in:\n  {shell.chronicle}/sessions/shed\n")


def test_only_folders_that_are_there_are_told_of(shell):
    shell("process", "--no-summaries")
    transcript, = shell.home.projects.glob("-work-api/*.jsonl")
    transcript.unlink()
    shutil.rmtree(shell.chronicle / "sessions/api")
    assert "Saved in" not in shell("process", "--project", "api", "--no-summaries").out


def test_after_an_update_only_the_pages_are_made_again(shell):
    """No session is new or changed because of that, also none that Claude Code no longer has or that is left out, and what Claude
    could not summarize is not sent to it again."""
    shell.claude.plan("too_long")
    shell("process", "--project", "api")
    summary, = shell.chronicle.glob("sessions/api/*/summary.md")
    told = summary.read_bytes()
    assert b"There is no summary yet. " in told and b"Write one with" not in told
    shell.claude.plan("ok")
    shell("process")
    paid = len(shell.claude.calls)
    next(shell.home.projects.glob("-work-garden/*.jsonl")).unlink()
    shell("config", "skip_projects", "shed")

    def update() -> None:
        for page in shell.chronicle.glob("sessions/*/*/detail.html"):
            page.write_bytes(page.read_bytes().replace(f"Chronicle {__version__}".encode(), b"Chronicle 0.0.1", 1))

    update()
    why = "again, because they are missing, damaged or from another version of Chronicle."
    failed = "Skipped 1 session that Claude could not summarize before."
    foreseen = said(shell("process", "--dry-run"))
    assert foreseen.startswith("Claude Code has 3 sessions here. 0 sessions would be recorded. 4 detail pages would be made "
                               f"{why} No summary would be written. {failed}")
    one = said(shell("process", "--project", "empty", "--no-summaries"))
    assert "Made 1 detail page again." in one and "other session" not in one
    done = said(shell("process"))
    assert done.startswith(f"Making 3 detail pages {why} page made: ") and "Made 3 detail pages again." in done and failed in done
    assert "Record" not in done and "ecorded:" not in done and len(shell.claude.calls) == paid and summary.read_bytes() == told
    assert said(shell("process", "--no-summaries")).startswith("Nothing new: every session is recorded already (3). Saved in: ")
    update()
    assert "Wrote 1 summary with 1 Claude call." in shell("process", "--failed").out


def test_damage_that_only_force_looks_for(shell):
    """In the middle of a page, of a session that is left out and of one that Claude Code no longer has."""
    shell("process", "--no-summaries")
    transcript, = shell.home.projects.glob("-work-api/*.jsonl")
    page, = shell.chronicle.glob("sessions/api/*/detail.html")
    whole, words = page.read_bytes(), ("process", "--session", transcript.stem[:8], "--no-summaries", "--force")

    def damage() -> None:
        page.write_bytes(whole.replace(b"Beans and peas.", b"Beans and pears", 1))

    damage()
    shell("config", "skip_projects", "api")
    assert said(shell(*words, "--dry-run")).startswith("0 sessions would be looked into, changed or not. 1 detail page would be made again")
    assert said(shell(*words)).startswith("Making 1 detail page again") and page.read_bytes() == whole
    transcript.unlink()
    damage()
    assert "1 session would be looked into, changed or not" in said(shell(*words, "--dry-run"))
    assert "1 session would be looked into, changed or not" in said(shell("process", "--project", "shed", "--force", "--dry-run"))
    assert "Made 1 detail page again." in shell(*words).out and page.read_bytes() == whole


def test_a_project_that_is_left_out_is_sent_to_claude_only_after_a_warning(shell):
    """Also when a recording was cut off, so that its record was not known before."""
    shell("process", "--no-summaries")
    shell("config", "skip_projects", "api")
    transcript, = shell.home.projects.glob("-work-api/*.jsonl")
    for is_there in (True, False):
        if not is_there:
            transcript.unlink()
        with contextlib.closing(sqlite3.connect(shell.chronicle / "chronicle.db")) as index, index:
            index.executescript("DELETE FROM sessions; DELETE FROM aside")
        done = shell("process", "--project", "api")
        assert done.code == 0 and f"new: api/{transcript.stem}\n" in done.out and "because you named it" not in done.out
        assert not shell.claude.calls and "Work on the api" in shell("list").out
    done = shell("process", "--project", "api")
    assert "because you named it" in said(done) and len(shell.claude.calls) == 1


def test_what_a_cut_off_recording_left_can_be_named(shell):
    """Its files are there, but the index does not know them, and Claude Code no longer has the session."""
    shell("process", "--no-summaries")
    transcript, = shell.home.projects.glob("-work-api/*.jsonl")
    transcript.unlink()
    for words in (("--session", transcript.stem[:8]), ("--project", "api"), ()):
        with contextlib.closing(sqlite3.connect(shell.chronicle / "chronicle.db")) as index, index:
            index.execute("DELETE FROM sessions WHERE id = ?", (transcript.stem,))
        done = shell("process", "--no-summaries", *words)
        assert done.code == 0 and f"new: api/{transcript.stem}\n" in done.out, words
        assert "Recorded 1 session: 1 new." in done.out and "Work on the api" in shell("list").out, words


def test_a_summary_that_failed_is_foreseen_also_if_the_files_only_have_other_times(shell):
    """As after they were copied to another computer."""
    shell.claude.plan("refusal", "ok")
    shell("process", "--project", "api")
    transcript, = shell.home.projects.glob("-work-api/*.jsonl")
    os.utime(transcript, (time.time() - 7200,) * 2)
    words = ("process", "--project", "api", "--failed")
    assert "1 session would be recorded: " in (foreseen := said(shell(*words, "--dry-run"))) and "Then up to 1 summary would be " in foreseen
    assert "Wrote 1 summary with 1 Claude call." in shell(*words).out


def test_no_summary_is_foreseen_of_a_session_whose_deletion_was_cut_short(shell, monkeypatch):
    shell("process", "--no-summaries")
    transcript, = shell.home.projects.glob("-work-api/*.jsonl")
    monkeypatch.setenv("CHRONICLE_HOME", str(shell.chronicle))
    deletions.mark(transcript.stem)
    assert said(shell("process", "--project", "api", "--dry-run")).endswith("0 sessions would be recorded. No summary would be written.")
    assert "No summary to write." in shell("process", "--project", "api").out and not shell.claude.calls


def test_claude_codes_folder_out_of_reach_is_not_a_deleted_session(shell):
    shell("process", "--no-summaries")
    away = shell.home.projects.rename(shell.home.projects.with_name("away"))
    done = said(shell("process", "--session", "on the api", "--no-summaries"))
    assert done.startswith(f"Claude Code has no sessions in {shell.home.projects}. Saved in: {shell.chronicle}/sessions/api/")
    away.rename(shell.home.projects)


def test_the_others_are_not_told_of_where_the_service_records_them(shell, monkeypatch):
    monkeypatch.setenv("CHRONICLE_HOME", str(shell.chronicle))
    shell("process", "--project", "shed", "--no-summaries")
    daemon = locks.DaemonLock.acquire()  # one that has not come to the other sessions yet
    try:
        daemon.tell(locks.WORKING)
        assert said(shell("process", "--project", "api", "--no-summaries")).endswith(f"Recorded 1 session: 1 new. Saved in: {shell.chronicle}/sessions/api")
    finally:
        daemon.release()
    assert said(shell("process", "--project", "api", "--no-summaries")).endswith(f"records them too. Saved in: {shell.chronicle}/sessions/api")


def test_a_session_that_claude_code_moved_is_asked_for_by_its_first_project(shell):
    shell("process", "--no-summaries")
    transcript, = shell.home.projects.glob("-work-api/*.jsonl")
    with open(transcript.rename(shell.home.projects / "-work-shed" / transcript.name), "a") as file:
        file.write('{"type":"mode","mode":"plan"}\n')
    shed, api = (said(shell("process", "--project", name, "--dry-run")) for name in ("shed", "api"))
    assert shed.startswith("Claude Code has 1 session of shed. 0 sessions would be recorded. ")
    assert api.startswith(f"Claude Code has 1 session of api. 1 session would be recorded: {transcript.stem[:8]} ")
    done = shell("process", "--project", "shed")
    assert "Nothing new: " in done.out and "1 other session is new or changed." in said(done) and "/api" not in done.out
    assert f"updated: api/{transcript.stem}\n" in shell("process", "--project", "api").out


def test_a_session_that_cannot_be_recorded(shell):
    broken = shell.session("/work/broken")
    broken.main.path.chmod(0)
    done = shell("process")
    broken.main.path.chmod(0o600)
    assert done.code == 1 and re.search(rf"^(failed|incomplete): work-broken/{broken.id}: .+", done.out, re.M)  # nothing tells where it ran
    assert "Wrote 3 summaries" in done.out


def test_sessions_that_may_not_be_read_are_not_no_sessions(shell):
    shell.home.projects.chmod(0)
    done = shell("process")
    shell.home.projects.chmod(0o700)
    assert done.code == 1 and "the sessions of Claude Code cannot be read: this user may not open" in done.err


def test_nothing_at_all(tmp_path):
    done = Shell(tmp_path)("process")
    assert done.code == 0 and "Claude Code has no sessions in" in done.out and "summar" not in done.out


def test_waits_for_another_process_and_says_so(shell):
    shell.chronicle.mkdir()
    with open(shell.chronicle / "chronicle.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        process = shell.start("process", "--no-summaries", stdout=subprocess.PIPE)
        lines = [process.stdout.readline() for _ in range(2)]
        assert lines[1].startswith(b"Another Chronicle process, perhaps the background service, is recording.")
    assert process.stdout.read().partition(b"Recorded ")[2].startswith(b"4 sessions: 4 new.\nSaved in:\n") and process.wait(10) == 0


def test_after_everything_was_deleted_nothing_is_said_to_be_done(tmp_path):
    shell = Shell(tmp_path)
    for number in range(2):
        shell.session("/work/garden", f"Dig bed {number}")
    shell("process", "--no-summaries")
    shell("delete", "bed 0", "--yes")
    assert said(shell("process", "--no-summaries")) == f"Nothing new: every session is recorded already (1). Saved in: {shell.chronicle}/sessions"
    shell("delete", "bed 1", "--yes")
    for words in (["process"], ["process", "--no-summaries"], ["process", "--failed"], ["list"]):
        done = shell(*words)
        assert done.code == 0 and said(done) == (
            "Nothing is recorded, and nothing waits to be. Claude Code has 2 sessions here; 2 were deleted from Chronicle, and "
            "`chronicle restore` lists them."), words


def test_sessions_without_content_have_no_summary(tmp_path):
    shell = Shell(tmp_path)
    empty = shell.home.session()
    empty.bookkeeping()
    shell.settle(empty)
    shell("process", "--no-summaries")
    assert shell("process").out.endswith(
        f"\nNo summary to write.\nSkipped 1 session in which nothing was asked or done.\nSaved in:\n  {shell.chronicle}/sessions\n")
