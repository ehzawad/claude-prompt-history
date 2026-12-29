"""What the commands found, said or advised wrongly in earlier versions, tried again."""
import re
import shlex
import subprocess

import pytest

from chronicle import paths, terminal
from chronicle.cli import COMMANDS
from tests.support.sessions import call, everything, image
from tests.support.shell import PROGRAM, Done, Shell, from_source


@pytest.fixture
def shell(tmp_path):
    shell = Shell(tmp_path)
    yield shell
    shell.shut_down()


def said(done) -> str:
    return " ".join((done.out + done.err).split())


def rows(done) -> list[str]:
    """The sessions of a list."""
    assert done.code == 0, done.err
    return [line for line in done.lines if re.match(r" *\d+  ", line)]


def three(shell, *names: str):
    """A finished session in each of these folders, the first one the newest."""
    return [shell.session(f"/work/{name}", f"Work on the {name}", hours=10 + place) for place, name in enumerate(names or ("beds", "shed", "roof"))]


def test_a_session_without_words_in_its_first_prompt_has_one_name(shell):
    session = shell.home.session()
    session.main.prompt([image()])
    session.main.reply("A gate.")
    shell.settle(session)
    three(shell, "shed")
    shell("process", "--no-summaries")
    name = f"Session {session.id[:8]}"
    shell("list")
    shell.claude.plan("refusal")
    for words in (["list"], ["show", 2], ["search", "gate"], ["process", "--session", session.id], ["process", "--force", "--dry-run"],
                  ["show", 1, "--diff", 2], ["show", name], ["delete", session.id, "--yes"], ["restore", session.id]):
        done = shell(*words)
        assert name in done.out and "without a title" not in done.out, words


def test_search_and_list_call_a_session_the_same(shell):
    session, = three(shell, "garden")
    shell("process", "--no-summaries")
    row, = rows(shell("list"))
    found = shell("search", "garden").out
    assert "Work on the garden" in row and "garden: Work on the garden\n" in found


def test_show_prints_the_title_of_the_list_and_what_it_prints_finds_the_session(shell):
    session = shell.home.session()
    session.main.prompt("Look into it")
    session.main.reply("Done.")
    session.title("API retries")
    shell.settle(session)
    three(shell, "shed")
    shell("process", "--no-summaries")
    assert shell("show", "api retries").out.count("API retries") == 1
    shell.claude.answer = {"title": "The uploader waits longer", "outcome": "It works.", "what_happened": ["It was changed."],
                           "decisions": [], "open_items": []}
    shell("process", "--project", "garden")
    shown = shell("show", "api retries")
    assert shown.out.startswith("The uploader waits longer\n") and re.search("^Title +API retries$", shown.out, re.M)
    assert shell("show", "uploader waits").out == shown.out
    assert shell("show", "uploader", "--diff", "shed").code == 0


def test_search_shows_every_session_that_it_finds(shell):
    for number in range(130):
        session = shell.home.session(project="-work-api", requests=False)
        session.main.prompt("Look at the uploader")
        made, = session.main.reply("The uploader starts.", call("Bash", command="run uploader"))
        session.main.result(made, "")
        session.main.reply("The uploader works.")
        shell.settle(session, "/work/api", hours=1 + number)
    shell("process", "--no-summaries")
    for words in ([], ["--full"]):
        done = shell("search", "uploader", *words)
        assert len(re.findall(r"^[0-9a-f]{8}  ", done.out, re.M)) == 130 and "\n130 sessions. " in done.out, words


def test_a_full_search_finds_all_that_the_plain_one_finds(shell):
    session = shell.home.session(requests=False)
    session.title("Autumn cleaning")
    session.main.prompt("Tidy up")
    made, = session.main.reply("First the beans.", "Then the peas.", call("Bash", command="sed -i s/a/b/ it"))
    session.main.result(made, "", structured={"bashEditDiff": {"changedFiles": ["/work/garden/trellis.txt"], "files": [
        {"filePath": "/work/garden/trellis.txt", "hunks": [{"oldStart": 1, "lines": ["-a", "+b"]}]}]}})
    shell.settle(session)
    shell.settle(everything(shell.home), hours=30)
    shell.claude.answer = {"title": "Tidy beds", "outcome": "Leaves were composted.", "what_happened": ["It was raked."],
                           "decisions": [], "open_items": []}
    assert shell("process").code == 0
    for words, count in ((["autumn"], 1), (["composted"], 2), (["trellis"], 1), (["beans", "peas"], 1), (["Autumn", "cleaning"], 1),
                         (["beds/north"], 1), (["pots"], 1), (["overloaded"], 1), (["Exit code 1"], 1), (["short rows"], 1)):
        for how in ([], ["--full"]):
            assert f"\n{count} session" in shell("search", *words, *how).out, (words, how)


