"""A heavy user's computer, and the session that went on for days. The limits are far above what a quiet computer needs."""
import os
import random
import re
import signal
import subprocess
import time
from datetime import UTC, datetime, timedelta

import pytest

from chronicle import record
from tests.browser.chrome import drive, needs_chrome
from tests.scenarios.checks import facts, is_whole, listed, rows
from tests.support.sessions import call

MANY = 2000
TURNS = 12_000  # of the large session, about 100 MB
WORDS = [f"{first}{second}{third}" for first in "bdfgklmnprst" for second in ("a", "e", "io", "ou") for third in ("n", "rl", "st", "m", "pe")]
_ID = re.compile(r"[0-9a-f]{8}(?=-[0-9a-f]{4}-4[0-9a-f]{3}-)")
_TIME = re.compile(r'(?<="timestamp":")[^"]+')


def words(chance: random.Random, how_many: int) -> str:
    return " ".join(chance.choices(WORDS, k=how_many))


def many_sessions(person, count: int) -> None:
    """Copies of one session with other ids, words and times, spread over 20 projects and 100 days."""
    first = person.works("PROMPT", "REPLY")
    text, chance = first.main.path.read_text(), random.Random(1)
    first.main.path.unlink()
    for number in range(count):
        copy = _ID.sub(lambda found: f"{int(found[0], 16) ^ (number * 7919 + 1):08x}", text)
        name = _ID.sub(lambda found: f"{int(found[0], 16) ^ (number * 7919 + 1):08x}", first.id)
        at = datetime.now(UTC) - timedelta(days=1, minutes=number * 72)
        copy = _TIME.sub(f"{at:%Y-%m-%dT%H:%M:%S.000Z}", copy).replace("PROMPT", f"Plant bed{number} {words(chance, 30)}")
        copy = copy.replace("REPLY", words(chance, 200)).replace("/work/garden", f"/work/garden{number % 20}")
        path = person.home.projects / f"-work-garden{number % 20}" / f"{name}.jsonl"
        path.parent.mkdir(exist_ok=True)
        path.write_text(copy)
        os.utime(path, (at.timestamp(), at.timestamp()))


def large_session(person, turns: int):
    """Days of work: many prompts, and calls whose results are long and all different."""
    session, chance = person.home.session(200, requests=False), random.Random(2)
    for number in range(turns):
        if number % 40 == 0:
            session.main.prompt(f"Go on with bed {number}. {words(chance, 60)}")
        made, = session.main.reply(words(chance, 40), call("Bash", command=f"cat beds/{number}"))
        session.main.result(made, words(chance, 1200))
        session.main.context.clear()
        session.main.rows.clear()
    session.main.reply("That was the last bed.")
    path = session.main.path
    os.utime(path, (time.time() - 86400,) * 2)
    return session


@pytest.fixture
def runs(person):
    """Run a command that must succeed within so many seconds and megabytes, and give what it printed."""
    def run(*command: str, seconds: float, megabytes: float) -> str:
        done = person.measured(*command)
        print(command, f"{done.seconds:.2f} s, {done.megabytes:.0f} MB")
        assert done.code == 0, done.out
        assert done.seconds < seconds and done.megabytes < megabytes, (command, done.seconds, done.megabytes)
        return done.out
    return run


def test_two_thousand_small_sessions(person, runs):
    many_sessions(person, MANY)
    assert f"Recorded {MANY:,} sessions: {MANY:,} new." in runs("process", "--no-summaries", seconds=150, megabytes=200)
    assert "Nothing new" in runs("process", "--no-summaries", seconds=15, megabytes=200)  # the slowest Mac of GitHub takes 9
    assert "bed0 " in runs("list", seconds=2, megabytes=150)
    assert runs("list", "--all", seconds=3, megabytes=150).count("Plant bed") == MANY
    assert "bed1234" in runs("search", "bed1234", seconds=2, megabytes=150)
    runs("search", "Plant", seconds=3, megabytes=150)
    assert f"{MANY:,} sessions." in runs("prompts", "--all", seconds=20, megabytes=150)
    assert "bed777" in runs("show", "bed777", seconds=2, megabytes=150)
    assert "2,000 of 2,000 records complete" in runs("doctor", "--verify", seconds=20, megabytes=200)
    for file in person.chronicle.glob("chronicle.db*"):
        file.unlink()
    assert "bed0 " in runs("list", seconds=30, megabytes=200)
    assert rows(person, "SELECT count(*) AS n FROM sessions")[0]["n"] == MANY


def test_a_very_large_session(person, runs):
    session = large_session(person, TURNS)
    assert session.main.path.stat().st_size > 150e6
    runs("process", "--no-summaries", seconds=100, megabytes=900)
    assert facts(person, session)["tools"][0]["calls"] == TURNS
    runs("process", seconds=100, megabytes=900)
    assert " yes " in listed(person, session) and len(person.claude.calls[-1]["prompt"]) < 2e6
    assert "Go on with bed 0" in runs("list", seconds=3, megabytes=150)
    runs("show", "1", seconds=3, megabytes=150)
    assert session.id[:8] in runs("search", "last bed", seconds=2, megabytes=150)
    runs("doctor", "--verify", seconds=30, megabytes=900)
    is_small = {path.name: path.stat().st_size / session.main.path.stat().st_size for path in person.stored(session).iterdir() if path.is_file()}
    assert is_small["record.jsonl.gz"] < 0.25 and is_small["detail.html"] < 0.3
    session.main.prompt("One more bed")
    session.main.reply("It is ready.")
    os.utime(session.main.path, (time.time() - 80000,) * 2)
    runs("process", "--no-summaries", seconds=100, megabytes=900)
    lines = person.record(session)
    assert record.verify(person.stored(session)) == [] and lines[-1]["events"] == session.main.path.read_bytes().count(b"\n")


@needs_chrome
def test_the_page_of_a_very_large_session_in_a_browser(person):
    session = large_session(person, TURNS)
    assert person.measured("process", "--no-summaries").code == 0
    begun = time.monotonic()
    results, log = drive({"open": (person.stored(session) / "detail.html").as_uri()},
                         {"until": "document.body.textContent.includes('Go on with bed 0')", "within": 20000}, {"heap": True})
    assert log == [] and time.monotonic() - begun < 30 and results[1]["value"]


@pytest.mark.parametrize("times", [1, 2])
def test_ctrl_c_during_a_very_large_session(person, times):
    """One Ctrl-C may finish what was begun, the second may not wait."""
    session = large_session(person, TURNS // 2)
    process = person.start("process", stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    time.sleep(2)
    begun = time.monotonic()
    for _ in range(times):
        os.killpg(process.pid, signal.SIGINT)
        time.sleep(0.3)
    out, err = process.communicate(timeout=600)
    assert process.returncode == 130 and b"Traceback" not in out + err
    if times == 2:
        assert time.monotonic() - begun < 5
    assert person.claude.calls == [] and b"with 1 Claude call" not in out
    assert person.measured("process").code == 0
    is_whole(person, session, [])
