import os
import shutil

import pytest

from chronicle import paths, record, sources
from tests.support import sessions


@pytest.fixture
def home(tmp_path):
    return sessions.Home(tmp_path)


def found(home):
    return sources.discover(home.root, home.tasks)


def kinds(session):
    return {file.rel.split("/", 2)[-1]: file.kind for file in session.files}


def test_every_file_of_a_session_is_found_with_its_kind(home):
    made = sessions.everything(home)
    session, = found(home)
    on_disk = {p for p in home.root.rglob("*") if p.is_file()} | {p for p in home.tasks.rglob("*") if p.is_file()}
    assert {file.path for file in session.files} == on_disk
    assert session.id == made.id and session.project == "-work-garden"
    counts = {}
    for kind in kinds(session).values():
        counts[kind] = counts.get(kind, 0) + 1
    assert counts == {
        "main": 1, "agent": 4, "workflow-agent": 6, "agent-meta": 10, "journal": 3, "workflow-run": 2,
        "workflow-script": 3, "model-calls": 1, "tool-result": 1, "title": 1, "precompact": 1, "other": 1,
        "task-output": 1}
    assert session.files[0].kind == "main"


def test_no_directory_at_all_is_no_sessions(tmp_path):
    assert sources.discover(tmp_path / "missing", tmp_path) == []


@pytest.mark.parametrize("name", ["-work-subagents", "-work-subagents-tool", "subagents", "work"])
def test_any_project_name_is_a_normal_project(home, name):
    sessions.small(home, project=name)
    session, = found(home)
    assert (session.project, len(session.files)) == (name, 1)


def in_folders(session, *folders):
    """One prompt in each of these folders, one after the other."""
    for folder in folders:
        row = session.main.prompt(f"We are in {folder}, not in \"cwd\":\"/work/quoted\"")
        text = session.main.path.read_text()
        cut = text.rindex(row["uuid"])
        session.main.path.write_text(text[:cut] + text[cut:].replace('"cwd":"/work/garden"', f'"cwd":"{folder}"'))


@pytest.mark.parametrize("folders, chosen", [
    (["/work/garden", "/work/garden/tests", "/work/garden"], ["/work/garden"]), (["/work/barn"], ["/work/barn", "-work-garden"]),
    (["/work/barn", "/work/barn/loft", "/work/garden"], ["/work/barn", "/work/garden"]),
    (["/work/barn", "/work", "/work/garden/tests"], ["/work/barn", "/work", "/work/garden"]),
    (["/work/bar", "/work/barn", "/work/my api"], ["/work/bar", "/work/barn", "/work/my api", "-work-garden"])])
def test_the_places_that_a_session_was_in(home, folders, chosen):
    session = home.session()
    session.main.raw(b"{not json: \"cwd\"")
    session.main.note("title", cwd=7)
    session.main.note("state", inner={"cwd": "/work/inner"})
    in_folders(session, *folders)
    been = list(sources.been_in(found(home)[0]))
    assert {place for place, by_the_user in been if by_the_user} == {*chosen} and {place for place, _ in been} == {*chosen, *folders}


def test_files_that_a_moved_session_left_behind_name_its_project(home):
    session = sessions.small(home, project="-work-barn")
    session.write("tool-results/one.txt", "twelve pots")
    (home.projects / "-work-garden").mkdir()
    shutil.move(session.main.path, home.projects / "-work-garden")
    moved, = found(home)
    assert moved.project == "-work-garden" and {*sources.been_in(moved)} == {("/work/garden", True), ("-work-barn", True)}


def test_only_a_full_uuid_is_a_session(home):
    project = home.projects / "-work-garden"
    project.mkdir()
    for name in ("notes.jsonl", "1234.jsonl", "00000000-0000-4000-8000-00000000000.jsonl",
                 "x00000000-0000-4000-8000-000000000000.jsonl"):
        (project / name).write_text("{}\n")
    (project / "memory").mkdir()
    (project / "memory" / "MEMORY.md").write_text("notes")
    assert found(home) == []


def test_files_set_aside_belong_to_their_session_and_are_none_themselves(home):
    made = sessions.small(home)
    path = made.main.path
    shutil.copy(path, path.with_name(f"{made.id}.orphaned-1930000000000-ab12.jsonl"))
    shutil.copy(path, path.with_name(f"{made.id}.jsonl.superseded-1930000000000"))
    path.with_name(f"{made.id}.desktop-released.json").write_text("{}")
    other = "00000000-0000-4000-8000-000000000000"
    path.with_name(f"{other}.orphaned-1930000000000-ab12.jsonl").write_text("{}\n")
    session, = found(home)
    assert sorted(file.kind for file in session.files) == ["main", "orphaned", "other", "superseded"]