def test_a_full_search_still_looks_at_the_title_of_a_session_whose_record_is_damaged(shell):
    session, = three(shell, "shed")
    session.title("Paint it")
    shell.settle(session, "/work/shed")
    shell("process", "--no-summaries")
    next(shell.chronicle.glob(f"sessions/*/{session.id}/record.jsonl.gz")).write_bytes(b"no record")
    next(shell.chronicle.glob(f"sessions/*/{session.id}/detail.html")).unlink()
    done = shell("search", "--full", "paint")
    assert "one session cannot be searched" in done.err and "\n1 session" in done.out


def test_failed_means_what_the_list_calls_failed(shell):
    three(shell, "beds", "shed")
    shell.claude.plan("offline")
    assert shell("process").code == 1
    assert [row.split()[5] for row in rows(shell("list"))] == ["failed"] * 2
    shell.claude.plan("ok")
    shell.session("/work/roof", "Work on the roof")
    assert "Wrote 2 summaries with 2 Claude calls." in shell("process", "--failed").out
    assert sorted(row.split()[5] for row in rows(shell("list"))) == ["no", "yes", "yes"]


def test_what_force_left_as_it_was_is_not_called_missing(shell):
    three(shell)
    shell("process")
    done = said(shell("process", "--force", "--limit", 1))
    assert "Wrote 1 summary with 1 Claude call. Skipped 2 sessions to stay within the limit of 1. " \
           "`chronicle process --force --all` summarizes all 3 again, one Claude call each." in done
    assert "Wrote 3 summaries with 3 Claude calls." in shell("process", "--force", "--all").out


def test_one_summary_is_not_announced_as_several(shell):
    for hours in (20, 21):
        shell.session("/work/shed", "Work on the shed", hours=hours)
    foreseen = said(shell("process", "--limit", 1, "--dry-run"))
    done = said(shell("process", "--project=-work-shed", "--limit", 1))
    assert "Then up to 1 summary would be written with Claude (sonnet, effort medium), one call, more only if" in foreseen
    assert "then writing up to 1 summary, one Claude call." in done
    assert "Writing 1 summary with Claude (sonnet, effort medium), one call, more only if" in done
    assert "Skipped 1 session without an up-to-date summary, to stay within the limit of 1. " \
           "`chronicle process --project shed --all` summarizes it too, one Claude call." in done
    assert "each" not in foreseen + done


def in_two_projects(shell):
    """A folder with a long path, and its two projects: as Claude Code names it now, and with the hash of an older version."""
    folder = shell.root.resolve() / ("b" * 130) / ("c" * 90) / "diary"
    folder.mkdir(parents=True)
    now = paths.project_of(str(folder))
    names = [now, f"{now[:200]}-1x2y3z4a5b6c"]
    for hours, (name, prompt) in enumerate(zip(names, ("Write a page", "Read an old page")), 20):
        session = shell.home.session(project=name)
        session.main.prompt(prompt)
        session.main.reply("Done.")
        shell.settle(session, str(folder), hours)
    return folder, names


@pytest.mark.parametrize("deeper", ["", "drafts"])
def test_a_folder_that_has_two_projects_is_not_taken_for_one_of_them(shell, deeper):
    folder, names = in_two_projects(shell)
    (folder / "drafts").mkdir()
    shell("process", "--no-summaries")
    for words in (["list", "--project"], ["search", "page", "--project"], ["story"], ["insight", "."], ["process", "--project", "--dry-run"]):
        done = shell(*words, cwd=folder / deeper)
        assert (done.code, done.out) == (2, "") and "fits 2 projects. Give the whole name of one:" in done.err, words
        assert all(f"\n  {name}" in done.err for name in names), words
    for name, title in zip(names, ("Write a page", "Read an old page")):
        row, = rows(shell("list", f"--project={name}"))
        assert title in row
    assert "Give the whole name of one:" in shell("list", "--project", "diary").err


