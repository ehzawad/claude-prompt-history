"""Every command as a user types it, in its own process: what it prints, where, and how it ends."""
import errno
import json
import os
import re
import time
import webbrowser
from pathlib import Path

import pytest

from chronicle import __version__, cli, commands
from chronicle.cli import _OLD_NAMES, COMMANDS
from tests.support.computer import wait_for
from tests.support.sessions import branched, call, everything, image
from tests.support.shell import Shell, from_source

MENU = "请把茶馆的菜单翻译成英文，并检查价格是否正确"


@pytest.fixture
def shell(tmp_path):
    shell = Shell(tmp_path)
    yield shell
    shell.shut_down()


@pytest.fixture
def garden(shell):
    """Four recorded sessions: `list` shows an empty one, uploader, tea house and seeds, in this order."""
    shell.seeds = shell.session("/work/garden", hours=40)
    shell.menu = shell.session("/work/tea-house", MENU, "好的。", hours=30)
    shell.uploader = shell.session("/work/api", "Fix the retry loop in the uploader", "Three attempts now.", hours=20)
    shell.empty = shell.home.session(project="-work-empty")
    shell.empty.main.linked("user", message={"role": "user", "content": "<command-name>/exit</command-name>"})
    shell.empty.title("Plant the garden")
    shell.settle(shell.empty, "/work/empty", 10)
    assert shell("process", "--no-summaries").code == 0
    assert shell("list").code == 0
    return shell


def old_session(shell, project="work-shed", day=1, letter="0a", title="Uploader retries", text="Three attempts, then a pause."):
    """A file as Chronicle 0.12 left it."""
    file = shell.chronicle / "projects" / project / "sessions" / f"2026-01-0{day}_1000_{letter * 4}.md"
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(f"# {title}\n\n**Session**: {letter * 4}\n\n{text}\n")
    return file


# --- The command line itself ---

def test_version_is_one_exact_line(shell):
    for word in ("--version", "-V"):
        done = shell(word)
        assert (done.code, done.out, done.err) == (0, f"chronicle {__version__}\n", "")


def test_help_shows_every_command_in_80_columns(shell):
    texts = [shell(*words) for words in ((), ("-h",), ("--help",), ("help",))]
    assert {(done.code, done.err) for done in texts} == {(0, "")}
    assert len({done.out for done in texts}) == 1
    for name, command in COMMANDS.items():
        assert (f"\n  {name} " in texts[0].out) == bool(command.group), name
    assert max(map(len, texts[0].lines)) <= 80 and "words of its title in quotes" in texts[0].out


@pytest.mark.parametrize("name", COMMANDS)
def test_h_only_prints_help(shell, name):
    done = shell(name, "-h")
    assert done.code == 0 and done.out.startswith(f"usage: chronicle {name} ") and done.err == ""
    assert max(map(len, done.lines)) <= 80
    assert shell(name, "--help").out == shell("help", name).out == done.out
    assert not shell.chronicle.exists()


@pytest.mark.parametrize("words, says", [
    (["lst"], "there is no command 'lst'. Did you mean `chronicle list`?"),
    (["xyzzy"], "there is no command 'xyzzy'. `chronicle -h` lists them all."),
    (["help", "lst"], "Did you mean `chronicle list`?"),
    (["--verbose"], "there is no command '--verbose'"),
    (["show"], "the following arguments are required: ID\nSee `chronicle show -h`."),
    (["list", "--foo"], "unrecognized arguments: --foo\nSee `chronicle list -h`."),
    (["show", "gate", "worktree"], "unrecognized arguments: worktree. A title or name of several words needs quotes\nSee `chronicle show -h`."),
    (["process", "--session", "gate", "worktree"], "A title or name of several words needs quotes"),
    (["story", "my", "shop"], "A title or name of several words needs quotes"),
    (["prompts", "--session", "gate", "worktree"], "--session goes without a project, and a title of several words needs quotes"),
    (["config", "effort", "low", "high"], "unrecognized arguments: high\nSee `chronicle config -h`."),
    (["process", "--limit", "0"], "'0' is not a whole number of 1 or more"),
    (["process", "--limit", "many"], "'many' is not a whole number of 1 or more"),
    (["service", "up"], "invalid choice: 'up' (choose from 'on', 'off', 'status')"),
    (["show", "3"], "number 3 is not in the last list. `chronicle list` numbers the sessions"),
    (["show", "beans"], "nothing is recorded yet"),
    (["story", "garden"], "nothing is recorded yet"),
    (["delete"], "name the sessions to delete"),
    (["delete", "--prune"], "name the sessions to delete"),
    (["delete", "--empty"], "name the sessions to delete"),
    (["delete", "abcd", "--prune", "--empty"], "name the sessions to delete"),
    (["search", ""], "there is nothing to look for"),
    (["list", "--project", ""], "no project has an empty name"),
    (["list", "--limit", "10", "--all"], "argument --all: not allowed with argument --limit"),
    (["process", "--limit", "10", "--all"], "argument --all: not allowed with argument --limit"),
    (["search", "--no-verify"], "there is no option --no-verify. To look for it, type `chronicle search -- --no-verify`"),
    (["config", "colour"], "unknown setting 'colour'; known: summaries, "),
    (["config", "effort", "huge"], "effort cannot be 'huge'"),
    (["config", "daily_cap", "-1"], "daily_cap"),
    (["config", "summaries", "maybe"], "summaries is on or off, not 'maybe'"),
])
def test_what_makes_no_sense_ends_with_2_and_an_error_that_helps(shell, words, says):
    done = shell(*words)
    assert (done.code, done.out) == (2, "")
    assert done.err.startswith("chronicle: ") and says in done.err and "Traceback" not in done.err


