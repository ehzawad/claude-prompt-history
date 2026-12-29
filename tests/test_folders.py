"""The folders below sessions/ and stories/: what they are called, and how those that have Claude Code's names get their own."""
import re
import shutil
import threading
import unicodedata
from pathlib import Path

import pytest

from chronicle import db, insight, library, locks, paths, projects, story
from tests.support import sessions
from tests.support.library import home, rows, stored  # noqa: F401

GARDEN, SHED = "-work-garden", "-work-shed"


@pytest.mark.parametrize("project, folder, taken, name", [
    ("-work-api", "/work/api", [], "api"),
    ("-work-api", "/work/api", ["shed"], "api"),
    ("-work-api", "/work/api", ["API"], "work-api"),
    ("-work-api", "/work/api", ["api", "work-api"], "api-2"),
    ("-work-api", "/work/api", ["api", "Work-API", "api-2"], "api-3"),
    ("-api", "/api", ["api"], "api-2"),
    ("-", "/", [], "project"),
    ("-work--config", "/work/.config", [], "config"),
    ("-work---x", "/work/--x", [], "x"),
    ("-work-my-api", "/work/my api", [], "my api"),
    ("-work-my-api", "/work/my\napi", [], "my-api"),
    ("-work----", "/work/家計簿", [], "家計簿"),
    ("-work-caf-", f"/work/{unicodedata.normalize('NFD', 'café')}", [], "café"),
    ("-work-caf-", f"/work/{unicodedata.normalize('NFD', 'café')}", ["CAFÉ"], "work-café"),
    ("tenant-1", "/work/api", [], "tenant-1"),  # a name that somebody chose for Claude Code
    ("-work-api", "", [], "-work-api")])  # nobody knows yet where that is
def test_what_a_folder_is_called(project, folder, taken, name):
    assert projects.name_for_folder(project, [folder], taken) == name


def test_a_very_long_name_fits_into_a_file_system():
    long = "家" * 80
    name = projects.name_for_folder(paths.project_of(f"/work/{long}"), [f"/work/{long}"], [])
    assert long.startswith(name) and 190 < len(name.encode()) <= 200


def scanned(home, *folders: str) -> list[sessions.Session]:
    made = [in_folder(home, folder) for folder in folders]
    library.scan()
    return made


def in_folder(home, folder: str) -> sessions.Session:
    session = sessions.small(home, project=paths.project_of(folder))
    session.main.path.write_text(session.main.path.read_text().replace('"cwd":"/work/garden"', f'"cwd":"{folder}"'))
    return session


def names() -> set[str]:
    return {directory.name for directory in paths.sessions_dir().iterdir()}


def test_each_project_has_a_folder_of_its_own_and_keeps_it(home):
    first, second, third = scanned(home, "/work/api", "/old/api", "/new/API")
    assert len(names()) == 3 and "api" in {name.casefold() for name in names()}
    assert names() < {"api", "API", "work-api", "old-api", "new-API"}
    where = {one.id: stored(one.id).parent for one in (first, second, third)}
    for folder, session in (("/work/api", first), ("/old/api", second), ("/new/API", third)):
        later, = scanned(home, folder)
        assert stored(later.id).parent == where[session.id]
    assert {row.project for row in rows()} == {"-work-api", "-old-api", "-new-API"}


def test_a_project_goes_on_in_the_folder_that_the_user_renamed(home):
    session, = scanned(home, "/work/garden")
    stored(session.id).parent.rename(paths.sessions_dir() / "my beds")
    later, = scanned(home, "/work/garden")
    assert names() == {"my beds"} and stored(later.id).parent.name == "my beds"
    assert library.folder(GARDEN) == "my beds" and {row.project for row in rows()} == {GARDEN}


def test_one_session_that_the_user_put_aside_takes_no_other_along(home):
    garden = scanned(home, "/work/garden", "/work/garden", "/work/garden")
    (paths.sessions_dir() / "important").mkdir()
    stored(garden[2].id).rename(paths.sessions_dir() / "important" / garden[2].id)
    later, = scanned(home, "/work/garden")
    assert stored(later.id).parent.name == "garden"