def test_a_file_of_a_long_folder_that_is_left_out_keeps_a_session_out_also_under_an_older_name(shell):
    folder = "/" + "/".join(["long" * 30] * 2) + "/diary"
    session, = three(shell, "garden")
    file = shell.home.projects / f"{paths.project_of(folder)[:200]}-1x2y3z4a5b6c" / session.id / "tool-results/abc.txt"
    file.parent.mkdir(parents=True)
    file.write_text("Dear diary")
    shell.settle(session, "/work/garden")
    told = said(shell("config", "skip_projects", folder))
    assert "sessions that were there for a time are left out" in told and "Nothing is left out" not in told
    done = shell("process")
    assert "Not recorded: 1 session that the setting skip_projects leaves out." in said(done) and not shell.claude.calls
    shell("config", "skip_projects", "")
    assert "1 new" in shell("process", "--no-summaries").out
    shell("config", "skip_projects", folder)
    assert "Skipped 1 session that the setting skip_projects keeps from Claude." in said(shell("process")) and not shell.claude.calls


def test_a_project_in_which_nothing_was_asked_is_not_said_to_have_its_summaries(shell):
    session = shell.home.session(project="-work-empty")
    session.main.command("/exit")
    shell.settle(session, "/work/empty")
    three(shell, "shed")
    shell("process")
    for words in (["--project", "empty"], ["--session", session.id]):
        assert shell("process", *words).out.partition("Saved in:")[0].endswith(
            "No summary to write.\nSkipped 1 session in which nothing was asked or done.\n"), words
    assert "Every session has its summary.\n" in shell("process").out


def test_a_session_that_is_not_recorded_yet_can_be_named(shell):
    three(shell)
    shell("process", "--no-summaries")
    new = [shell.session(f"/work/{name}", f"Work on the {name}") for name in ("gate", "pond")]
    assert f"\n  {new[0].id[:8]}  " in shell("process", "--dry-run").out
    foreseen = shell("process", "--session", new[0].id[:8], "--dry-run")
    assert foreseen.code == 0 and "Then up to 1 summary would be written" in said(foreseen)
    done = shell("process", "--session", new[0].id[:8].upper())
    assert done.code == 0 and "Recorded 1 session: 1 new." in done.out and f"summary ok: gate/{new[0].id}" in done.out
    assert "Wrote 1 summary with 1 Claude call." in done.out
    last = shell.session("/work/well", "Work on the well")
    assert f"summary ok: well/{last.id}" in shell("process", "--session", last.id).out
    assert "no recorded session fits 'cafe'" in shell("process", "--session", "cafe").err


def test_why_an_unrecorded_session_that_was_named_gets_no_summary(shell):
    session, broken, _ = three(shell, "diary", "shed", "roof")
    shell("config", "skip_projects", "diary")
    done = shell("process", "--session", session.id[:8])
    assert done.code == 2 and f"session {session.id[:8]} is not recorded, because the setting skip_projects leaves it out" in said(done)
    broken.main.path.chmod(0)
    failed = shell("process", "--session", broken.id)
    broken.main.path.chmod(0o600)
    assert failed.code == 1 and "No summary to write." in failed.out and not shell.claude.calls
    shell("process", "--no-summaries")
    shell("delete", broken.id, "--yes")
    deleted = shell("process", "--session", broken.id)
    assert deleted.code == 2 and f"`chronicle restore {broken.id[:8]}` records it again" in said(deleted)
    alike = [broken.main.path.with_name(f"cafe000{number}-0000-4000-8000-000000000000.jsonl") for number in (1, 2)]
    for path in alike:
        path.write_bytes(broken.main.path.read_bytes())
    first, second = (path.stem for path in alike)
    several = shell("process", "--session", "cafe")
    assert several.code == 2 and f"'cafe' fits 2 sessions. Give the whole id of one: {first} {second}" in said(several)
    assert f"new: shed/{first}\n" in shell("process", "--session", first, "--no-summaries").out
    unclear = shell("process", "--session", "cafe")  # one that is recorded, and one that is not
    assert unclear.code == 2 and f"'cafe' fits 2 sessions. Give the whole id of one: {second} {first}" in said(unclear)
    shell("config", "skip_projects", "shed")
    assert shell("process", "--session", "cafe").err == unclear.err  # although one of them is left out
    assert "is not recorded, because the setting skip_projects leaves it out" in said(shell("process", "--session", second))


