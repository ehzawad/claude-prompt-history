import json
import os
import resource
import stat
import subprocess
import sys

import pytest

from chronicle import install_hooks, links, paths, settings
from chronicle.install_hooks import HooksError


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("CHRONICLE_HOME", raising=False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    (tmp_path / "home/.claude").mkdir(parents=True)
    return tmp_path / "home"


@pytest.fixture
def file(home):
    return home / ".claude/settings.json"


def old_entry(home, **more):
    return {"type": "command", "command": str(home / ".local/bin/chronicle-hook"), "args": []} | more


OTHERS = [
    {"type": "command", "command": "/opt/chronicle-hook", "args": []},
    {"type": "command", "command": "my-tool --config /opt/chronicle-hook"},
    {"type": "command", "command": "chronicle-hook --mine"},
    {"type": "command", "command": "chronicle-hook", "args": ["mine"]},
    {"type": "command", "command": "~/.local/bin/chronicle", "args": ["list"]},
    {"type": "prompt", "prompt": "chronicle-hook"},
    {"type": "http", "url": "http://localhost/chronicle-hook"},
    "not even an object",
]


def test_nothing_to_do_touches_nothing(file):
    assert install_hooks.sync() == install_hooks.remove() == 0
    assert not file.exists()
    file.write_text('{"hooks":{"Stop":[]},  "x": 1.50}')
    before = file.stat()
    assert install_hooks.sync() == 0
    assert file.read_text() == '{"hooks":{"Stop":[]},  "x": 1.50}' and file.stat().st_ino == before.st_ino


def test_old_entries_go_and_the_rest_stays(home, file):
    shell_form = {"type": "command", "command": "chronicle-hook", "async": True}
    beside_runtime = {"command": str(home / ".chronicle/runtime/chronicle-hook"), "args": []}
    content = {"a": 1, "hooks": {
        "SessionStart": [{"matcher": "", "hooks": [old_entry(home), *OTHERS]}],
        "Stop": [{"hooks": [shell_form]}, {"hooks": []}],
        "SessionEnd": [{"hooks": [beside_runtime]}],
        "SomethingNew": [{"hooks": [old_entry(home)]}],
        "Odd": "text", "Odder": [1, {"hooks": 2}, {}],
    }, "z": None}
    file.write_text(json.dumps(content))
    assert install_hooks.count() == 4
    assert install_hooks.remove() == 4
    assert json.loads(file.read_text()) == {"a": 1, "hooks": {
        "SessionStart": [{"matcher": "", "hooks": OTHERS}],
        "Stop": [{"hooks": []}],
        "Odd": "text", "Odder": [1, {"hooks": 2}, {}],
    }, "z": None}
    assert install_hooks.count() == 0


def test_hooks_key_goes_with_the_last_entry(home, file):
    file.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [old_entry(home)]}]}, "model": "x"}))
    install_hooks.remove()
    assert json.loads(file.read_text()) == {"model": "x"}


@pytest.mark.parametrize("indent, ending", [(2, "\n"), (4, ""), ("\t", "\n\n"), (None, "\n")])
def test_layout_is_kept(home, file, indent, ending):
    group = {"hooks": [{"type": "command", "command": "say"}]}
    text = json.dumps({"ü": "日本 😀", "hooks": {"Stop": [group, {"hooks": [old_entry(home)]}]}},
                      indent=indent, ensure_ascii=False) + ending
    file.write_text(text, "utf-8")
    install_hooks.remove()
    assert file.read_text("utf-8") == json.dumps(
        {"ü": "日本 😀", "hooks": {"Stop": [group]}}, indent=indent, ensure_ascii=False) + ending


@pytest.mark.parametrize("text", ["", "\n"])
def test_a_byte_order_mark_is_kept(home, file, text):
    """Claude Code reads such a file, see its changelog, also when nothing else is in it."""
    file.write_text(f"\ufeff{text}", "utf-8")
    assert install_hooks.count() == install_hooks.remove() == 0 and install_hooks.problems() == []
    file.write_text("\ufeff" + json.dumps({"x": 1, "hooks": {"Stop": [{"hooks": [old_entry(home)]}]}}), "utf-8")
    assert install_hooks.remove() == 1 and file.read_text("utf-8") == '\ufeff{"x": 1}'


def test_half_a_surrogate_pair_survives(home, file):
    file.write_text(json.dumps({"x": "\ud83d", "hooks": {"Stop": [{"hooks": [old_entry(home)]}]}}))
    install_hooks.remove()
    assert json.loads(file.read_text()) == {"x": "\ud83d"}


