"""The pretend `claude` that the other tests rely on."""
import os
import subprocess
import time

from tests.support import fake_claude
from tests.support.fake_claude import FakeClaude


def test_calls_that_start_together_each_take_their_own_turn(tmp_path, monkeypatch):
    fake = FakeClaude(tmp_path)
    write = os.write

    def write_while_another_starts(file, data):
        write(file, data)
        with open(fake.state / "turn", "ab") as turns:
            turns.write(data)

    monkeypatch.setattr(os, "write", write_while_another_starts)
    assert [fake_claude.take_turn(fake.state), fake_claude.take_turn(fake.state)] == [1, 3]


def test_a_call_that_nobody_waits_for_ends(tmp_path):
    """Or it would stay for minutes after a test that killed whoever called."""
    fake = FakeClaude(tmp_path)
    fake.plan("hangs")
    caller = subprocess.Popen(["/bin/sh", "-c", f"{fake.command} & wait"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
    while not fake.calls:
        time.sleep(0.02)
    pid = fake.calls[0]["pid"]
    time.sleep(0.5)
    os.kill(pid, 0)
    caller.kill()
    caller.wait()
    deadline = time.monotonic() + 10
    while subprocess.run(["ps", "-p", str(pid)], stdout=subprocess.DEVNULL).returncode == 0:
        assert time.monotonic() < deadline
        time.sleep(0.05)
