import json
import os
import subprocess
import sys

import pytest

from chronicle import paths, settings

ID = "00000000-0000-4000-8000-0000000000ab"


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CHRONICLE_HOME", str(tmp_path / "chronicle"))
    return tmp_path / "chronicle"


def test_places_follow_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CHRONICLE_HOME")
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    assert (paths.home(), paths.claude_root()) == (tmp_path / ".chronicle", tmp_path / ".claude")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "other"))
    monkeypatch.setenv("CLAUDE_CODE_TMPDIR", str(tmp_path / "tmp"))
    assert paths.claude_root() == tmp_path / "other"
    assert paths.task_output_root() == tmp_path / "tmp" / f"claude-{os.getuid()}"


def test_a_session_keeps_its_first_directory():
    first = paths.session_dir(ID, "-work-garden")
    assert first == paths.sessions_dir() / "-work-garden" / ID
    paths.make_dir(first)
    assert paths.session_dir(ID, "-work-shed") == first


@pytest.mark.parametrize("session_id, project", [("../../x", "p"), (ID, "../p"), (ID, ".."), (ID, ""), (ID + "/x", "p")])
def test_no_path_leaves_the_store(session_id, project):
    with pytest.raises(ValueError):
        paths.session_dir(session_id, project)
    with pytest.raises(ValueError):
        paths.deleted_marker("../x")


def test_new_directories_and_files_are_private(home):
    directory = paths.make_dir(home / "a" / "b")
    paths.write_atomic(directory / "file", "text")
    assert [p.stat().st_mode & 0o777 for p in (home, home / "a", directory, directory / "file")] == [0o700] * 3 + [0o600]


def test_a_failed_write_leaves_the_old_file_and_no_other(home, monkeypatch):
    directory = paths.make_dir(home)
    paths.write_atomic(directory / "file", "old")

    def parts():
        yield b"new"
        raise OSError(28, "No space left on device")

    with pytest.raises(OSError):
        paths.write_atomic(directory / "file", parts())
    assert [p.name for p in directory.iterdir()] == ["file"]
    assert (directory / "file").read_text() == "old"


def test_settings_with_a_byte_order_mark_are_read(home):
    paths.make_dir(home)
    paths.config_file().write_text('\ufeff{"model": "opus"}', "utf-8")
    assert settings.load()["model"] == "opus"


def test_a_model_chosen_over_the_defaults_of_an_old_version_counts(home):
    paths.make_dir(home)
    left = {"processing_mode": "background", "model": "opus", "max_retries": 3, "skip_projects": ["shed"], "fallback_model": "sonnet"}
    paths.config_file().write_text(json.dumps(left))
    assert settings.load()["model"] == "sonnet" and settings.load()["skip_projects"] == ["shed"]
    settings.save("model", "opus")
    assert settings.load()["model"] == "opus" and settings.load()["skip_projects"] == ["shed"]
    paths.config_file().write_text(json.dumps(left | {"model": "haiku"}))
    assert settings.load()["model"] == "haiku", "this one was typed by somebody"


def test_writing_keeps_a_link_to_a_file_and_replaces_one_to_a_device(home):
    directory, elsewhere = paths.make_dir(home), paths.make_dir(home / "elsewhere")
    (elsewhere / "old").write_text("old")
    os.mkfifo(elsewhere / "device")
    for name in ("old", "missing", "device"):
        (directory / name).symlink_to(elsewhere / name)
        paths.write_atomic(directory / name, "new")
        assert (directory / name).read_text() == "new"
    assert [(directory / name).is_symlink() for name in ("old", "missing", "device")] == [True, True, False]
    assert (elsewhere / "device").is_fifo()


def test_only_temporary_files_of_dead_processes_are_removed(home):
    directory = paths.make_dir(home)
    dead = subprocess.Popen([sys.executable, "-c", ""])
    dead.wait()
    stale = directory / f".record.{dead.pid}.abcd1234.tmp"
    own = paths.temp_name(directory / "record")
    for path in (stale, own, directory / ".hidden.tmp"):
        path.touch()
    inside = paths.make_dir(directory / "inside") / stale.name
    inside.touch()
    paths.remove_stale_temps(directory)
    assert {p.name for p in directory.iterdir()} == {own.name, ".hidden.tmp", "inside"} and inside.exists()
    paths.remove_stale_temps(directory, below=True)
    assert own.exists() and not inside.exists()
    paths.remove_stale_temps(directory / "missing", below=True)


def test_defaults_without_a_file():
    assert settings.load() == {
        "summaries": False, "model": "sonnet", "effort": "medium", "daily_cap": 40, "api_key_billing": False,
        "session_titles": False, "skip_projects": []}


@pytest.mark.parametrize("name, typed, value", [
    ("summaries", "on", True), ("summaries", "OFF", False), ("model", "opus[1m]", "opus[1m]"), ("effort", "high", "high"),
    ("daily_cap", "0", 0), ("skip_projects", "scratch, tmp", ["scratch", "tmp"]), ("skip_projects", "", [])])
def test_a_typed_value_is_checked_stored_and_read_back(name, typed, value):
    settings.save(name, settings.parse(name, typed))
    assert settings.load()[name] == value


@pytest.mark.parametrize("name, typed", [
    ("summaries", "maybe"), ("effort", "huge"), ("daily_cap", "-1"), ("daily_cap", "many"), ("model", ""),
    ("model", "--dangerous"), ("colour", "red")])
def test_a_wrong_value_is_refused(name, typed, home):
    with pytest.raises(settings.SettingsError):
        settings.save(name, settings.parse(name, typed))
    assert not paths.config_file().exists()


@pytest.mark.parametrize("entry, project, left_out", [
    ("notes", "-work-secret-notes", True), ("secret notes", "-work-secret-notes", True), ("/work/my_api/", "-work-my-api", True),
    ("-work-a", "-work-api", True), ("Cellar", "-work-cellar", True), ("家計簿", "-work----", True), ("家計簿", "-work-shop", False),
    ("cafe\u0301", "-work-caf-", True), ("\N{ROCKET}-rocket", "-work----rocket", True), ("~/api", "-home-dana-api", True),
    ("/w/" + "a" * 220, "-w-" + "a" * 197 + "-1x2y3z", True), ("garden", "-work-api", False),
    *((nothing, "-work-api", False) for nothing in ("", ".", "-", "/", "_"))])
def test_the_projects_that_an_entry_leaves_out(monkeypatch, entry, project, left_out):
    monkeypatch.setenv("HOME", "/home/dana")
    assert settings.leaves_out([entry], project) == left_out
    assert not settings.leaves_out([], project)


def test_keys_of_other_versions_survive_and_null_means_default(home):
    paths.make_dir(home)
    paths.config_file().write_text(json.dumps({"processing_mode": "background", "model": None, "effort": "low"}))
    assert (settings.load()["model"], settings.load()["effort"]) == ("sonnet", "low")
    settings.save("daily_cap", 3)
    assert json.loads(paths.config_file().read_text()) == {
        "processing_mode": "background", "model": None, "effort": "low", "daily_cap": 3}


@pytest.mark.parametrize("content", ["{", "[]", '{"daily_cap": "many"}', '{"summaries": 1}', '{"daily_cap": true}'])
def test_an_unusable_file_is_reported_not_guessed(home, content):
    paths.make_dir(home)
    paths.config_file().write_text(content)
    with pytest.raises(settings.SettingsError):
        settings.load()
