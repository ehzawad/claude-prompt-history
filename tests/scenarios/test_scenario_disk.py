"""A disk that is full, and a home that cannot be written to."""
import os
import random
import subprocess
import sys
from pathlib import Path

import pytest

from chronicle import record
from tests.scenarios.checks import facts, is_quiet_failure, is_whole, listed, said
from tests.scenarios.person import Person

MEGABYTE = 1_000_000


@pytest.fixture
def small_disk(tmp_path):
    """A disk of its own with 100 MB, as a Mac can make one without being asked for a password."""
    if sys.platform != "darwin":
        pytest.skip("only a Mac lets anybody make a small disk")
    image, place = tmp_path / "disk.sparseimage", tmp_path / "disk"
    place.mkdir()
    subprocess.run(["hdiutil", "create", "-quiet", "-size", "100m", "-type", "SPARSE", "-fs", "HFS+", "-volname", "chronicle-test", image], check=True)
    subprocess.run(["hdiutil", "attach", "-quiet", "-nobrowse", "-mountpoint", place, image], check=True)
    yield place
    subprocess.run(["hdiutil", "detach", "-quiet", "-force", place], check=True)


@pytest.fixture
def crowded(small_disk, tmp_path):
    """Somebody whose Chronicle is on that disk."""
    person = Person(tmp_path / "pc")
    person.chronicle = person.computer.chronicle = small_disk / "chronicle"
    person.env["CHRONICLE_HOME"] = str(person.chronicle)
    person.installs()
    yield person
    person.shut_down()


def fill(disk: Path, left: int) -> Path:
    """Leave only so many bytes."""
    filler = disk / "filler"
    with open(filler, "wb", buffering=0) as out:
        try:
            while True:
                out.write(b"\1" * 65536)
        except OSError:
            pass
        out.truncate(max(0, out.tell() - left))
    return filler


def noise(kilobytes: int, seed: int) -> str:
    """Text that takes as much room on the disk."""
    return random.Random(seed).randbytes(kilobytes * 500).hex()


def test_full_disk(crowded, small_disk):
    person = crowded
    old = person.works("Plant beans")
    assert person("process").code == 0
    page = person.page(old)
    stored = facts(person, old)
    person.goes_on(old, "Make a list", noise(1500, 1))
    new = person.works("Mow the lawn", noise(1500, 2), hours=40)
    for left in (0, MEGABYTE // 5, 3 * MEGABYTE):
        filler = fill(small_disk, left)
        done = person("process")
        assert is_quiet_failure(done), (left, done)
        assert "No space left on device" in said(done) or "disk is full" in said(done), left
        assert person.page(old).endswith("</html>\n") and record.verify(person.stored(old)) == [], left
        filler.unlink()
        assert "Plant beans" in listed(person, old), left
    if facts(person, old) == stored:
        assert person.page(old) == page
    done = person("process")
    assert (done.code, done.err) == (0, "")
    is_whole(person, old)
    is_whole(person, new)
    assert person("doctor", "--verify").code in (0, 1) and "complete and undamaged" in person("doctor", "--verify").out


def test_looking_things_up_while_the_disk_is_full(crowded, small_disk):
    person = crowded
    session = person.works("Plant beans")
    assert person("process").code == 0
    fill(small_disk, 0)
    for words in (("show", session.id[:8]), ("show", "beans"), ("search", "beans")):
        done = person(*words)
        assert done.code == 0 and ("Plant beans" in done.out or "An invented sentence" in done.out), (words, done)
    unnumbered = person("list")  # it cannot keep the numbers that the next command would use
    assert unnumbered.code == 0 or is_quiet_failure(unnumbered) and "disk is full" in unnumbered.err
    sick = person("doctor")
    assert sick.code == 1 and "0.0 GB free where Chronicle keeps its data" in said(sick)


# --- Read-only ---

def protect(directory: Path, yes: bool = True) -> None:
    """Take away, or give back, the right to write to a directory and everything in it."""
    for path in (directory, *directory.rglob("*")):
        if not path.is_symlink():
            mode = path.stat().st_mode
            path.chmod(mode & ~0o222 if yes else mode | 0o200)


@pytest.mark.skipif(os.getuid() == 0, reason="root may write everywhere")
def test_a_home_that_cannot_be_written_to(person):
    session = person.works("Plant beans")
    person("process")
    page = person.page(session)
    person.goes_on(session, "And peas")
    protect(person.chronicle)
    try:
        for words in (("process",), ("config", "model", "opus"), ("delete", session.id[:8], "--yes")):
            done = person(*words)
            assert is_quiet_failure(done) and str(person.chronicle) in done.err + done.out, (words, done)
        for words in (("list",), ("show", "beans"), ("search", "beans")):
            done = person(*words)
            assert "Traceback" not in done.err and "mistake in Chronicle" not in done.err, words
            assert done.code == 0 or str(person.chronicle) in done.err, (words, done)
        assert person("--version").code == person("-h").code == 0
        assert person.page(session) == page
    finally:
        protect(person.chronicle, False)
    done = person("process")
    assert (done.code, done.err) == (0, "")
    is_whole(person, session)


@pytest.mark.skipif(os.getuid() == 0, reason="root may write everywhere")
def test_installing_into_a_home_that_cannot_be_written_to(newcomer):
    newcomer.release()
    home = newcomer.computer.home
    protect(home)
    try:
        before = sorted(home.rglob("*"))
        done = newcomer.runs_installer()
        assert done.code == 1 and "Permission denied" in done.err and "Traceback" not in done.err
        assert sorted(home.rglob("*")) == before
    finally:
        protect(home, False)
    assert newcomer.runs_installer("--no-service").code == 0