def test_links_mode_and_neighbours_are_kept(home, file):
    real = home / "dotfiles/settings.json"
    real.parent.mkdir()
    real.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [old_entry(home)]}]}}))
    real.chmod(0o644)
    (home / "middle").symlink_to(real)
    file.symlink_to(home / "middle")
    os.umask(0o077)
    install_hooks.remove()
    assert file.is_symlink() and os.readlink(file) == str(home / "middle") and (home / "middle").is_symlink()
    assert json.loads(real.read_text()) == {}
    assert stat.S_IMODE(real.stat().st_mode) == 0o644
    assert os.listdir(real.parent) == ["settings.json"] and os.listdir(file.parent) == ["settings.json"]


@pytest.mark.parametrize("text", ['{"a": 1,}', "{} // note", "[]", '{"hooks": []}', '{"a": NaN}', "\x00"])
def test_a_file_that_is_not_plain_json_is_left_alone(file, text):
    file.write_text(text, "utf-8")
    for action in (install_hooks.sync, install_hooks.remove, install_hooks.count):
        with pytest.raises(HooksError):
            action()
    assert file.read_text("utf-8") == text
    assert install_hooks.problems()


def test_bytes_that_are_not_utf_8(file):
    file.write_bytes('{"a": "é"}'.encode("latin-1"))
    with pytest.raises(HooksError):
        install_hooks.remove()


def test_change_by_somebody_else_wins(home, file, monkeypatch):
    file.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [old_entry(home)]}]}}))
    theirs = json.dumps({"model": "theirs"})
    dump = install_hooks._dump

    def slow(*args):
        file.write_text(theirs)
        return dump(*args)

    monkeypatch.setattr(install_hooks, "_dump", slow)
    with pytest.raises(HooksError, match="changed by something else"):
        install_hooks.remove()
    assert file.read_text() == theirs and os.listdir(file.parent) == ["settings.json"]


def test_full_disk_leaves_the_file_whole(home, file):
    text = json.dumps({"pad": "x" * 20_000, "hooks": {"Stop": [{"hooks": [old_entry(home)]}]}})
    file.write_text(text)
    code = "from chronicle import install_hooks\ntry: install_hooks.remove()\nexcept install_hooks.HooksError as e: print(e)"

    def small_files():
        import signal
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        resource.setrlimit(resource.RLIMIT_FSIZE, (8192, 8192))

    root = str(paths.__file__).rsplit("/", 2)[0]
    result = subprocess.run([sys.executable, "-c", code], env=os.environ | {"PYTHONPATH": root}, preexec_fn=small_files,
                            capture_output=True, text=True)
    assert "cannot write" in result.stdout, result.stderr
    assert file.read_text() == text and os.listdir(file.parent) == ["settings.json"]


def test_read_only_file_is_respected(home, file):
    file.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [old_entry(home)]}]}}))
    file.chmod(0o400)
    if os.access(file, os.W_OK):
        pytest.skip("this user can write anything")
    with pytest.raises(HooksError, match="read-only"):
        install_hooks.remove()


def test_locale_does_not_matter(home, file):
    file.write_text(json.dumps({"language": "Türkçe 日本", "hooks": {"Stop": [{"hooks": [old_entry(home)]}]}},
                               ensure_ascii=False), "utf-8")
    root = str(paths.__file__).rsplit("/", 2)[0]
    subprocess.run([sys.executable, "-c", "from chronicle import install_hooks; install_hooks.remove()"], check=True,
                   env=os.environ | {"PYTHONPATH": root, "LC_ALL": "en_US.ISO8859-1", "PYTHONUTF8": "0"})
    assert json.loads(file.read_text("utf-8")) == {"language": "Türkçe 日本"}


# --- The optional SessionStart hook ---