# --- Looking ---

def test_first_run_says_what_to_do(shell):
    assert "Claude Code has no sessions in" in shell("list").out
    shell.session("/work/garden")
    for words in (["list"], ["search", "beans"], ["insight"]):
        done = shell(*words)
        assert done.code == 0 and "Nothing is recorded yet. Claude Code has 1 session here:" in done.out, words
        assert "chronicle process --no-summaries" in done.out
    assert not shell.claude.calls


def test_list_numbers_the_newest_first(garden):
    done = garden("list")
    header, *rows = done.lines[:5]
    assert header.split() == ["No.", "Last", "active", "Project", "Summary", "Title"]
    assert [row.split()[0] for row in rows] == ["1", "2", "3", "4"]
    assert ["empty" in rows[0], "api" in rows[1], "tea-house" in rows[2], "garden" in rows[3]] == [True] * 4
    assert " -  " in rows[0] and " no  " in rows[1]
    assert MENU[:20] in rows[2]


def test_list_says_when_there_are_more(garden):
    done = garden("list", "--limit", 2)
    assert "2 of 4 sessions. `chronicle list --all` shows all of them." in done.out
    assert "of 4" not in garden("list", "--all").out


def test_list_names_the_command_that_writes_missing_summaries(garden):
    hint = "summarizes the newest 10 without one, a Claude call each."
    assert garden("list").out.endswith(f"\n\n`chronicle process` {hint}\n")
    assert f"`chronicle process --project=-work-api` {hint}" in " ".join(garden("list", "--project", "api").out.split())
    assert hint not in garden("list", "--limit", 1).out  # of these every one is as it can be
    garden("config", "skip_projects", "api")
    assert "process" not in garden("list", "--project", "api").out and hint in garden("list").out
    garden("config", "summaries", "on")
    assert hint not in garden("list").out
    garden("config", "summaries", "off")
    garden("config", "skip_projects", "")
    garden("process")
    assert " no " not in garden("list").out and hint not in garden("list").out


def test_projects_are_named_by_folder_name_or_part(garden):
    everyone = {word: garden("list", f"--project={word}").out for word in ("garden", "-work-garden", "/work/garden", "/work/garden/beds", "gard")}
    assert len(set(everyone.values())) == 1 and "Which seeds" in everyone["garden"] and "uploader" not in everyone["garden"]
    assert garden("list", "--project", "-work-garden").out == everyone["garden"]
    missing = garden("list", "--project", "cellar")
    assert missing.code == 2 and "no project fits 'cellar'. Recorded projects: " in missing.err and "tea-house" in missing.err
    several = garden("list", "--project", "work")
    assert several.code == 2 and "'work' fits 4 projects." in several.err and "\n  -work-tea-house  /work/tea-house" in several.err


def test_a_project_is_left_out_as_the_shell_would_name_it(shell):
    (shell.root / "work/beds").mkdir(parents=True)
    work = shell.root / "work"
    for typed, meant in ((".", work), ("./beds, ../work/", f"{work}/beds, {work}"), ("..", shell.root), ("beds", "beds")):
        assert shell("config", "skip_projects", typed, cwd=work).out.startswith(f"skip_projects = {meant}\n")


def test_project_of_the_current_folder(shell):
    folder = shell.root / "bed"
    (folder / "deep").mkdir(parents=True)
    shell.session(str(folder))
    shell.session("/work/api", "Fix the uploader")
    shell("process", "--no-summaries")
    for place in (folder, folder / "deep"):
        done = shell("list", "--project", cwd=place)
        assert "Which seeds" in done.out and "uploader" not in done.out
    outside = shell("list", "--project")
    assert outside.code == 2 and "is recorded. Recorded projects: " in outside.err


def test_show_prints_facts_and_later_the_summary(garden):
    before = garden("show", 2)
    assert before.code == 0 and "Fix the retry loop in the uploader" in before.out
    assert f"There is no summary yet. Write one with `chronicle process --session {garden.uploader.id[:8]}`." in " ".join(before.out.split())
    assert re.search(r"^Folder +/work/api$", before.out, re.M) and garden.uploader.id in before.out
    way_in = re.search(r"in the detail page, which `chronicle (open \S+)` opens", " ".join(before.out.split()))[1]
    assert f"/{garden.uploader.id}/detail.html" in garden(*way_in.split()).out
    garden("process")
    after = garden("show", garden.uploader.id[:8])
    assert "An invented sentence." in after.out and "WHAT HAPPENED" in after.out
    for mark in ("| Facts", "**", "](", "\\"):
        assert mark not in after.out
    assert max(len(line) for line in after.lines if "/" not in line) <= 80


