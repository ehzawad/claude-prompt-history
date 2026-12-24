"""Run steps in a headless Chrome with a throwaway profile; see drive.mjs for what a step can be."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

_NAMES = ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "google-chrome", "google-chrome-stable",
          "chromium", "chromium-browser")


def _missing() -> str | None:
    if not shutil.which("node"):
        return "node is not installed"
    version = subprocess.run(["node", "--version"], capture_output=True, text=True).stdout
    if int(version.lstrip("v").partition(".")[0] or 0) < 22:
        return f"node {version.strip()} has no WebSocket"
    return None if _chrome() else "Chrome is not installed"


def _chrome() -> str | None:
    return next(filter(None, map(shutil.which, _NAMES)), None)


_reason = _missing()
if _reason and os.environ.get("CI"):
    raise RuntimeError(f"no test of the pages would run: {_reason}")
needs_chrome = pytest.mark.skipif(bool(_reason), reason=_reason or "")


def drive(*steps: dict) -> tuple[list, list[str]]:
    """What each step gave, and everything the browser logged: messages, errors, refused loads."""
    done = subprocess.run(["node", str(Path(__file__).with_name("drive.mjs")), _chrome()], input=json.dumps(steps),
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    answer = json.loads(done.stdout)
    return answer["results"], answer["log"]
