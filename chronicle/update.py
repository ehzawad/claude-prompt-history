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

RELEASES = "https://github.com/ehzawad/claude-prompt-history/releases"


def update(version: str | None = None) -> int:
    """Install the latest release, or `version`. Returns the exit code."""
    if not getattr(sys, "frozen", False):
        print("This Chronicle runs from its source code. Update that instead, for example with `git pull`.",
              file=sys.stderr)
        return 2
    if version and not re.fullmatch(r"v?\d+\.\d+\.\d+[\w.-]*", version):
        print(f"{version!r} is not a version; an example is 1.0.0", file=sys.stderr)
        return 2
    wanted = f"download/v{version.removeprefix('v')}" if version else "latest/download"
    url = f"{os.environ.get('CHRONICLE_BASE_URL') or RELEASES}/{wanted}/install.sh"
    with tempfile.TemporaryDirectory(prefix="chronicle-update-") as directory:
        installer = Path(directory) / "install.sh"
        problem = _download(url, installer)
        if problem:
            print(f"Nothing was updated: {problem}", file=sys.stderr)
            return 1
        release = _release_of(installer)
        if release is None:
            print(f"Nothing was updated: {url} is not a Chronicle installer.", file=sys.stderr)
            return 1
        if release == f"v{__version__}" and not version:
            print(f"Chronicle {__version__} is the latest version.")
            return 0
        return _run(installer)


def _download(url: str, file: Path) -> str | None:
    """Fetch with curl, which knows the system's certificates and proxies. Returns what went wrong."""
    try:
        result = subprocess.run(["curl", "-fsSL", "--retry", "2", "-o", file, url],
                                capture_output=True, text=True, errors="replace")
    except OSError as error:
        return f"cannot run curl: {error}"
    if result.returncode != 0:
        return f"{url} could not be downloaded. {result.stderr.strip()}"
    return None


def _release_of(installer: Path) -> str | None:
    """The release the installer belongs to. None if the file is something else or incomplete."""
    text = installer.read_text("utf-8", "replace")
    found = re.search(r'^RELEASE="(v[^"]+)"$', text, re.M)
    return found[1] if found and text.startswith("#!") and text.rstrip().endswith('main "$@"') else None


def _run(installer: Path) -> int:
    env = os.environ | {"CHRONICLE_HOME": str(paths.home())}
    env.pop("CHRONICLE_VERSION", None)
    process = subprocess.Popen(["/bin/bash", installer], env=env)
    while True:
        try:
            return process.wait()
        except KeyboardInterrupt:
            pass  # the installer got it too, and is undoing what it did
