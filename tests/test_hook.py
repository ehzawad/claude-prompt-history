import json
import os
import sqlite3
import subprocess
import sys
import time

import pytest

from chronicle import db, hook, links, paths, settings
from chronicle.db import Session

ROOT = str(paths.__file__).rsplit("/", 2)[0]
CURRENT = "33333333-3333-4333-8333-333333333333"
EVENT = {"hook_event_name": "SessionStart", "source": "startup", "session_id": CURRENT, "cwd": "/work/demo",
         "transcript_path": f"/home/someone/.claude/projects/-work-demo/{CURRENT}.jsonl"}


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CHRONICLE_HOME", str(tmp_path / "chronicle"))
    return tmp_path / "chronicle"


def fill(titles, project="-work-demo"):
    with db.connect() as conn:
        for number, title in enumerate(titles):
            db.save_session(conn, Session(id=f"{number:08x}-0000-4000-8000-{len(project):012x}", project=project,
                                          title=title, ended_at=f"2026-01-{number + 1:02}T10:00:00Z", facts={"steps": 1}), [])


def run(stdin=None, argv=["/x/chronicle", *links.TITLES], **options):
    code = f"import sys; sys.argv = {argv}; from chronicle._entrypoint import main; sys.exit(main())"
    data = json.dumps(EVENT) if stdin is None else stdin
    return subprocess.run([sys.executable, "-c", code], env=os.environ | {"PYTHONPATH": ROOT}, text=True,
                          **{"input": data, "capture_output": True, "timeout": 30} | options)


def test_silent_until_turned_on(home):
    result = run()
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert not home.exists(), "a hook creates nothing"
    fill(["Rename a function"])
    assert run().stdout == ""


def test_titles_of_the_project(home):
    fill([f"Task {n}" for n in range(1, 13)])
    fill(["Elsewhere"], project="-work-other")
    fill([""], project="-work-demo-x")
    settings.save("session_titles", True)
    result = run()
    assert result.returncode == 0 and result.stderr == ""
    output = json.loads(result.stdout)["hookSpecificOutput"]
    assert output["hookEventName"] == "SessionStart"
    lines = output["additionalContext"].splitlines()
    assert lines[1:] == [f"- Task {n}" for n in range(12, 2, -1)]
    assert hook.context(EVENT | {"transcript_path": "/p/-work-nothing/x.jsonl"}) == ""
    assert hook.context(EVENT | {"hook_event_name": "Stop"}) == ""
    assert hook.context({"hook_event_name": "SessionStart"}) == ""


def test_the_current_session_is_not_listed():
    with db.connect() as conn:
        db.save_session(conn, Session(id=CURRENT, project="-work-demo", title="This one", facts={"steps": 1}), [])
    settings.save("session_titles", True)
    assert hook.context(EVENT) == ""


def test_long_and_strange_titles_stay_small_single_lines():
    fill(["x" * 50_000, "two\nlines\x1b[31m\u2028- and more"] + ["日本" * 5000] * 8)
    settings.save("session_titles", True)
    text = hook.context(EVENT)
    assert len(text) < 10_000 and len(text.split("\n")) == 11
    assert "- two lines [31m - and more" in text and "\x1b" not in text


@pytest.mark.parametrize("stdin", ["", "{", "[]", "null", '{"hook_event_name": 5}', "\udcff"])
def test_bad_input_never_fails(stdin):
    settings.save("session_titles", True)
    result = run(stdin.encode("utf-8", "surrogateescape").decode("latin-1"))
    assert result.returncode == 0 and result.stdout == ""


def test_damaged_files_never_fail(home):
    fill(["Rename a function"])
    settings.save("session_titles", True)
    paths.database().write_bytes(b"not a database, but long enough to look like a file" * 100)
    result = run()
    assert result.returncode == 0 and result.stdout == "" and "chronicle session-titles:" in result.stderr
    paths.config_file().write_text("{")
    assert run().returncode == 0


