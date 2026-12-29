"""The folders below sessions/ and stories/: what they are called, and how those that have Claude Code's names get their own."""
import contextlib
import re
import shutil
import threading
import unicodedata
from pathlib import Path

import pytest

from chronicle import claude_cli, db, gate, insight, library, locks, paths, projects, settings, sources, story, summary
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


def test_a_project_without_a_folder_of_its_own_keeps_its_story(home):
    garden, shed = scanned(home, "/work/garden", "/work/shed")
    stored(shed.id).rename(paths.sessions_dir() / "garden" / shed.id)
    first = [story.write(project).path for project in (GARDEN, SHED)]
    assert first[0] != first[1] and [story.write(project).path for project in (GARDEN, SHED)] == first
    assert garden.id in first[0].read_text() and shed.id in first[1].read_text()


def test_what_was_written_about_a_project_that_is_gone_is_not_taken_for_that_of_another(home):
    old, = scanned(home, "/old/garden")
    written = story.write("-old-garden").path
    library.remove([old.id])
    new, = scanned(home, "/work/garden")
    assert (written.parent.name, stored(new.id).parent.name) == ("garden", "work-garden")
    library.restore(old.id)
    assert stored(old.id).parent.name == "garden" and story.write("-old-garden").path == written


def test_output_that_is_saved_before_the_first_recording_does_not_split_a_project(home):
    made = [in_folder(home, "/work/garden") for _ in range(3)]
    for session in made:
        session.task_output("b1", "drip drip")
    library.scan()
    assert names() == {"garden"} and {row.project for row in rows()} == {GARDEN} and len(rows()) == 3


def test_projects_of_one_name_get_two_folders_when_their_output_is_saved_first(home):
    for folder in ("/work/api", "/old/api"):
        in_folder(home, folder).task_output("b1", "drip drip")
    library.scan()
    assert len(names()) == 2 and {library.folder(project) for project in ("-work-api", "-old-api")} == names()


def test_output_that_was_saved_of_a_session_that_is_left_out_is_not_recorded(home, monkeypatch):
    """Only the place where it was saved tells the project, once Claude Code has deleted the rest."""
    session = in_folder(home, "/work/garden")
    output = session.task_output("b1", "a secret of the garden")
    with monkeypatch.context() as patched:
        patched.setattr(library, "_capture", lambda *_: None)  # as if Chronicle had been killed after it had saved the output
        library.scan()
    directory = stored(session.id)
    assert [path.name for path in directory.iterdir()] == ["pending"]
    shutil.rmtree(home.projects)
    home.projects.mkdir()
    shutil.rmtree(home.tasks)
    settings.save("skip_projects", ["/work/garden"])
    assert library.scan().results == [] and not (directory / paths.RECORD_NAME).exists() and rows() == []


def test_a_session_keeps_its_first_project_when_two_scans_meet(home, monkeypatch):
    """The later one had looked before the session was stored, and Claude Code has moved it since."""
    session = in_folder(home, "/work/shed")
    session.main.path.parent.rename(home.projects / GARDEN)
    seen_before = sources.discover()
    (home.projects / GARDEN).rename(home.projects / SHED)
    library.scan()
    (home.projects / SHED).rename(home.projects / GARDEN)
    with open(home.projects / GARDEN / session.main.path.name, "a") as transcript:
        transcript.write('{"type":"mode","mode":"plan"}\n')
    monkeypatch.setattr(library, "discover", lambda only=None: seen_before)
    assert [(result.status, result.project) for result in library.scan().results] == [("updated", SHED)]
    assert [row.project for row in rows()] == [SHED]


def test_a_summary_is_stored_although_its_folder_got_another_name_meanwhile(home, monkeypatch):
    session, = scanned(home, "/work/garden")
    directory = stored(session.id)

    def answers(*_, **__):
        directory.parent.rename(paths.sessions_dir() / "plot")
        return gate.Reply(claude_cli.Outcome.OK, {"title": "Beds", "outcome": "Dug.", "what_happened": [], "decisions": [], "open_items": []},
                          model="example", calls=1)
    monkeypatch.setattr(gate, "ask", answers)
    assert library.summarize(directory).state == "ok"
    assert summary.read(stored(session.id))["title"] == "Beds" and rows()[0].summary.state == "ok"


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
    written[0].write_text(f"{written[0].read_text()}cp /backup/sessions/-work-my-beds/ usb; [mine](../../sessions/my%20beds/{made[1].id}/summary.md)\n")
    (paths.sessions_dir() / "my beds/notes.txt").write_text("Mine.")
    for name in ("my beds", "shed"):
        (paths.sessions_dir() / name / ".DS_Store").touch()  # Finder leaves one in each folder that it shows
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

    with monkeypatch.context() as patched:
        patched.setattr(Path, "rename", lambda *given: (cut_off(), rename(*given))[1])
        patched.setattr(paths, "write_atomic", lambda *given: (cut_off(), write(*given))[1])
        if ends == "killed":
            with pytest.raises(KeyboardInterrupt):
                library.scan()
        else:
            assert library.scan().results == []  # what can be recorded is recorded all the same
    assert len(steps) >= step + 1
    for session in made:
        assert library.place(session.id, "").joinpath(paths.RECORD_NAME).exists()  # it is found at any moment
    assert library.scan().results == [] and is_as_now(made, texts)


