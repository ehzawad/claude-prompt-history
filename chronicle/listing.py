"""What `list`, `search` and `show` print about sessions."""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime

from . import db, legacy, library, model, paths, projects, record, summary
from .bodies import dig, seconds, string
from .digest import REQUESTS
from .facts import output
from .speaker import as_typed
from .story import many
from .terminal import Progress, columns, cut, fitting, one_line, pad, say, warn, width, wrap

type Any = db.Stored | legacy.Old

LISTED = 25  # sessions, when the user names no number
_FILES_SHOWN = 12


def when(at: str | float | None) -> str:
    """A time as `ls` writes it, in 12 columns: the time of day only in the last months."""
    moment = seconds(at) if isinstance(at, str) else at
    if not moment:
        return "unknown"
    local = datetime.fromtimestamp(moment)
    recent = abs((datetime.now() - local).days) < 180
    return local.strftime("%b %e %H:%M" if recent else "%b %e  %Y")


def folder(session: Any) -> str:
    """What a person calls the project of a session."""
    place = session.cwd if isinstance(session, db.Stored) else session.directory
    return one_line(projects.called(session.project, [place]))


def has_content(session: db.Stored) -> bool:
    """Whether anything was asked or done, so that there is something to summarize."""
    return session.summary.state != "empty" and bool(session.facts["steps"] or session.facts["turns"].keys() & set(REQUESTS))


# --- list ---

@dataclass(frozen=True)
class _Row:
    id: str
    at: str
    folder: str
    summary: str
    title: str


def _row(session: Any, stands_in: bool = False) -> _Row:
    """`stands_in`: there is a summary by 0.12, which counts as long as this version has none."""
    if isinstance(session, legacy.Old):
        return _Row(session.id, session.started, folder(session), legacy.KIND, session.title)
    state = {"ok": "yes", "stale": "older"}.get(session.summary.state, "no")
    if stands_in and state == "no":
        state = legacy.KIND
    elif not has_content(session):
        state = "-"
    elif session.summary.note and session.summary.retry_at and state != "yes":  # 0: Claude could not be used, whatever the session
        state = "failed"
    return _Row(session.id, session.ended_at, folder(session), state, session.title or f"Session {session.id[:8]}")


def sessions(project: str | None, limit: int | None) -> tuple[int, set[str]]:
    """Print the newest sessions and number them. Returns how many there are in all, and which of the printed have no summary."""
    old = legacy.by_id()
    rows = [_row(one, one.id in old) for one in (*library.index(db.list_sessions, project), *legacy.sessions(project))]
    rows.sort(key=lambda row: seconds(row.at) or 0, reverse=True)
    shown = rows[:limit]
    library.remember(row.id for row in shown)
    if shown:
        _table([("No.", "Last active", "Project", "Summary", "Title"),
                *((str(number), when(row.at), row.folder, row.summary, row.title) for number, row in enumerate(shown, 1))])
    return len(rows), {row.id for row in shown if row.summary == "no"}


def candidates(found: Iterable[Any]) -> str:
    """Sessions to choose from, by their ids."""
    lines = []
    for one in found:
        row = _row(one)
        lines.append(f"  {row.id[:8]}  {when(row.at):12}  " + cut(f"{row.folder}: {row.title}", width() - 26))
    return "\n".join(lines)


