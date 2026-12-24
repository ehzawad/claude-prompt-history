"""What earlier versions got wrong at the command line, tried again: the same actions, the same kinds of input."""
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import unicodedata
from datetime import UTC, datetime
from pathlib import Path

import pytest

from chronicle import hook, legacy
from tests.support import notes
from tests.support.sessions import Home, branched, call
from tests.support.shell import PROGRAM, REPO, Shell, from_source

WRITTEN = {"title": "Rotate the keys", "outcome": "The keys were rotated.\n\nThe migration was rolled back.",
           "what_happened": ["One key was replaced."], "decisions": [], "open_items": ["Who rotates\nthe other keys?", "Which region is next?"]}


@pytest.fixture
def shell(tmp_path):
    shell = Shell(tmp_path)
    yield shell
    shell.shut_down()


def rows(done) -> list[str]:
    """The sessions of a list."""
    assert done.code == 0, done.err
    return [line for line in done.lines if re.match(r" *\d+  ", line)]


def said(done) -> str:
    return " ".join((done.out + done.err).split())


def suggested(done, command: str) -> list[str]:
    """The words after `chronicle` in the only command of this name that the output tells the user to run."""
    line, = {line for line in re.findall(r"`chronicle ([^`]+)`", said(done)) if line.split()[0] == command}
    return shlex.split(line)


def recorded(shell, *folders: str) -> None:
    """One session in each folder, the last one the newest, titled after its folder."""
    for number, folder in enumerate(folders):
        shell.session(folder, f"Work in {folder}", hours=20 + len(folders) - number)
    assert shell("process", "--no-summaries").code == 0


def old(shell, written: str, folder: str = "/work/shed", key: str = "work-shed", title: str = "Dig a bed", letter: str = "0a") -> Path:
    """A session that 0.12 summarized."""
    file = shell.chronicle / "projects" / key / "sessions" / f"2031-01-01_1000_{letter * 4}_dig.md"
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(notes.old_file(letter * 4, title, datetime(2031, 1, 1, 10, tzinfo=UTC), folder, written), "utf-8")
    return file


def told(shell) -> list[dict]:
    """What the last call to Claude was given about sessions."""
    return [json.loads(line) for line in shell.claude.calls[-1]["prompt"].split("<sessions>\n")[1].split("\n</sessions>")[0].splitlines()]


def digest(shell, monkeypatch) -> dict:
    monkeypatch.setenv("CHRONICLE_HOME", str(shell.chronicle))
    return legacy.digest(legacy.sessions()[0])


def claude_codes_name(folder: str) -> str:
    """The name Claude Code gives a project: composed letters, a dash for each UTF-16 unit, cut after 200 with a hash."""
    written = unicodedata.normalize("NFC", folder).encode("utf-16-le")
    units = [int.from_bytes(written[at:at + 2], "little") for at in range(0, len(written), 2)]
    name = re.sub("[^a-zA-Z0-9]", "-", "".join(map(chr, units)))
    signed = (sum(unit * 31 ** place for place, unit in enumerate(reversed(units))) + 2 ** 31) % 2 ** 32 - 2 ** 31
    return name if len(name) <= 200 else f"{name[:200]}-{in_base_36(abs(signed))}"


