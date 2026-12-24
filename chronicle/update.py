"""`chronicle update`: downloads the installer of a release and runs it.

The installer that belongs to a release names that release, so the program and
its checksum cannot come from two different ones.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from . import __version__, paths

_VERSION = r"\d+\.\d+\.\d+[\w.-]*"
RELEASES = "https://github.com/ehzawad/claude-prompt-history/releases"


def update(version: str | None = None) -> int:
    """Install the latest release, or `version`. Returns the exit code."""
    if not getattr(sys, "frozen", False):
        print("This Chronicle runs from its source code. Update that instead, for example with `git pull`.",
              file=sys.stderr)
        return 2
    if version and not re.fullmatch(f"v?{_VERSION}", version):
        print(f"{version!r} is not a version; an example is 1.0.0", file=sys.stderr)
        return 2
    named = version.removeprefix("v") if version else ""
    wanted = f"download/v{named}" if named else "latest/download"
    url = f"{os.environ.get('CHRONICLE_BASE_URL') or RELEASES}/{wanted}/install.sh"
    try:
        temporary = tempfile.TemporaryDirectory(prefix="chronicle-update-")
    except OSError as error:
        print(f"Nothing was updated: there is no place for temporary files ({error}). Free some space, or set TMPDIR to the "
              "whole path of a folder that you can write to.", file=sys.stderr)
        return 1
    with temporary as directory:
        installer = Path(directory) / "install.sh"
        problem = _download(url, installer)
        if problem:
            print(f"Nothing was updated: {problem}", file=sys.stderr)
            return 1
        release = _release_of(installer)
        if release is None:
            print(f"Nothing was updated: {url} is not a Chronicle installer.", file=sys.stderr)
            return 1
        if named and release != named:
            print(f"Nothing was updated: {url} installs {release}, not {named}.", file=sys.stderr)
            return 1
        if not named and _order(release) <= _order(__version__):
            print(f"Chronicle {__version__} is the latest version." if release == __version__ else
                  f"Chronicle {__version__} is newer than the latest release. `chronicle update {release}` goes back to that.")
            return 0
        return _run(installer)


def _download(url: str, file: Path) -> str | None:
    """Fetch with curl, which knows the system's certificates and proxies. Returns what went wrong."""
    try:
        result = subprocess.run(["curl", "-fsSL", "--retry", "2", "-o", file, url],
                                capture_output=True, text=True, errors="replace")
    except OSError as error:
        return f"cannot run curl: {error}"
    if result.returncode != 0 or not file.exists():  # curl 8.14, which macOS 27 has, forgets a failure when it may retry
        return f"{url} could not be downloaded. {result.stderr.strip()}"
    return None


def _release_of(installer: Path) -> str | None:
    """The version the installer belongs to. None if the file is something else or incomplete."""
    text = installer.read_text("utf-8", "replace")
    found = re.search(f'^RELEASE="v({_VERSION})"$', text, re.M)
    return found[1] if found and text.startswith("#!") and text.rstrip().endswith('main "$@"') else None


def _order(version: str) -> tuple:
    """For comparing: 1.10.0 is newer than 1.9.0, and 1.0.0 is newer than 1.0.0-rc2."""
    numbers, rest = re.fullmatch(r"(\d+\.\d+\.\d+)(.*)", version).groups()
    return ([int(number) for number in numbers.split(".")], not rest,
            [int(part) if part.isdecimal() else part for part in re.split(r"(\d+)", rest)])


def _run(installer: Path) -> int:
    env = os.environ | {"CHRONICLE_HOME": str(paths.home())}
    env.pop("CHRONICLE_VERSION", None)
    process = subprocess.Popen(["/bin/bash", installer], env=env)
    while True:
        try:
            return process.wait()
        except KeyboardInterrupt:
            pass  # the installer got it too, and is undoing what it did