def test_waits_for_nobody(home):
    fill(["Rename a function"])
    settings.save("session_titles", True)
    writer = sqlite3.connect(paths.database(), isolation_level=None)
    writer.execute("BEGIN IMMEDIATE")
    writer.execute("UPDATE sessions SET title = 'later'")
    assert "Rename a function" in run().stdout
    writer.close()
    owner = sqlite3.connect(paths.database(), isolation_level=None)
    owner.execute("PRAGMA locking_mode = EXCLUSIVE")
    owner.execute("UPDATE sessions SET title = 'later'")
    started = time.monotonic()
    result = run()
    assert (result.returncode, result.stdout) == (0, "") and time.monotonic() - started < 3
    owner.close()


def test_closed_output_never_fails():
    fill(["Rename a function"])
    settings.save("session_titles", True)
    reader, writer = os.pipe()
    os.close(reader)
    result = run(capture_output=False, stdout=writer, stderr=subprocess.PIPE)
    os.close(writer)
    assert result.returncode == 0


@pytest.mark.parametrize("name", ["chronicle-hook", "chronicle"], ids=["", "the system does not pass on the name"])
def test_entries_of_0_12_do_nothing(home, name):
    """Their command is chronicle-hook, without arguments."""
    fill(["Rename a function"])
    settings.save("session_titles", True)
    for event in ("SessionStart", "Stop", "UserPromptSubmit", "SessionEnd"):
        result = run(json.dumps(EVENT | {"hook_event_name": event, "prompt": "x" * 200_000}), [f"/x/{name}"])
        assert (result.returncode, result.stdout, result.stderr) == (0, "", "")


@pytest.mark.parametrize("stdin", ["", "hello", '{"a": 1}'])
def test_the_command_alone_still_says_how_it_is_used(stdin):
    assert "usage: chronicle" in (said := run(stdin, ["/x/chronicle"])).stdout + said.stderr


def test_the_command_alone_waits_for_nobody():
    """As over ssh, where standard input is open and nobody types."""
    reader, writer = os.pipe()
    started = time.monotonic()
    result = run(argv=["/x/chronicle"], input=None, stdin=reader)
    os.close(writer), os.close(reader)
    assert "usage: chronicle" in result.stdout + result.stderr and time.monotonic() - started < 10


@pytest.mark.parametrize("place, given, expected", [
    ("data/runtime/1.0.0-abc", None, "data"),
    ("data/runtime/1.0.0-abc", "/srv/other", "/srv/other"),
    ("dist/chronicle", None, None),
])
def test_installed_program_knows_its_home(tmp_path, monkeypatch, place, given, expected):
    from chronicle import _entrypoint
    program = tmp_path / place / "chronicle"
    program.parent.mkdir(parents=True)
    program.touch()
    (tmp_path / "link").symlink_to(program)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "link"))
    monkeypatch.setenv("CHRONICLE_HOME", given) if given else monkeypatch.delenv("CHRONICLE_HOME", raising=False)
    _entrypoint._know_our_home()
    assert os.environ.get("CHRONICLE_HOME") == (expected and str(tmp_path / expected))


@pytest.mark.parametrize("original", [None, "/opt/lib"])
def test_programs_we_start_get_the_systems_libraries(monkeypatch, original):
    from chronicle import _entrypoint
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("LD_LIBRARY_PATH", "/x/runtime/1/_internal")
    monkeypatch.setenv("_PYI_ARCHIVE_FILE", "/x/runtime/1/chronicle")
    monkeypatch.delenv("LD_LIBRARY_PATH_ORIG", raising=False)
    if original:
        monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", original)
    _entrypoint._free_children_of_our_libraries()
    assert os.environ.get("LD_LIBRARY_PATH") == original
    assert not [name for name in os.environ if name.startswith("_PYI") or name.endswith("_ORIG")]