def in_base_36(number: int) -> str:
    return (in_base_36(number // 36) if number >= 36 else "") + "0123456789abcdefghijklmnopqrstuvwxyz"[number % 36]


def works_in(shell, folder: Path, prompt: str = "Which seeds do we have?") -> None:
    """Make the folder, and a session in it as Claude Code stores it."""
    folder.mkdir(parents=True, exist_ok=True)
    session = shell.home.session(project=claude_codes_name(str(folder)))
    session.main.prompt(prompt)
    session.main.reply("Beans and peas.")
    shell.settle(session, unicodedata.normalize("NFC", str(folder)))


def moves(shell, *folders: Path, project: Path | None = None) -> None:
    """A session that was in these folders, one after the other. Claude Code keeps it with the last, where /cd took it, or with `project`."""
    session = shell.home.session(project=claude_codes_name(str(project or folders[-1])))
    for folder in folders:
        folder.mkdir(parents=True, exist_ok=True)
        session.main.prompt(f"Dear {folder.name}")
        session.main.reply("Written.")
        shell.settle(session, str(folder))


def edits(shell, *files: str, folder: str = "/work/shop", prompt: str = "Change them", hours: float = 24, tool: str = "Edit"):
    """A session that changed these files, with the tool for edits or with a command."""
    session = shell.home.session(project=re.sub("[^a-zA-Z0-9]", "-", folder))
    session.main.prompt(prompt)
    patch = [{"oldStart": 1, "lines": ["-a", "+b"]}]
    for file in files:
        given = {"file_path": file, "old_string": "a", "new_string": "b"} if tool == "Edit" else {"command": "sed -i s/a/b/ it"}
        made, = session.main.reply(call(tool, **given))
        session.main.result(made, "Done", structured={"filePath": file, "structuredPatch": patch} if tool == "Edit" else {
            "bashEditDiff": {"changedFiles": [file], "files": [{"filePath": file, "hunks": patch}]}})
    session.main.reply("Changed.")
    return shell.settle(session, folder, hours)


# --- Naming a project ---

def test_the_exact_name_of_a_project_wins_over_longer_names(shell):
    recorded(shell, "/work/acme-api-client", "/work/api", "/work/api-gateway")
    for name in ("api", "API", "-work-api", "/work/api"):
        row, = rows(shell("list", "--project", name))
        assert row.endswith("Work in /work/api")
        assert re.findall("Work in .*", shell("search", "work", "--project", name).out)[0] == "Work in /work/api"
        assert "/stories/-work-api/" in shell("story", name).out
        assert "/stories/-work-api/" in shell("insight", name).out
        assert "Wrote 1 summary" in shell("process", "--force", "--project", name).out
    assert {re.search(r"summary ok: (\S+)/", shell("process", "--force", "--project", "api").out)[1]} == {"-work-api"}


def test_a_name_that_fits_several_projects_chooses_none(shell):
    recorded(shell, "/home/kim/shop", "/work/shop")
    for words in (["list", "--project", "shop"], ["search", "work", "--project", "shop"], ["story", "shop"], ["insight", "shop"],
                  ["process", "--project", "shop"], ["list", "--project", "sho"]):
        done = shell(*words)
        assert (done.code, done.out) == (2, "") and "fits 2 projects" in done.err and "/home/kim/shop" in done.err, words
    assert not shell.claude.calls


@pytest.mark.parametrize("name", ["-", "_", " ", "..."])
def test_punctuation_alone_names_no_project(shell, name):
    for folder in ("/work/shop", "/work/web"):  # the only one, then one of two
        recorded(shell, folder)
        done = shell("process", "--project", name)
        assert done.code == 2 and not shell.claude.calls, folder


@pytest.mark.parametrize("words", [["list", "--project"], ["search", "work", "--project"], ["process", "--project"], ["story"], ["insight"],
                                   ["prompts"]], ids=lambda words: words[0])
def test_an_empty_project_name_is_refused(shell, words):
    here = shell.root / "here"
    here.mkdir()
    recorded(shell, str(here), "/work/shop")
    shell.session("/work/shop", "Not recorded yet")
    done = shell(*words, "", cwd=here)
    assert done.code == 2 and not shell.claude.calls
    assert len(rows(shell("list"))) == 2


def test_the_folder_of_a_project_names_it_in_every_command(shell):
    recorded(shell, "/work/shop", "/work/web")
    row, = rows(shell("list", "--project", "/work/shop"))
    assert "Work in /work/shop" in row
    assert "\n1 session." in shell("search", "work", "--project", "/work/shop").out
    assert "Wrote 1 summary" in shell("process", "--project", "/work/shop").out
    assert "for the story of -work-shop: " in said(shell("story", "/work/shop"))
    assert "/stories/-work-shop/" in shell("insight", "/work/shop").out


@pytest.mark.parametrize("name", [".", "./", "../shop", "../shop/", "deep/..", "..", "../"])
def test_a_relative_path_names_its_folder(shell, name):
    shop = shell.root / "work/shop"
    (shop / "deep").mkdir(parents=True)
    recorded(shell, str(shop), "/work/web")
    row, = rows(shell("list", "--project", name, cwd=shop / "deep" if name in ("..", "../") else shop))
    assert f"Work in {shop}"[:40] in row


def test_a_slash_after_the_name_as_the_shell_completes_it_changes_nothing(shell):
    work = shell.root / "work"
    for name in ("api", "api-server"):
        (work / name).mkdir(parents=True)
    recorded(shell, str(work / "api"), str(work / "api-server"))
    row, = rows(shell("list", "--project", "api/", cwd=work))
    assert " api " in row
    assert "api: Work" in shell("search", "work", "--project", "api/", cwd=work).out
    assert suggested(shell("story", "api/", cwd=work), "process")[1].endswith("-work-api")
    elsewhere = shell("list", "--project", "api/")
    assert elsewhere.code == 2 and f"no session of {shell.root}/api is recorded" in elsewhere.err


def test_the_project_that_was_found_is_named_and_not_what_was_typed(shell):
    recorded(shell, "/work/api-server")
    row, = rows(shell("list", "--project", "api"))
    assert " api-server " in row
    assert "-work-api-server" in said(shell("story", "api"))


def test_a_name_means_the_same_project_in_every_command_before_and_after_it_is_recorded(shell):
    recorded(shell, "/work/api-server")
    shell.session("/work/api", "Not recorded yet")
    for words in (["list", "--project", "api"], ["search", "work", "--project", "api"], ["story", "api"], ["insight", "api"]):
        done = shell(*words)
        assert done.code == 2 and "no session of api is recorded yet. Claude Code has 1 session there: `chronicle process" in said(done), words
    row, = rows(shell("list", "--project", "ap"))  # a part of both, of which only one has something to list
    assert " api-server " in row
    unclear = shell("process", "--project", "ap")
    assert unclear.code == 2 and "fits 2 projects" in unclear.err and not shell.claude.calls
    assert "summary ok: -work-api/" in shell("process", "--project", "api").out and len(shell.claude.calls) == 1
    row, = rows(shell("list", "--project", "api"))
    assert " api " in row


ODD = {"decomposed": unicodedata.normalize("NFD", "café-app"), "emoji": "\N{ROCKET}-rocket", "no-latin": "家計簿",
       "long": f"{'a' * 200}/{'b' * 120}"}  # cut among the a, wherever the tests run


@pytest.mark.parametrize("name", ODD.values(), ids=ODD)
def test_a_folder_with_an_unusual_name_is_found_from_inside(shell, name):
    works_in(shell, shell.root / name)
    recorded(shell, "/work/shop")
    row, = rows(shell("list", "--project", cwd=shell.root / name))
    assert "Which seeds" in row
    assert "\n1 session." in shell("search", "seeds", "--project", cwd=shell.root / name).out


@pytest.mark.parametrize("name", ODD.values(), ids=ODD)
def test_a_folder_with_an_unusual_name_can_be_chosen_for_its_first_recording(shell, name):
    works_in(shell, shell.root / name)
    shell.session("/work/shop")
    done = shell("process", "--project", cwd=shell.root / name)
    assert done.code == 0 and "Wrote 1 summary with 1 Claude call." in done.out, done.err


def test_folders_whose_long_names_begin_alike_are_not_taken_for_each_other(shell):
    one, two = (shell.root / ODD["long"] / name for name in ("one", "two"))
    works_in(shell, one, "Dig the first bed")
    (two / "deep").mkdir(parents=True)
    (one / "deep").mkdir()
    shell("process", "--no-summaries")
    for words, cwd in ((["list", "--project"], two), (["list", "--project", two], None), (["process", "--project"], two / "deep"), (["story"], two)):
        done = shell(*words, cwd=cwd or shell.root)
        assert (done.code, done.out) == (2, "") and "no session of " in done.err, words
    assert not shell.claude.calls
    works_in(shell, two, "Dig the second bed")
    assert "summary ok" in shell("process", "--project", cwd=two / "deep").out and len(shell.claude.calls) == 1
    for folder, title in ((one, "Dig the first bed"), (two, "Dig the second bed")):
        for words, cwd in ((["list", "--project"], folder), (["list", "--project"], folder / "deep"), (["list", "--project", folder], None)):
            row, = rows(shell(*words, cwd=cwd or shell.root))
            assert title in row or "invented" in row, words


def test_a_session_that_moved_between_long_folders_is_found_from_each(shell):
    shop = shell.root / ODD["long"]
    deep, other = shop / "deep", shop.with_name("other")
    for folders in ((deep, shop), (shop, deep), (shop, other)):
        moves(shell, *folders)
        for place in (*folders, folders[0] / "src"):
            place.mkdir(exist_ok=True)
            assert "Wrote 1 summary" in shell("process", "--force", "--project", cwd=place).out
            assert len(rows(shell("list", "--project", cwd=place))) == 1
        assert len(rows(shell("list", "--project", folders[-1].name))) == 1
        shutil.rmtree(shell.chronicle)
        shutil.rmtree(shell.home.root / "projects")


def test_projects_with_long_names_are_told_apart_by_their_other_sessions(shell):
    shop = shell.root / ODD["long"]
    beds, trees = shop / "beds", shop / "trees"
    works_in(shell, shop, "Sweep the shop")
    moves(shell, shop, beds)
    moves(shell, shop, trees, project=shop)  # only Claude's commands went there
    works_in(shell, trees, "Cut the trees")
    for _ in range(2):  # before and after they are recorded
        for place, count in ((shop, 2), (beds, 1), (trees, 1)):
            assert shell("process", "--no-summaries", "--project", cwd=place).code == 0
            assert len(rows(shell("list", "--project", cwd=place))) == len(rows(shell("list", "--project", place.name))) == count, place.name
    assert "Cut the trees" in shell("list", "--project", "trees").out


@pytest.mark.parametrize("shop", ["shop", ODD["long"]], ids=["short", "long"])
@pytest.mark.parametrize("sessions", [
    {"": ["", "deep", ""], "deep": ["deep", "deep/src", "deep"]}, {"": ["", "deep"], "deep": ["deep", "deep/src"]}, {"one": ["two", "one"], "two": ["one", "two"]},
    {"": ["", "src", ""], "deep": ["", "deep"]}, {"": ["", "deep", ""], "deep": ["", "deep"]}, {"one": ["one", "two"], "two": ["two"]},
    {"one": ["", "one"], "one/deep": ["one", "one/deep"]}, {"one": ["one", "two"], "two": ["two", "two/src"]}],
    ids=["and back", "stayed inside", "crossed", "one moved in", "both in both", "ended in a folder that was added", "each moved in", "added and inside"])
def test_each_folder_has_the_sessions_that_claude_code_keeps_there(shell, shop, sessions):
    shop = shell.root / shop
    for home, folders in sessions.items():
        moves(shell, *(shop / folder for folder in folders), project=shop / home)
    for _ in range(2):  # before and after they are recorded
        for folder in (shop / home for home in sessions):
            for words, cwd in (([], folder), ([folder], shell.root), ([folder.name], shell.root)):
                done = shell("process", "--force", "--project", *words, cwd=cwd)
                assert re.findall(r"summary ok: (\S+)/", done.out) == [claude_codes_name(str(folder))], (folder.name, words, done.err)
                assert len(rows(shell("list", "--project", *words, cwd=cwd))) == 1


def test_where_the_hash_of_a_long_name_is_unknown_the_user_is_asked_and_no_other_folder_is_taken(shell):
    shop = shell.root / ODD["long"]
    moves(shell, shop, shop / "one")
    moves(shell, shop / "one", shop / "one/deep")
    for number, project in enumerate(sorted((shell.home.root / "projects").iterdir())):
        project.rename(project.with_name(f"{project.name[:200]}-{number}3x2p5kd0r7qw"))  # an older version took another hash
    for _ in range(2):  # before and after they are recorded
        for words, cwd in (([], shop / "one"), ([shop / "one"], shell.root), (["one"], shell.root)):
            done = shell("process", "--project", *words, cwd=cwd)
            assert done.code == 2 and "fits 2 projects" in done.err and not shell.claude.calls, words
        shell("process", "--no-summaries")
    names = re.findall(r"^  (-\S+)  ", done.err, re.M)
    assert len(names) == 2 and all(len(rows(shell("list", "--project", name))) == 1 for name in names)
    assert len(rows(shell("list", "--project", cwd=shop / "one/deep"))) == 1


def test_a_name_without_latin_letters_can_be_typed_as_it_is_printed(shell):
    recorded(shell, "/work/家計簿", "/work/shop")
    assert " 家計簿 " in shell("list").out
    row, = rows(shell("list", "--project", "家計簿"))
    assert " 家計簿 " in row
    assert "\n1 session." in shell("search", "work", "--project", "家計簿").out
    assert "Wrote 1 summary" in shell("process", "--project", "家計簿").out
    assert "for the story of -work----: " in said(shell("story", "家計簿"))


@pytest.mark.parametrize("folder", ["/__w/shop/shop", "/.config/nvim", "/srv"])
def test_a_printed_name_that_starts_with_dashes_is_accepted(shell, folder):
    shell.session(folder, "Work here too", hours=50)
    recorded(shell, folder, "/work/web")
    key = re.sub("[^a-zA-Z0-9]", "-", folder)
    row, second = rows(shell("list", f"--project={key}"))
    assert f"Work in {folder}" in row and "Work here too" in second
    assert "Wrote 2 summaries" in shell(*suggested(shell("story", folder), "process")).out
    first, last = (one.name for one in (shell.chronicle / "sessions" / key).iterdir())
    again = shell(*suggested(shell("delete", first, "--yes"), "story"))
    assert f"/stories/{key}/story.md" in again.out
    assert "chronicle story" not in said(shell("delete", last, "--yes"))  # there is nothing left to tell


def test_every_name_that_an_ambiguous_one_lists_is_accepted(shell):
    recorded(shell, "/__w/shop/shop", "/_w/shop/shop")
    names = re.findall(r"^  (-\S+)  ", shell("list", "--project", "shop").err, re.M)
    assert len(names) == 2
    for name in names:
        assert len(rows(shell("list", "--project", name))) == 1


def test_sessions_that_ran_in_the_root_folder_are_found(shell):
    recorded(shell, "/", "/work/shop")
    for done in (shell("list", "--project", "/"), shell("list", "--project", cwd="/")):
        row, = rows(done)
        assert "Work in /" in row and "shop" not in row


def test_of_two_folders_that_share_one_name_only_the_one_that_is_meant_is_left_out(shell):
    recorded(shell, "/work/shop/web", "/work/shop-web", "/work/garden")
    assert "leaves out" not in said(shell("config", "skip_projects", "/work/shop/web")) and "1 of 3 projects (web)." in said(
        shell("config", "skip_projects", "/work/shop/web"))
    for words in (["process"], ["process", "--project", "/work/shop-web", "--force"], ["story", "shop-web"], ["insight", "shop-web"]):
        done = shell(*words)
        assert "1 session that the setting skip_projects keeps from Claude" in said(done) and "because you named it" not in said(done), words
    assert not [one for one in shell.claude.calls if "Work in /work/shop/web" in one["prompt"]]
    assert [one for one in shell.claude.calls if "Work in /work/shop-web" in one["prompt"]]


def test_a_project_with_a_very_long_folder_can_be_named_though_it_is_left_out(shell):
    place = "/work/" + "private-notes-" * 16
    recorded(shell, place)
    shell("config", "skip_projects", "private-notes")
    assert "Wrote 1 summary" in shell("process", "--project", place).out


def test_the_root_folder_is_not_the_project_of_every_other_folder(shell):
    recorded(shell, "/", "/work/shop")
    assert "no session of" in shell("list", "--project", cwd=shell.root).err
    row, = rows(shell("list", "--project", "-"))  # Claude Code's name for it
    assert "Work in /" in row


def test_a_mistyped_option_is_not_a_project(shell):
    recorded(shell, "/work/shop")
    for words in (["list", "--al"], ["process", "--dry"], ["process", "--project", "shop", "--fore"], ["story", "--shop"], ["insight", "--al"]):
        done = shell(*words)
        assert done.code == 2 and words[-1] in done.err and not shell.claude.calls, words


def test_a_mistyped_option_is_no_part_of_a_project_name(shell):
    recorded(shell, "/work/api", "/work/.allotment")
    for words in (["insight", "-a"], ["story", "-a"], ["insight", "--all"], ["story", "--all"], ["process", "--project", "--all-of-it"], ["list", "--project", "-a"],
                  ["process", "--project", "--al"]):
        done = shell(*words)
        assert (done.code, done.out) == (2, "") and f"unrecognized arguments: {words[-1]}" in done.err, words
    assert not shell.claude.calls and not (shell.chronicle / "stories").exists()
    for name in ("-work-api", "-WORK-API"):  # but the whole name is one, as it is printed
        assert "/stories/-work-api/story.md" in shell("story", name).out


def test_a_name_that_claude_code_was_given_for_every_project_is_understood(shell):
    here, elsewhere = shell.root / "jobs/one", shell.root / "jobs/two"
    for folder in (here, elsewhere):
        folder.mkdir(parents=True)
        session = shell.home.session(project="tenant")
        session.main.prompt(f"Work in {folder.name}")
        shell.settle(session, str(folder))
    recorded(shell, "/work/shop")
    chosen = {"CLAUDE_CODE_PROJECT_DIR_NAME": "tenant"}
    for done in (shell("list", "--project", cwd=here), shell("list", "--project", cwd=shell.root, env=chosen), shell("list", "--project", "tenant")):
        assert len(rows(done)) == 2 and all(" tenant " in row for row in rows(done))
    assert "Wrote 2 summaries" in shell("process", "--project", cwd=shell.root, env=chosen).out
    row, = rows(shell("list", "--project", "/work/shop", env=chosen))
    assert "Work in /work/shop" in row


def test_folders_that_share_one_name_are_marked_in_the_list(shell):
    recorded(shell, "/work/shop/web", "/work/shop-web")
    first, second = rows(shell("list", "--project", "/work/shop/web"))
    assert re.search(r" shop-web +no +Work in /work/shop-web$", first) and re.search(r" web +no +Work in /work/shop/web$", second)


def test_titles_from_another_folder_are_not_given_as_those_of_this_project(shell, monkeypatch):
    recorded(shell, "/work/shop/web", "/work/shop-web")
    shell("config", "session_titles", "on")
    monkeypatch.setenv("CHRONICLE_HOME", str(shell.chronicle))
    text = hook.context({"hook_event_name": "SessionStart", "source": "startup", "session_id": "", "cwd": "/work/shop/web",
                         "transcript_path": str(shell.home.root / "projects/-work-shop-web/x.jsonl")})
    assert "- Work in /work/shop/web" in text
    assert "- Work in /work/shop-web" not in text.splitlines()
    deeper = hook.context({"hook_event_name": "SessionStart", "source": "compact", "session_id": "", "cwd": "/work/shop/web/src",
                           "transcript_path": str(shell.home.root / "projects/-work-shop-web/x.jsonl")})
    assert deeper == text
    shell("config", "skip_projects", "/work/shop/web")
    assert not hook.context({"hook_event_name": "SessionStart", "source": "startup", "session_id": "", "cwd": "/work/shop/web",
                             "transcript_path": str(shell.home.root / "projects/-work-shop-web/x.jsonl")})


@pytest.mark.parametrize("names", [("northwind-billing-service-api", "northwind-billing-service-web"), ("northwind-api-billing-service", "northwind-web-billing-service"),
                                   ("家計簿と仕事の記録と庭の計画表一", "家計簿と仕事の記録と庭の計画表")], ids=["end", "middle", "wide"])
def test_projects_with_long_names_can_be_told_apart_in_the_list(shell, names):
    recorded(shell, *(f"/work/{name}" for name in names))
    listed = shell("list")
    second, first = (row.split()[4] for row in rows(listed))
    assert first != second
    for shown, name in ((first, names[0]), (second, names[1])):  # and what is shown can be typed
        row, = rows(shell("list", "--project", shown))
        assert f"Work in /work/{name}"[:15] in row
        assert f"/stories/{re.sub('[^a-zA-Z0-9]', '-', f'/work/{name}')}/story.md" in shell("story", shown).out


def test_a_folder_named_like_those_of_chronicles_own_calls_is_recorded(shell):
    recorded(shell, "/work/chronicle-call-center")
    assert "Work in /work/chronicle-call-center" in shell("show", "call-center").out  # the list would cut the title


def test_a_deleted_current_folder_is_explained(shell):
    recorded(shell, "/work/shop")
    for command in ("list --project", "story", "process --project", "config skip_projects .", "config skip_projects web,./x"):
        done = subprocess.run(["bash", "-c", f"mkdir gone; cd gone; rmdir ../gone; {shlex.join(PROGRAM)} {command}"], cwd=shell.root, env=shell.env,
                              capture_output=True, text=True, timeout=60)
        assert (done.returncode, done.stdout) == (2, ""), command
        assert done.stderr == "chronicle: the current folder was deleted, so nothing tells which project or folder is meant. Name it, or go to another folder\n"
    assert not shell.claude.calls and shell("config", "skip_projects").out == "\n"


@from_source
def test_only_a_deleted_current_folder_is_called_deleted(shell):
    """Python says without the name of a file, too, that it finds no folder for temporary files."""
    recorded(shell, "/work/shop")
    installed = [sys.executable, "-c", "import sys; sys.frozen = True; from chronicle.__main__ import main; sys.exit(main())"]

    def run(before: str, program: list[str], *words: str) -> subprocess.CompletedProcess:
        return subprocess.run(["bash", "-c", f"{before} {shlex.join([*program, *words])}"], cwd=shell.root, capture_output=True, text=True,
                              env=shell.env | {"CHRONICLE_BASE_URL": "file:///nowhere"}, timeout=60)

    deleted, no_space = "mkdir gone; cd gone; rmdir ../gone;", "ulimit -f 0;"  # not a byte can be written to any file
    for before in (no_space, deleted + no_space, deleted + "TMPDIR=here"):
        done = run(before, installed, "update")
        assert (done.returncode, done.stdout) == (1, ""), before
        assert done.stderr.startswith("Nothing was updated: there is no place for temporary files (") and "TMPDIR" in done.stderr, before
        assert "folder was deleted" not in done.stderr and ("No usable temporary directory found" in done.stderr) == (no_space in before)
    for command, code in (("list --project shop", 2), ("doctor", 1)):  # and it is also asked for when Claude Code's own folder is given from there
        done = run(deleted + "CLAUDE_CONFIG_DIR=here", PROGRAM, *command.split())
        assert done.returncode == code and "the current folder was deleted" in " ".join((done.stdout + done.stderr).split()), command


# --- Projects that wait, are left out or cannot be summarized ---

def test_before_the_first_recording_every_look_leads_to_it(shell):
    shell.session("/work/shop")
    for words in (["list", "--project", "shop"], ["story", "shop"]):
        done = shell(*words)
        assert done.code == 2 and "no session of shop is recorded yet. Claude Code has 1 session there: `chronicle process " in said(done)
    assert "nothing is recorded yet. See `chronicle list`" in shell("list", "--project", "shed").err
    assert "Claude Code has 1 session here: `chronicle process` " in said(shell("list"))


def test_a_project_that_waits_to_be_recorded_is_not_called_unknown(shell):
    recorded(shell, "/work/web")
    shell.session("/work/shop")
    for name in ("shop", "/work/shop"):
        assert "chronicle process" in said(shell("list", "--project", name)), name


def test_the_command_suggested_for_one_project_summarizes_no_other(shell):
    recorded(shell, "/work/api", "/work/api/deep", "/work/api-gateway")
    done = shell(*suggested(shell("story", "/work/api"), "process"))
    assert "Wrote 1 summary with 1 Claude call." in done.out and "ok: -work-api/" in done.out


def test_the_command_suggested_for_one_session_summarizes_only_that(shell):
    recorded(shell, "/work/shop", "/work/web", "/work/api")
    done = shell(*suggested(shell("show", "shop"), "process"))
    assert done.code == 0 and len(shell.claude.calls) == 1 and "ok: -work-shop/" in done.out


@pytest.mark.parametrize("newer", [30, 0], ids=["recorded later", "still written to"])
def test_the_command_suggested_for_an_older_session_pays_for_no_other(shell, newer):
    for hours, prompt in ((50, "Dig the first bed"), (40, "Dig the second bed"), (35, "Dig the third bed")):
        shell.session("/work/shop", prompt, hours=hours)
    recorded(shell, "/work/web")
    shell.session("/work/shop", "Dig the newest bed", hours=newer)
    done = shell(*suggested(shell("show", "second bed"), "process"))
    assert "Recorded 1 session: 1 new." in done.out and "Wrote 1 summary with 1 Claude call." in done.out and len(shell.claude.calls) == 1
    assert "There is no summary" not in shell("show", re.search(r"summary ok: \S+/(\S+):", done.out)[1]).out
    assert "Dig the second bed" in shell.claude.calls[0]["prompt"]


def test_no_command_is_suggested_for_a_session_in_which_nothing_was_done(shell):
    session = shell.home.session(project="-work-shop")
    session.main.command("/exit")
    shell.settle(session, "/work/shop")
    recorded(shell, "/work/web", "/work/api")
    page = shell.chronicle / "sessions/-work-shop" / session.id / "summary.md"
    for text in (said(shell("show", session.id)), " ".join(page.read_text().split())):
        assert "Nothing was asked or done in this session, so it needs no summary." in text and "chronicle process" not in text


@pytest.mark.parametrize("look", ["story", "show"])
def test_the_command_suggested_after_a_refusal_does_something(shell, look):
    recorded(shell, "/work/web", "/work/shop")
    shell.claude.plan("refusal", "ok")
    shell("process", "--limit", 1)
    told = shell(look, "shop")
    assert "could not summarize 1 session" in said(told) or "can't help with this" in said(told)
    tried = len(shell.claude.calls)
    done = shell(*suggested(told, "process"))
    assert "ok: -work-shop/" in done.out and "Wrote 1 summary with 1 Claude call." in done.out and len(shell.claude.calls) == tried + 1


def test_a_preview_tells_of_sessions_that_claude_could_not_summarize(shell):
    recorded(shell, "/work/shop")
    shell.claude.plan("refusal")
    shell("process")
    assert "could not summarize" in said(shell("process"))
    assert "could not summarize" in said(shell("process", "--dry-run"))


def test_projects_that_are_left_out_are_not_announced_as_waiting(shell):
    shell.session("/work/private-notes", "Dear diary")
    shell("config", "skip_projects", "private-notes")
    assert "Claude Code has 1 session here: `chronicle process`" not in said(shell("list"))
    assert "every session is recorded already" not in said(shell("process"))


def test_a_project_that_is_left_out_later_is_not_sent_to_claude(shell):
    recorded(shell, "/work/private-notes", "/work/shop")
    shell("config", "skip_projects", "private-notes")
    shell("process")
    assert len(shell.claude.calls) == 1


@pytest.mark.parametrize("name", ["notes", "private_notes", "家計簿"])
def test_a_project_is_left_out_by_the_name_of_its_folder(shell, name):
    shell.session(f"/work/{name}", "Dear diary")
    assert shell("config", "skip_projects", name).code == 0
    shell("process")
    assert not shell.claude.calls and not (shell.chronicle / "sessions").exists()


@pytest.mark.parametrize("name", ["家", "é", "仕事", "家計簿", "C#", "R&D", "my_api"])
def test_only_the_project_that_is_meant_is_left_out(shell, name):
    others = ("/work/garden", "/work/garden/.claude/worktrees/beds", "/work/notes - old/x", "/work/cellar")
    for number, folder in enumerate((f"/work/{name}", *others)):
        shell.session(folder, f"Work in {folder}", hours=30 - number)
    said_first = said(shell("config", "skip_projects", name))
    assert said_first == f"skip_projects = {name} Left out by skip_projects: 1 of 5 projects ({name})."
    done = shell("process", "--no-summaries")
    assert "Recorded 4 sessions: 4 new." in done.out and "Not recorded: 1 session that the setting skip_projects leaves out." in done.out
    again = shell("process", "--no-summaries")
    assert "every session is recorded already (4)" in again.out and "Not recorded: 1 session" in again.out
    assert f"ok settings Left out by skip_projects: 1 of 5 projects ({name})." in said(shell("doctor"))
    assert not any(name in row for row in rows(shell("list")))
    here = shell("list", "--project", name)
    assert here.code == 2 and f"nothing of {name} is recorded, because the setting skip_projects leaves it out." in said(here)


def test_no_call_is_announced_where_everything_is_left_out(shell):
    recorded(shell, "/work/private-notes")
    shell("config", "skip_projects", "private-notes")
    done = shell("insight")
    assert done.code == 0 and done.out.replace("\n", " ") == ("Without 1 session that the setting skip_projects keeps from Claude. "
                                                              "There is no session with anything in it to write about. ")
    assert "Asking Claude" not in done.out and not shell.claude.calls


def test_nobody_gets_what_was_recorded_of_a_project_that_is_left_out_later(shell, monkeypatch):
    recorded(shell, "/work/private-notes", "/work/shop")
    moved = shell.session("/work/shop", "Dear diary, before the shop")
    moved.main.path.write_text(moved.main.path.read_text().replace('"cwd":"/work/shop"', '"cwd":"/work/private-notes"', 1))
    shell("process", "--no-summaries")
    shell("config", "skip_projects", "private-notes")
    preview = shell("process", "--dry-run")
    assert "Then up to 1 summary would be written" in said(preview) and "Skipped 2 sessions that the setting skip_projects keeps from Claude." in said(preview)
    assert "Skipped 2 sessions that the setting skip_projects keeps from Claude." in said(shell("process"))
    assert "The setting skip_projects keeps this session from Claude" in said(shell("show", "dear diary"))
    assert "Without 1 session that the setting skip_projects keeps from Claude." in said(shell("story", "shop"))
    assert "Without 2 sessions that the setting skip_projects keeps from Claude." in said(shell("insight"))
    assert len(shell.claude.calls) >= 3
    assert not [one for one in shell.claude.calls if "private-notes" in one["prompt"] or "diary" in one["prompt"]]
    shell("config", "session_titles", "on")
    monkeypatch.setenv("CHRONICLE_HOME", str(shell.chronicle))
    text = hook.context({"hook_event_name": "SessionStart", "source": "startup", "session_id": "", "cwd": "/work/shop",
                         "transcript_path": str(shell.home.root / "projects/-work-shop/x.jsonl")})
    assert "- Work in /work/shop" in text and "diary" not in text
    assert len(rows(shell("list"))) == 3  # it stays recorded, and is seen by its owner


def test_nobody_gets_what_was_said_after_a_move_into_a_folder_that_is_left_out_later(shell):
    session = shell.session("/work/shop", "Work in /work/shop")
    shell("process", "--no-summaries")
    session.main.prompt("Dear diary")
    inside = shell.home.root / "projects/-work-shop-diary" / session.main.path.name  # where /cd takes it
    inside.parent.mkdir()
    session.main.path = session.main.path.rename(inside)
    shell.settle(session, "/work/shop/diary")
    assert "1 changed" in shell("process", "--no-summaries").out
    shell("config", "skip_projects", "/work/shop/diary")
    assert "Skipped 1 session that the setting skip_projects keeps from Claude." in said(shell("process")) and not shell.claude.calls


@pytest.mark.parametrize("entry", ["/work/diary", "diary"])
@pytest.mark.parametrize("how", ["branched", "set aside", "left a file"])
def test_nobody_gets_what_came_from_a_folder_that_is_left_out_later(shell, monkeypatch, how, entry):
    diary = shell.session("/work/diary", "Dear diary", "Rain again.")
    session = branched(diary, "-work-shop") if how == "branched" else shell.home.session(project="-work-shop", requests=False)
    if how == "set aside":  # as when /cd finds a transcript of the same session in the folder
        diary.main.path.rename(session.main.path.with_name(f"{session.id}.jsonl.superseded-1930000000000"))
    elif how == "left a file":
        (shell.home.root / "projects/-work-diary" / session.id).mkdir()
        (shell.home.root / "projects/-work-diary" / session.id / "notes.txt").write_text("Dear diary")
    session.main.prompt("Sweep the shop")
    session.main.reply("Swept.")
    shell.settle(session, "/work/shop")
    if how != "set aside":
        diary.main.path.unlink()
    for before in (True, False):  # it was set, or the sessions were recorded
        shell("config", "skip_projects", entry if before else "")
        assert ("Not recorded: 1 session that" if before else "Recorded 1 session") in shell("process", "--no-summaries").out
    shell("config", "skip_projects", entry)
    assert "Skipped 1 session that the setting skip_projects keeps from Claude." in said(shell("process"))
    assert "Without 1 session that the setting skip_projects keeps from Claude." in said(shell("insight")) and not shell.claude.calls
    shell("config", "session_titles", "on")
    monkeypatch.setenv("CHRONICLE_HOME", str(shell.chronicle))
    assert not hook.context({"hook_event_name": "SessionStart", "source": "startup", "session_id": "", "cwd": "/work/shop",
                             "transcript_path": str(shell.home.root / "projects/-work-shop/x.jsonl")})


@pytest.mark.parametrize("entry", ["path", "word"])
@pytest.mark.parametrize("way", ["into", "out of", "through", "through and elsewhere"])
@pytest.mark.parametrize("shop", ["shop", ODD["long"]], ids=["short", "long"])
def test_nothing_goes_to_claude_of_a_session_that_was_in_a_folder_that_is_left_out(shell, monkeypatch, shop, way, entry):
    shop = shell.root.resolve() / shop
    diary = shop / "diary"
    entry = str(diary) if entry == "path" else "diary"
    moves(shell, *{"into": (shop, diary), "out of": (diary, shop), "through": (shop, diary, shop),
                   "through and elsewhere": (shop, diary, shop.with_name("garden"))}[way])
    for command in (["config", "skip_projects", entry], ["doctor"]):
        assert "Nothing is left out" not in said(shell(*command))
    only_passed = entry == "diary" and way.startswith("through")
    # Claude's own commands may have gone there, so a word alone, such as `docs`, does not keep the session out of the record.
    assert ("Skipped 1 session that the setting skip_projects keeps from Claude." if only_passed else
            "Not recorded: 1 session that the setting skip_projects leaves out.") in said(shell("process")) and not shell.claude.calls
    assert len(rows(shell("list"))) == only_passed and "Nothing is left out" not in said(shell("doctor"))
    shell("config", "skip_projects", "")
    assert only_passed or "1 new" in shell("process", "--no-summaries").out
    assert "Nothing is left out" not in said(shell("config", "skip_projects", entry))
    assert "Skipped 1 session that the setting skip_projects keeps from Claude." in said(shell("process"))
    assert "Without 1 session that the setting skip_projects keeps from Claude." in said(shell("insight"))
    shell("config", "session_titles", "on")
    monkeypatch.setenv("CHRONICLE_HOME", str(shell.chronicle))
    kept, = shell.chronicle.glob("sessions/*")
    assert not hook.context({"hook_event_name": "SessionStart", "source": "startup", "session_id": "", "cwd": str(shop),
                             "transcript_path": str(shell.home.root / "projects" / kept.name / "x.jsonl")})
    assert not shell.claude.calls


def test_what_config_doctor_and_list_say_of_an_entry_is_what_process_does(shell):
    shop = shell.root / "shop"
    moves(shell, shop / "diary", shop)
    shell("config", "skip_projects", "diary, cellar")
    for command in (["config", "skip_projects", "diary, cellar"], ["doctor"]):
        told = said(shell(*command))
        assert "No project fits diary, but sessions that were there for a time are left out." in told
        assert "Nothing is left out for cellar in skip_projects: no project fits." in told
    told = said(shell("list", "--project", "shop"))
    assert "nothing of shop is recorded, because the setting skip_projects leaves it out" in told and "chronicle process" not in told
    shell("config", "skip_projects", "")
    session = shell.session(str(shop), "Sweep the shop")
    assert "Recorded 2 sessions" in shell("process", "--no-summaries").out
    session.main.prompt("Water the greenhouse")
    shell.settle(session, str(shop / "greenhouse"))
    for entry in (shop / "greenhouse", "greenhouse"):  # only what is new in a session is in the folder that the entry means
        assert "Nothing is left out" not in said(shell("config", "skip_projects", entry)) + said(shell("doctor"))
        shell("process")
    assert [one["prompt"].count("greenhouse") for one in shell.claude.calls] == [0, 0]


def test_what_is_new_in_a_session_that_is_left_out_later_is_announced_as_not_recorded(shell):
    session = shell.session("/work/private-notes", "Dear diary")
    recorded(shell, "/work/shop")
    shell("config", "skip_projects", "private-notes")
    assert "Not recorded" not in shell("process", "--no-summaries").out
    session.main.prompt("And another day")
    for words in (["--dry-run"], [], []):
        assert "Not recorded: 1 session that the setting skip_projects leaves out." in shell("process", "--no-summaries", *words).out
    assert "another day" not in shell("show", "diary").out


def test_a_project_that_is_left_out_goes_to_claude_when_its_owner_names_it(shell):
    recorded(shell, "/work/private-notes", "/work/shop")
    shell("config", "skip_projects", "private-notes")
    done = shell("process", "--project", "private-notes")
    assert "skip_projects leaves out private-notes. Nothing new of it is recorded, but what is" in said(done) and "Wrote 1 summary" in done.out
    assert "you named it" not in said(shell("process", "--project", "private-notes", "--no-summaries"))
    assert "skip_projects leaves out private-notes" in said(shell("story", "private-notes")) and len(shell.claude.calls) > 1
    assert "skip_projects" not in said(shell("story", "shop"))


# --- Lists and numbers ---

def test_sessions_deleted_one_after_the_other_are_those_that_were_shown(shell):
    recorded(shell, *(f"/work/{name}" for name in "abcd"))
    assert [row.split()[-1] for row in rows(shell("list"))] == ["/work/d", "/work/c", "/work/b", "/work/a"]
    assert "c: Work in /work/c" in shell("delete", 2, "--yes").out
    assert "b: Work in /work/b" in shell("delete", 3, "--yes").out
    recorded(shell, "/work/new", "/work/newer", "/work/newest")
    assert "a: Work in /work/a" in shell("delete", 4, "--yes").out
    again = shell("delete", 4, "--yes")
    assert again.code == 2 and "number 4 of the last list is not stored any more" in again.err
    assert [row.split()[-1] for row in rows(shell("list"))] == ["/work/newest", "/work/newer", "/work/new", "/work/d"]


def test_numbers_mean_the_list_they_came_from_in_any_folder(shell):
    web = shell.root / "web"
    web.mkdir()
    recorded(shell, "/work/api", str(web))
    row, = rows(shell("list", "--project", "api", cwd=web))
    assert "Work in /work/api" in row
    assert "api: Work in /work/api" in shell("delete", 1, "--yes", cwd=web).out


def test_the_command_under_the_list_of_one_project_keeps_to_it(shell):
    recorded(shell, "/work/api", "/work/api/deep", "/work/web")
    shell.session("/work/api", "Work in /work/api again")
    shell("process", "--no-summaries")
    shorter = shell("list", "--project", "/work/api", "--limit", 1)
    whole = rows(shell(*suggested(shorter, "list")))
    assert len(whole) == 2 and all("/work/api" in row for row in whole)


def test_sessions_of_the_same_minute_stand_in_order(shell):
    for second, title in ((20, "Try the queue"), (50, "Replace the queue"), (5, "Choose the queue")):  # not the order of their ids
        session = shell.home.session(project="-work-shop")
        session.clock = datetime(2031, 5, 1, 10, 0, second, tzinfo=UTC)
        session.main.prompt(title)
        session.main.reply("Yes.")
        shell.settle(session, "/work/shop")
    shell("process", "--no-summaries")
    assert [re.search(r"\w+ the queue", row)[0] for row in rows(shell("list"))] == ["Replace the queue", "Try the queue", "Choose the queue"]
    assert re.search("Try the queue +Replace the queue", shell("show", 1, "--diff").out)
    assert "there is no earlier session" in shell("show", 3, "--diff").err


@pytest.mark.parametrize("words", [["show", "0"], ["show", "99"], ["show", "-1"], ["open", "0"], ["delete", "0", "--yes"], ["delete", "-1", "--yes"],
                                   ["show", "1", "--diff", "0"], ["rewind", "0"], ["rewind", "--diff", "0"], ["rewind", "--delete", "0"],
                                   ["rewind", "--summary", "-3"], ["rewind", "--summary", "0"], ["rewind", "--summary", "2"], ["rewind", "--since", "2"]], ids=" ".join)
def test_a_number_that_no_session_has_is_refused(shell, words):
    here = shell.root / "here-1"  # which stands in the title
    here.mkdir()
    recorded(shell, str(here))
    shell("process")
    rows(shell("list"))
    paid = len(shell.claude.calls)
    done = shell(*words, cwd=here)
    assert (done.code, done.out) == (2, "") and len(shell.claude.calls) == paid
    assert len(rows(shell("list"))) == 1


@pytest.mark.parametrize("words", [["rewind", "--summary"], ["rewind", "--since"], ["rewind"], ["rewind", "--diff"], ["rewind", "--delete"]], ids=" ".join)
def test_the_number_of_an_old_command_is_not_looked_for_in_titles(shell, words):
    here = shell.root / "here"
    here.mkdir()
    recorded(shell, str(here), "/work/shop")
    shell.session(str(here), "Goals for 2031")
    shell("process")
    rows(shell("list"))
    paid = len(shell.claude.calls)
    done = shell(*words, "2031", cwd=here)
    assert (done.code, done.out) == (2, "") and "number 2031 is not in the last list" in done.err and len(shell.claude.calls) == paid
    assert shell("show", "2031").code == 0  # today's commands do look there


@pytest.mark.parametrize("words", [["list", "--limit", "-1"], ["list", "--limit", "-10"], ["process", "--limit", "-1"],
                                   ["query", "timeline", "--limit", "-1"]], ids=" ".join)
def test_a_negative_limit_is_refused(shell, words):
    recorded(shell, "/work/a", "/work/b", "/work/c")
    done = shell(*words)
    assert (done.code, done.out) == (2, "") and "argument --limit" in done.err and not shell.claude.calls


# --- Options ---

@pytest.mark.parametrize("words", [["rewind", "3", "--delete", "1"], ["rewind", "--since", "4", "--prune"],
                                   ["rewind", "--summary", "2", "--diff", "2"], ["rewind", "--delete", "1", "--prune"], ["delete", "1", "--prune", "--empty"]], ids=" ".join)
def test_actions_that_exclude_each_other_are_refused(shell, words):
    recorded(shell, "/work/a", "/work/b", "/work/c", "/work/d")
    rows(shell("list"))
    done = shell(*words, input="yes\n")
    assert (done.code, done.out) == (2, "") and not shell.claude.calls
    assert len(rows(shell("list"))) == 4


def test_a_limit_together_with_all_does_not_pay_for_all(shell):
    recorded(shell, "/work/a", "/work/b", "/work/c")
    for limit in (1, 10):  # 10 is what it is without the option
        done = shell("process", "--limit", limit, "--all")
        assert done.code == 2 and "not allowed with" in done.err and not shell.claude.calls


def test_a_session_together_with_another_project_is_refused(shell):
    recorded(shell, "/work/shop", "/work/api")
    shell("config", "skip_projects", "api, shop")
    rows(shell("list"))
    for words in ([], ["--dry-run"], ["--no-summaries"], ["--force"]):
        done = shell("process", "--session", 1, "--project", "shop", *words)
        assert (done.code, done.out) == (2, "") and not shell.claude.calls, words
        assert re.search(r"session \w{8} belongs to -work-api, not to -work-shop\. Leave out --project", said(done)), words
    done = shell("process", "--session", 1, "--project", "api")  # its own
    assert done.code == 0 and "ok: -work-api/" in done.out and len(shell.claude.calls) == 1 and said(done).count("because you named it") == 1


@pytest.mark.parametrize("line, code, says", [
    ("query my api", 2, "unrecognized arguments: api"), ("query shop --help", 0, "usage: chronicle list"),
    ("query --project shop search T", 2, "unrecognized arguments: search T")])
def test_the_old_shortcut_for_a_project_ignores_nothing(shell, line, code, says):
    recorded(shell, "/work/shop", "/work/my-api")
    done = shell(*line.split())
    assert done.code == code and says in done.out + done.err and "Work in" not in done.out


def test_the_old_shortcut_for_a_project_honours_a_project_option(shell):
    recorded(shell, "/work/shop", "/work/my-api")
    row, = rows(shell("query", "shop", "--project", "my-api"))
    assert "Work in /work/my-api" in row


# --- Searching ---

@pytest.mark.parametrize("term", ["--no-verify", "-rf", "--full-path", "-f"])
def test_a_flag_can_be_looked_for(shell, term):
    shell.session("/work/shop", f"Never commit with {term} again")
    shell("process", "--no-summaries")
    assert "\n1 session." in shell("search", "--", term).out
    done = shell("search", term)
    assert "\n1 session." in done.out or f"-- {term}" in done.err


@pytest.mark.parametrize("words", [[""], [" "], ["--full", " "], ['" "'], ["--full", " ", '"  "']], ids=repr)
def test_a_search_for_nothing_is_refused(shell, words):
    recorded(shell, "/work/shop")
    old(shell, notes.WRITTEN)
    done = shell("search", *words)
    assert (done.code, done.out) == (2, "") and "there is nothing to look for" in done.err


@pytest.mark.parametrize("stored, typed", [("NFD", "NFC"), ("NFC", "NFD")])
@pytest.mark.parametrize("place", ["index", "full", "old"])
def test_accents_are_found_however_they_are_composed(shell, place, stored, typed):
    text = unicodedata.normalize(stored, "It printed café-fm.txt")
    if place == "old":
        recorded(shell, "/work/shop")
        old(shell, f"## Summary\n\n{text}\n")
    else:
        shell.session("/work/shop", text)
        shell("process", "--no-summaries")
    done = shell("search", *(["--full"] if place == "full" else []), unicodedata.normalize(typed, "café"))
    assert "\n1 session." in done.out


@pytest.mark.parametrize("place", ["index", "full", "old"])
@pytest.mark.parametrize("stored", ["FAILED  tests/unit.py", "FAILED tests/unit.py", "FAILED\n\ttests/unit.py"], ids=repr)
def test_words_that_stand_together_are_found_whatever_space_is_between_them(shell, place, stored):
    recorded(shell, "/work/web")
    if place == "old":
        old(shell, f"## Summary\n\nIt said {stored} twice.\n")
    else:
        session = shell.home.session(project="-work-shop")
        session.main.prompt("Run the tests")
        made, = session.main.reply(call("Bash", command="make   all"))
        session.main.result(made, stored, error=True)
        shell.settle(session, "/work/shop")
        shell("process", "--no-summaries")
        assert "\n1 session." in shell("search", "make   all").out and "\n1 session." in shell("search", "make all").out
    for typed in ("FAILED  tests/unit.py", "failed tests/unit.py", "FAILED\ttests/unit.py", '"FAILED   tests/unit.py"'):
        done = shell("search", *(["--full"] if place == "full" else []), typed)
        assert "\n1 session." in done.out and "FAILED tests/unit.py" in said(done), typed
    assert 'Nothing found for "tests/unit.py FAILED".' in shell("search", "tests/unit.py  FAILED").out


@pytest.mark.parametrize("place, stored, typed, shown", [(place, *words) for place in ("index", "full", "old") for words in (
    (unicodedata.normalize("NFD", "café-fm.txt"), "café", "café-fm.txt"), ("café-fm.txt", unicodedata.normalize("NFD", "CAFÉ"), "café-fm.txt"),
    ("die lange hauptstraße", "HAUPTSTRAßE", "lange hauptstraße"), ("die lange HAUPTSTRASSE", "hauptstrasse", "lange HAUPTSTRASSE"))] + [
    (place, "die lange hauptstraße", "HAUPTSTRASSE", "lange hauptstraße") for place in ("full", "old")])
def test_the_excerpt_shows_the_place_that_was_found(shell, place, stored, typed, shown):
    text = f"{'Straße ' * 40}{stored} {'and more ' * 40}"  # ß counts as two letters where case does not matter
    recorded(shell, "/work/web")
    if place == "old":
        old(shell, f"## Summary\n\n{text}\n")
    else:
        session = shell.home.session(project="-work-shop")
        session.main.prompt("List the files")
        made, = session.main.reply(call("Bash", command="ls"))
        session.main.result(made, text, error=place == "index")
        shell.settle(session, "/work/shop")
        shell("process", "--no-summaries")
    done = shell("search", *(["--full"] if place == "full" else []), typed)
    assert "\n1 session." in done.out
    assert shown in said(done) and len(done.out) < 500


def test_colours_in_what_a_command_printed_do_not_reach_the_terminal(shell):
    session = shell.home.session(project="-work-shop")
    session.main.prompt("Run the tests")
    for printed, failed in (("\x1b[32mpassed\x1b[0m \x1b]0;owned\x07marrows\x1b[2J", False), ("\x1b[31mfailed\x1b[0m\x9b2J leeks\x1b[", True)):
        made, = session.main.reply(call("Bash", command="pytest --color=yes"))
        session.main.result(made, printed, error=failed)
    shell.settle(session, "/work/shop")
    old(shell, "## Summary\n\nIt printed \x1b[2J\x1b]0;owned\x07radishes.\n")
    shell("process", "--no-summaries")
    for words in (["search", "--full", "marrows"], ["search", "--full", "leeks"], ["search", "leeks"], ["search", "radishes"], ["show", "dig bed"]):
        done = shell(*words)
        assert words[-1] in done.out or words[0] == "show" and "radishes" in done.out
        assert not re.search("[\x00-\x08\x0b-\x1f\x7f-\x9f]", done.out + done.err), words


# --- Comparing and showing ---

def test_comparing_claims_nothing_about_open_questions(shell):
    edits(shell, "/work/shop/src/app.py", prompt="Rotate the keys", hours=50)
    shell.claude.answer = WRITTEN
    shell("process")
    shell.claude.answer = WRITTEN | {"title": "Explain a hash", "open_items": [], "what_happened": []}
    shell.session("/work/shop", "What is a hash?", hours=30)
    shell.session("/work/shop", "And what is a salt?", hours=20)
    shell("process")
    rows(shell("list"))
    for number in (1, 2):
        done = shell("show", number, "--diff")
        assert done.code == 0 and not re.search("resolved|answered|settled|no longer open|continu", done.out, re.I)
    assert "- Who rotates the other keys?\n- Which region is next?" in shell("show", 3).out


def test_two_sessions_that_only_asked_something_are_not_said_to_share_files_or_decisions(shell):
    for hours, prompt in ((30, "What is a hash?"), (20, "And what is a salt?")):
        shell.session("/work/shop", prompt, hours=hours)
    shell("process", "--no-summaries")
    rows(shell("list"))
    done = shell("show", 1, "--diff")
    assert done.code == 0 and not re.search("files|decisions|same", done.out, re.I)


def test_a_file_is_the_same_whichever_tool_changed_it(shell):
    edits(shell, "/work/shop/src/app.py", "/work/shop/src/old.py", hours=30)
    edits(shell, "/work/shop/src/app.py", "/work/shop/src/new.py", hours=20, tool="Bash")
    shell("process", "--no-summaries")
    rows(shell("list"))
    text = shell("show", 1, "--diff").out
    assert "FILES CHANGED IN BOTH\n- /work/shop/src/app.py\n" in text
    assert "IN THE FIRST ONLY\n- /work/shop/src/old.py\n" in text and "IN THE SECOND ONLY\n- /work/shop/src/new.py\n" in text


def test_a_backtick_in_a_file_name_hides_no_other_file(shell):
    files = ["src/a`b.py", "src/api.py", "src/cli.py", "src/db `retry()`.py"]
    edits(shell, *(f"/work/shop/{file}" for file in files))
    edits(shell, "/work/shop/src/api.py", hours=10)
    shell("process", "--no-summaries")
    rows(shell("list"))
    shown = re.findall(r"^- (.*) \+1 −1$", shell("show", 2).out, re.M)
    assert [line.strip("`") for line in shown] == files
    compared = shell("show", 1, "--diff").out
    assert all(f"\n- /work/shop/{file}\n" in compared for file in files)


def test_every_paragraph_and_question_of_a_summary_is_shown(shell):
    shell.session("/work/shop")
    shell.claude.answer = WRITTEN
    shell("process")
    text = shell("show", "seeds").out
    assert "The keys were rotated. The migration was rolled back." in " ".join(text.split())
    assert "- Who rotates the other keys?\n- Which region is next?" in text


# --- What 0.12 wrote ---

def test_headings_in_the_log_of_an_old_session_are_not_decisions(shell):
    dug = old(shell, "## Summary\n\nDug.\n\n## Key decisions\n\n### Dig by hand\n")
    old(shell, "## Summary\n\nNothing was asked.\n", letter="0b", title="Nothing")
    assert "\n### Turn index\n" in dug.read_text("utf-8").partition("### Dig by hand\n")[2]
    shell("story", "shed")
    assert [[one["what"] for one in session["decisions"]] for session in told(shell)] == [["Dig by hand"], []]


def test_all_of_an_old_summary_is_told(shell, monkeypatch):
    old(shell, "## Summary\n\nThe keys were rotated.\n\nThe migration was rolled back.\n\n## Open questions\n\n- Which region?\n- When?\n\n")
    assert digest(shell, monkeypatch)["outcome"] == "The keys were rotated. The migration was rolled back."
    assert digest(shell, monkeypatch)["open_items"] == ["Which region?", "When?"]
    assert "The migration was rolled back." in shell("show", "0a0a0a0a").out


def test_an_old_question_with_a_line_break_is_told_whole(shell, monkeypatch):
    old(shell, "## Summary\n\nDug.\n\n## Open questions\n\n- Which beans,\nthe white or the brown ones?\n- How deep?\n\n")
    assert digest(shell, monkeypatch)["open_items"] == ["Which beans, the white or the brown ones?", "How deep?"]


@pytest.mark.parametrize("what, whole", [
    ("Move the version check into __init__", "Move the version check into __init__"),
    ("Rename the package to _core_", "Rename the package to _core_"),
    ("Move to another database _rejected_", "Move to another database (rejected)"),
    ("Rename the package to _core_ _deferred_", "Rename the package to _core_ (deferred)")])
def test_an_underscored_name_at_the_end_of_an_old_decision_is_no_status(shell, monkeypatch, what, whole):
    old(shell, f"## Summary\n\nDug.\n\n## Key decisions\n\n### {what}\n**Rationale**: It is clearer\n\n")
    assert [one["what"] for one in digest(shell, monkeypatch)["decisions"]] == [whole]


def test_records_from_before_0_10_belong_to_the_same_project(shell):
    old(shell, notes.WRITTEN, "/work/garden", key="-work-garden")  # up to 0.9.1 the first dash was kept
    old(shell, notes.WRITTEN, "/work/garden/beds", key="work-garden", letter="0b")
    old(shell, notes.WRITTEN, "/.work/garden", key="-work-garden", letter="0c")  # later
    recorded(shell, "/work/garden")
    assert len(rows(shell("list", "--project", "/work/garden"))) == 3
    assert len(rows(shell("list", "--project", "/.work/garden"))) == 1


def test_settings_that_an_old_version_wrote_by_itself_do_not_choose_the_model(shell):
    shell.chronicle.mkdir()
    (shell.chronicle / "config.json").write_text(json.dumps({  # the first run of 0.8.6 to 0.8.9 left this
        "processing_mode": "foreground", "concurrency": 5, "model": "opus", "poll_interval_seconds": 5, "quiet_minutes": 5,
        "scan_interval_minutes": 30, "max_retries": 3, "skip_projects": [], "fallback_model": "sonnet"}))
    shell.session("/work/shop")
    assert shell("process").code == 0
    args = shell.claude.calls[0]["args"]
    assert "--fallback-model" not in args and args[args.index("--model") + 1] != "opus"


# --- Files that move, vanish or cannot be read ---

def test_project_folders_behind_links_are_shown_like_others(shell):
    recorded(shell, "/work/shop", "/work/web")
    old(shell, notes.WRITTEN)
    elsewhere = shell.root / "notes"
    elsewhere.mkdir()
    for folder in ("sessions/-work-shop", "projects/work-shed"):
        moved = shutil.move(shell.chronicle / folder, elsewhere / folder.replace("/", "-"))
        (shell.chronicle / folder).symlink_to(moved)
    for _ in range(2):
        assert len(rows(shell("list"))) == 3
        assert "\n3 sessions." in shell("search", "work").out and "\n1 session." in shell("search", "spade").out
        assert "Work in /work/shop" in shell("search", "--full", "/work/shop").out
        assert "Work in /work/shop" in shell("show", "shop").out and "The bed is dug." in shell("show", "dig bed").out
        (shell.chronicle / "chronicle.db").unlink()  # the index is then made again from the folders
    assert shell("doctor", "--verify").code == 0


def test_reading_while_every_session_is_written_again(shell):
    recorded(shell, *(f"/work/{name}" for name in "abcdefgh"))
    rows(shell("list"))
    codes, done = [], threading.Event()

    def write():
        while not done.is_set():
            codes.append(shell("process", "--no-summaries", "--force").code)

    writer = threading.Thread(target=write)
    writer.start()
    try:
        for _ in range(4):
            for words in (["search", "--full", "work"], ["search", "work"], ["list"], ["show", 3], ["show", 3, "--diff", 4]):
                read = shell(*words)
                assert (read.code, read.err) == (0, ""), words
                assert "\n8 sessions." in read.out or words[0] != "search"
    finally:
        done.set()
        writer.join()
    assert set(codes) == {0}


def test_a_record_that_vanished_hides_no_other(shell):
    recorded(shell, "/work/a", "/work/b", "/work/c")
    shutil.rmtree(next((shell.chronicle / "sessions/-work-b").iterdir()))
    done = shell("search", "--full", "work")
    assert "\n2 sessions." in done.out and "one session cannot be searched" in done.err and "Traceback" not in done.err
    assert shell("list").code == shell("search", "work").code == shell("show", "work in /work/a").code == 0


def test_an_old_file_that_cannot_be_read_hides_no_other(shell):
    recorded(shell, "/work/shop")
    old(shell, notes.WRITTEN)
    old(shell, notes.WRITTEN, letter="0b").unlink()
    (shell.chronicle / "projects/work-shed/sessions/2031-01-01_1000_0b0b0b0b_dig.md").symlink_to(shell.root / "moved.md")
    listed = shell("list")
    assert "Work in /work/shop" in listed.out and "Dig a bed" in listed.out, listed.err
    searched = shell("search", "work")  # a word of the prompt in the new session, and of the folder in the old one
    assert "\n2 sessions." in searched.out and searched.err.count("one file of Chronicle 0.12 cannot be read: ") == 1
    shell("story", "shed")
    assert "Dig a bed" in (shell.chronicle / "stories/-work-shed/story.md").read_text()


# --- Settings and places ---

@pytest.mark.parametrize("name, value, allowed", [
    ("skip_projects", "secret", 'a list in brackets, such as ["garden"]'), ("skip_projects", [1], "a list in brackets"),
    ("daily_cap", "30", "a whole number of 0 or more, without quotes"), ("daily_cap", 1.5, "a whole number of 0 or more"),
    ("model", 5, 'the name of a model, such as "sonnet"'), ("effort", 2, "one of low, medium, high, xhigh, max"),
    ("summaries", "on", "true or false, without quotes"), ("session_titles", 1, "true or false")])
def test_a_setting_of_the_wrong_type_is_named_and_not_used(shell, name, value, allowed):
    recorded(shell, "/work/shop")
    (shell.chronicle / "config.json").write_text(json.dumps({name: value}))
    checked = shell("doctor")
    assert checked.code == 1 and f"PROBLEM settings {name} cannot be {value!r}" in said(checked) and "ok index 1 session" in said(checked)
    done = shell("process")
    assert done.code == 3 and f"{name} cannot be {value!r}, only {allowed}" in done.err and not shell.claude.calls


def test_settings_set_to_null_are_the_defaults(shell):
    shell.chronicle.mkdir()
    (shell.chronicle / "config.json").write_text('{"skip_projects": null, "daily_cap": null, "model": null}')
    shell.session("/work/shop")
    assert shell("doctor").code == 0 and "Wrote 1 summary" in shell("process").out


def test_settings_in_another_encoding_are_named_and_the_rest_is_checked(shell):
    recorded(shell, "/work/shop")
    (shell.chronicle / "config.json").write_bytes('{"skip_projects": ["é"]}'.encode("latin-1"))
    checked = shell("doctor")
    assert checked.code == 1 and "PROBLEM settings cannot read" in said(checked) and "ok sessions 1 session" in said(checked)
    done = shell("process")
    assert done.code == 3 and "Repair the file or delete it" in done.err and "Traceback" not in done.err
    assert len(rows(shell("list"))) == 1


def test_two_accounts_are_read_from_their_own_folders(shell):
    shell.session("/work/shop", "Paint the shop")
    (shell.root / "second").mkdir()
    other = Home(shell.root / "second")
    session = other.session(seed=77, project="-work-home")
    session.main.prompt("Clean the home")
    session.main.reply("Clean.")
    account = {"CLAUDE_CONFIG_DIR": str(other.root)}
    assert "Paint" in shell("process", "--no-summaries").out or "Paint" in shell("list").out
    assert "Clean" not in shell("list").out
    assert f"1 session of Claude Code in {other.root}/projects" in said(shell("doctor", env=account))
    assert "Recorded 1 session: 1 new." in shell("process", "--no-summaries", env=account).out
    assert shell("config", "session_titles", "on", env=account).code == 0
    assert "session-titles" in (other.root / "settings.json").read_text() and not (shell.home.root / "settings.json").exists()


def test_a_relative_home_does_not_give_each_folder_its_own_chronicle(shell):
    shell.session("/work/shop")
    for folder in ("a", "b"):
        (shell.root / folder).mkdir()
        for words in (("process",), ("list",), ("config", "summaries", "on"), ("doctor",), ("daemon",), ("uninstall",)):
            done = shell(*words, cwd=shell.root / folder, env={"CHRONICLE_HOME": "chronicle-data"})
            assert (done.code, done.out) == (3, "") and "Give it the whole path" in done.err, (words, done)
    assert shell("-h", env={"CHRONICLE_HOME": "chronicle-data"}).code == 0
    assert not shell.claude.calls and not list(shell.root.rglob("chronicle-data"))


# --- What the documents say, and the tests themselves ---

def test_documented_ways_to_install_work_as_written():
    texts = {path: path.read_text() for path in (REPO / "install.sh", *REPO.glob("*.md"), *REPO.glob("docs/**/*.md"))}
    for path, text in texts.items():
        assert not re.search(r"CHRONICLE_\w+=\S+\s+curl[^\n]*\|", text), f"{path}: the variable reaches curl and not the installer"
        assert not re.search(r"install\.sh[^\n]*&&\s*chronicle\s", text), f"{path}: ~/.local/bin may not be on PATH yet"
        assert not re.search(r"\|\s*(ba|z)?sh\b[^\n]*&&\s*chronicle\s", text), f"{path}: ~/.local/bin may not be on PATH yet"
    assert "bash install.sh [--version vX.Y.Z]" in texts[REPO / "install.sh"]


def test_running_the_tests_touches_nothing_of_the_person_who_runs_them(tmp_path):
    browser = tmp_path / "browser"
    browser.write_text(f"#!/bin/sh\necho \"$@\" >>{tmp_path}/opened\n")
    browser.chmod(0o755)
    own = {tmp_path / "home/.chronicle/config.json": '{"model": "opus"}', tmp_path / "data/config.json": '{"skip_projects": ["mine"]}',
           tmp_path / "data/events.jsonl": "{}\n", tmp_path / "claude/settings.json": '{"mine": 1}'}
    for file, text in own.items():
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
    env = os.environ | {"HOME": str(tmp_path / "home"), "CHRONICLE_HOME": str(tmp_path / "data"), "CLAUDE_CONFIG_DIR": str(tmp_path / "claude"),
                        "BROWSER": str(browser), "PYTHONDONTWRITEBYTECODE": "1"}
    before = notes.tree(tmp_path)
    tests = [*(f"tests/test_{name}.py" for name in ("capture_settings", "hook", "library", "install_hooks", "legacy")),
             *(f"tests/test_cli.py::test_{name}" for name in ("config", "story_and_insight", "open_starts_the_browser"))]
    done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:xdist", f"--basetemp={tmp_path}-inner", *tests],
                          cwd=REPO, env=env, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stdout[-3000:]
    assert notes.tree(tmp_path) == before and not (tmp_path / "opened").exists()


@pytest.mark.parametrize("entry", ["/", "//"])
def test_the_folder_that_holds_everything_leaves_out_every_project(shell, entry):
    shell("config", "summaries", "on")
    recorded(shell, "/work/garden", "/work/shop")
    assert "Left out by skip_projects: 2 of 2 projects (shop, garden)." in said(shell("config", "skip_projects", entry))
    assert "Skipped 2 sessions that the setting skip_projects keeps from Claude." in said(shell("process")) and not shell.claude.calls