def test_one_id_in_two_projects_is_one_session(home):
    made = sessions.everything(home)
    moved = home.projects / "-work-garden-shed"
    moved.mkdir()
    shutil.move(made.dir, moved / made.id)
    session, = found(home)
    assert session.project == "-work-garden"
    assert {file.rel.split("/")[0] for file in session.files} == {"-work-garden", "-work-garden-shed", "tmp"}


def test_background_output_is_found_wherever_the_command_was_started(home):
    made = sessions.small(home)
    made.task_output("b1", "here")
    (home.tasks / made.project).rename(home.tasks / "-work-shed")
    made.home.tasks.joinpath("-work-shed", "00000000-0000-4000-8000-000000000000", "tasks").mkdir(parents=True)
    session, = found(home)
    assert session.project == "-work-garden"
    assert session.files[-1].rel == f"tmp/-work-shed/{made.id}/tasks/b1.output"


def test_a_session_without_its_transcript_is_still_found(home):
    made = sessions.everything(home)
    made.main.path.unlink()
    session, = found(home)
    assert session.mains == [] and session.files


def test_symlinks_are_not_followed(home, tmp_path):
    made = sessions.small(home)
    secret = tmp_path / "secret.txt"
    secret.write_text("outside")
    (made.dir / "tool-results").mkdir(parents=True)
    (made.dir / "tool-results" / "out.txt").symlink_to(secret)
    (made.dir / "tree").symlink_to(tmp_path)
    (home.projects / "linked").symlink_to(home.projects / made.project)
    agent = made.task_output("shell", "real output")
    agent.with_name("agent.output").symlink_to(made.main.path)
    os.mkfifo(made.dir / "pipe")
    session, = found(home)
    assert sorted(file.kind for file in session.files) == ["main", "task-output"]