def test_an_id_goes_before_words_of_a_title(shell):
    """A session can be called after another one, which is not recorded yet."""
    new = shell.session("/work/well", "Dig the well")
    about = shell.session("/work/shed", f"Go on with session {new.id[:8]}", hours=20)
    shell("process", "--session", about.id, "--no-summaries")
    for words in (("open", new.id[:8]), ("show", new.id)):
        done = shell(*words)
        assert done.code == 2 and f"session {new.id[:8]} is not recorded yet." in done.err, words
    done = shell("process", "--session", new.id[:8])
    assert f"new: well/{new.id}\n" in done.out and f"summary ok: well/{new.id}" in done.out and len(shell.claude.calls) == 1
    assert shell("show", "go on with session").code == 0


def test_a_whole_id_is_never_taken_for_words_of_a_title(shell):
    gone = "5e81c0d4-0000-4000-8000-000000000000"
    about = shell.session("/work/shed", f"Go on with session {gone}")
    shell("process", "--no-summaries")
    for words in (("show", gone), ("open", gone.upper()), ("delete", gone, "--yes"), ("process", "--session", gone)):
        done = shell(*words)
        assert done.code == 2 and "no recorded session fits" in done.err, words
    assert about.id[:8] in shell("show", gone[:8]).out  # which can be words


def test_what_can_be_named_is_told_when_it_is_to_be_recorded(shell):
    nothing = shell("process", "--project", "well")
    assert nothing.code == 2 and f"no project fits 'well', because Claude Code has none in {shell.home.projects}" in said(nothing)
    three(shell)
    only_id = "A session that is not recorded yet has only its id: `chronicle process --dry-run` shows it"
    assert f"nothing is recorded yet. See `chronicle list`. {only_id}" in said(shell("process", "--session", "on the beds"))
    shell("process", "--project", "shed", "--no-summaries")
    assert f"no recorded session fits 'on the beds'. `chronicle list` shows them, `chronicle search` finds words in them. {only_id}" in said(
        shell("process", "--session", "on the beds"))
    for words, problem in ((["--project", "well"], "no project fits 'well'"), (["--project"], f"there is no session of {shell.root} to record"),
                           (["--project", ""], "no project has an empty name")):
        done = shell("process", *words)
        assert done.code == 2 and said(done).startswith(f"chronicle: {problem}. Projects: ") and "beds" in done.err and "roof" in done.err, words
    assert "no project fits 'well'. Recorded projects: shed" in said(shell("list", "--project", "well"))


def test_a_project_of_which_every_session_was_deleted(shell):
    """Claude Code still has them, so that nothing may say that there are none."""
    session = shell.session("/work/shed")
    shell("process", "--no-summaries")
    shell("delete", session.id, "--yes")
    for words, problem in ((["--project", "shed"], "no project fits 'shed'"), (["--project"], f"there is no session of {shell.root} to record")):
        done = shell("process", *words)
        assert done.code == 2 and said(done) == f"chronicle: {problem}. `chronicle restore` lists the deleted sessions", words


def test_an_option_that_names_one_thing_is_not_taken_twice(shell):
    """The first one would be passed over without a word."""
    first, second, _ = three(shell)
    for words in (["process", "--session", first.id, "--session", second.id], ["process", "--project", "beds", "--project=shed"],
                  ["list", "--project", "--project", "shed"], ["prompts", "--session", first.id, "--session", second.id]):
        done = shell(*words)
        assert done.code == 2 and f"{words[1]} can be given only once" in done.err, words
    assert not list(shell.chronicle.glob("sessions/*"))


def test_advice_without_claude_records_no_more_than_was_asked_for(shell):
    three(shell)
    shell.without_claude()
    for words in ((), ("--project", "shed"), ("--project", "shed", "--dry-run")):
        done = said(shell("process", *words))
        assert "The same command with `--no-summaries` only records and does not need it." in done, words


