"""What Chronicle keeps about invented sessions once they are summarized: index rows and summary.json.

    garden = Project("-home-kim-garden")
    session = garden.add(day=3, title="Plant beans", files=2)     # with a summary
    garden.add(day=4, notes=None)                                 # without one
"""
from __future__ import annotations

import hashlib
import json
import random
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from chronicle import db, library, paths

START = datetime(2031, 3, 1, 10, tzinfo=UTC)
MODEL = "claude-test-1"


def made_up(title: str, **changed) -> dict:
    """What Claude wrote about a session with this title."""
    return {"title": title, "outcome": f"{title} is done.", "what_happened": [f"The work on “{title}” went well."],
            "decisions": [{"what": f"Begin {title}", "why": "It was due.", "alternatives": ["Wait"], "evidence": ["t-1"]}],
            "open_items": [f"Look at {title} again."]} | changed


def tokens(steps: int) -> dict:
    return {"input_tokens": 10 * steps, "output_tokens": 200 * steps, "cache_creation_input_tokens": 500 * steps,
            "cache_read_input_tokens": 9000 * steps, "thinking_tokens": 20 * steps}


class Project:
    def __init__(self, name: str):
        self.name = name
        self.directory = name.replace("-", "/")
        self.count = 0

    def _new(self, day: float) -> tuple[str, datetime]:
        self.count += 1
        source = random.Random(f"{self.name} {self.count}")
        return str(uuid.UUID(int=source.getrandbits(128), version=4)), START + timedelta(days=day)

    def add(self, day: float, title: str = "Plant beans", notes: dict | None | str = "made up", prompts: int = 3, files: int | list[dict] = 1,
            calls: int = 10, failed: int = 1, models: dict[str, int] | None = None, stale: bool = False,
            hours: float = 1, **facts) -> str:
        """A captured session, in the index and on disk; its id."""
        session, start = self._new(day)
        end = start + timedelta(hours=hours)
        started, ended = (moment.isoformat(timespec="milliseconds").replace("+00:00", "Z") for moment in (start, end))
        used = [{"model": model, "steps": steps, **tokens(steps)} for model, steps in (models or {MODEL: 20}).items()]
        steps = sum(one["steps"] for one in used)
        facts = {
            "session": session, "project": self.name, "title": title, "name": title, "started": started, "ended": ended,
            "worked_ms": int(hours * 1_800_000), "directories": [self.directory], "been_in": [self.directory], "prompts": prompts,
            "turns": {"typed": prompts} if prompts else {}, "steps": steps, "unanswered": 0,
            "compactions": 0, "api_errors": 0, "usage": tokens(steps), "models": used, "recorded_cost_usd": None,
            "calls": calls, "failed_calls": failed, "denied_calls": 0,
            "tools": [{"tool": "Bash", "calls": calls, "failed": failed}] if calls else [],
            "files": files if isinstance(files, list) else [
                {"path": f"{self.directory}/bed{number}.py", "state": "changed", "added": 5, "removed": 2, "exact": True,
                 "calls": [f"c-{number}"]} for number in range(files)],
            "commits": [], "pushes": [], "pull_requests": [], "agents": {"count": 0, "in_workflows": 0, "outcomes": {}},
            "workflows": {"count": 0, "outcomes": {}}, "missing": {}, "not_counted": {}} | facts
        given = made_up(title) if notes == "made up" else notes
        row = db.Session(session, self.name, self.directory, title, started, ended, ended, prompts=prompts, tool_calls=calls,
                         facts=facts, record_sha256="ab" * 32)
        said = [db.Entry("prompt", f"Prompt {n}", f"t-{n}", (start + (end - start) * n / prompts).isoformat()) for n in range(prompts)]
        with db.connect() as conn:  # first, or a new database would want to read the files below
            db.save_session(conn, row, said, db.Summary("stale" if stale else "ok" if given else "none"))
        directory = paths.make_dir(library.place(session, self.name))
        for name in (paths.RECORD_NAME, paths.DETAIL_NAME, paths.SUMMARY_NAME):
            (directory / name).write_text("invented")
        if given is not None:
            (directory / paths.SUMMARY_DATA_NAME).write_text(json.dumps(given | {"schema": 1, "session": session, "facts": facts}))
        return session


def tree(directory: Path) -> dict[str, tuple]:
    """Everything that would show a change under `directory`."""
    return {str(path): (path.lstat().st_mode, path.lstat().st_mtime_ns, path.lstat().st_ino,
                        hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else sorted(map(str, path.iterdir())))
            for path in (directory, *directory.rglob("*"))}
