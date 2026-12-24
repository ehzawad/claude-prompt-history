"""Sessions that Chronicle 0.12.x summarized. Its files are read here and never written.

    projects/<key>/sessions/<date>_<time>_<8 characters of the id>_<title>.md
    .processed/<hash>    first line: the whole session id

`<key>` is Claude Code's project name without its first dash, or up to 0.9.1 with it. A session file holds what Claude wrote
about the session, then a log of every turn, then the prompts.
"""
from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from . import db, paths, projects

KIND = "0.12"  # of a hit in these files, next to the kinds of db.Entry

_FILE = re.compile(r"(\d{4}-\d\d-\d\d_\d{4}|unknown)_([0-9a-f]{8})(?:_(.*))?\.md")
_ABOUT = re.compile(r"\*\*Session\*\*: .*? \| \*\*Date\*\*: (.*?) \| \*\*Branch\*\*: .* \| \*\*Turns\*\*: (\d+)")
_DIRECTORY = "**Project**: "
_WRITTEN_PART = re.compile(r"\n## Turn-by-turn log\n|\n<details><summary>User prompts \(verbatim\)</summary>\n")
_SECTION = re.compile(
    r"^## (Summary|What happened|Key decisions|Problems solved|Developer reasoning|Follow-ups & clarifications"
    r"|Technical details|Architecture|Planning|Open questions|Cross-references|Notable activity|Other|Files changed)$", re.M)
_LABEL = re.compile(r"^\*\*([A-Z][\w ]*)\*\*:[ ]?", re.M)


@dataclass(frozen=True)
class Old:
    """One session as 0.12 stored it."""
    id: str          # only its first 8 characters when 0.12 did not note the rest
    project: str     # as Claude Code and `sessions/` name it
    title: str
    started: str     # ISO 8601 UTC, "" when unknown
    directory: str   # where the session ran
    turns: int
    path: Path


def sessions(project: str | None = None, covered: bool = False) -> list[Old]:
    """Newest first. Without those that 1.0 holds itself, unless `covered`; never one the user deleted."""
    hidden = {marker.name for marker in paths.deleted_dir().glob("*")}
    if not covered:
        hidden |= {record.parent.name for record in paths.sessions_dir().glob(f"*/*/{paths.RECORD_NAME}")}
    hidden |= {name[:8] for name in hidden}  # for entries whose whole id is not known
    whole = _whole_ids()
    found = []
    for path in paths.legacy_projects_dir().glob("*/sessions/*.md"):
        name = _FILE.fullmatch(path.name)
        known = whole.get(name[2], name[2]) if name else ""
        if name and known not in hidden:
            found.append(_old(path, name, known))
    return sorted((old for old in found if project in (None, old.project)), key=lambda old: (old.started, old.id), reverse=True)


def find(text: str) -> list[Old]:
    """Sessions whose id starts with `text` (4 characters or more), else those with all its words in the title."""
    prefix, words, known = text.strip().lower(), text.casefold().split(), sessions()
    if re.fullmatch(r"[0-9a-f-]{4,36}", prefix):
        by_id = [old for old in known if old.id.startswith(prefix) or prefix.startswith(old.id)]
        if by_id:
            return by_id
    return [old for old in known if words and all(word in old.title.casefold() for word in words)]


def search(text: str, project: str | None = None) -> list[db.Hit]:
    """Sessions whose file holds every word of `text`, newest first. "Quoted words" stay together."""
    terms = [quoted or word for quoted, word in re.findall(r'"([^"]+)"|(\S+)', text)]
    patterns = [re.compile(re.escape(term), re.I) for term in terms]
    hits = []
    for old in sessions(project) if patterns else ():
        content = _read(old.path)
        places = [pattern.search(content) for pattern in patterns]
        if all(places):
            count = sum(1 for _ in patterns[0].finditer(content))
            hits.append(db.Hit(old.id, old.project, old.title, KIND, "", old.started, _around(content, places[0]), count))
    return hits


def text(old: Old) -> str:
    """The whole file."""
    return _read(old.path)


