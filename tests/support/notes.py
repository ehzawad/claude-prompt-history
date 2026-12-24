"""What Chronicle keeps about invented sessions once they are summarized: index rows, summary.json and files of 0.12.

    garden = Project("-home-kim-garden")
    session = garden.add(day=3, title="Plant beans", files=2)     # with a summary
    garden.add(day=4, notes=None)                                 # without one
    garden.add_old(day=1, title="Dig a bed")                      # kept by 0.12
"""
from __future__ import annotations

import hashlib
import json
import random
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from chronicle import db, paths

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
        directory = paths.make_dir(paths.session_dir(session, self.name))
        for name in (paths.RECORD_NAME, paths.DETAIL_NAME, paths.SUMMARY_NAME):
            (directory / name).write_text("invented")
        if given is not None:
            (directory / paths.SUMMARY_DATA_NAME).write_text(json.dumps(given | {"schema": 1, "session": session, "facts": facts}))
        return session

    def add_old(self, day: float, title: str = "Dig a bed", written: str | None = None, whole_id: bool = True) -> str:
        """A session as 0.12 stored it; its id."""
        session, start = self._new(day)
        folder = paths.legacy_projects_dir() / self.name.removeprefix("-") / "sessions"
        folder.mkdir(parents=True, exist_ok=True)
        slug = "".join(letter if letter.isalnum() else "-" for letter in title.lower())[:40].rstrip("-")
        (folder / f"{start:%Y-%m-%d_%H%M}_{session[:8]}_{slug}.md").write_text(
            old_file(session, title, start, self.directory, WRITTEN if written is None else written), "utf-8")
        if whole_id:
            markers = paths.home() / ".processed"
            markers.mkdir(exist_ok=True)
            (markers / hashlib.sha256(session.encode()).hexdigest()[:16]).write_text(f"{session}\n{start.isoformat()}\n0.0000\n")
        return session


WRITTEN = """\
## Summary

The bed is dug.
It is two metres long.

## What happened

First the lawn was cut away.

Then the spade broke.

## Key decisions

### Dig by hand
**Context**: The ground is soft
**Rationale**: A digger would
crush the roots.
**Alternatives considered**:
- Rent a digger

### Fence the bed _deferred_

## Problems solved

**Problem**: The spade broke
**Solution**: Borrow one

## Planning

**Initial plan**: One bed

**Deferred**:
- The fence

## Open questions

- Which beans?
- How deep?
"""


def old_file(session: str, title: str, start: datetime, directory: str, written: str) -> str:
    """A session file as 0.12.6 writes it, with a log that quotes such a file."""
    return f"""\
# {title}

**Session**: {session[:8]} | **Date**: {start:%Y-%m-%d %H:%M:%S} | **Branch**: main | **Turns**: 12
**Project**: {directory}

{written}
## Turn-by-turn log

### Turn index

- `T001` · {start:%H:%M:%S} · USER #1 — Please dig the new bed

### Full chronological log

<details><summary>Full chronological log — 1 turns, 0 tool calls, 0 tool outputs · untruncated</summary>

T001 · [{start:%H:%M:%S}] · USER #1

````
Please dig the new bed

```
## Summary

Only quoted here.
```
````

</details>

---

<details><summary>User prompts (verbatim)</summary>

**Prompt 1** ({start:%Y-%m-%d %H:%M:%S}):
> Please dig the new bed

</details>
"""


def tree(directory: Path) -> dict[str, tuple]:
    """Everything that would show a change under `directory`."""
    return {str(path): (path.lstat().st_mode, path.lstat().st_mtime_ns, path.lstat().st_ino,
                        hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else sorted(map(str, path.iterdir())))
            for path in (directory, *directory.rglob("*"))}