def test_a_dry_run_foresees_what_force_does(shell):
    three(shell)
    shell("process", "--no-summaries")
    foreseen = said(shell("process", "--force", "--dry-run", "--no-summaries"))
    assert "3 sessions would be looked into, changed or not: " in foreseen and "would be recorded" not in foreseen
    assert "Looking into 3 sessions, changed or not." in said(shell("process", "--force", "--no-summaries"))
    shell.claude.plan("refusal", "ok")
    shell("process", "--limit", 1)
    assert "Then up to 1 summary would be written" in said(shell("process", "--failed", "--force", "--dry-run"))
    assert "Wrote 1 summary" in shell("process", "--failed", "--force").out


@pytest.mark.parametrize("recorded", [True, False])
def test_a_dry_run_foresees_that_a_session_which_may_go_on_is_skipped(shell, recorded):
    session = shell.session("/work/shed", "Work on the shed", hours=0)
    if recorded:
        shell("process", "--no-summaries")
    foreseen, done = shell("process", "--dry-run"), shell("process")
    assert "No summary would be written." in foreseen.out and "No summary to write." in done.out
    skipped = f"Skipped 1 session written to in the last 5 minutes, because it may still go on. `chronicle process --session {session.id[:8]}` does not wait."
    assert skipped in said(foreseen) and skipped in said(done)
    for words in (["--session", session.id], ["--force"]):
        assert "Then up to 1 summary would be written" in said(shell("process", "--dry-run", *words)), words
    assert not shell.claude.calls


@pytest.mark.parametrize("words", [["delete", "shed"], ["uninstall", "--purge"]])
def test_ctrl_c_at_a_question_ends_its_line(shell, words):
    three(shell, "shed")
    shell("process", "--no-summaries")
    done = shell.terminal(*words, interrupt=lambda out: "confirm:" in out)
    assert done.code == 130 and re.search(r"confirm: \^C\r\n$", done.out), done.out[-60:]
    assert len(rows(shell("list"))) == 1


@pytest.mark.parametrize("closing", ["<&-", ">&-", "2>&-", "<&- >&- 2>&-"])
def test_a_question_that_nobody_can_read_or_answer_is_a_no(shell, closing):
    three(shell, "shed")
    shell("process", "--no-summaries")
    done = subprocess.run(["bash", "-c", f"{shlex.join(PROGRAM)} delete shed {closing}"], cwd=shell.root, env=shell.env, input=b"",
                          capture_output=True, timeout=60)
    assert done.returncode == 2 and b"mistake" not in done.stderr and len(rows(shell("list"))) == 1
    if ">&-" not in closing.split():
        assert "Nothing was deleted. There was nobody to ask; `--yes` deletes without asking." in " ".join(done.stdout.decode().split())


@pytest.mark.parametrize("closing", ["<&-", ">&-", "2>&-", "<&- >&- 2>&-"])
def test_uninstall_deletes_no_records_where_nobody_can_read_or_answer_its_question(shell, closing):
    three(shell, "shed")
    shell("process", "--no-summaries")
    done = subprocess.run(["bash", "-c", f"{shlex.join(PROGRAM)} uninstall --purge {closing}"], cwd=shell.root, env=shell.env, input=b"yes\n",
                          capture_output=True, timeout=60)
    assert (done.returncode, done.stderr) == (shell("uninstall", "--purge").code, b"") == (0, b"") and len(rows(shell("list"))) == 1


@pytest.mark.parametrize("typed, meant", [
    ("install", ""), ("undelete", "restore"), ("remove", "delete"), ("lst", "list"), ("serch", "search"), ("stop", "service off"),
    ("start", "service on"), ("unrelated", "")])
def test_an_unknown_command_is_not_answered_with_another_one_that_does_the_opposite(shell, typed, meant):
    done = shell(typed)
    assert done.code == 2 and re.findall("Did you mean `chronicle ([^`]+)`", done.err) == ([meant] if meant else [])