def _table(rows: list[tuple[str, ...]]) -> None:
    number, _, project, state, _ = (max(columns(cell) for cell in column) for column in zip(*rows))
    names = {cells[2] for cells in rows}
    project = next(room for room in range(min(project, max(12, width() // 4)), project + 1)
                   if len({_short(name, room) for name in names}) == len(names))  # none looks like another
    for cells in rows:
        begin = f"{cells[0]:>{number}}  {cells[1]:12}  {pad(_short(cells[2], project), project)}  {cells[3]:{state}}  "
        say(begin + cut(cells[4], max(20, width() - columns(begin))))  # a narrow terminal breaks the line itself


def _short(name: str, room: int) -> str:
    """The beginning and the end of a long name, because names in one folder often begin or end alike. projects.fits knows it so."""
    if columns(name) <= room:
        return name
    begin = "" if name.startswith("-") else fitting(name, (room - 1) // 2)  # Claude Code's name, `-home-kim-garden`: the end says most
    return begin + projects.CUT + fitting(name[::-1], room - 1 - columns(begin))[::-1]


# --- search ---

def hits(text: str, project: str | None, everywhere: bool) -> int:
    """Print the sessions in which the text was found. Returns how many there are."""
    found: dict[str, list[db.Hit]] = {}
    for hit in _everywhere(text, project) if everywhere else library.index(db.search, text, project, limit=200, per_session=3):
        found.setdefault(hit.session_id, []).append(hit)
    old = legacy.by_id()
    stored = {one.id: one for one in library.index(db.list_sessions)}
    for hit in legacy.search(text, project):
        if hit.session_id not in stored or stored[hit.session_id].summary.state not in ("ok", "stale"):
            found.setdefault(hit.session_id, []).append(hit)
    for number, (session_id, group) in enumerate(found.items()):
        session, first = stored.get(session_id) or old.get(session_id), group[0]
        at = session.ended_at if isinstance(session, db.Stored) else first.at
        begin = f"{session_id[:8]}  {when(at):12}  "
        name = folder(session) if session else first.project  # deleted just now
        say(("\n" if number else "") + begin + cut(f"{name}: {first.title or 'without a title'}", width() - len(begin)))
        shown = [*(hit for hit in group if hit.kind != legacy.KIND)][:3] + [hit for hit in group if hit.kind == legacy.KIND]
        for hit in shown:
            say(wrap(hit.snippet, f"  {hit.kind:9} "))
        if (more := sum({hit.kind == legacy.KIND: hit.in_session for hit in group}.values()) - len(shown)) > 0:
            say(f"  {'':9} and {more:,} more")
    return len(found)


def _everywhere(text: str, project: str | None) -> Iterator[db.Hit]:
    """Like db.search, but in everything that a record holds, which has to be read for this."""
    terms = [_folded(" ".join(quoted.split()) or word) for quoted, word in re.findall(r'"([^"]+)"|(\S+)', text)]
    stored = library.index(db.list_sessions, project)
    with Progress() as progress:
        for number, session in enumerate(stored, 1):
            progress.show(f"Looking through session {number} of {len(stored)}")
            try:
                nodes = list(library.every_node(paths.sessions_dir() / session.project / session.id))
            except (record.Damaged, OSError) as error:
                warn(f"one session cannot be searched: {library.said(error)}")
                continue
            texts = ((kind, node["id"], node["at"] or "", " ".join(said.split())) for node in nodes for kind, said in _texts(node))
            found = [text for text in texts if all(term in _folded(text[-1]) for term in terms)]
            yield from (db.Hit(session.id, session.project, session.title, kind, ref, at, _around(said, terms[0]), len(found))
                        for kind, ref, at, said in found[:3])


def _folded(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def _around(text: str, term: str, letters: int = 60) -> str:
    place = _folded(text).find(term)
    start, end = max(0, place - letters), place + len(term) + letters
    return ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")


def _texts(node: dict) -> Iterator[tuple[str, str]]:
    """Everything that a node of the model says, with a word for what it is."""
    if model.is_repeated(node):
        return
    if node["t"] != "step":
        said = "\n".join(string(part.get("text")) for part in node.get("body", ()))
        yield ("message" if node["t"] == "turn" else "notice"), as_typed(said) or said
        return
    for block in node["blocks"]:
        if block["t"] != "call":
            yield ("reply" if block["t"] == "text" else "thinking"), string(block.get("text"))
    for call in model.every_call(node):
        yield "call", " ".join((string(call["tool"]), *_strings(call["input"])))
        yield ("error" if dig(call, "result", "error") else "output"), output(call)


def _strings(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict | list):
        for item in value.values() if isinstance(value, dict) else value:
            yield from _strings(item)


# --- show ---

def told(session: db.Stored, why_none: str) -> str:
    """The summary, or the facts and why there is none, as plain text."""
    directory = paths.sessions_dir() / session.project / session.id
    written, old = summary.read(directory), legacy.by_id().get(session.id)
    text = summary.render(written, session.facts | {"title": session.title}, why_none)
    text = text.replace(summary.PAGE, f"the detail page, which `chronicle open {session.id[:8]}` opens")
    if old and not written:
        text = text.replace(summary.NONE_YET, "This version has written no summary of it yet.")
        text = f"{_by_0_12(old)}\n\n{legacy.written(old)}\n\n{plain(text)}"
    else:
        text = plain(text)
    return f"{text}\n\nSession  {session.id}\nPage     {directory / paths.DETAIL_NAME}"


def told_by_0_12(old: legacy.Old) -> str:
    return f"{_by_0_12(old)}\n\n{legacy.text(old).strip()}"


def _by_0_12(old: legacy.Old) -> str:
    return f"Written by Chronicle 0.12: {old.path}"


_EVIDENCE = re.compile(r" \((?:\[[^\]]+\]\(detail\.html#[^)]*\)(?:, )?)+\)$")  # nothing can be clicked here
_INLINE = re.compile(r"(?P<fence>`+)(?P<code>.+?)(?P=fence)|\\(?P<character>.)|\[(?P<label>(?:\\.|[^\]\\])+)\]\([^)]*\)|\*\*")


def plain(markdown: str) -> str:
    """The Markdown that summary.render writes, as text for a terminal."""
    lines = []
    for line in markdown.splitlines():
        if line in ("| Facts | |", "|---|---|", "---"):
            continue
        if row := re.fullmatch(r"\| ([^|]+) \| (.*) \|", line):
            lines.append(wrap(_unmarked(row[2].replace("\\|", "|"), code=""), f"{row[1]:14} "))
        elif line.startswith("## "):
            lines.append(line[3:].upper())
        else:
            begin = "- " if line.startswith("- ") else ""
            lines.append(wrap(_unmarked(_EVIDENCE.sub("", line).removeprefix("# ").removeprefix(begin)), begin))
    return "\n".join(lines).strip()


def _unmarked(text: str, code: str = "`") -> str:
    def shown(found: re.Match) -> str:
        if found["code"]:
            return f"{code}{found['code'].strip()}{code}"
        return found["character"] or (_unmarked(found["label"], code) if found["label"] else "")
    return _INLINE.sub(shown, text)


# --- show --diff ---

def before(session: db.Stored) -> db.Stored:
    """The session before this one in the same project."""
    earlier = [one for one in library.index(db.list_sessions, session.project)
               if one.started_at < session.started_at and one.id != session.id]
    if not earlier:
        raise library.NotFound("there is no earlier session in this project. `--diff ID` compares with any other")
    return max(earlier, key=lambda one: one.started_at)


def compared(first: db.Stored, second: db.Stored) -> str:
    """What two sessions have in common and what not, from what is stored about them."""
    both = (first, second)
    room = (min(width(), 120) - 17) // 2 - 2
    lines = ["".join(pad(cut(cell, room), room + 2) for cell in cells).rstrip()
             for cells in (tuple(folder(one) for one in both), tuple(one.title for one in both))]
    text = [f"{'':17}{lines[0]}", f"{'':17}{lines[1]}", ""]
    for name, *values in zip(_COMPARED, *(_figures(one) for one in both)):
        if any(values):
            mark = " " if values[0] == values[1] else "*"
            text.append(f"{mark} {name:15}" + "".join(pad(cut(value or "-", room), room + 2) for value in values).rstrip())
    text.append("\nA star marks what differs.")
    old = legacy.by_id()
    for which, one in zip(("first", "second"), both):
        data, by = summary.read(paths.sessions_dir() / one.project / one.id), ""
        if not data and one.id in old:
            data, by = legacy.digest(old[one.id]), ", written by Chronicle 0.12"
        if data:
            text += [f"\nTHE {which} SESSION{by}".upper(), wrap(data["outcome"]), *(wrap(made["what"], "- ") for made in data["decisions"])]
    files = [{file["path"] for file in one.facts["files"]} for one in both]
    for which, group in (("both", files[0] & files[1]), ("the first only", files[0] - files[1]), ("the second only", files[1] - files[0])):
        if group:
            text += [f"\nFILES CHANGED IN {which}".upper(), *(wrap(path, "- ") for path in sorted(group)[:_FILES_SHOWN])]
            text += [f"- and {len(group) - _FILES_SHOWN:,} more"] if len(group) > _FILES_SHOWN else []
    return "\n".join(text)


_COMPARED = ("Session", "Started", "Prompts", "Steps", "Tool calls", "Failed calls", "Agents", "Workflows", "Files changed",
             "Lines", "Commits", "Models", "Output tokens", "Claude worked")


def _figures(session: db.Stored) -> tuple[str, ...]:
    facts, files = session.facts, session.facts["files"]
    minutes = round((facts["worked_ms"] or 0) / 60_000)

    def number(count: int) -> str:
        return f"{count:,}" if count else ""

    return (session.id[:8], when(session.started_at), number(facts["prompts"]), number(facts["steps"]), number(facts["calls"]),
            number(facts["failed_calls"]), number(facts["agents"]["count"]), number(facts["workflows"]["count"]), number(len(files)),
            f"+{sum(file['added'] for file in files):,} -{sum(file['removed'] for file in files):,}" if files else "",
            number(len(facts["commits"])), ", ".join(one["model"] for one in facts["models"]),
            number(facts["usage"]["output_tokens"]), many(minutes, "minute") if minutes else "")