def test_a_folder_with_sessions_of_two_projects_is_of_neither(home):
    """Or both would write their story into the same file."""
    garden, shed = scanned(home, "/work/garden", "/work/shed")
    stored(shed.id).rename(paths.sessions_dir() / "garden" / shed.id)
    assert (library.folder(GARDEN), library.folder(SHED)) == ("work-garden", "shed")
    assert library.scan().results == [] and library.place(garden.id, GARDEN) == paths.sessions_dir() / "garden" / garden.id


def test_what_was_written_about_a_project_that_is_gone_is_not_taken_for_that_of_another(home):
    paths.make_dir(paths.stories_dir() / "garden")
    session, = scanned(home, "/work/garden")
    assert stored(session.id).parent.name == "work-garden"


def test_output_that_is_saved_before_the_first_recording_does_not_split_a_project(home):
    made = [in_folder(home, "/work/garden") for _ in range(3)]
    for session in made:
        session.task_output("b1", "drip drip")
    library.scan()
    assert names() == {"garden"} and {row.project for row in rows()} == {GARDEN} and len(rows()) == 3


def test_a_project_gets_its_name_as_soon_as_a_session_tells_where_it_is(home):
    silent = home.session(project=GARDEN)
    silent.main.note("mode", mode="normal")
    library.scan()
    assert names() == {GARDEN}
    scanned(home, "/work/garden")
    library.scan()
    assert names() == {"garden"} and len(list((paths.sessions_dir() / "garden").iterdir())) == 2


# --- What versions before 1.5 left ---

def as_before(*folders: str) -> None:
    """Give these folders the names that they had then, and what was written about them the links."""
    files = [file for file in paths.stories_dir().rglob("*.*") if file.is_file()]
    for name in folders:
        old = f"-work-{name.replace(' ', '-')}"
        quoted = name.replace(" ", "%20")
        for file in files:
            file.write_text(file.read_text().replace(f"/sessions/{quoted}/", f"/sessions/{old}/").replace(f'"{quoted}/story.md"', f'"{old}/story.md"'))
    for name in folders:
        for top in (paths.sessions_dir(), paths.stories_dir()):
            if (top / name).exists():
                (top / name).rename(top / f"-work-{name.replace(' ', '-')}")


@pytest.fixture
def before(home):
    """Two projects with what earlier versions wrote about them: their files, by the path that each has now."""
    made = scanned(home, "/work/my beds", "/work/my beds", "/work/shed")
    written = [story.write("-work-my-beds").path, insight.write("-work-my-beds").path, insight.write(None).path]
    for page, up in ((written[1], "../.."), (written[2], "..")):  # as for a session in which Claude worked for a minute or more
        page.write_text(f'{page.read_text()}<a href="{up}/sessions/my%20beds/{made[0].id}/detail.html">Dig the beds</a>\n')
    (paths.sessions_dir() / "my beds/notes.txt").write_text("Mine.")
    texts = {path: path.read_text() for path in written}
    assert "../../sessions/my%20beds/" in texts[written[0]] and '"my%20beds/story.md"' in texts[written[2]]
    as_before("my beds", "shed")
    assert names() == {"-work-my-beds", SHED} and "%20" not in written[2].read_text()
    return made, texts


def is_as_now(made, texts) -> bool:
    assert {path.name for path in paths.stories_dir().iterdir()} == {"my beds", "insight.html"}
    assert {path: path.read_text() for path in texts} == texts
    assert [stored(session.id).parent.name for session in made] == ["my beds", "my beds", "shed"]
    assert (paths.sessions_dir() / "my beds/notes.txt").read_text() == "Mine."
    assert {row.project for row in rows()} == {"-work-my-beds", SHED} and len(rows()) == 3
    for path in texts:
        links = re.findall(r'(?:^\[\w+\]: |href=")([^\s"#]+)', texts[path], re.M)
        assert links and all((path.parent / link.replace("%20", " ")).is_file() for link in links), path
    return names() == {"my beds", "shed"}