def test_a_session_is_named_by_number_id_or_title(garden):
    texts = {garden("show", name).out for name in (2, garden.uploader.id, garden.uploader.id[:4], "uploader retry", "UPLOADER")}
    assert len(texts) == 1
    assert "number 9 is not in the last list" in garden("show", 9).err
    several = garden("show", "the")
    assert several.code == 2 and "Name one by its id:" in several.err and garden.uploader.id[:8] in several.err
    unknown = garden("show", "abcdef")
    assert unknown.code == 2 and "no recorded session fits 'abcdef'. `chronicle list` shows them" in unknown.err


def test_numbers_stay_until_the_next_list(garden):
    newest = garden.session("/work/new", "Paint the shed", hours=1)
    garden("process", "--no-summaries")
    garden("search", "beans")
    garden("show", 3)
    assert garden.uploader.id in garden("show", 2).out
    garden("list")
    assert newest.id in garden("show", 1).out


def test_compare_two_sessions(shell):
    shell.session("/work/garden", "Dig the bed", hours=50)
    shell.settle(everything(shell.home), "/work/garden", 40)
    shell("process")
    shell("list")
    done = shell("show", 1, "--diff")
    assert done.code == 0 and "Dig the bed" in done.lines[1] and max(map(len, done.lines)) <= 80
    assert re.search(r"^\* Tool calls +- +29$", done.out, re.M) and re.search(r"^  Models +claude-test-1 +claude-test-1$", done.out, re.M)
    assert "THE FIRST SESSION" in done.out and "THE SECOND SESSION" in done.out
    assert re.search(r"^\* Tool calls +29 +-$", shell("show", 1, "--diff", 2).out, re.M)
    alone = shell("show", 2, "--diff")
    assert alone.code == 2 and "there is no earlier session in this project" in alone.err


def test_open_starts_the_browser(garden):
    done = garden("open", 2)
    page = garden.chronicle / f"sessions/-work-api/{garden.uploader.id}/detail.html"
    assert (done.code, done.out) == (0, f"Opened {page}\n")
    page.unlink()
    done = garden("open", 2)
    assert done.code == 1 and f"{page} is missing. `chronicle process --no-summaries` makes it again." in done.err
    assert garden("process", "--no-summaries").code == 0 and page.exists()