def test_a_title_of_several_words_needs_quotes_and_the_help_says_so(shell):
    session = shell.home.session()
    session.title("Garden work")
    session.main.prompt("Dig")
    shell.settle(session)
    shell("process", "--no-summaries")
    for words in (["show"], ["open"], ["process", "--session"], ["show", session.id, "--diff"]):
        done = shell(*words, "Garden", "work")
        assert done.code == 2 and "unrecognized arguments: work. A title or name of several words needs quotes" in said(done), words
    assert "Garden work" in shell("show", "Garden work").out
    for words in (["-h"], ["show", "-h"], ["open", "-h"], ["delete", "-h"]):
        assert "in quotes" in said(shell(*words)), words
    assert "quotes" not in said(shell("show", session.id, "--fast"))


@pytest.mark.parametrize("line, is_cut", [
    ("list garden", False), ("list garden --project", False), ("process garden", False), ("process garden work", False),
    ("process --limit 3 garden", False), ("show 3 --fast beds --diff", False), ("restore Garden work", False), ("open 1 2", False), ("show 0a1b2c3d 4e5f6a7b", False),
    ("search peas --project shop --full beans", False), ("list --project my shop", True), ("list --project=my shop", True),
    ("search peas --full --project my shop", True), ("insight my shop", True), ("show Shed - roof", True), ("show 3 beds", True),
    ("show Chapter 2", True)])
def test_only_a_name_that_was_cut_at_a_space_is_said_to_need_quotes(shell, line, is_cut):
    done = shell(*shlex.split(line))
    assert done.code == 2 and "unrecognized arguments: " in done.err and ("needs quotes" in done.err) == is_cut, done.err


def fits(done, width: int) -> bool:
    """Whether every line fits, but for a path or a command that is longer than a line. It stands alone, or behind the name of its row."""
    return all(len(line) <= width or re.fullmatch(r"(.*  |- )?(/\S+|\(?`chronicle [^`]+`\S*)", line) for line in done.lines)


@from_source
def test_what_service_says_fits_the_terminal(shell):
    for words, width in ((["on"], 80), (["status"], 60), (["off"], 80), (["status"], 60), (["off"], 60)):
        done = shell.terminal("service", *words, columns=width)
        assert done.code == 0 and fits(done, width), (words, done.lines)


def test_what_commands_say_fits_a_narrow_terminal(shell):
    three(shell)
    assert "without using Claude" in said(done := shell.terminal("list", columns=40)) and fits(done, 40), done.lines
    for words in (["show", "shed"], ["process", "--dry-run"], ["process"], ["process", "--force", "--limit", 1], ["process"], ["search", "zeppelins at the fence"],
                  ["config", "summaries", "on"], ["service"], ["open", "shed"], ["story", "shed"], ["doctor"],
                  ["delete", "beds", "--yes"], ["restore", "beef"]):
        assert fits(done := shell.terminal(*words, columns=40), 40), (words, done.lines)


@pytest.mark.parametrize("path", ["/Volumes/Backup Disk/chronicle/config.json", "/Volumes/Disk of Kim's/My notes/config.json", "/家/控えのディスク/記録.json",
                                  "~/a b/c"])
def test_a_path_is_never_broken(monkeypatch, path):
    monkeypatch.setattr(terminal, "width", lambda: 30)
    lines = terminal.wrap(f"One command changes one. They are kept in {path}, and in /tmp or ~/x. Nothing else and no other file.").split("\n")
    assert sum(path in line for line in lines) == 1 and all(len(line) <= 30 or line.startswith(path) for line in lines), lines


@from_source
def test_what_config_update_and_uninstall_say_fits_the_terminal(shell):
    three(shell, "shed")
    shell("service", "on")
    (shell.root / "home/.local/bin").mkdir(parents=True)
    (shell.root / "home/.local/bin/chronicle").write_text("another program")
    for words in (["config"], ["update"], ["uninstall", "--purge"], ["uninstall"]):
        done = shell.terminal(*words, typed="yes\n", columns=60)
        lines = Done(done.code, done.out.replace("confirm: ", "confirm:\n"))  # what was typed ahead stands above the question
        assert done.code == (2 if "update" in words else 0) and fits(lines, 60), (words, lines.lines)


@pytest.mark.parametrize("width", [50, 60, 80])
def test_every_help_fits_the_terminal(shell, width):
    for words in ([], *([name] for name in COMMANDS)):
        done = shell.terminal(*words, "-h", columns=width)
        assert done.code == 0 and max(map(len, done.lines)) <= width, (words, max(done.lines, key=len))