def test_folders_with_claude_codes_names_get_their_own(before):
    made, texts = before
    with db.connect() as conn:
        conn.execute("INSERT INTO meta VALUES ('mine', 'stays')")
    assert library.scan().results == [] and is_as_now(made, texts)
    assert library.index(db.get_meta, "mine") == "stays"
    assert library.scan().results == [] and is_as_now(made, texts)


def test_the_first_look_of_a_new_version_and_a_dry_run_rename_nothing(before):
    from chronicle import daemon, process
    daemon.first_look()
    process.run(process.Wanted(limit=0), dry_run=True)
    assert names() == {"-work-my-beds", SHED}


@pytest.mark.parametrize("ends", ["killed", "refused"])
@pytest.mark.parametrize("step", range(6))
def test_what_was_cut_off_while_folders_were_renamed_is_finished(before, monkeypatch, step, ends):
    made, texts = before
    steps, rename, write = [], Path.rename, paths.write_atomic

    def cut_off(*_) -> None:
        steps.append(1)
        if len(steps) == step + 1:
            raise KeyboardInterrupt if ends == "killed" else PermissionError(13, "not now")

    monkeypatch.setattr(Path, "rename", lambda *given: (cut_off(), rename(*given))[1])
    monkeypatch.setattr(paths, "write_atomic", lambda *given: (cut_off(), write(*given))[1])
    if ends == "killed":
        with pytest.raises(KeyboardInterrupt):
            library.scan()
    else:
        assert library.scan().results == []  # what can be recorded is recorded all the same
    monkeypatch.undo()
    assert len(steps) >= step + 1
    for session in made:
        assert library.place(session.id, "").joinpath(paths.RECORD_NAME).exists()  # it is found at any moment
    assert library.scan().results == [] and is_as_now(made, texts)


@pytest.fixture(autouse=True)
def _the_same_places(home, monkeypatch, tmp_path):  # noqa: F811
    """monkeypatch.undo() above must not lead anybody to the user's own folders."""
    import os
    values = {name: os.environ[name] for name in ("HOME", "CHRONICLE_HOME", "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_TMPDIR")}
    undo = monkeypatch.undo

    def undo_and_stay():
        undo()
        for name, value in values.items():
            monkeypatch.setenv(name, value)
    monkeypatch.undo = undo_and_stay


def test_a_session_that_the_user_also_has_elsewhere_stays_the_one_that_is_used(home):
    """Another name could put the copy first, which may be older."""
    session, other = scanned(home, "/work/garden", "/work/shed")
    as_before("garden", "shed")
    shutil.copytree(paths.sessions_dir() / GARDEN, paths.sessions_dir() / "backup")
    library.scan()
    assert names() == {GARDEN, "backup", "shed"} and library.place(session.id, GARDEN).parent.name == GARDEN


def test_nothing_is_renamed_while_an_installation_could_still_go_back(home):
    session, = scanned(home, "/work/garden")
    as_before("garden")
    paths.make_dir(paths.runtime_dir())
    with locks.program_lock() as alone:
        assert alone
        scan = threading.Thread(target=library.scan)
        scan.start()
        scan.join(1)
        assert scan.is_alive() and names() == {GARDEN}
    scan.join(20)
    assert not scan.is_alive() and names() == {"garden"}


def test_a_story_goes_where_the_project_is_when_it_is_done(home, monkeypatch):
    session, = scanned(home, "/work/garden")
    tell = story._sessions

    def renamed_meanwhile(project):
        found = tell(project)
        if (paths.sessions_dir() / "garden").exists():
            (paths.sessions_dir() / "garden").rename(paths.sessions_dir() / "plot")
        return found
    monkeypatch.setattr(story, "_sessions", renamed_meanwhile)
    written = story.write(GARDEN).path
    assert written == paths.stories_dir() / "plot/story.md" and f"../../sessions/plot/{session.id}/" in written.read_text()
