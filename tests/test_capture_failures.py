"""Fail or die at every step of writing: the last record must stand and the next capture must be whole."""
import builtins
import os
import signal
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

from chronicle import paths, record, sources
from tests.support import sessions
from tests.support.sessions import image, png

REPO = Path(__file__).parent.parent


class Stop(BaseException):
    """A crash: nothing may catch it."""


def arrange(tmp_path):
    """A stored session, with new rows, a new image, lost rows and stashed output waiting."""
    home, out = sessions.Home(tmp_path), tmp_path / "out"
    made = sessions.small(home)
    made.write("tool-results/x.txt", "kept words " * 50)
    output = made.task_output("b1", "background words")
    session, = sources.discover(home.root, home.tasks)
    record.capture(session, out)
    output.write_text("background words and more")
    sources.stash(sources.refresh(session), out)
    output.unlink()
    (made.dir / "tool-results" / "x.txt").unlink()
    made.main.prompt([image(), image(png(5))])
    return made, home, out


def texts(out):
    """Each row, except the output whose first half the whole one replaces."""
    rows = Counter(repr(event.row) for event in record.load(out / paths.RECORD_NAME).events)
    del rows[repr("background words")]
    return rows


class Steps:
    """Counts the calls that change or sync files below `out`, and fails the chosen one."""

    def __init__(self, monkeypatch, out, fail_at=None, error=None):
        self.out, self.fail_at, self.error, self.names = str(out), fail_at, error, []
        for name in ("replace", "unlink", "fsync", "mkdir", "rmdir", "utime"):
            monkeypatch.setattr(os, name, self.wrap(name, getattr(os, name)))
        monkeypatch.setattr(builtins, "open", self.opening(builtins.open))

    def step(self, name):
        self.names.append(name)
        if len(self.names) - 1 == self.fail_at:
            raise self.error

    def wrap(self, name, real):
        def call(target, *args, **options):
            if isinstance(target, int) or str(target).startswith(self.out):
                self.step(name)
            return real(target, *args, **options)
        return call

    def opening(self, real):
        def call(path, mode="r", *args, **options):
            file = real(path, mode, *args, **options)
            if str(path).startswith(self.out) and set(mode) & set("wxa"):
                try:
                    self.step("open")
                except BaseException:
                    file.close()
                    raise
                return Writing(file, self)
            return file
        return call


class Writing:
    def __init__(self, file, steps):
        self._file, self._steps = file, steps

    def write(self, data):
        self._file.write(data[: len(data) // 2])
        self._steps.step("write")
        self._file.write(data[len(data) // 2:])

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self._file.close()

    def __getattr__(self, name):
        return getattr(self._file, name)


def count_steps(tmp_path, monkeypatch):
    _, home, out = arrange(tmp_path)
    session, = sources.discover(home.root, home.tasks)
    with monkeypatch.context() as patch:
        steps = Steps(patch, out)
        assert record.capture(session, out).status == "written"
    return steps.names


@pytest.mark.parametrize("error", [OSError(28, "No space left on device"), Stop()], ids=["full", "crash"])
def test_a_failure_at_any_step_loses_nothing(tmp_path, monkeypatch, error):
    names = count_steps(tmp_path / "count", monkeypatch)
    assert {"open", "write", "fsync", "replace"} <= set(names)
    for step, name in enumerate(names):
        made, home, out = arrange(tmp_path / str(step))
        before = texts(out)
        session, = sources.discover(home.root, home.tasks)
        with monkeypatch.context() as patch:
            Steps(patch, out, step, error)
            try:
                record.capture(session, out)
            except type(error):
                pass
        assert record.verify(out) == [], (step, name)
        after = texts(out)
        assert not before - after, (step, name)
        record.capture(sources.refresh(session), out)
        assert record.verify(out) == [], (step, name)
        final = texts(out)
        assert not after - final, (step, name)
        assert repr("background words and more") in final, (step, name)
        assert sum(final.values()) == sum(before.values()) + 2, (step, name)
        left = [path for path in out.rglob("*") if path.name.startswith(".") or "pending" in path.parts]
        # A temporary file that could not be removed goes when another process captures.
        assert left == [] or name == "unlink", (step, name)


def test_a_killed_process_leaves_the_last_record_and_the_next_cleans_up(tmp_path):
    made, home, out = arrange(tmp_path)
    for _ in range(3000):
        made.main.prompt(made.name(900))
    before = (out / paths.RECORD_NAME).read_bytes()
    code = ("import sys; from pathlib import Path; from chronicle import record, sources\n"
            "root, tasks, out = map(Path, sys.argv[1:])\n"
            "session, = sources.discover(root, tasks)\n"
            "print('go', flush=True)\n"
            "while True: record.capture(session, out, force=True)\n")
    seen = False
    for _ in range(12):
        child = subprocess.Popen([sys.executable, "-c", code, home.root, home.tasks, out], stdout=subprocess.PIPE,
                                 cwd=REPO, env={**os.environ, "PYTHONPATH": str(REPO)})
        child.stdout.readline()
        while not (temps := list(out.glob(".*.tmp"))) and child.poll() is None:
            pass
        child.send_signal(signal.SIGKILL)
        child.wait()
        child.stdout.close()
        seen = seen or bool(temps)
        assert record.verify(out) == []
    assert seen and (out / paths.RECORD_NAME).read_bytes()[:2] == before[:2]
    session, = sources.discover(home.root, home.tasks)
    record.capture(session, out, force=True)
    assert record.verify(out) == [] and list(out.glob(".*.tmp")) == []


def test_a_store_that_cannot_be_written_is_an_error_not_a_silence(tmp_path):
    home, out = sessions.Home(tmp_path), tmp_path / "out"
    sessions.small(home)
    session, = sources.discover(home.root, home.tasks)
    out.write_text("a file is in the way")
    with pytest.raises(OSError):
        record.capture(session, out)