def test_without_a_browser_the_page_is_named(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(webbrowser, "open", lambda address: False)
    assert commands._browse(tmp_path / "detail.html") == 1
    assert f"no browser could be started. The page is {tmp_path / 'detail.html'}" in capsys.readouterr().err


def test_search(shell):
    shell.settle(everything(shell.home))
    shell.session("/work/api", "Fix the uploader", "Beans are not involved.")
    shell("process", "--no-summaries")
    found = shell("search", "beans")
    assert found.code == 0 and "\n2 sessions. `chronicle open ID` opens one" in found.out
    assert re.search(r"^  reply +Beans are not involved\.$", found.out, re.M)
    assert "1 session." in shell("search", "beans", "--project", "api").out
    nothing = shell("search", "zeppelin")
    assert nothing.code == 0 and "Nothing found for zeppelin.\n`--full` also looks" in nothing.out
    quoted = shell("search", "involved beans")
    assert 'Nothing found for "involved beans".' in quoted.out and "Without the quotes" in quoted.out
    assert "1 session." in shell("search", "involved", "beans").out


def test_search_full_finds_what_tools_printed(shell):
    session = shell.home.session()
    look = call("Bash", command="ls", description="Look")
    session.main.reply(look)
    session.main.result(look, "marrows.txt\nleeks.txt")
    shell.settle(session)
    shell("process", "--no-summaries")
    assert "Nothing found" in shell("search", "marrows").out
    for words in (["MARROWS", "leeks"], ["marrows.txt leeks"]):
        done = shell("search", "--full", *words)
        assert re.search(r"^  output +marrows\.txt leeks\.txt$", done.out, re.M) and "1 session." in done.out
    assert "Nothing found" in shell("search", "--full", "zeppelin").out


# --- Prompts ---

def test_prompts_prints_all_that_was_typed_as_it_was_typed(shell):
    session = shell.home.session()
    main = session.main
    main.prompt("Plant these:\n\n    beans  = 3\n    leeks\t= 4\n")
    task, = main.reply(call("Agent", prompt="Count the beds", description="Count", subagent_type="general-purpose"))
    main.midturn("and water them")
    child = session.agent(task)
    child.reply("Three.")
    main.notification(child.agent_id, result="Three.", tool_use_id=task.id)
    main.command("/model", "opus")
    main.prompt([image()])
    main.reply("Done.")
    shell.settle(session, hours=2)
    shell("process", "--no-summaries")
    done = shell("prompts", "garden")
    heading, *lines = done.out.splitlines()
    assert done.code == 0 and heading.startswith(f"{session.id[:8]}  ") and "garden: " in heading
    assert [line[16:] for line in lines[:-2]] == [
        "Plant these:", "", "    beans  = 3", "    leeks   = 4", "and water them", "/model opus", "[1 image]"]
    assert [bool(line[:16].strip()) for line in lines[:-2]] == [True, False, False, False, True, True, True]
    assert lines[-2:] == ["", "4 prompts in 1 session."]
    assert not shell.claude.calls


def test_prompts_of_a_project_a_session_or_all_of_them_with_the_oldest_first(garden):
    later = garden.session("/work/garden", "Water the seeds", hours=5)
    garden("process", "--no-summaries")
    garden("list")
    told = garden("prompts", "garden").out
    assert told.index(garden.seeds.id[:8]) < told.index(later.id[:8]) and "uploader" not in told and "2 prompts in 2 sessions." in told
    assert garden("prompts", "-work-garden").out == told
    one = garden("prompts", "--session", 1).out
    assert "Water the seeds" in one and garden.seeds.id[:8] not in one and "1 prompt in 1 session." in one
    everything_asked = garden("prompts", "--all").out
    assert all(words in everything_asked for words in (MENU, "Fix the retry loop", "Water the seeds", "/exit"))
    assert "5 prompts in 5 sessions." in everything_asked
    for words, says in ((["garden", "--all"], "not allowed with argument"), (["--session", 1, "--all"], "not allowed with argument"),
                        (["cellar"], "no project fits 'cellar'"), (["--session", "zeppelin"], "no recorded session fits"),
                        (["tea", "house"], "A title or name of several words needs quotes")):
        done = garden("prompts", *words)
        assert (done.code, done.out) == (2, "") and says in done.err, words


def test_prompts_of_the_current_folder(shell):
    folder = shell.root / "bed"
    folder.mkdir()
    assert "nothing is recorded yet" in shell("prompts", cwd=folder).err and "Nothing is recorded yet" in shell("prompts", "--all").out
    shell.session(str(folder), "Dig here")
    shell.session("/work/api", "Dig there")
    shell("process", "--no-summaries")
    done = shell("prompts", cwd=folder)
    assert "Dig here" in done.out and "Dig there" not in done.out


def test_prompts_copied_by_a_branch_are_printed_once(shell):
    first = shell.home.session()
    first.main.prompt("Plant beans")
    first.main.reply("Planted.")
    branch = branched(first)
    branch.main.prompt("Plant leeks instead")
    branch.main.reply("Planted.")
    for session, hours in ((first, 3), (branch, 2)):
        shell.settle(session, hours=hours)
    shell("process", "--no-summaries")
    done = shell("prompts", "--all")
    assert done.out.count("Plant beans") == done.out.count("Plant leeks instead") == 2  # each also as the title of its session
    assert "2 prompts in 2 sessions." in done.out
    assert "2 prompts in 1 session." in shell("prompts", "--session", branch.id).out


def test_prompts_are_printed_once_after_their_rows_were_rewritten(shell):
    session = shell.session("/work/garden", "Plant beans", hours=3)
    shell("process", "--no-summaries")
    before = shell("prompts", "garden").out
    path = session.main.path
    path.write_text(path.read_text().replace('"gitBranch":"main"', '"gitBranch":"beds"'))
    shell.settle(session, hours=2)
    assert "1 changed" in shell("process", "--no-summaries").out
    after = shell("prompts", "garden").out
    assert "1 prompt in 1 session." in before and after.splitlines()[1:] == before.splitlines()[1:]


def test_prompts_that_a_page_does_not_show_yet_are_printed(shell):
    session = shell.session("/work/garden", "Plant beans", hours=3)
    shell("process", "--no-summaries")
    page = shell.chronicle / f"sessions/-work-garden/{session.id}/detail.html"
    before = page.read_bytes()
    session.main.prompt("Plant leeks")
    session.main.reply("Planted.")
    shell.settle(session, hours=2)
    shell("process", "--no-summaries")
    page.write_bytes(before)  # as when the computer was turned off between the record and the page
    assert "2 prompts in 1 session." in shell("prompts", "garden").out
    page.with_name("record.jsonl.gz").unlink()
    assert "1 prompt in 1 session." in shell("prompts", "garden").out


def test_a_prompt_without_a_time_stays_in_its_place(shell):
    session = shell.home.session()
    for words in ("Plant beans", "Plant leeks", "Plant onions"):
        session.main.prompt(words)
        session.main.reply("Planted.")
    shell.settle(session, hours=2)
    path = session.main.path
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    for row in rows:
        if "Plant leeks" in json.dumps(row.get("message", "")):
            row.pop("timestamp")
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    shell.settle(session, hours=2)
    shell("process", "--no-summaries")
    assert re.findall(r"^  (\w+) .*Plant (\w+)$", shell("prompts", "garden").out, re.M)[1] == ("unknown", "leeks")


def test_prompts_are_read_from_the_record_where_the_page_is_damaged(garden):
    whole = garden("prompts", "--all")
    directory = garden.chronicle / f"sessions/-work-api/{garden.uploader.id}"
    page = (directory / "detail.html").read_bytes()
    for harm in (page[:len(page) // 2], page.replace(b"H4sI", b"H4sJ"), b""):
        (directory / "detail.html").write_bytes(harm)
        assert garden("prompts", "--all").out == whole.out
    (directory / "detail.html").unlink()
    assert garden("prompts", "--all").out == whole.out
    (directory / "record.jsonl.gz").write_bytes(b"no record")
    done = garden("prompts", "--all")
    assert done.code == 1 and f"the prompts of session {garden.uploader.id[:8]} cannot be read: " in done.err
    assert "3 prompts in 3 sessions." in done.out and MENU in done.out


def test_prompts_says_what_only_0_12_knows(garden):
    old_session(garden)
    assert "4 prompts in 4 sessions. 1 session more is known from Chronicle 0.12 only: `chronicle show ID`" in " ".join(garden("prompts", "--all").out.split())
    assert "No prompt was found. 1 session more is known" in " ".join(garden("prompts", "shed").out.split())
    done = garden("prompts", "--session", "0a0a")
    assert (done.code, done.out) == (1, "") and "`chronicle show 0a0a0a0a` prints all that it wrote" in " ".join(done.err.split())


# --- Story and insight ---

def test_story_and_insight(garden):
    garden("process")
    label = garden.uploader.id[:8]
    garden.claude.answer = {"overview": "An uploader.", "chapters": [{"title": "Retries", "paragraphs": [{"text": "It tried.", "sessions": [label]}]}],
                            "turning_points": [], "still_open": []}
    done = garden("story", "api")
    file = garden.chronicle / "stories/-work-api/story.md"
    assert done.code == 0 and done.out.endswith(f"Wrote {file}\n") and "An uploader." in file.read_text()
    assert "for the story of -work-api: one call" in done.out
    assert garden("story").code == 2


@pytest.mark.parametrize("mode, code, says", [
    ("signed_out", 3, "Sign in with `claude auth login`"), ("limit", 3, "Try again after"), ("offline", 1, "Unable to connect"),
    ("crash", 1, "internal trouble"), ("quiet_refusal", 1, ": Claude refused without saying why."),
    ("terminated", 130, ": claude was stopped.")])
@pytest.mark.parametrize("words", [("story", "api"), ("insight",)])
def test_story_and_insight_without_an_answer(garden, words, mode, code, says):
    garden("process")
    garden.claude.plan(mode)
    done = garden(*words)
    assert done.code == code and says in " ".join(done.out.split()) and done.err == ""
    assert Path(done.lines[-2].removeprefix("What there is without that: ")).stat().st_size > 400


@pytest.mark.parametrize("words", [("story", "api"), ("insight",)])
def test_a_stored_answer_is_used_without_announcing_a_call(garden, words):
    garden("process")
    label = garden.uploader.id[:8]
    garden.claude.answer = {"overview": "An uploader.", "chapters": [{"title": "Retries", "paragraphs": [{"text": "It tried.", "sessions": [label]}]}],
                            "turning_points": [], "still_open": []} if words[0] == "story" else {
        "observations": [{"title": "Little", "text": "You wrote little.", "figures": ["f1"]}]}
    first, calls = garden(*words), len(garden.claude.calls)
    assert "Asking Claude (sonnet, effort medium) for" in " ".join(first.out.split())
    again = garden(*words)
    assert "Asking Claude" not in again.out and "Wrote " in again.out and len(garden.claude.calls) == calls


def test_story_without_summaries_does_not_claim_to_ask_claude(garden):
    done = garden("story", "api")
    assert done.code == 0 and "Asking" not in done.out and not garden.claude.calls
    assert "1 of 1 session has no summary: `chronicle process --project=-work-api --all`" in " ".join(done.out.split())


# --- Delete and restore ---

def test_delete_shows_what_goes_and_asks(garden):
    directory = garden.chronicle / f"sessions/-work-api/{garden.uploader.id}"
    for typed in ("no\n", "\n", "y\n"):
        done = garden("delete", 2, input=typed)
        assert done.code == 0 and "Nothing was deleted." in done.out and directory.exists()
    nobody = garden("delete", 2)
    assert nobody.code == 2 and "`--yes` deletes without asking" in nobody.out and directory.exists()
    done = garden("delete", 2, input="yes\n")
    said = " ".join(done.out.split())
    assert done.code == 0 and "This deletes what Chronicle keeps of 1 session:" in said
    assert garden.uploader.id[:8] in said and "api: Fix the retry loop" in said and "Deleted 1 session." in said
    assert "Claude Code's own transcripts stay as they are." in said
    assert not directory.exists() and garden.uploader.main.path.exists()
    garden("process", "--no-summaries")
    assert "uploader" not in garden("list").out


def test_restore(garden):
    assert garden("restore").out == "No session was deleted.\n"
    garden("delete", 2, 4, "--yes")
    garden.seeds.main.path.unlink()
    listed = garden("restore").out
    assert re.search(rf"^  {garden.uploader.id[:8]}  .{{12}}  api$", listed, re.M)
    assert f"  {garden.seeds.id[:8]}  cannot come back: Claude Code no longer has its transcript" in listed
    done = garden("restore", 2)
    assert done.code == 0 and f"Recorded again: {garden.uploader.id[:8]}  api: Fix the retry loop" in done.out
    assert "uploader" in garden("list").out
    for name, says in ((garden.seeds.id[:8], "cannot come back"), ("abcdef", "no removed sessions have an id that starts with 'abcdef'")):
        failed = garden("restore", name)
        assert failed.code == 2 and says in failed.err


def test_delete_warns_of_what_cannot_come_back_and_what_still_tells(garden):
    garden.claude.plan("crash")
    garden("story", "api")
    old = old_session(garden, "work-api", letter=garden.uploader.id[:2], title="An older summary")
    old = old.rename(old.with_name(f"2026-01-01_1000_{garden.uploader.id[:8]}.md"))
    garden.uploader.main.path.unlink()
    said = " ".join(garden("delete", 2, "--yes").out.split())
    assert f"No transcript is left of {garden.uploader.id[:8]}: deleting it cannot be undone." in said
    assert "stories/-work-api/story.md Delete this file. " in said  # no session is left to write it again from
    assert f"{old} Chronicle 0.12 wrote this file" in said and old.exists()


def test_delete_all_empty_sessions(garden):
    done = garden("delete", "--prune", "--empty", input="yes\n")
    assert done.code == 0 and garden.empty.id[:8] in done.out and "Deleted 1 session." in done.out
    assert "No recorded session is empty." in garden("delete", "--prune", "--empty").out


# --- Settings and the service ---

def test_config(shell):
    done = shell("config")
    assert done.code == 0 and re.search(r"^summaries +off +write summaries automatically", done.out, re.M)
    assert max(len(line) for line in done.lines if "/" not in line) <= 80
    assert shell("config", "effort", "high").out == "effort = high\n"
    assert shell("config", "effort").out == "high\n"
    assert shell("config", "skip_projects", "-work-a, tmp").out == "skip_projects = -work-a, tmp\n"
    assert shell("config", "skip_projects", "").out == "skip_projects = (none)\n"
    on = shell("config", "summaries", "on")
    assert "at most 40 Claude calls a day" in " ".join(on.out.split()) and "`chronicle service on` turns it on" in on.out
    assert json.loads((shell.chronicle / "config.json").read_text()) == {"effort": "high", "skip_projects": [], "summaries": True}
    shell("config", "daily_cap", "1")
    assert "at most 1 Claude call a day" in " ".join(shell("config", "summaries", "on").out.split())
    assert "Automatic summaries are on: 0 of at most 1 Claude call made today." in shell("service").out


def test_session_titles_change_the_hooks_of_claude_code(shell):
    file = shell.home.root / "settings.json"
    assert "Claude Code sessions that start from now on get" in shell("config", "session_titles", "on").out
    assert "session-titles" in file.read_text()
    assert "no longer get" in shell("config", "session_titles", "off").out
    assert "session-titles" not in file.read_text()
    file.write_text("{oops")
    failed = shell("config", "session_titles", "on")
    assert failed.code == 3 and "the setting is saved, but Claude Code's own settings could not be changed: " in failed.err
    assert file.read_text() == "{oops"


@pytest.mark.parametrize("number, says", [(errno.ENOSPC, "No space left on device"), (errno.EDQUOT, os.strerror(errno.EDQUOT))])
def test_a_full_disk_is_named_and_not_the_file_that_could_not_be_written(tmp_path, monkeypatch, capsys, number, says):
    monkeypatch.setenv("CHRONICLE_HOME", str(tmp_path / "new"))

    def full(path, *_):
        raise OSError(number, os.strerror(number), str(path.with_name(f".{path.name}.1234.tmp")))

    monkeypatch.setattr("chronicle.paths.write_atomic", full)
    assert cli.main(["config", "effort", "low"]) == 1
    assert capsys.readouterr().err == (f"chronicle: the disk is full, so nothing can be stored in {tmp_path / 'new'} ({says}). "
                                       "Make room, then try again.\n")
    monkeypatch.setattr("chronicle.paths.make_dir", lambda path: full(path / "x"))
    assert cli.main(["process", "--no-summaries"]) == 1
    told = capsys.readouterr().err
    assert "the disk is full, so nothing can be stored in " in told and "Make room" in told and "Errno" not in told and ".tmp" not in told


def test_unusable_settings(garden):
    file = garden.chronicle / "config.json"
    file.write_text("{oops")
    for words in (["process"], ["config"], ["config", "effort", "low"], ["story", "api"], ["service"]):
        done = garden(*words)
        assert done.code == 3 and done.err.count(str(file)) == 1 and "Repair the file or delete it." in done.err, words
    assert garden("list").code == garden("show", 2).code == garden("search", "beans").code == 0
    file.write_text('{"effort": "huge"}')
    done = garden("process")
    assert done.code == 3 and "effort cannot be 'huge'" in done.err and f"The wrong value is in {file}." in done.err
    assert garden("config", "effort", "low").code == 0 and garden("process", "--no-summaries").code == 0


@from_source
def test_the_service_records_a_first_session_soon_although_it_goes_on(shell):
    """Only what is recorded already waits until the session is quiet."""
    shell("service", "on")
    shell.session("/work/garden", hours=0)
    said = " ".join(shell("list").out.split())
    assert "Claude Code has 1 session here. The background service records them within a minute, or `chronicle process --no-summaries`" in said
    shell("service", "off")
    shell("service", "on")  # which looks at once, not only after some seconds
    end = time.monotonic() + 60
    while "Which seeds" not in shell("list").out:
        assert time.monotonic() < end
        time.sleep(0.2)


@from_source
def test_service(shell):
    assert shell("service", "off").out == "The background service was not on.\n"
    assert "The background service is off. `chronicle service on` turns it on." in shell("service").out
    on = shell("service", "on")
    assert on.code == 0 and re.match(r"The background service is on \(process \d+\)\.", on.out)
    now = shell("service", "status")
    assert now.code == 0 and "The background service is on (process " in now.out and "daemon.log" in now.out
    second = shell("daemon")
    assert second.code == 0 and "Another daemon runs already." in second.out + second.err
    assert shell("service", "off").out.startswith("The background service is off.")


@from_source
def test_a_claude_that_moved_is_found_by_the_service_once_it_is_turned_on_again(shell):
    """Another version of Node, which has a folder of its own."""
    shell.session("/work/garden")
    shell("config", "summaries", "on")
    elsewhere = shell.root / "node-24/bin"
    elsewhere.mkdir(parents=True)
    shell.claude.command.rename(elsewhere / "claude")
    shell("service", "on")
    wait_for(lambda: "the claude command was not found" in " ".join(shell("service").out.split()))
    assert "`chronicle service on` tells the background service a new PATH." in " ".join(shell("service").out.split())
    shell.env["PATH"] = f"{elsewhere}:{shell.env['PATH']}"
    advice = "The background service does not find `claude`, because it looks where the PATH led when the service was turned on. `chronicle service on`"
    assert advice in " ".join(shell("service").out.split()) and advice in " ".join(shell("doctor").out.split())
    renewed = " ".join(shell("service", "on").out.split())
    assert advice not in renewed and "wait until" not in renewed
    wait_for(lambda: shell.claude.calls)
    assert "No problem found." in shell("doctor").out


def test_service_that_cannot_be_turned_on(shell):
    (shell.manager / "no-manager").touch()
    done = shell("service", "on")
    assert done.code == 1 and "`chronicle process --no-summaries` records sessions without the service" in done.err
    (shell.manager / "no-manager").unlink()
    (shell.manager / "reject").touch()
    assert shell("service", "on").code == 1
    broken = shell("service")
    assert broken.code == 1 and "`chronicle service on`" in " ".join(broken.out.split())


@from_source
def test_update_and_uninstall_from_source(garden):
    done = garden("update")
    assert done.code == 2 and "This Chronicle runs from its source code." in done.err
    assert garden("uninstall").code == 0 and (garden.chronicle / "sessions").exists()
    old = old_session(garden)
    kept = garden("uninstall", "--purge", input="yes\nno\n")
    assert kept.code == 0 and "Everything Chronicle recorded:" in kept.out and "Written by Chronicle 0.12" in kept.out
    assert not (garden.chronicle / "sessions").exists() and old.exists()


# --- What 0.12 left ---

def test_sessions_of_0_12_can_be_read_and_nothing_else(garden):
    first, second = old_session(garden), old_session(garden, day=2, letter="0b", title="Paint the shed", text="Green \x1b[31mit is.")
    before = {file: (file.read_bytes(), file.stat().st_mtime_ns) for file in (first, second)}
    rows = garden("list").lines[5:7]
    assert [row.split()[0] for row in rows] == ["5", "6"] and all(" 0.12 " in row for row in rows)
    shown = garden("show", 6)
    assert f"Written by Chronicle 0.12: {first}" in shown.out and "Three attempts, then a pause." in shown.out
    assert garden("show", "0a0a").out == garden("show", "0a0a0a0a").out == shown.out
    assert "\x1b" not in garden("show", "paint shed").out
    assert re.search(r"^  0\.12 +.*then a pause\.$", garden("search", "pause").out, re.M)
    for words, code, says in ((["open", 6], 1, "0.12 made no page"), (["delete", 6, "--yes"], 1, f"Delete it yourself: {first}"),
                              (["show", 6, "--diff"], 2, "0.12 kept no figures"),
                              (["show", 2, "--diff", 6], 2, "0.12 kept no figures"),
                              (["process", "--session", 6], 2, "is known from Chronicle 0.12 only")):
        done = garden(*words)
        assert done.code == code and says in done.err, words
    assert "0.12" in garden("list", "--project", "shed").out
    assert {file: (file.read_bytes(), file.stat().st_mtime_ns) for file in before} == before


def test_what_0_12_wrote_stands_in_until_there_is_a_new_summary(shell):
    session = shell.session("/work/shed", "Investigate the onion beds")
    kept = old_session(shell, letter="0c", title="The onion story", text="## Summary\n\nIndigo was the reason for the delay.")
    kept = kept.rename(kept.with_name(f"2026-01-01_1000_{session.id[:8]}.md"))
    shell("process", "--no-summaries")
    row, = [line for line in shell("list").lines if "onion beds" in line]
    assert " 0.12 " in row and "The onion story" not in shell("list").out
    shown = shell("show", "onion story").out
    assert f"Written by Chronicle 0.12: {kept}" in shown and "Indigo was the reason" in shown
    assert "written no summary of it yet. Write one with `chronicle process" in " ".join(shown.split()) and f"Session  {session.id}" in shown
    shell.session("/work/shed", "Dig a bed", hours=50)
    shell("process", "--no-summaries")
    compared = shell("show", "dig a bed", "--diff", "onion beds").out
    assert "\nTHE SECOND SESSION, WRITTEN BY CHRONICLE 0.12\nIndigo was the reason for the delay.\n" in compared
    found = shell("search", "Indigo").out
    assert re.search(r"^  0\.12 +.*Indigo\s+was\s+the\s+reason", found, re.M) and "\n1 session." in found
    assert "\n1 session." in shell("search", "onion").out  # which both hold

    label = session.id[:8]
    shell.claude.answer = {"overview": "Onions.", "chapters": [{"title": "Onions", "paragraphs": [{"text": "Late.", "sessions": [label]}]}],
                           "turning_points": [], "still_open": []}
    told = shell("story", "shed")
    assert "Asking Claude" in told.out and "Indigo was the reason" in shell.claude.calls[-1]["prompt"]

    (shell.claude.state / "answer").unlink()
    assert shell("process").code == 0
    assert "yes" in shell("list").out and "Indigo" not in shell("show", 1).out
    assert "Nothing found" in shell("search", "Indigo").out and kept.exists()


@pytest.mark.parametrize("old, new", [
    ("query projects", "list"), ("query timeline --limit 2", "list --limit 2"), ("query sessions garden", "list --project garden"),
    ("query show garden", "list --project garden"), ("query garden", "list --project garden"), ("query search beans", "search beans"),
    ("rewind", "list --project"), ("rewind --project garden", "list --project garden"), ("rewind --since 3", "list --project"),
    ("rewind 2", "show 2"), ("rewind --diff 2", "show 2 --diff"), ("rewind --delete 2", "delete 2"),
    ("rewind --prune", "delete --prune --empty"), ("rewind --summary 3", "story"),
    ("uninstall-daemon", "service off"), ("daemon --stop", "service off"), ("daemon --status", "service status"),
    ("install-hooks", "config session_titles on"),
])
def test_old_names_work_and_name_the_new_one(garden, old, new):
    done, now = garden(*old.split()), garden(*new.split())
    note, _, rest = done.err.partition("\n")
    assert re.fullmatch(r"chronicle: `chronicle .+` is now `chronicle .+`\.", note)
    assert (done.code, done.out, rest) == (now.code, now.out, now.err)


@from_source
def test_old_names_that_start_the_service(shell):
    for old in ("install-daemon", "daemon --bg"):
        assert re.search(r"The background service is on \(process \d+\)", shell(*old.split()).out)


@pytest.mark.parametrize("old", _OLD_NAMES)
def test_h_after_an_old_name_only_prints_help(shell, old):
    done = shell(*old.replace("N", "1").split(), "-h")
    assert done.code == 0 and done.out.startswith("usage: chronicle ") and not shell.chronicle.exists()


def test_an_id_of_which_nothing_is_recorded_says_what_helps(shell):
    first = shell.session("/work/garden")
    assert "is not recorded yet. `chronicle process --no-summaries`" in shell("show", first.id[:8]).err, "where nothing is"
    shell("process", "--no-summaries")
    new, secret = shell.session("/work/kitchen", "Oil the pans"), shell.session("/work/diary", "Dear diary")
    shell("config", "skip_projects", "diary")
    shell("delete", first.id, "--yes")
    for one, says in ((new, "is not recorded yet. `chronicle process --no-summaries` records what is new"),
                      (secret, "is not recorded, because the setting skip_projects leaves it out"),
                      (first, f"was deleted. `chronicle restore {first.id[:8]}` records it again")):
        for words in (["show"], ["open"], ["delete", "--yes"], *([] if one is new else [["process", "--session"]])):  # which records it
            done = shell(*words, one.id[:8].upper())
            assert done.code == 2 and f"chronicle: session {one.id[:8]} {says}\n" == done.err, words


def test_no_call_is_announced_where_claude_code_is_missing(garden):
    garden("process")
    garden.session("/work/api", "Fix the downloader")
    garden("process", "--no-summaries")
    garden.without_claude()
    for words in (["insight"], ["story", "api"]):
        done = garden(*words)
        assert done.code == 3 and "the claude command was not found. " in done.out and "Install Claude Code, or put" in " ".join(done.out.split())
        assert "Asking Claude" not in done.out + done.err, words