def digest(old: Old) -> dict:
    """What Claude wrote about the session, under the names summary.json uses."""
    parts = _sections(_plain(_WRITTEN_PART.split(_read(old.path), 1)[0]))
    return {
        "title": old.title, "outcome": " ".join(parts.get("Summary", "").split()),
        "what_happened": [*_paragraphs(parts.get("What happened", "")),
                          *_paragraphs(_LABEL.sub(r"\1: ", parts.get("Problems solved", "")))],
        "decisions": list(_decisions(parts.get("Key decisions", ""))),
        "open_items": [*_points(parts.get("Open questions", "")),
                       *_points(_labelled(parts.get("Planning", "")).get("Deferred", ""))],
    }


# --- One file ---

def _old(path: Path, name: re.Match, known_id: str) -> Old:
    with open(path, encoding="utf-8", errors="replace") as file:
        head = [file.readline(10_000).rstrip("\n") for _ in range(4)]
    about = _ABOUT.fullmatch(head[2])
    day, minute = (name[1][:10], name[1][11:]) if name[1] != "unknown" else ("", "")
    from_name = f"{day}T{minute[:2]}:{minute[2:]}:00Z" if day else ""
    dated = about and re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", about[1])
    directory = head[3].removeprefix(_DIRECTORY) if head[3].startswith(_DIRECTORY) else ""
    return Old(
        id=known_id, project=_project(path.parent.parent.name, directory),
        title=_plain(head[0].removeprefix("# ")) if head[0].startswith("# ") else (name[3] or "").replace("-", " "),
        started=about[1].replace(" ", "T") + "Z" if dated else from_name,
        directory=directory,
        turns=int(about[2]) if about else 0, path=path)


def _project(key: str, directory: str) -> str:
    """Claude Code's name. "-x" is the folder "/x" as it was kept up to 0.9.1, or "/.x" as it was kept later."""
    name = "-" + key
    return key if key.startswith("-") and not projects.folder_of(name, [directory]) else name


def _whole_ids() -> dict[str, str]:
    """Session ids by their first 8 characters."""
    ids = {}
    for marker in (paths.home() / ".processed").glob("*"):
        first = _read(marker).partition("\n")[0].strip()
        if paths.is_session_id(first):
            ids[first[:8]] = first
    return ids


def _read(path: Path) -> str:
    return path.read_text("utf-8", errors="replace")


def _plain(text: str) -> str:
    """0.12 wrote some tags of a summary as entities."""
    return text.replace("&lt;", "<").replace("&gt;", ">")


def _around(content: str, found: re.Match, width: int = 60) -> str:
    start, end = max(0, found.start() - width), found.end() + width
    return ("…" if start else "") + " ".join(content[start:end].split()) + ("…" if end < len(content) else "")


# --- What Claude wrote ---

def _sections(written: str) -> dict[str, str]:
    _, *parts = _SECTION.split(written)
    named: dict[str, str] = {}
    for name, content in zip(parts[::2], parts[1::2]):
        named.setdefault(name, content.strip())
    return named


def _paragraphs(content: str) -> list[str]:
    return [" ".join(part.split()) for part in re.split(r"\n\s*\n", content) if part.strip()]


def _points(content: str) -> list[str]:
    return [line[2:].strip() for line in content.splitlines() if line.startswith("- ") and line[2:].strip()]


def _labelled(content: str) -> dict[str, str]:
    """The texts behind `**Label**:`, each up to the next label."""
    _, *parts = _LABEL.split(content)
    return {name: text.strip() for name, text in zip(parts[::2], parts[1::2])}


def _decisions(content: str) -> Iterator[dict]:
    for block in re.split(r"^### ", content, flags=re.M)[1:]:
        what, _, rest = block.partition("\n")
        named = _labelled(rest)
        yield {"what": re.sub(r" _([^_]+)_$", r" (\1)", what.strip()),  # a status such as "deferred"
               "why": " ".join(named.get("Rationale", "").split()) or None,
               "alternatives": _points(named.get("Alternatives considered", ""))}
