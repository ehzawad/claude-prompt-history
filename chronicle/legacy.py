"""Sessions that Chronicle 0.12.x summarized. Its files are read here and never written.

    projects/<key>/sessions/<date>_<time>_<8 characters of the id>_<title>.md
    .processed/<hash>    first line: the whole session id

`<key>` is Claude Code's project name without its first dash, or up to 0.9.1 with it. A session file holds what Claude wrote
about the session, then a log of every turn, then the prompts.
"""
from __future__ import annotations

import html
import re
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from . import db, deletions, paths, projects
from .terminal import warn

KIND = "0.12"  # the label of all that comes from these files

_FILE = re.compile(r"(\d{4}-\d\d-\d\d_\d{4}|unknown)_([0-9a-f]{8})(?:_(.*))?\.md")
_ABOUT = re.compile(r"\*\*Session\*\*: .*? \| \*\*Date\*\*: (.*?) \| \*\*Branch\*\*: .* \| \*\*Turns\*\*: (\d+)")
_DIRECTORY = "**Project**: "
_LOG = r"\n## Turn-by-turn log\n"
_MARKS = (  # of the end of what Claude wrote; the first with all that the versions of 0.x always wrote behind this heading
    rf"{_LOG}\n(?:(?:### Turn index\n\n(?:- .*\n)+\n)?### Full chronological log\n\n[<`]|(?:`{{3,}}\n)?\n\[)",
    _LOG, r"\n<details><summary>User prompts \(verbatim\)</summary>\n")
_SECTION = re.compile(
    r"^## (Summary|What happened|Key decisions|Problems solved|Developer reasoning|Follow-ups & clarifications"
    r"|Technical details|Architecture|Planning|Open questions|Cross-references|Notable activity|Other|Files changed)$", re.M)
_LABEL = re.compile(r"^\*\*([A-Z][\w ]*)\*\*:[ ]?", re.M)
_DECISION = re.compile(r"^### (.*)$", re.M)
_POINT = re.compile(r"^-() ", re.M)  # it has no name
_CODE_BLOCK = re.compile(r"^((?:\*\*[^*\n]+\*\*: |- )?)( *(`{3,}|~{3,})[^`\n]*\n.*?^ *\3[`~]* *$)", re.M | re.S)
_TAG = re.compile(r"&lt;(?=!--)|&lt;/?(?:details|summary)\b.*?&gt;", re.I)  # all of which 0.12 made entities in what Claude wrote
_IN_LOG = re.compile(r"^(`{4,})\n.*?^\1$|&(?:lt|gt|amp);", re.M | re.S)  # there it did so everywhere but in blocks of code
_STATUS = re.compile(  # Claude chose the word, so one that is not here stays as it was written
    r" _((?:(?:not(?: yet)?|partly|partially|to be|in|under) )?(?:abandoned|accepted|adopted|approved|cancell?ed|chosen|completed|confirmed"
    r"|considered|decided|deferred|discussion|done|dropped|final|implemented|open|pending|planned|postponed|progress|proposed|reconsidered"
    r"|rejected|replaced|reversed|reverted|revised|superseded|tentative))_$", re.I)


@dataclass(frozen=True)
class Old:
    """One session as 0.12 stored it."""
    id: str          # only its first 8 characters when neither 0.12 nor 1.0 knows the rest
    project: str     # as Claude Code and `sessions/` name it
    title: str
    started: str     # ISO 8601 UTC, "" when unknown
    directory: str   # where the session ran
    turns: int
    path: Path


def sessions(project: str | None = None, covered: bool = False) -> list[Old]:
    """Newest first, each once. Without those that 1.0 holds itself, unless `covered`; never one the user deleted."""
    last = {old.id: old for old in sorted(files(covered), key=_version)}
    return sorted((old for old in last.values() if project in (None, old.project)), key=lambda old: (old.started, old.id), reverse=True)


def files(covered: bool = True) -> list[Old]:
    """Like `sessions`, with every file of a session: one that 0.9.1 had summarized got a second in another folder later."""
    held = {record.parent.name for record in paths.sessions_dir().glob(f"*/*/{paths.RECORD_NAME}")}
    hidden = deletions.ids() | (set() if covered else held)
    hidden |= {name[:8] for name in hidden}  # for entries whose whole id is not known
    whole = {name[:8]: name for name in held} | _whole_ids()
    found = []
    for path in sorted(paths.legacy_projects_dir().glob("*/sessions/*.md")):
        name = _FILE.fullmatch(path.name)
        known = whole.get(name[2], name[2]) if name else ""
        if name and known not in hidden:
            try:
                found.append(_old(path, name, known))
            except OSError as error:
                _say_unreadable(str(error))
    return found


def _version(old: Old) -> tuple:
    """What is greater for the later one of two files of a session. Its time is that of the session, mostly the same in both."""
    return old.path.parent.parent.name != old.project, old.started, old.turns


def by_id() -> dict[str, Old]:
    """All of them, also those that 1.0 holds, to stand in where 1.0 has no summary of its own."""
    return {old.id: old for old in sessions(covered=True)}


