"""A disk that is full, and a home that cannot be written to."""
import contextlib
import os
import random
import subprocess
import sys
import time
from pathlib import Path

import pytest

import chronicle
from chronicle import record
from tests.scenarios.checks import facts, is_quiet_failure, is_whole, listed, said
from tests.scenarios.person import Person

MEGABYTE = 1_000_000


@pytest.fixture
def small_disk(tmp_path):
    """A disk of its own with 200 MB. Anybody can make one on a Mac; on Linux it takes root, which the build servers give."""
    image, place = tmp_path / "disk.sparseimage", tmp_path / "disk"
    place.mkdir()
    if sys.platform != "darwin":
        if not os.environ.get("CI"):
            pytest.skip("only root can make a small disk here")
        subprocess.run(["sudo", "-n", "mount", "-t", "tmpfs", "-o", f"size=200m,mode=700,uid={os.getuid()},gid={os.getgid()}", "tmpfs", place],
                       check=True)
        yield place
        subprocess.run(["sudo", "-n", "umount", "--lazy", place], check=True)
        return
    subprocess.run(["hdiutil", "create", "-quiet", "-size", "200m", "-type", "SPARSE", "-fs", "HFS+", "-volname", "chronicle-test", image],
                   check=True)
    attached = subprocess.run(["hdiutil", "attach", "-nobrowse", "-mountpoint", place, image], check=True, capture_output=True, text=True)
    device = attached.stdout.split()[0]  # the folder no longer leads to it once it is unmounted, which may be before it is let go
    yield place
    for _ in range(60):  # macOS may still be busy with it
        done = subprocess.run(["hdiutil", "detach", "-force", device], capture_output=True, text=True)
        if done.returncode == 0:
            return
        time.sleep(0.5)
    raise AssertionError(f"cannot let go of {device}: {done.stderr}")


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
        for size in (1 << 16, 1 << 9):
            with contextlib.suppress(OSError):
                while True:
                    out.write(b"\1" * size)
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


@pytest.mark.parametrize("left", [0, 20_000, 3 * MEGABYTE])
def test_the_user_is_told_that_the_disk_is_full(crowded, small_disk, left):
    """Not that the database cannot be opened, which sounds as if it were broken."""
    person = crowded
    person.works("Plant beans")
    assert person("process").code == 0
    person.works("Make a list", noise(5000, 1))
    fill(small_disk, left)
    done = person("process")
    assert is_quiet_failure(done)
    assert "No space left on device" in said(done) or "disk is full" in said(done), done
    for words in (("list",), ("show", "beans"), ("search", "beans"), ("config", "effort", "low"), ("doctor",)):
        done = person(*words)
        about_the_disk = any(text in said(done) for text in ("disk is full", "No space left on device", "0.0 GB free where Chronicle keeps"))
        assert (done.code, done.err) == (0, "") or is_quiet_failure(done) and about_the_disk, (words, done)
        assert "[Errno" not in done.err, (words, done)


def test_the_very_first_commands_on_a_full_disk(crowded, small_disk):
    crowded.works("Plant beans")
    fill(small_disk, 0)
    for words in (("process", "--no-summaries"), ("config", "effort", "low")):
        done = crowded(*words)
        assert is_quiet_failure(done) and "the disk is full" in said(done) and "Make room, then try again." in said(done), done
        assert "[Errno" not in done.err, done


@pytest.fixture
def cramped(small_disk, tmp_path):
    """Somebody whose whole HOME is on that disk."""
    person = Person(small_disk / "pc")
    person.computer.state = tmp_path / "state"
    person.computer.state.mkdir()
    person.env["FAKE_STATE"] = str(person.computer.state)
    person.installs()
    yield person
    person.shut_down()


@pytest.mark.parametrize("left", [0, 12_000])
def test_setting_up_on_a_full_disk(cramped, small_disk, left):
    before = sorted(cramped.chronicle.glob("runtime/*"))
    filler = fill(small_disk, left)
    for words in (("service", "on"), ("update", chronicle.__version__), ("doctor",)):
        done = cramped(*words)
        assert is_quiet_failure(done), (words, done)
        assert "full" in said(done) and "ake room, then try again." in said(done) or any(  # what systemctl and curl say of it
            words in said(done) for words in ("No space left on device", "Failure writing output")), (words, done)
        assert "[Errno" not in done.out + done.err, (words, done)
    assert sorted(cramped.chronicle.glob("runtime/*")) == before
    filler.unlink()
    assert cramped("service", "on").code == 0


def test_the_service_says_that_the_disk_is_full_when_the_daemon_cannot(crowded, small_disk):
    assert crowded("service", "on").code == crowded("service", "off").code == 0
    log = crowded.chronicle / "daemon.log"
    fill(small_disk, 0)
    with contextlib.suppress(OSError), open(log, "ab", buffering=0) as out:
        out.write(b"\n" * 4096)  # what was free behind its end
    done = crowded("service", "on")
    assert is_quiet_failure(done) and "the disk is full" in said(done) and "Make room, then try again." in said(done), done


def test_looking_things_up_while_the_disk_is_nearly_full(crowded, small_disk):
    person = crowded
    session = person.works("Plant beans")
    assert person("process").code == 0
    fill(small_disk, MEGABYTE)
    for words in (("list",), ("show", session.id[:8]), ("show", "beans"), ("search", "beans"), ("open", "beans")):
        done = person(*words)
        assert (done.code, done.err) == (0, ""), (words, done)
    sick = person("doctor")
    assert sick.code == 1 and "0.0 GB free where Chronicle keeps its data" in said(sick)


def test_the_service_goes_on_when_there_is_room_again(crowded, small_disk):
    person = crowded
    assert person("service", "on").code == 0
    session = person.works("Make a list", noise(5000, 1))
    filler = fill(small_disk, 2 * MEGABYTE)
    person.wait_for(lambda: "No space left on device" in person.log() or "disk is full" in person.log(), 40)
    assert not (list(person.chronicle.glob("sessions/*/*/detail.html")))
    filler.unlink()
    os.utime(session.main.path)  # the next look is due when the session goes on
    person.goes_on(session, "Shorten the list")
    person.wait_for(lambda: person.is_stored(session) and (person.stored(session) / "detail.html").exists(), 60)
    assert "Traceback" not in person.log() and person.computer.holder() == person.computer.service_pid()
    assert person("process").code == 0
    is_whole(person, session)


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
        done = newcomer.runs_installer("--service")
        assert done.code == 1 and "Permission denied" in done.err and "Traceback" not in done.err
        assert sorted(home.rglob("*")) == before
    finally:
        protect(home, False)
    assert newcomer.runs_installer("--no-service").code == 0
