"""packaging/release.sh, which checks and publishes a release, with invented files and a pretend GitHub."""
import hashlib
import json
import os
import subprocess
import sys
import tarfile

import pytest

from chronicle import __version__
from tests.support.computer import REPO, script

TAG = f"v{__version__}"
NAMES = ["chronicle-darwin-arm64", "chronicle-linux-x86_64"]

# Keeps releases in a directory: draft, published or prerelease, and which one is the latest.
GH = r'''
import json, os, shutil, sys
from pathlib import Path

place = Path(os.environ["FAKE_GITHUB"])
verb, *args = sys.argv[2:]
known = json.loads((place / "known.json").read_text())
names = [word for word in args if not word.startswith("-")]
if (place / "no answer").exists():
    sys.exit("error connecting to api.github.com")
if verb == "list" and "tagName,isDraft" in args:
    print("\n".join(json.dumps(state == "draft") for tag, state in known.items() if f'"{tag}"' in args[-1]))
elif verb == "list":
    print("\n".join(tag for tag, state in known.items() if state == "published"))
elif verb == "delete":
    del known[names[0]]
    shutil.rmtree(place / names[0])
elif verb == "create":
    assert names[0] not in known and "--draft" in args
    known[names[0]] = "draft"
    (place / names[0]).mkdir()
    for file in args[1:args.index("--draft")]:
        shutil.copy(file, place / names[0])
    if (place / "loses bytes").exists():
        (place / names[0] / "install.sh").write_text("")
elif verb == "download":
    shutil.copytree(place / names[0], args[args.index("--dir") + 1], dirs_exist_ok=True)
elif verb == "edit":
    assert "--draft=false" in args
    known[names[0]] = "prerelease" if "--prerelease" in args else "published"
    if "--latest" in args:
        (place / "latest").write_text(names[0])
    elif "--prerelease" not in args:
        assert "--latest=false" in args
(place / "known.json").write_text(json.dumps(known))
'''


def pack(directory, name: str, inside: str = "") -> None:
    program = directory.parent / "made" / (inside or name) / "chronicle"
    program.parent.mkdir(parents=True, exist_ok=True)
    program.write_text(f"the program {name}")
    archive = directory / f"{name}.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(program.parent, program.parent.name)
    archive.with_name(f"{archive.name}.sha256").write_text(f"{hashlib.sha256(archive.read_bytes()).hexdigest()}  {archive.name}\n")


@pytest.fixture
def files(tmp_path):
    directory = tmp_path / "release"
    directory.mkdir()
    for name in NAMES:
        pack(directory, name)
    (directory / "install.sh").write_text((REPO / "install.sh").read_text().replace('RELEASE=""', f'RELEASE="{TAG}"'))
    return directory


@pytest.fixture
def github(tmp_path):
    place = tmp_path / "github"
    place.mkdir()
    (place / "known.json").write_text("{}")
    script(tmp_path / "bin/gh", GH)
    return place


def run(*words, github=None) -> subprocess.CompletedProcess:
    env = os.environ | ({"FAKE_GITHUB": str(github), "PATH": f"{github.parent}/bin:{os.environ['PATH']}"} if github else {})
    return subprocess.run(["/bin/bash", REPO / "packaging/release.sh", *map(str, words)], capture_output=True, text=True, env=env, cwd=REPO.parent)


def test_the_files_of_a_release(files):
    done = run("check", files)
    assert (done.returncode, done.stderr) == (0, "") and f"the files of {__version__}" in done.stdout


def _renamed(files):
    for end in (".tar.gz", ".tar.gz.sha256"):
        (files / f"{NAMES[1]}{end}").rename(files / f"other-name{end}")


def _of_another_file(files):
    checksum = files / f"{NAMES[0]}.tar.gz.sha256"
    checksum.write_text((files / f"{NAMES[1]}.tar.gz.sha256").read_text())


@pytest.mark.parametrize("spoil", [
    lambda files: (files / f"{NAMES[0]}.tar.gz").write_bytes(b"changed"),
    lambda files: (files / "install.sh").unlink(),
    lambda files: (files / "notes.txt").write_text("one too many"),
    lambda files: (files / "install.sh").write_text((REPO / "install.sh").read_text().replace('RELEASE=""', 'RELEASE="v0.0.1"')),
    lambda files: pack(files, NAMES[0], inside="another program"),
    _renamed, _of_another_file])
def test_files_that_do_not_belong_to_the_release(files, github, spoil):
    spoil(files)
    assert run("check", files).returncode != 0
    assert run("publish", files, TAG, github=github).returncode != 0 and json.loads((github / "known.json").read_text()) == {}


@pytest.mark.parametrize("known, tag, latest", [
    ({}, TAG, TAG), ({"v0.12.6": "published", "v1.0.0-rc1": "prerelease"}, TAG, TAG), ({TAG: "draft"}, TAG, TAG),
    ({"v0.12.6": "published", "v9.10.0": "published"}, "v9.9.0", None), ({"v9.9.0": "published"}, "v9.10.0", "v9.10.0"),
    ({"v0.12.6": "published"}, "v1.0.0-rc1", None)])
def test_only_the_newest_version_becomes_the_latest(files, github, known, tag, latest):
    """Also when the tag of an older one was made at the same time and comes through later."""
    (github / "known.json").write_text(json.dumps(known))
    for name in known:
        (github / name).mkdir()
    done = run("publish", files, tag, github=github)
    assert done.returncode == 0, done.stdout + done.stderr
    assert json.loads((github / "known.json").read_text()) == known | {tag: "prerelease" if "-" in tag else "published"}
    assert ((github / "latest").read_text() if (github / "latest").exists() else None) == latest
    assert sorted(path.name for path in (github / tag).iterdir()) == sorted(path.name for path in files.iterdir())


def test_nothing_is_published_while_github_does_not_answer(files, github):
    (github / "no answer").touch()
    done = run("publish", files, TAG, github=github)
    assert done.returncode == 1 and "Nothing was published" in done.stderr and json.loads((github / "known.json").read_text()) == {}


def test_nothing_is_published_twice_or_damaged(files, github):
    assert run("publish", files, TAG, github=github).returncode == 0
    again = run("publish", files, TAG, github=github)
    assert again.returncode == 1 and "is already published" in again.stderr
    (github / "loses bytes").touch()
    damaged = run("publish", files, "v9.9.9", github=github)
    assert damaged.returncode == 1 and "stays a draft" in damaged.stderr
    assert json.loads((github / "known.json").read_text())["v9.9.9"] == "draft"


@pytest.mark.parametrize("ci", ["", "true"])
def test_on_the_build_servers_a_missing_browser_is_a_failure(ci):
    """Elsewhere the tests of the pages are skipped."""
    done = subprocess.run([sys.executable, "-c", "from tests.browser import chrome; print(chrome.needs_chrome.kwargs['reason'])"], cwd=REPO,
                          env=os.environ | {"PATH": "/nonexistent", "CI": ci}, capture_output=True, text=True)
    assert (done.returncode != 0) == bool(ci) and "node is not installed" in done.stdout + done.stderr