def test_titles_on_and_off(home, file):
    file.write_text(json.dumps({"hooks": {"SessionStart": [{"hooks": [OTHERS[0]]}, {"hooks": [old_entry(home)]}],
                                          "Stop": [{"hooks": [old_entry(home)]}]}}))
    settings.save("session_titles", True)
    assert "outdated" in install_hooks.problems()[0]
    assert install_hooks.sync() == 2
    entry = {"type": "command", "command": str(home / ".local/bin/chronicle"), "args": ["session-titles"], "timeout": 5}
    assert json.loads(file.read_text()) == {"hooks": {"SessionStart": [
        {"hooks": [OTHERS[0]]}, {"matcher": "startup|clear|compact", "hooks": [entry]}]}}
    inode = file.stat().st_ino
    assert install_hooks.sync() == 0 and file.stat().st_ino == inode
    assert "is missing" in install_hooks.problems()[0]
    program = paths.make_dir(paths.runtime_dir() / "current") / "chronicle"
    program.write_text("#!/bin/sh\n")
    program.chmod(0o755)
    paths.make_dir(home / ".local/bin")
    links.command().symlink_to(program)
    links.hook().symlink_to("chronicle")
    assert install_hooks.problems() == []
    settings.save("session_titles", False)
    assert "outdated" in install_hooks.problems()[0]
    assert install_hooks.sync() == 1
    assert json.loads(file.read_text()) == {"hooks": {"SessionStart": [{"hooks": [OTHERS[0]]}]}}


def test_titles_without_a_settings_file(home, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / "work"))
    settings.save("session_titles", True)
    install_hooks.sync()
    assert "SessionStart" in json.loads((home / "work/settings.json").read_text())["hooks"]
    assert not (home / ".claude/settings.json").exists()


def test_config_dir_and_default_are_both_cleaned(home, file, monkeypatch):
    # 0.12.x wrote to ~/.claude whatever CLAUDE_CONFIG_DIR said.
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / "work"))
    (home / "work").mkdir()
    for place in (file, home / "work/settings.json"):
        place.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [old_entry(home)]}]}}))
    settings.save("session_titles", True)
    assert install_hooks.sync() == 2
    assert json.loads(file.read_text()) == {}
    assert list(json.loads((home / "work/settings.json").read_text())["hooks"]) == ["SessionStart"]


def test_every_directory_that_got_the_hook_is_remembered(home, file, monkeypatch):
    """Two accounts have a directory each, and the next command comes from a shell that knows only one of them."""
    settings.save("session_titles", True)
    install_hooks.sync(here=True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / "work"))
    install_hooks.sync(here=True)
    both = [file, home / "work/settings.json"]
    before = [place.read_text() for place in both]
    assert all("SessionStart" in text for text in before)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / "third"))
    assert install_hooks.sync() == 0 and [place.read_text() for place in both] == before and not (home / "third").exists()
    assert not [problem for problem in install_hooks.problems() if "outdated" in problem]
    monkeypatch.delenv("CLAUDE_CONFIG_DIR")
    assert install_hooks.count() == 2
    settings.save("session_titles", False)
    assert install_hooks.sync() == 2 and [json.loads(place.read_text()) for place in both] == [{}, {}]
    assert not paths.hooked_file().exists()


def test_a_directory_that_is_gone_does_not_come_back(home, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / "work"))
    settings.save("session_titles", True)
    install_hooks.sync(here=True)
    (home / "work/settings.json").unlink()
    (home / "work").rmdir()
    monkeypatch.delenv("CLAUDE_CONFIG_DIR")
    install_hooks.sync()
    assert install_hooks.count() == install_hooks.remove() == 0 and install_hooks.problems() == [] and not (home / "work").exists()


def give_the_command_to(home):
    paths.make_dir(home / "runtime/current")
    paths.make_dir(links.command().parent)
    links.command().symlink_to(home / "runtime/current/chronicle")
    links.hook().symlink_to("chronicle")


def test_hooks_of_a_chronicle_in_another_home_stay(home, file, monkeypatch):
    settings.save("session_titles", True)
    install_hooks.sync()
    before = file.read_text()
    give_the_command_to(home / ".chronicle")
    monkeypatch.setenv("CHRONICLE_HOME", str(home / "trial"))
    assert install_hooks.count() == install_hooks.sync() == install_hooks.remove() == 0 and install_hooks.problems() == []
    settings.save("session_titles", True)
    with pytest.raises(HooksError, match="bin/chronicle belongs to the Chronicle in .*/.chronicle"):
        install_hooks.sync()
    assert "belongs to the Chronicle in" in install_hooks.problems()[0]
    assert file.read_text() == before


def test_same_file_through_two_names_is_handled_once(home, file, monkeypatch):
    (home / "work").symlink_to(home / ".claude")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / "work"))
    file.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [old_entry(home)]}]}}))
    assert install_hooks.count() == 1


def test_all_hooks_disabled_is_reported(file):
    settings.save("session_titles", True)
    install_hooks.sync()
    file.write_text(json.dumps(json.loads(file.read_text()) | {"disableAllHooks": True}))
    assert "disableAllHooks" in install_hooks.problems()[0]