def find(text: str) -> list[Old]:
    """Sessions whose id starts with `text` (4 characters or more), else those with all its words in the title. Also what
    1.0 holds, perhaps under another title."""
    prefix, words, known = text.strip().lower(), text.split(), sessions(covered=True)
    if re.fullmatch(r"[0-9a-f-]{4,36}", prefix):
        by_id = [old for old in known if old.id.startswith(prefix) or prefix.startswith(old.id)]
        if by_id:
            return by_id
    return [old for old in known if words and db.holds(old.title, words)]


def search(wanted: str, project: str | None = None) -> list[db.Hit]:
    """Sessions whose file holds every word of `wanted`, newest first, also those that 1.0 holds. "Quoted words" stay together."""
    terms = db.terms(wanted)
    hits = []
    for old in sessions(project, covered=True) if terms else ():
        if db.holds(content := text(old), terms):
            count = db.folded(content).count(db.folded(terms[0]))
            hits.append(db.Hit(old.id, old.project, old.title, KIND, "", old.started, db.snippet(content, terms[0]), count))
    return hits


def text(old: Old) -> str:
    """The whole file, without the entities that 0.12 put into it."""
    by_claude, log = _halves(_read(old.path))
    return _plain(by_claude) + _IN_LOG.sub(lambda one: one[0] if one[1] else html.unescape(one[0]), log)


def written(old: Old) -> str:
    """What Claude wrote, without the log and the prompts behind it."""
    return _plain(_halves(_read(old.path))[0]).strip()


def digest(old: Old) -> dict:
    """What Claude wrote about the session, under the names summary.json uses."""
    parts = _sections(written(old))
    return {
        "title": old.title, "outcome": " ".join(parts.get("Summary", "").split()),
        "what_happened": [*_paragraphs(parts.get("What happened", "")),
                          *_paragraphs(_LABEL.sub(r"\1: ", parts.get("Problems solved", "")))],
        "decisions": list(_decisions(parts.get("Key decisions", ""))),
        "open_items": [*_points(parts.get("Open questions", "")),
                       *_points(_labelled(parts.get("Planning", "")).get("Deferred", ""))],
    }


# --- One file ---

@cache
def _say_unreadable(why: str) -> None:
    """Once, however often a command looks."""
    warn(f"one file of Chronicle 0.12 cannot be read: {why}")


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
        title=(_plain(head[0].removeprefix("# ")) if head[0].startswith("# ") else (name[3] or "").replace("-", " ")).strip()
        or f"Session {known_id[:8]}",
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
    try:
        return path.read_text("utf-8", errors="replace")
    except OSError as error:
        _say_unreadable(str(error))
        return ""


def _halves(content: str) -> tuple[str, str]:
    """What Claude wrote, and the log with the prompts behind it."""
    for mark in _MARKS:
        if places := [found.start() for found in re.finditer(mark, content)]:
            place = next((place for place in places if _is_the_end(content, place, mark)), places[0])
            return content[:place], content[place:]
    return content, ""


def _is_the_end(content: str, place: int, mark: str) -> bool:
    """Whether the log begins at this mark. Claude may quote it in a block of code, and so may whatever the log tells."""
    if not any(block.start() < place < block.end() for block in _CODE_BLOCK.finditer(content)):
        return True
    # A block that Claude left open seems to end in the log, in which 0.x closed every block and wrote the mark nowhere else.
    return not re.search(rf"^ *(?:```|~~~)|{mark}", _CODE_BLOCK.sub("", content[place + 1:]), re.M)


def _plain(text: str) -> str:
    """What Claude wrote, in which 0.12 made entities of some tags."""
    return _TAG.sub(lambda tag: tag[0].replace("&lt;", "<").replace("&gt;", ">"), text)


# --- What Claude wrote ---

def _parts(mark: re.Pattern, content: str) -> list[tuple[str, str]]:
    """What each mark names, with the text up to the next one. In a block of code nothing is a mark."""
    hidden = _CODE_BLOCK.sub(lambda block: block[1] + re.sub(r"\S", "x", block[2]), content)
    marks = list(mark.finditer(hidden))
    ends = [*(later.start() for later in marks[1:]), len(content)]
    return [(content[slice(*one.span(1))].strip(), content[one.end():end].strip()) for one, end in zip(marks, ends)]


def _sections(written: str) -> dict[str, str]:
    return dict(reversed(_parts(_SECTION, written)))  # of two with one name the first counts


def _paragraphs(content: str) -> list[str]:
    return [" ".join(part.split()) for part in re.split(r"\n\s*\n", content) if part.strip()]


def _points(content: str) -> list[str]:
    return [" ".join(point.split()) for _, point in _parts(_POINT, content) if point]


def _labelled(content: str) -> dict[str, str]:
    """The texts behind `**Label**:`, each up to the next label."""
    return dict(_parts(_LABEL, content))


def _decisions(content: str) -> Iterator[dict]:
    for what, rest in _parts(_DECISION, content):
        named = _labelled(rest)
        yield {"what": _STATUS.sub(r" (\1)", what), "why": " ".join(named.get("Rationale", "").split()) or None,
               "alternatives": _points(named.get("Alternatives considered", ""))}
