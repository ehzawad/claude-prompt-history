"""Start of the packaged program, which is one file with three uses. packaging/build.sh has it call loading.begin() before.

`chronicle` is the command, and with `session-titles` the hook of Claude Code.
`chronicle finish-install` is what install.sh runs from a freshly unpacked copy.
The link `chronicle-hook` to it does nothing: entries of 0.12 with that name can still be in some settings file.
"""
from __future__ import annotations

import os
import select
import sys
from pathlib import Path

from chronicle import paths


def main() -> int:
    paths.keep_to_ourselves()
    if getattr(sys, "frozen", False):
        _free_children_of_our_libraries()
        _know_our_home()
    if _is_hook_of_0_12():
        return 0
    if sys.argv[1:2] == ["finish-install"]:
        from chronicle.install import main as finish_install
        return finish_install(sys.argv[2:])
    from chronicle.__main__ import main as command
    return command()


def _is_hook_of_0_12() -> bool:
    """Not every system passes on the name that a program was started by, such as an Intel container on an Apple computer.
    Then what Claude Code sends to its hooks tells, or a message for people would go into the user's session."""
    if os.path.basename(sys.argv[0]) == "chronicle-hook":
        return True
    if sys.argv[1:] or sys.stdin is None or sys.stdin.isatty() or not select.select([sys.stdin], [], [], 1)[0]:
        return False
    try:
        return b'"hook_event_name"' in os.read(sys.stdin.fileno(), 1 << 16)
    except OSError:
        return False


def _free_children_of_our_libraries() -> None:
    """Undo what PyInstaller's start code set for this process, so that programs
    it starts (claude, systemctl, curl, a browser) load the system's libraries."""
    original = os.environ.pop("LD_LIBRARY_PATH_ORIG", None)
    if original is not None:
        os.environ["LD_LIBRARY_PATH"] = original
    elif sys.platform != "darwin":
        os.environ.pop("LD_LIBRARY_PATH", None)
    for name in [name for name in os.environ if name.startswith("_PYI_")]:
        del os.environ[name]


def _know_our_home() -> None:
    """Take the home from the installed program's place, <home>/runtime/<version>/chronicle,
    because a hook or a new shell may lack the CHRONICLE_HOME it was installed with."""
    runtime = Path(sys.executable).resolve().parent.parent
    if runtime.name == "runtime" and not os.environ.get("CHRONICLE_HOME"):
        os.environ["CHRONICLE_HOME"] = str(runtime.parent)


if __name__ == "__main__":
    raise SystemExit(main())
