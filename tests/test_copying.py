"""`chronicle copy`: what stands in the new folder, what it is called, and what is refused."""
import errno
import os
import re
import shutil
import signal

import pytest

from chronicle import claude_cli, cli, copying, db, library, paths, record
from tests.support import sessions
from tests.support.library import home, stored  # noqa: F401
from tests.support.shell import Shell


@pytest.fixture
def shell(tmp_path):
    shell = Shell(tmp_path)
    shell.login = shell.session("/work/web", "Fix the login page", hours=30)
    shell.other = shell.session("/work/web", "Review the code", hours=20)
    shell.session("/work/shed", "Fix the roof", hours=10)
    shell("process", "--no-summaries")
    shell.out = shell.root / "to share"
    shell.out.mkdir()
    return shell


def said(done) -> str:
    return " ".join((done.out + done.err).split())


def below(folder) -> dict[str, bytes]:
    return {str(path.relative_to(folder)): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def test_a_project_is_copied_with_names_that_a_person_can_read(shell):
    before = below(shell.chronicle / "sessions")
    done = shell("copy", "web", shell.out)
    copy = shell.out / "web-sessions"
    assert done.code == 0 and re.fullmatch(rf"Copied 2 sessions of web \([\d.]+ [kM]B\) to:\n  {copy}\n", done.out)
    names = sorted(folder.name for folder in copy.iterdir())
    assert [name[10:] for name in names] == [f"-fix-the-login-page-{shell.login.id[:8]}", f"-review-the-code-{shell.other.id[:8]}"]
    assert all(re.fullmatch(r"\d{4}-\d\d-\d\d", name[:10]) for name in names)
    for name, session in zip(names, (shell.login, shell.other)):
        assert below(copy / name) == below(shell.chronicle / "sessions/web" / session.id)
        assert record.verify(copy / name) == []
    assert {path.stat().st_mode & 0o077 for path in (copy, *copy.rglob("*"))} == {0}
    assert [path.name for path in shell.out.iterdir()] == ["web-sessions"] and below(shell.chronicle / "sessions") == before


@pytest.mark.parametrize("how", ["number", "id", "title", "one word of a title"])
def test_a_session_is_copied(shell, how):
    shell("list")
    what = {"number": "3", "id": shell.login.id[:8], "title": "fix the login page", "one word of a title": "login"}[how]
    done = shell("copy", what, "to share")
    copy, = shell.out.iterdir()
    assert done.code == 0 and done.out.endswith(f"\n  {copy}\n") and "Copied 1 session (" in done.out
    assert copy.name.endswith(f"-fix-the-login-page-{shell.login.id[:8]}") and "Fix the login page" in (copy / "detail.html").read_text()


def test_the_project_of_this_folder_and_one_that_is_named_by_its_folder(shell):
    (shell.root / "api").mkdir()
    shell.settle(shell.home.session(project=re.sub("[^a-zA-Z0-9]", "-", str(shell.root / "api"))), hours=5)
    transcript, = shell.home.projects.glob("*-api/*.jsonl")
    transcript.write_text(f'{{"type":"user","cwd":"{shell.root}/api","message":{{"role":"user","content":"Hello"}}}}\n')
    shell("process", "--no-summaries")
    for what, cwd in ((".", shell.root / "api"), (shell.root / "api", shell.root), ("API", shell.root)):
        assert shell("copy", what, shell.out, cwd=cwd).code == 0 and (shell.out / "api-sessions").is_dir(), what
        shutil.rmtree(shell.out / "api-sessions")
    assert shell("copy", "web", ".", cwd=shell.out).code == 0 and (shell.out / "web-sessions").is_dir()


def test_nothing_is_overwritten(shell):
    (shell.out / "web-sessions").mkdir()
    (shell.out / "web-sessions/mine.txt").write_text("Mine.")
    done = shell("copy", "web", shell.out)
    assert done.code == 1 and f"{shell.out}/web-sessions is there already, and nothing is overwritten." in said(done)
    assert below(shell.out) == {"web-sessions/mine.txt": b"Mine."}


def test_what_is_refused_and_why(shell):
    (shell.root / "notes.txt").write_text("Mine.")
    for words, why in (
            (["web", "nowhere"], f"there is no folder {shell.root}/nowhere. Make it first, or name one that exists. A title of several words needs quotes"),
            (["login", "page"], f"there is no folder {shell.root}/page. "),
            (["fix", "the", "login", "page", shell.out], "A title or name of several words needs quotes"),
            (["web", "notes.txt"], f"{shell.root}/notes.txt is a file, not a folder"),
            (["web", shell.chronicle], "belongs to Chronicle itself"), (["web", shell.chronicle / "sessions/shed"], "belongs to Chronicle itself"),
            (["web"], "copy what, and where to? For example `chronicle copy 3 ~/Desktop`"), ([], "copy what, and where to?"),
            (["shed roof", shell.out], "no recorded session has a title with 'shed roof', and no project fits 'shed roof'. Recorded projects: "),
            (["fix", shell.out], "'fix' fits 2 sessions. Name one by its id:"),
            (["wor", shell.out], "no recorded session has a title with 'wor', and no project fits 'wor'."),  # a part of every path
            (["--all", shell.out], "No option and no project has this name"),
            (["/nowhere", shell.out], "no session of /nowhere is recorded"),
            (["/work/web/src", shell.out], "no session of /work/web/src is recorded")):
        done = shell("copy", *words)
        assert done.code == 2 and why in said(done), (words, said(done))
    assert list(shell.out.iterdir()) == [] and below(shell.root / "home/.chronicle/sessions/shed").keys() != set()


def test_a_name_that_begins_with_a_dash_keeps_its_place(shell):
    done = shell("copy", "-work-web", shell.out)
    assert done.code == 0 and (shell.out / "web-sessions").is_dir()
    assert "usage: chronicle copy" in shell("copy", "--help").out


def test_a_title_with_a_slash_is_no_folder(shell):
    """From inside a project, a folder that is not there would mean the project around it."""
    (shell.root / "api").mkdir()
    folder = str(shell.root / "api")
    slashed = shell.session(folder, "Fix src/api", hours=5)
    shell.session(folder, "A private log", hours=4)
    shell("process", "--no-summaries")
    done = shell("copy", "Fix src/api", shell.out, cwd=folder)
    assert done.code == 0 and "Copied 1 session (" in done.out and [one.name[11:] for one in shell.out.iterdir()] == [f"fix-src-api-{slashed.id[:8]}"]


def test_the_folder_that_process_tells_of_can_be_named(shell):
    where = said(shell("process", "--session", shell.login.id, "--no-summaries")).partition("Saved in: ")[2]
    for number, (what, cwd) in enumerate(((where, shell.root), (".", where))):
        (shell.out / str(number)).mkdir()
        done = shell("copy", what, shell.out / str(number), cwd=cwd)
        assert "Copied 1 session (" in done.out and len(list((shell.out / str(number)).glob(f"*-{shell.login.id[:8]}"))) == 1, done.err
    page = f"{where}/detail.html"  # as `chronicle show` prints it
    (shell.out / "page").mkdir()
    assert "Copied 1 session (" in shell("copy", page, shell.out / "page").out
    assert "Copied 2 sessions of web" in shell("copy", ".", shell.out, cwd=shell.chronicle / "sessions/web").out
    missing = shell("copy", f"{shell.chronicle}/sessions/web/nothing", shell.out)
    assert missing.code == 2 and f"{shell.chronicle}/sessions/web/nothing is not the folder of a session" in said(missing)


def test_of_two_folders_with_one_name_of_claude_codes_only_the_one_that_was_named_is_copied(shell):
    """What is copied may be given to somebody."""
    shell.session("/work/my-api", "Plan the public one", hours=8)
    shell.session("/work/my_api", "A private note", hours=7)
    shell("process", "--no-summaries")
    for number, (what, count, called) in enumerate((("/work/my-api", 1, "my-api"), ("my-api", 1, "my-api"), ("my_api", 1, "my_api"), ("-work-my-api", 2, None))):
        (into := shell.out / str(number)).mkdir()
        done = shell("copy", what, into)
        copy, = into.iterdir()
        assert done.code == 0 and f"Copied {count} session" in done.out and len(list(copy.iterdir())) == count, what
        if called:
            assert copy.name == f"{called}-sessions" and f" of {called} (" in done.out
            assert copy.joinpath(next(copy.iterdir())).name.startswith("20") and ("private" in next(copy.iterdir()).name) == (called == "my_api")


def test_the_sessions_of_another_folder_do_not_stand_in_for_those_that_are_not_recorded(shell):
    shell.session("/work/my_api", "A private note", hours=7)
    shell("process", "--no-summaries")
    shell.session("/work/my-api", "Plan the public one", hours=2)
    for what in ("my-api", "/work/my-api"):
        done = shell("copy", what, shell.out)
        assert done.code == 2 and f"no session of {what} is recorded, only of /work/my_api" in said(done) and list(shell.out.iterdir()) == []
    assert "Copied 1 session of my_api (" in shell("copy", "my_api", shell.out).out


def test_a_name_that_was_chosen_for_claude_code_does_not_mix_folders(shell):
    for folder, hours in (("/work/public", 8), ("/work/private", 7)):
        session = shell.home.session(project="tenant")
        session.main.prompt(f"Work in {folder}")
        session.main.reply("Done.")
        shell.settle(session, folder, hours)
    shell("process", "--no-summaries")
    assert "Copied 1 session of public" in shell("copy", "/work/public", shell.out).out
    assert "Copied 2 sessions of tenant" in shell("copy", "tenant", shell.out).out


def test_a_project_that_is_named_but_not_recorded_gives_no_other_session_that_has_the_word(shell):
    shell.session("/work/login", "Start", hours=2)
    done = shell("copy", "login", shell.out)
    assert done.code == 2 and "no session of login is recorded yet." in said(done) and list(shell.out.iterdir()) == []
    shell("config", "skip_projects", "/work/login")
    assert "nothing of login is recorded, because the setting skip_projects leaves it out" in said(shell("copy", "login", shell.out))


def test_a_project_that_is_called_by_a_number(shell):
    shell.session("/work/days/07", "Solve the seventh", hours=2)
    shell("process", "--no-summaries")
    shell("list")
    assert "Copied 1 session of 07 (" in shell("copy", "07", shell.out).out
    assert "Copied 1 session (" in shell("copy", "2", shell.out).out
    assert "number 77 is not in the last list" in shell("copy", "77", shell.out).err


def test_a_folder_that_is_there_is_no_title(shell):
    """Many titles have a dot in them."""
    shell.session("/work/web", "Update README.md with api/orders", hours=3)
    shell("process", "--no-summaries")
    (shell.root / "blog/api").mkdir(parents=True)
    for what in (".", "..", "api/", "./api"):
        done = shell("copy", what, shell.out, cwd=shell.root / "blog")
        assert done.code == 2 and "is recorded" in done.err and list(shell.out.iterdir()) == [], (what, done.out)


def test_only_what_is_in_a_folder_below_sessions_is_copied_from_it(shell):
    (chosen := shell.chronicle / "sessions/to share").mkdir()
    (shell.chronicle / "sessions/web" / shell.login.id).rename(chosen / shell.login.id)
    assert "Copied 1 session of to share (" in shell("copy", chosen, shell.out).out
    assert [one.name[-8:] for one in (shell.out / "to share-sessions").iterdir()] == [shell.login.id[:8]]


def test_dots_lead_where_the_shell_would_go(shell):
    (shell.root / "disk/inside").mkdir(parents=True)
    (shell.root / "linked").symlink_to(shell.root / "disk/inside")
    assert shell("copy", "web", "linked/..").code == 0 and (shell.root / "disk/web-sessions").is_dir()


def test_a_project_that_is_not_recorded_yet(shell):
    shell.session("/work/new", "Start")
    done = shell("copy", "new", shell.out)
    assert done.code == 2 and "`chronicle process --project new --no-summaries` records it" in said(done)


# --- Inside ---

@pytest.fixture
def out(tmp_path):
    (tmp_path / "out").mkdir()
    return tmp_path / "out"


def test_what_is_not_masked_yet_and_what_is_only_begun_stay_behind(home, out):  # noqa: F811
    session = sessions.small(home)
    library.scan()
    directory = stored(session.id)
    (directory / "pending/tmp").mkdir(parents=True)
    (directory / "pending/tmp/b1.output").write_text("password")
    paths.temp_name(directory / paths.SUMMARY_NAME).write_text("half")
    (directory / "my notes.md").write_text("Mine.")
    (out / "elsewhere.md").write_text("Kept elsewhere.")
    (directory / "linked.md").symlink_to(out / "elsewhere.md")
    (directory / ".#summary.md").symlink_to("nowhere")
    (directory / "round and round").symlink_to("..")
    (directory / "also").symlink_to("pending")
    (directory / "also.output").symlink_to("pending/tmp/b1.output")
    assert copying.copy(session.id, str(out)) == 0
    copy, = (path for path in out.iterdir() if path.is_dir())
    assert {path.name for path in copy.iterdir()} == {"detail.html", "summary.md", "record.jsonl.gz", "files", "my notes.md", "linked.md"}
    assert not (copy / "linked.md").is_symlink() and (copy / "linked.md").read_text() == "Kept elsewhere."
    assert (copy / "my notes.md").stat().st_mtime == (directory / "my notes.md").stat().st_mtime


def test_sessions_with_ids_that_begin_alike_do_not_get_into_one_folder(home, out):  # noqa: F811
    for _ in range(2):
        sessions.small(home)
    for number, path in enumerate(sorted(home.projects.glob("*/*.jsonl"))):
        path.rename(path.with_name(f"5e81c0d4-000{number}-4000-8000-000000000000.jsonl"))
    library.scan()
    assert copying.copy("garden", str(out)) == 0
    assert len(list((out / "garden-sessions").iterdir())) == 2


@pytest.mark.parametrize("trouble", ["full disk", "Ctrl-C", "Ctrl-C twice", "Ctrl-C at the last file", "a file that cannot be read"])
def test_a_copy_is_whole_or_not_there(home, out, monkeypatch, capsys, trouble):  # noqa: F811
    for _ in range(3):
        sessions.small(home)
    library.scan()
    copyfile, done = shutil.copyfile, []
    files = sum(path.is_file() for path in paths.sessions_dir().rglob("*"))

    def limited(source, target):
        if len(done) == (files - 1 if "last" in trouble else 4):
            if "Ctrl-C" in trouble:
                for _ in range(2 if "twice" in trouble else 1):
                    os.kill(os.getpid(), signal.SIGINT)
            else:
                number = errno.ENOSPC if trouble == "full disk" else errno.EACCES
                raise OSError(number, os.strerror(number), str(source), None, str(target))
        done.append(target)
        return copyfile(source, target)
    monkeypatch.setattr(shutil, "copyfile", limited)
    code = cli.main(["copy", "garden", str(out)])
    told = capsys.readouterr()
    assert list(out.iterdir()) == [] and "Copied" not in told.out
    assert not 0 < signal.getitimer(signal.ITIMER_REAL)[0] < 60  # else a second Ctrl-C ends the command while it cleans up
    if "Ctrl-C" in trouble:
        assert code == 130 and told.out == "Stopped. Nothing was copied.\n"
    else:
        assert code == 1
    if trouble == "full disk":
        assert f"the disk is full, so nothing can be stored in {out} " in told.err and ".tmp" not in told.err


def test_a_folder_that_cannot_be_written_to(home, out, capsys):  # noqa: F811
    sessions.small(home)
    library.scan()
    out.chmod(0o500)
    assert cli.main(["copy", "garden", str(out)]) == 1
    out.chmod(0o700)
    assert f"cannot write to {out}: " in capsys.readouterr().err


def test_a_session_whose_files_are_missing_is_told_of(home, out, capsys):  # noqa: F811
    gone, there = sessions.small(home), sessions.small(home)
    library.scan()
    shutil.rmtree(stored(gone.id))
    assert cli.main(["copy", "garden", str(out)]) == 1
    told = capsys.readouterr()
    assert "Copied 1 session of garden" in told.out and "the files of 1 session are missing" in told.err
    assert cli.main(["copy", gone.id, str(out)]) == 1 and "Copied" not in capsys.readouterr().out
    assert [path.name for path in out.iterdir()] == ["garden-sessions"]


@pytest.mark.parametrize("title, name", [
    ("Fix the login page", "fix-the-login-page"), ("  What's new, in `v1.2/3`?\n", "what-s-new-in-v1-2-3"), ("", ""), ("...", ""),
    ("家計簿を直す", "家計簿を直す"), ("বাংলা লেখা", "বাংলা-লেখা"), ("Zoë's Café", "zoë-s-café"),
    ("word " * 40, "-".join(["word"] * 12)), ("x" * 100, "x" * 60), ("家" * 100, "家" * 60), ("🌱" * 100, "🌱" * 50)])
def test_what_the_folder_of_a_session_is_called(title, name):
    session = db.Stored("5e81c0d4-0000-4000-8000-000000000000", "-work-web", title=title, ended_at="2031-03-02T12:00:00Z")
    assert copying._name(session) == "-".join(filter(None, ("2031-03-02", name, "5e81c0d4")))
    assert copying._name(db.Stored(session.id, "-work-web", title=title)) == "-".join(filter(None, (name, "5e81c0d4")))
    assert len(copying._name(session).encode()) < 230