def test_a_session_that_the_user_also_has_elsewhere_stays_the_one_that_is_used(home):
    """Another name could put the copy first, which may be older."""
    session, other = scanned(home, "/work/garden", "/work/shed")
    as_before("garden", "shed")
    shutil.copytree(paths.sessions_dir() / GARDEN, paths.sessions_dir() / "backup")
    library.scan()
    assert names() == {GARDEN, "backup", "shed"} and library.place(session.id, GARDEN).parent.name == GARDEN


def test_two_processes_that_begin_at_once_rename_a_folder_only_once(before, monkeypatch):
    """The slower one had looked before the other one was done."""
    made, texts = before
    late = library._after_installation

    @contextlib.contextmanager
    def after_the_other():
        monkeypatch.setattr(library, "_after_installation", late)
        library._name_folders()
        yield
    monkeypatch.setattr(library, "_after_installation", after_the_other)
    assert library.scan().results == [] and is_as_now(made, texts)


def test_while_the_disk_with_a_folder_is_away_its_project_goes_on_elsewhere(home, tmp_path):
    session, = scanned(home, "/work/garden")
    (disk := tmp_path / "disk").mkdir()
    folder = (paths.sessions_dir() / "garden").rename(disk / "garden")
    (paths.sessions_dir() / "garden").symlink_to(folder)
    disk.rename(tmp_path / "away")
    later = in_folder(home, "/work/garden")
    assert (later.id, "new") in [(result.id, result.status) for result in library.scan(only=later.id).results]
    assert stored(later.id).parent.name == "work-garden"
    (tmp_path / "away").rename(disk)
    assert library.scan().results == [] and stored(session.id).parent.name == "garden"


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


def test_a_story_of_a_project_that_is_gone_is_not_replaced_when_a_folder_gets_its_name(home):
    old, = scanned(home, "/old/garden")
    written = story.write("-old-garden").path
    written.write_text(written.read_text() + "My own note.\n")
    library.remove([old.id])
    silent = home.session(project=GARDEN)
    silent.main.note("mode", mode="normal")
    library.scan()
    scanned(home, "/work/garden")
    library.scan()
    assert names() == {"work-garden"} and story.write(GARDEN).path.parent.name == "work-garden"
    assert "My own note." in written.read_text()


def test_a_folder_that_could_not_be_renamed_keeps_its_story_from_another_project(home, monkeypatch):
    old, = scanned(home, "/old/garden")
    scanned(home, "/work/garden")
    written = story.write("-old-garden").path
    written.write_text(written.read_text() + "My own note.\n")
    assert written.parent.name == "garden"
    for top in (paths.sessions_dir(), paths.stories_dir()):
        (top / "garden").rename(top / "-old-garden")
    (paths.sessions_dir() / "work-garden").rename(paths.sessions_dir() / GARDEN)
    rename = Path.rename

    def refused(path, target):
        if path == paths.sessions_dir() / "-old-garden":
            raise PermissionError(13, "not now")
        return rename(path, target)
    with monkeypatch.context() as patched:
        patched.setattr(Path, "rename", refused)
        library.scan()
    assert names() == {"-old-garden", "work-garden"}
    assert story.write(GARDEN).path.parent.name == "work-garden"
    library.scan()
    assert names() == {"garden", "work-garden"} and "My own note." in written.read_text() and old.id in written.read_text()
    assert story.write("-old-garden").path == written and "My own note." in written.read_text()


def test_a_story_that_was_written_before_the_renaming_went_on_does_not_stop_it(home, monkeypatch):
    session, = scanned(home, "/work/garden")
    story.write(GARDEN)
    as_before("garden")
    rename = Path.rename
    with monkeypatch.context() as patched:
        patched.setattr(Path, "rename", lambda path, target: rename(path, target) if path.parent == paths.stories_dir() else 1 / 0)
        with pytest.raises(ZeroDivisionError):
            library.scan()
    assert story.write(GARDEN).path.parent.name == GARDEN
    library.scan()
    assert names() == {"garden"} and session.id in (paths.stories_dir() / "garden/story.md").read_text()


def test_a_program_folder_that_cannot_be_opened_does_not_stop_the_recording(home):
    scanned(home, "/work/garden")
    as_before("garden")
    paths.make_dir(paths.runtime_dir()).chmod(0)
    try:
        scanned(home, "/work/shed")
    finally:
        paths.runtime_dir().chmod(0o700)
    assert len(rows()) == 2 and names() == {GARDEN, "shed"}
