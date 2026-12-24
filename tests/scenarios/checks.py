"""What must be true of Chronicle's files whatever happened before, read without Chronicle's own index."""
from __future__ import annotations

import base64
import gzip
import hashlib
import json
import re
import sqlite3
import stat
from pathlib import Path

from chronicle import record
from tests.oracle.oracle import Oracle
from tests.scenarios.person import Person
from tests.support.sessions import Session

NAMES = {"record.jsonl.gz", "detail.html", "summary.md", "summary.json", "files"}


def is_whole(person: Person, session: Session, transcripts: list[Path] | None = None) -> None:
    """One directory, whose files belong together, and in which the oracle finds everything Claude Code wrote.

    `transcripts` are the session's when they are not where it began, or empty when nothing is left to compare.
    """
    directory = person.stored(session)
    left = {path.name for path in directory.iterdir()} - NAMES
    assert not left, f"{left} left in {directory}"
    for path in (directory, *directory.rglob("*")):
        assert stat.S_IMODE(path.stat().st_mode) == (0o700 if path.is_dir() else 0o600), path
        assert not path.name.startswith("."), path
    assert record.verify(directory) == []
    digest = hashlib.sha256((directory / "record.jsonl.gz").read_bytes()).hexdigest()
    page = (directory / "detail.html").read_text()
    assert f'<meta name="chronicle-record" content="{digest}">' in page and page.endswith("</html>\n")
    assert row(person, session)["record_sha256"] == digest
    text = (directory / "summary.md").read_text()
    assert text.startswith("# ") and "[detail.html](detail.html)\n" in text and text.endswith("Keep your own notes in another one.*\n")
    if (directory / "summary.json").exists():
        assert json.loads((directory / "summary.json").read_text())["session"] == session.id
    transcripts = [session.main.path] if transcripts is None else transcripts
    if transcripts:
        tasks = sorted(session.home.tasks.glob(f"*/{session.id}/tasks/*.output"))
        report = Oracle(transcripts, directory, 1, tasks).report()
        assert report["ok"], json.dumps(report, indent=1)


def row(person: Person, session: Session) -> sqlite3.Row:
    """What the index holds of a session."""
    return rows(person, "SELECT * FROM sessions WHERE id = ?", session.id)[0]


def rows(person: Person, query: str, *values: object) -> list[sqlite3.Row]:
    conn = sqlite3.connect(person.chronicle / "chronicle.db", isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute(query, values).fetchall()
    finally:
        conn.close()


def said(done) -> str:
    """What was printed, whatever the width of the terminal."""
    return " ".join((done.out + done.err).split())


def is_quiet_failure(done) -> bool:
    """An error a user can read: on stderr or in the report, without a traceback."""
    return done.code != 0 and "Traceback" not in done.out + done.err and "mistake in Chronicle" not in done.err


def facts(person: Person, session: Session) -> dict:
    """The figures that the index holds of a session."""
    return json.loads(row(person, session)["facts"])


def unpacked(page: str) -> str:
    """A page whose packed parts stand in it as text."""
    return re.sub(r"(<script[^>]*data-seg[^>]*>)([^<]*)(</script>)",
                  lambda found: found[1] + gzip.decompress(base64.b64decode(found[2])).decode() + found[3], page)


def nodes(person: Person, session: Session) -> list[dict]:
    """What the page holds in its packed parts, in order."""
    parts = re.findall(r"<script[^>]*data-seg[^>]*>(.*?)</script>", unpacked(person.page(session)), re.S)
    return [json.loads(line) for part in parts for line in part.splitlines()]


def listed(person: Person, session: Session) -> str:
    """The line of `chronicle list` that shows a session."""
    number = [one["id"] for one in rows(person, "SELECT id FROM sessions ORDER BY ended_at DESC, id")].index(session.id) + 1
    line, = (line for line in person("list", "--all").lines if re.match(rf" *{number}  ", line))
    return line