def test_a_project_directory_that_the_user_named(home, monkeypatch):
    """CLAUDE_CODE_PROJECT_DIR_NAME gives it another name than that of the folder. Commands may still write under the latter."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home.root))
    monkeypatch.setenv("CLAUDE_CODE_PROJECT_DIR_NAME", "tenant")
    made = sessions.small(home, project="tenant")
    made.task_output("shell", "real output")
    (home.tasks / "tenant").rename(home.tasks / "-work-garden")
    session, = sources.discover(tasks=home.tasks)
    assert (session.project, [file.kind for file in session.files]) == ("tenant", ["main", "task-output"])
    assert sources.folder(session) == "/work/garden"


@pytest.mark.parametrize("linked", [0, 1, 2])
def test_no_folder_on_the_way_to_a_file_may_be_a_link(home, tmp_path, linked):
    made = sessions.small(home)
    made.write("tool-results/a.txt", "real result")
    files = [made.task_output("shell", "real output"), made.dir / "tool-results/a.txt"]
    session, = found(home)
    before = [file for file in session.files if file.kind != "main"]
    assert len(before) == 2
    for number, file in enumerate(files):
        if linked == 2 and number:
            continue  # a folder of a project, which has the transcript too
        folder = file.parents[linked]
        folder.rename(tmp_path / f"elsewhere{number}")
        folder.symlink_to(tmp_path / f"elsewhere{number}")
        inventoried, = (one for one in before if one.path == file)
        with pytest.raises(OSError, match="symbolic link"):
            sources.open_file(inventoried)
    session, = found(home)
    assert [file.kind for file in session.files] == (["main", "tool-result"] if linked == 2 else ["main"])


def test_a_whole_directory_of_claude_code_may_be_on_another_disk(home, tmp_path):
    made = sessions.small(home)
    made.task_output("shell", "real output")
    for folder in (home.projects, home.tasks):
        folder.rename(tmp_path / f"disk-{folder.name}")
        folder.symlink_to(tmp_path / f"disk-{folder.name}")
    session, = found(home)
    assert [file.kind for file in session.files] == ["main", "task-output"]
    for file in session.files:
        sources.open_file(file).close()


def test_a_file_swapped_after_the_inventory_is_refused(home, tmp_path):
    made = sessions.small(home)
    session, = found(home)
    made.main.path.unlink()
    made.main.path.symlink_to(tmp_path / "elsewhere")
    with pytest.raises(OSError):
        sources.open_file(session.files[0])
    made.main.path.unlink()
    os.mkfifo(made.main.path)
    with pytest.raises(OSError, match="not a regular file"):
        sources.open_file(session.files[0])


def test_transcripts_of_chronicles_own_calls_are_left_out(home):
    sessions.small(home, project="-private-tmp-chronicle-call-a1b-c2d3-tmp")  # as it is called, see test_claude_cli.py
    assert found(home) == []
    for project in ("-work-chronicle-call-recorder", "-work-chronicle-call-a1b-c2d3-tmp-notes", "-work-chronicle-call-tmp"):
        sessions.small(home, project=project)
    assert len(found(home)) == 3


def test_the_fingerprint_follows_every_file(home):
    made = sessions.everything(home)
    session, = found(home)
    before = sources.fingerprint(session)
    assert sources.fingerprint(sources.refresh(session)) == before
    seen = {before}
    made.main.queued("one more")
    seen.add(sources.fingerprint(sources.refresh(session)))
    made.write("tool-results/new.txt", "new")
    seen.add(sources.fingerprint(sources.refresh(session)))
    made.task_output("b1", "changed")
    seen.add(sources.fingerprint(sources.refresh(session)))
    path = made.main.path
    copy = path.with_suffix(".copy")
    shutil.copy2(path, copy)
    os.replace(copy, path)
    seen.add(sources.fingerprint(sources.refresh(session)))
    assert len(seen) == 5


def test_refresh_of_a_session_that_is_gone(home):
    made = sessions.small(home)
    session, = found(home)
    made.main.path.unlink()
    assert sources.refresh(session).files == ()


def test_background_output_is_stashed_before_it_vanishes(home, tmp_path):
    made = sessions.small(home)
    output = made.task_output("b7", "first\n")
    out = tmp_path / "out"
    session, = found(home)
    assert sources.stash(session, out) == 1
    assert sources.stash(session, out) == 0
    output.write_text("first\nsecond\n")
    assert sources.stash(sources.refresh(session), out) == 1
    output.unlink()
    kept = sources.with_stash(sources.refresh(session), out).files[-1]
    assert (kept.kind, kept.path.read_text(), kept.path.stat().st_mode & 0o777) == ("task-output", "first\nsecond\n", 0o600)
    assert kept.rel == session.files[-1].rel
    sources.clear_stash(out, [kept])
    assert not (out / sources.STASH_NAME).exists()


def _written(monkeypatch):
    """How many bytes each copy that `stash` makes gets."""
    counts = []
    original = sources._bring_up_to_date

    def counted(copy, output, size):
        class Copy:
            def write(self, data):
                counts[-1] += len(data)
                return copy.write(data)

            def __getattr__(self, name):
                return getattr(copy, name)

        counts.append(0)
        original(Copy(), output, size)
    monkeypatch.setattr(sources, "_bring_up_to_date", counted)
    return counts


def test_of_background_output_that_grew_only_the_rest_is_copied(home, tmp_path, monkeypatch):
    output = sessions.small(home).task_output("b7", "drip\n" * 100_000)
    written = _written(monkeypatch)
    out = tmp_path / "out"

    def stashed():
        sources.stash(*found(home), out)
        copy, = (out / sources.STASH_NAME).rglob("*.output")
        return copy.read_bytes()

    assert stashed() == output.read_bytes()
    with output.open("a") as file:
        file.write("drop\n")
    assert stashed() == output.read_bytes()
    output.write_bytes(b"other words" + output.read_bytes()[11:] + b"!")  # another command, whose output is as long
    assert stashed() == output.read_bytes()
    output.write_bytes(b"short")
    assert stashed() == b"short"
    assert written == [500_000, 5, 500_006, 5]


def test_background_output_without_end_does_not_fill_the_disk(home, tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "KEPT_BYTES", 1000)
    made = sessions.small(home)
    output = made.task_output("b7", "drip" * 200)
    written = _written(monkeypatch)
    out = tmp_path / "out"
    for _ in range(3):
        sources.stash(*found(home), out)
        with output.open("a") as file:
            file.write("drop" * 100)
    assert written == [800, 200, 0]
    output.unlink()
    assert record.capture(*found(home), out).status == "written"
    kept = record.load(out / paths.RECORD_NAME)
    assert [event.row for event in kept.events][-1] == "drip" * 200 + "drop" * 50
    assert kept.sources[-1]["bytes"] == 1600
    assert kept.sources[-1]["bad_rows"] == [[1, "only the first 1000 of 1600 bytes are kept"]]


def test_a_stashed_copy_newer_than_the_capture_stays(home, tmp_path):
    made = sessions.small(home)
    output = made.task_output("b7", "first\n")
    out = tmp_path / "out"
    captured, = found(home)
    output.write_text("first\nsecond\n")
    os.utime(output, ns=(1, captured.files[-1].mtime_ns + 5_000_000_000))
    sources.stash(sources.refresh(captured), out)
    sources.clear_stash(out, captured.files)
    assert sources.with_stash(captured, out).files == captured.files
    assert any((out / sources.STASH_NAME).rglob("*.output"))
