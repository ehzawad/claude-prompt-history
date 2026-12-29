"""The stored sessions: captured, indexed, found, summarized, removed and brought back.

    scan(...)               bring everything up to date with Claude Code's files
    place(id, project)      the directory of a session, folder(project) the name of the one around it,
    story_folder(project)   where what is written about it belongs
    index(work, ...)        work(connection, ...) on the database; every command reads it this way
    resolve(text)           the stored session a user means; remember(ids) numbers a list for it
    summarize(directory)    summary.write, then the index
    remove(ids)             restore(text)

Apart from summary.py nothing else writes below sessions/ and deleted/ or to the database rows
of sessions. Files come first and the row comes last, so whatever a crash cuts short, the
next scan sees it and finishes it. A lost database is filled again from the files.
"""
from __future__ import annotations

import contextlib
import datetime
import json
import math
import re
import shutil
import sqlite3
import threading
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import quote

from . import __version__, claude_cli, db, deletions, gate, locks, model, page, paths, pipeline, projects, record, redact, settings, sources, summary
from . import facts as counted
from .bodies import dig, seconds, string
from .speaker import as_typed
from .wording import short

QUIET_SECONDS = 5 * 60    # a waiting scan captures a session when nothing was written for so long,
LONGEST_WAIT = 30 * 60    # or so long after its last capture
ACTIVE_SECONDS = 60 * 60  # an agent can work for so long while nothing else in its session changes
UNDERWAY = "Chronicle was stopped while it captured this"  # which is so if nobody works any more
RETRY_DELAYS = (0, 10 * 60, 60 * 60, 6 * 60 * 60)  # before a waiting scan captures again what failed
SEARCHED_LENGTH = 4000  # of a command or an error; detail.html holds the rest


class LibraryError(Exception):
    """What was asked for cannot be done; the message says why."""


class NotFound(LibraryError):
    pass


class Ambiguous(LibraryError):
    """Several sessions fit. `candidates` holds them, newest first."""

    def __init__(self, text: str, candidates: list[db.Stored]):
        super().__init__(f"{text!r} fits {len(candidates)} sessions")
        self.candidates = candidates


class Stopped(KeyboardInterrupt):
    """A signal came while something was waited for."""


# --- The index ---

def index[Answer](work: Callable[..., Answer], *args, **options) -> Answer:
    """work(connection, *args, **options) on the database, which is filled first if it was lost.

    When the file turns out to be damaged, the work is done again on a new one.
    """
    try:
        return _on_index(work, *args, **options)
    except sqlite3.DatabaseError as error:
        if not db.is_damage(error):
            raise
    return _on_index(work, *args, **options)


def _on_index[Answer](work: Callable[..., Answer], *args, **options) -> Answer:
    with db.connect() as conn:
        if not db.needs_rebuild(conn):
            return work(conn, *args, **options)
    rebuild()
    with db.connect() as conn:
        return work(conn, *args, **options)


def rebuild() -> None:
    """Fill a new database from the stored sessions, and set aside those that cannot be read."""
    problems = {}

    def next_one(directory: Path) -> tuple[db.Session, db.Summary, list[db.Entry]]:
        if claude_cli.stopping():
            raise Stopped
        row, told, entries = describe(directory)
        if row.facts["unread"]:
            problems[row.id] = "; ".join(row.facts["unread"])
        return row, told, entries

    with working(), db.connect() as conn:
        if db.needs_rebuild(conn):
            problems |= {directory.name: said(error) for directory, error in db.rebuild(conn, next_one)}
            for session_id, why in problems.items():
                db.set_aside(conn, session_id, db.Aside(why, tries=1, until=0))


def describe(directory: Path) -> tuple[db.Session, db.Summary, list[db.Entry]]:
    """What the index holds about a stored session, from its files alone."""
    stored = record.load(directory / paths.RECORD_NAME)
    session = model.derive(stored)
    row, told, entries = _described(directory, session, counted.compute(session), record.sha256(directory))
    row.fingerprint = "" if session.unread else string(stored.header.get("fingerprint"))
    row.look_at = page.running_until(directory / paths.DETAIL_NAME)
    return row, told, entries


def _described(directory: Path, session: model.Session, facts: dict, record_sha256: str,
               project: str = "") -> tuple[db.Session, db.Summary, list[db.Entry]]:
    """`project` is what the index calls it, if it knows the session. Its record may still have an earlier name."""
    project = project or session.project
    entries = list(_entries(session, facts, directory))
    first = next((entry.text for entry in entries if entry.kind == "prompt"), "")  # in a page, when the record was damaged
    replies = sum(node["branch"] == "live" and node["t"] == "step" and node["stop"] != "tool_use" and bool(_said_in(node))
                  for node in session.threads[0].nodes)
    row = db.Session(
        id=directory.name, project=project,
        cwd=projects.folder_or_first(project, facts["directories"]),
        title=facts["name"] or short(first, 90), started_at=facts["started"] or "", ended_at=facts["ended"] or "",
        captured_at=facts["captured"] or "", open=facts["open"], prompts=facts["prompts"], replies=replies,
        tool_calls=facts["calls"], errors=facts["failed_calls"] + facts["api_errors"], agents=facts["agents"]["count"],
        workflows=facts["workflows"]["count"], facts=facts, record_sha256=record_sha256)
    written = summary.read(directory)
    if written:
        entries.append(_summary_entry(written))
    return row, _state_of(written, record_sha256), entries


def _entries(session: model.Session, facts: dict, directory: Path) -> Iterator[db.Entry]:
    """What a search looks through."""
    yield db.Entry("title", facts["title"] or "")
    for thread in session.threads:
        if thread.id not in (model.MODEL_CALLS, model.FILES):
            nodes = sorted(thread.nodes, key=lambda node: node["branch"] == "inherited")  # its own come first among the finds
            yield from said_once((entry for node in nodes for entry in _entries_of(node)), lambda entry: (entry.kind, entry.ref, entry.text))
    for file in facts["files"]:
        yield db.Entry("file", file["path"], file["calls"][0])
    for thread, node in in_earlier_pages(directory, {node["id"] for node in session.nodes}):
        if thread not in (model.MODEL_CALLS, model.FILES):
            yield from (replace(entry, ref="") for entry in _entries_of(node))


def said_once[Said](found: Iterable[Said], what: Callable[[Said], tuple[str, str, str]]) -> Iterator[Said]:
    """These without what the older version of a rewritten row says again. `what` tells the kind, the id of the node and the words."""
    known = set()
    for one in found:
        kind, ref, text = what(one)
        key = kind, model.OTHER_VERSION.sub("", ref), hash(text)
        if key not in known:
            known.add(key)
            yield one


def _entries_of(node: dict) -> Iterator[db.Entry]:
    ref, at = node["id"], node["at"] or ""
    if model.is_repeated(node):
        return
    if node["t"] == "turn" and node["origin"] in counted.PROMPTS:
        yield db.Entry("prompt", _typed(node), ref, at)
    elif node["t"] == "notice" and node["kind"] == "API error":
        yield db.Entry("error", _text(node["body"]), ref, at)
    elif node["t"] == "step":
        yield db.Entry("reply", _said_in(node), ref, at)
        for call in model.every_call(node):
            yield db.Entry("command", string(dig(call["input"], "command"))[:SEARCHED_LENGTH], call["id"], at)
            if dig(call, "result", "error"):
                yield db.Entry("error", counted.output(call)[:SEARCHED_LENGTH], call["id"], at)


def every_node(directory: Path, lacking: Callable[[], object] = lambda: None) -> Iterator[dict]:
    """The nodes of a stored session, also those that only a page still shows because the record was damaged.

    `lacking` is called when the page is damaged too, so that some are missing."""
    try:
        nodes = list(model.derive(record.load(directory / paths.RECORD_NAME)).nodes)
    except record.Damaged:
        nodes = [node for thread, node in page.nodes(directory / paths.DETAIL_NAME) if thread != page.SHAPES]
        if not nodes:
            raise
        if not page.is_whole(directory / paths.DETAIL_NAME):
            lacking()
    yield from nodes
    yield from (node for _, node in in_earlier_pages(directory, {node["id"] for node in nodes}))


def prompts(directory: Path, lacking: Callable[[], object] = lambda: None) -> list[dict]:
    """The turns of a stored session in which something was asked. Its page is read, if that is whole and shows all of the record,
    because it takes less time."""
    detail, stored = directory / paths.DETAIL_NAME, directory / paths.RECORD_NAME
    if page.is_whole(detail) and (not stored.exists() or page.is_made_from(detail, record.sha256(directory))):
        nodes = [node for thread, node in page.nodes(detail) if thread != page.SHAPES]
        nodes += [node for _, node in in_earlier_pages(directory, {node["id"] for node in nodes})]
    else:
        nodes = every_node(directory, lacking)
    return [node for node in nodes if node["t"] == "turn" and node["origin"] in counted.PROMPTS
            and node["thread"] != model.MODEL_CALLS and not model.is_repeated(node) and not model.OTHER_VERSION.search(node["id"])]


def in_earlier_pages(directory: Path, known: set[str]) -> Iterator[tuple[str, dict]]:
    """Nodes that only the pages of damaged records show, with their threads. `known` holds the ids of all others."""
    for older in record.earlier_pages(directory):
        for thread, node in page.nodes(older):
            if thread != page.SHAPES and node["id"] not in known:
                known.add(node["id"])
                yield thread, node


def _typed(prompt: dict) -> str:
    text = _text(prompt["body"])
    return as_typed(text) or text


def _said_in(step: dict) -> str:
    return _text([block for block in step["blocks"] if block["t"] == "text"])


def _text(parts: list[dict]) -> str:
    return "\n".join(part["text"] for part in parts if "text" in part)


# --- Places ---

def directories() -> dict[str, Path]:
    """The directory of each stored session, by its id."""
    return {directory.name: directory for directory in sorted(paths.sessions_dir().glob("*/*"), key=paths.in_use_first(), reverse=True)
            if paths.is_session_id(directory.name)}


def first_projects(stored: dict[str, Path], known: dict[str, db.State]) -> dict[str, str]:
    """The project that each session was first stored in, by its id: it belongs to that one, also when Claude Code moves it.

    What the index does not know, as after a capture that was cut off, the record of the `stored` session tells, if it can.
    """
    lost = {session_id: record.project(directory) for session_id, directory in stored.items() if session_id not in known}
    return {session_id: state.project for session_id, state in known.items()} | {one: project for one, project in lost.items() if project}


def place(session_id: str, project: str, chosen: dict[str, Path] | None = None) -> Path:
    """Where a session is stored, in whichever folder below `sessions/`, or else where it will be.

    `chosen` keeps for a scan where the first new session of each project went, as looking for a folder takes time when there are many.
    """
    if found := paths.find_session_dir(session_id):
        return found
    chosen = {} if chosen is None else chosen
    if project not in chosen or not chosen[project].is_dir():  # nothing was stored after all
        chosen[project] = paths.sessions_dir() / folder(project) / session_id
    return chosen[project].with_name(session_id)


def folder(project: str) -> str:
    """The folder of a project below `sessions/`: of those that hold only its sessions the one that Chronicle would make, or else the
    one with the most, whatever the user called it. If there is none, a name for a new one.
    """
    stored, known, held = directories(), index(db.states), defaultdict(Counter)
    first = first_projects(stored, known)
    for session_id, directory in stored.items():
        held[directory.parent.name][first.get(session_id, "")] += 1  # "" where nobody knows
    own = [name for name, projects_there in sorted(held.items()) if projects_there.keys() - {""} == {project}]
    if len(own) == 1:
        return own[0]
    ran_in = _ran_in(project)
    if own:
        usual = projects.name_for_folder(project, ran_in, [])
        return max(own, key=lambda name: (name == usual, held[name].total()))
    # Behind a link that leads nowhere may be the sessions of a disk that is away. Its project waits for it, another one does not.
    away = [] if project in first.values() else [item.name for item in paths.sessions_dir().glob("*") if not item.is_dir()]
    return projects.name_for_folder(project, ran_in, [*held, *away])


def _ran_in(project: str) -> list[str]:
    """Where its sessions ran. If none tells, a folder of this name in the user's home is looked for."""
    there = Path.home() / project.removeprefix(f"{paths.project_of(str(Path.home()))}-")
    return index(db.folders, project) or [sources.folder_of_project(project) or (str(there) if there.is_dir() else "")]


def _name_folders() -> None:
    """Give each folder below `sessions/` that has Claude Code's name of a project its own: before version 1.5 all had that, and now
    one has it, without the dash, as long as no session tells where the project is."""
    stored = directories()
    first = first_projects(stored, index(db.states))
    for old in sorted({directory.parent for directory in stored.values()}):
        inside = [one.name for one in old.glob("*") if one.name in stored]
        known = {first[one] for one in inside if one in first} or {old.name}
        if len(known) > 1 or any(stored[one].parent != old for one in inside):
            continue  # it is not of one project alone, or a copy that the user made
        project, = known
        if old.name not in (project, projects.file_name(project)):
            continue

        def new_name() -> str:
            return projects.name_for_folder(project, _ran_in(project), [other.name for other in old.parent.iterdir() if other != old])

        if new_name() != old.name:
            with contextlib.suppress(OSError), _after_installation(), working():  # the next scan tries again
                new = new_name()
                _note_folders(new)  # first, or a copy of it could seem to be the one in use
                old.rename(old.with_name(new))


def _note_folders(*coming: str) -> None:
    """Note which folders below `sessions/` are in use, so that none that the user copies there is taken for one of them, whatever it
    is called: the sessions would go on in the copy, and be lost with it."""
    stored, inside = directories(), defaultdict(list)
    for directory in paths.sessions_dir().glob("*/*"):
        if directory.name in stored:
            inside[directory.parent.name].append(directory == stored[directory.name])
    names = sorted({*coming, *(name for name, in_use in inside.items() if all(in_use))})
    if names != paths.folders_in_use():
        with working():
            paths.write_atomic(paths.folders_file(), json.dumps(names, ensure_ascii=False))


def _tidy_folders() -> None:
    for bring_up_to_date in (_note_folders, _name_folders, _mend_stories):
        with contextlib.suppress(OSError):  # whatever is in the way of that must not keep anything from being recorded
            bring_up_to_date()


@contextlib.contextmanager
def _after_installation() -> Iterator[None]:
    """Until an installation is done, the version before this one may have to go on with what is stored."""
    while True:
        with locks.program_lock() as alone:
            if alone:
                break
        if claude_cli.stopping():
            raise Stopped
        time.sleep(0.2)
    yield


# --- What was written about several sessions ---

_NAMED = re.compile(paths.SESSION_ID.pattern)
_LINK = re.compile(rb"(?<=\.\./sessions/)[^/\"\s]+(?=/(%b)/)" % paths.SESSION_ID.pattern.encode())


def stories() -> dict[str, Path]:
    """The folder below `stories/` that tells of a project, by its name."""
    return {project: folder for _, folder, project in sorted(_told(), reverse=True) if project}


def _told() -> list[tuple[bool, Path, str]]:
    """Every folder below `stories/` in which something is written, whether it only is a copy that the user made of one, and the project
    that it tells of, "" if nothing says so."""
    first = first_projects(directories(), index(db.states))
    found = [(folder, *_told_of(folder, first)) for folder in paths.stories_dir().glob("*") if _written_in(folder)]
    return [(not is_own, folder, project) for folder, project, is_own in found]


def _written_in(folder: Path) -> list[Path]:
    return [file for file in (folder / "story.md", folder / paths.insight_page().name) if file.is_file()]


def _told_of(folder: Path, first: dict[str, str]) -> tuple[str, bool]:
    """The project of a folder of stories, and whether Chronicle made that folder. Before version 1.5 its name told both, and nothing
    beside the story."""
    with contextlib.suppress(FileNotFoundError):
        project, _, name = (folder / paths.TOLD_OF_NAME).read_text("utf-8", "replace").strip().partition("\n")
        return project, name == folder.name
    if folder.name.startswith("-"):
        return folder.name, True
    named = {one for file in _written_in(folder) for one in _NAMED.findall(paths.read_edited(file))}
    return max(Counter(first[one] for one in named if one in first).items(), key=lambda item: item[1], default=("", 0))[0], False


def _note_whose(folder: Path, project: str, name: str) -> None:
    paths.write_atomic(folder / paths.TOLD_OF_NAME, f"{project}\n{name}\n")


def story_folder(project: str) -> Path:
    """Where what is written about a project belongs: where it is already, or else in a folder that is no other project's. The
    folder is there then, and says whose it is. Whoever writes holds the work lock."""
    others = [folder.name for _, folder, told_of in _told() if told_of]
    mine = stories().get(project) or paths.stories_dir() / projects.name_like(folder(project), [paths.insight_page().name, *others])
    _note_whose(paths.make_dir(mine), project, mine.name)
    return mine


def _mend_stories() -> None:
    """Let what was written about sessions lead to where they are now, and keep it in a folder with the name that theirs has."""
    stored, everything = directories(), paths.insight_page()

    def now(link: re.Match) -> bytes:
        directory = stored.get(link[1].decode())
        return quote(directory.parent.name).encode() if directory else link[0]

    def change(file: Path, by: Callable[[bytes], bytes]) -> None:
        if file.is_file() and by(text := file.read_bytes()) != text:
            with working():
                paths.write_atomic(file, by(file.read_bytes()))

    for file in (everything, *(file for folder in paths.stories_dir().glob("*") for file in _written_in(folder))):
        with contextlib.suppress(OSError):  # the next scan tries again
            change(file, lambda text: _LINK.sub(now, text))
    first = first_projects(stored, index(db.states))
    recorded = {first.get(one) for one in stored}
    for project, old in stories().items():
        new = old.with_name(folder(project)) if project in recorded else old
        if new != old and new != everything and not new.exists():
            with contextlib.suppress(OSError):
                old_link, new_link = (f'href="{quote(name)}/story.md"'.encode() for name in (old.name, new.name))
                change(everything, lambda text: text.replace(old_link, new_link))
                with working():
                    _note_whose(old, project, new.name)
                    old.rename(new)


# --- Scanning ---

PAGE_MADE = "page made"  # again, of what was recorded before


@dataclass(frozen=True)
class Result:
    """What came of capturing one session.

    `status` is "new", "updated", PAGE_MADE, "incomplete" (stored, but without what `error` names) or
    "failed" (what was stored before still stands, `error` says why).
    """
    id: str
    project: str
    status: str
    directory: Path
    error: str = ""

    @property
    def name(self) -> str:
        """Its path below `sessions/`."""
        return f"{self.directory.parent.name}/{self.id}"


@dataclass
class Scan:
    found: int = 0  # sessions among Claude Code's files, without those that the user deleted
    left_out: int = 0  # those among them of which something is not recorded because of the setting skip_projects
    results: list[Result] = field(default_factory=list)  # one for each session that was captured or should have been
    active: list[str] = field(default_factory=list)  # sessions written to within ACTIVE_SECONDS
    busy: list[str] = field(default_factory=list)  # and within QUIET_SECONDS
    look_again: float = math.inf  # when another scan has something to do even if no file changes until then
    stopped: bool = False  # by a signal, before it was done


def scan(only: str | None = None, within: str | None = None, force: bool = False, wait_for_quiet: bool = False,
         on_result: Callable[[Result], None] | None = None) -> Scan:
    """Capture every session that changed, the newest first, and index it.

    `only` is a session id and `within` a project: the others are left as they are. `force` also looks into the
    files of sessions that seem unchanged, and for damage to what is stored of them.
    `wait_for_quiet` leaves sessions that are being written for later, and what failed for longer;
    just the output of their background commands is saved, because it vanishes soon. Trouble with
    one session is in its Result; unusable settings and an unusable database are raised.
    """
    config, done = settings.load(), Scan()

    def tell(result: Result | None) -> None:
        if result:
            done.results.append(result)
            if on_result:
                on_result(result)

    def is_meant(session_id: str, project: str) -> bool:
        return only in (None, session_id) and within in (None, project)

    try:
        (known, checked), asides = index(_what_is_known), asides_now(config)
        thorough = force or not wait_for_quiet or checked != _today()
        if thorough:
            _remove_stale_temps()
            _tidy_folders()
        _finish_removals(known, thorough)
        found = [session for session in discover(only) if is_meant(session.id, session.project)]
        now = time.time()
        whole = thorough and only is None and within is None
        stored = directories() if thorough else {}
        if thorough:
            first = first_projects(stored, known)
            stored = {one: directory for one, directory in stored.items() if is_meant(one, first.get(one, directory.parent.name))}
            found += left_behind(stored, found, known, force)
        here = {session.id for session in found}
        found += [_without_files(session_id, state.project) for session_id, state in known.items()
                  if is_overdue(state) and session_id not in here and is_meant(session_id, state.project)]
        found = [session for session in found if not paths.deleted_marker(session.id).exists()]
        done.found = sum(bool(session.files) for session in found)
        if thorough and not sources.out_of_reach():
            for session_id in index(db.asides).keys() - {session.id for session in found}:
                if whole or session_id == only or session_id in stored:
                    index(db.set_aside, session_id, None)  # nothing can be tried again
        due, chosen = [], {}
        for session in sorted(found, key=lambda session: -session.last_write_ns):
            state, aside = known.get(session.id), asides.get(session.id)
            if is_unwanted(aside, config) and not force and not (
                    thorough and lacking(state, stored.get(session.id)) == "page"):
                continue
            at = 0 if force else _when(session, state, aside, now, wait_for_quiet, thorough, stored.get(session.id))
            if at <= now:
                due.append((session, state, aside))
            quiet_at, active_until = (_written_at(session, now) + time for time in (QUIET_SECONDS, ACTIVE_SECONDS))
            done.busy += [session.id] if quiet_at > now else []
            done.active += [session.id] if active_until > now else []
            done.look_again = min(done.look_again, *(time for time in (at, quiet_at, math.inf) if time > now))
            if at < math.inf and is_changed(session, state):
                tell(_save_output(session, config, chosen))
        for session, state, _ in due:
            if state is None and (begun := paths.find_session_dir(session.id)):  # as by a capture that failed: the others go there, too
                chosen.setdefault(session.project, begun)
        for session, state, aside in due:
            if claude_cli.stopping():
                raise Stopped
            tell(_capture(session, state, aside, config, force, chosen))
        if done.results:
            _tidy_folders()  # now more may be known of a project
        asides = index(db.asides)
        done.left_out = sum(is_unwanted(asides.get(session.id), config) and is_changed(session, known.get(session.id))
                            for session in found if session.files)
    except Stopped:
        done.stopped = True
    else:
        if whole:
            index(db.set_meta, _CHECKED, _today())
    return done


_CHECKED = "pages checked"  # the version and day on which a scan last looked at every stored page


def _what_is_known(conn: sqlite3.Connection) -> tuple[dict[str, db.State], str | None]:
    return db.states(conn), db.get_meta(conn, _CHECKED)


def _left_out(config: dict) -> str:
    return f"left out by skip_projects: {json.dumps(config['skip_projects'])}"  # in ASCII, as db changes how accents are written


def is_left_out(session: db.Stored, config: dict) -> bool:
    """Whether the setting skip_projects keeps a stored session from Claude."""
    return projects.leaves_out(config["skip_projects"], projects.places([session.project], session.facts["been_in"]))


def with_named(config: dict, project: str | None) -> dict:
    """The settings for a command in which the user names a project: no entry of skip_projects that means it counts.

    One that means only some of several folders which share the name does.
    """
    if not project or not config["skip_projects"]:
        return config
    folders = {projects.folder_of(project, [one.cwd]) for one in index(db.list_sessions, project)} or {""}
    return config | {"skip_projects": [entry for entry in config["skip_projects"] if not all(
        projects.leaves_out([entry], projects.places([project], filter(None, [folder]))) for folder in folders)]}


def is_unwanted(aside: db.Aside | None, config: dict) -> bool:
    """Whether a session was set aside because of the setting skip_projects as it is now."""
    return aside is not None and aside.why == _left_out(config)


def asides_now(config: dict) -> dict[str, db.Aside]:
    """The sessions that a scan with these settings leaves alone. Those that only other settings left out are not among them."""
    return {session_id: aside for session_id, aside in index(db.asides).items()
            if aside.tries or is_unwanted(aside, config)}


def _today() -> str:
    return f"{__version__} {datetime.date.today()}"


def discover(only: str | None = None) -> list[sources.Session]:
    """Claude Code's sessions. One that is stored belongs to the project that it was first stored in, also when Claude Code moves it."""
    first = first_projects(directories(), index(db.states))
    return [replace(session, project=first.get(session.id, session.project)) for session in sources.discover(only=only)]


def is_changed(session: sources.Session, state: db.State | None) -> bool:
    return state is None or state.open or state.fingerprint != sources.fingerprint(session)


def is_overdue(state: db.State | None) -> bool:
    """Whether the page shows something as running that has written nothing for so long since that it counts as interrupted."""
    return state is not None and 0 < state.look_at <= time.time()


def _when(session: sources.Session, state: db.State | None, aside: db.Aside | None, now: float,
          waiting: bool, thorough: bool, directory: Path | None) -> float:
    """When to capture a session: 0 for at once, infinite for never as long as it stays as it is."""
    if aside and now < aside.until <= now + RETRY_DELAYS[-1] and waiting:  # else the clock was ahead when that was noted
        return aside.until
    if is_changed(session, state):
        if state is None or not waiting:
            return 0
        return min(_written_at(session, now) + QUIET_SECONDS, _believed(seconds(state.captured_at) or 0, now) + LONGEST_WAIT)
    if thorough and lacking(state, directory):
        return 0
    return state.look_at or math.inf


def is_busy(session: sources.Session) -> bool:
    """Whether the session is or was just being written to, so that a summary of it can wait."""
    now = time.time()
    return _written_at(session, now) + QUIET_SECONDS > now


def _written_at(session: sources.Session, now: float) -> float:
    """When the session was last written to, as far as that can be known."""
    return max((_believed(file.mtime_ns / 1e9, now) for file in session.files), default=0)


def _believed(at: float, now: float) -> float:
    """A time noted earlier, or 0 if it lies ahead by more than clocks differ: the clock was wrong when it was noted."""
    return at if at <= now + QUIET_SECONDS else 0


def left_behind(stored: dict[str, Path], found: list[sources.Session], known: dict[str, db.State],
                force: bool = False) -> list[sources.Session]:
    """Those of the stored sessions that Claude Code no longer has, so that they were not `found`, and whose record, page or row
    still needs work.

    What was saved of their background output is recorded only if Claude Code's other files are in reach.
    """
    left, here, in_reach = [], {session.id for session in found}, not sources.out_of_reach()
    first = first_projects(stored, known)
    for session_id, directory in stored.items():
        if session_id in here:
            continue
        session = _without_files(session_id, first.get(session_id) or sources.stashed_project(directory) or directory.parent.name)
        if in_reach and sources.with_stash(session, directory).files or (directory / paths.RECORD_NAME).exists() and (
                is_overdue(state := known.get(session.id)) or lacking(state, directory, every_byte=force)):
            left.append(session)
    return left


def _without_files(session_id: str, project: str) -> sources.Session:
    return sources.Session(session_id, project, (), paths.claude_root(), paths.task_output_root())


def has_sources(session: sources.Session) -> bool:
    """Whether Claude Code still has files of the session, or the output of a background command was saved and is not recorded yet."""
    return bool(session.files or (directory := paths.find_session_dir(session.id)) and sources.with_stash(session, directory).files)


def lacking(state: db.State | None, directory: Path | None, every_byte: bool = False) -> str:
    """What a session needs even if nobody went on with it: "page" if only that is missing, damaged or of another version, "record"
    if that is missing or another one than the page and the index know, or "" for nothing.

    Only a record that is younger than its page, as after a capture that was cut off, is read for this, or with
    `every_byte` each one.
    """
    if state is None or directory is None:
        return "record"
    kept, detail = directory / paths.RECORD_NAME, directory / paths.DETAIL_NAME
    try:
        if not page.is_current(detail, state.record_sha256, every_byte):
            return "page" if kept.exists() else "record"
        is_older = not kept.exists() or kept.stat().st_mtime_ns <= detail.stat().st_mtime_ns
        return "" if is_older and not every_byte or record.sha256(directory) == state.record_sha256 else "record"
    except FileNotFoundError:
        return "record"
    except OSError:
        return "page"  # the capture of this session tells what is wrong, and the others go on


def _save_output(session: sources.Session, config: dict, chosen: dict[str, Path]) -> Result | None:
    """Copy the output of background commands, which the next capture may find gone."""
    if not any(file.kind == "task-output" for file in session.files) or pipeline.is_left_out(session, config):
        return None
    with working():
        directory = place(session.id, session.project, chosen)
        try:
            if not paths.deleted_marker(session.id).exists():
                sources.stash(session, directory)
        except OSError as error:
            return Result(session.id, session.project, "incomplete", directory, f"background output is not saved: {said(error)}")
    return None


def _capture(session: sources.Session, state: db.State | None, aside: db.Aside | None, config: dict,
             force: bool, chosen: dict[str, Path]) -> Result | None:
    """Capture and index one session. None when there was nothing to store after all."""
    with working():
        session, known = sources.refresh(session), index(db.states, session.id)  # the lock may have taken long
        now_known, stored = known.get(session.id), paths.find_session_dir(session.id)
        first = first_projects({session.id: stored} if stored else {}, known)
        session = replace(session, project=first.get(session.id, session.project))
        if now_known != state and not force and not is_changed(session, now_known):
            return None  # another process was faster
        tries = aside.tries + 1 if aside else 1
        until = time.time() + RETRY_DELAYS[min(tries, len(RETRY_DELAYS)) - 1]
        directory = place(session.id, session.project, chosen)
        # Written first, so that a session that ends the process every time does not hold up the others.
        index(db.set_aside, session.id, db.Aside(UNDERWAY, tries, until))
        try:
            captured = _page_again(session, directory, config) or pipeline.capture_session(session, directory, config, force)
            if captured.status == "busy":
                raise LibraryError("its files were rewritten while they were read")
            if captured.status == "skipped":
                news = captured.session is not None
                if captured.record_sha256 and not _is_known(captured, now_known):  # its capture was cut off
                    news = _index_capture(session, now_known, captured, incomplete=True)
                index(db.set_aside, session.id, db.Aside(_left_out(config), 0, math.inf))
                return Result(session.id, session.project, _what_came(captured, now_known), directory) if news else None
            problems = "; ".join(captured.result.problems) if captured.result else ""
            if captured.status == "damaged":
                detail = directory / paths.DETAIL_NAME
                raise LibraryError(problems + (f". {detail} still shows everything" if page.is_whole(detail) else ""))
            if not captured.record_sha256:
                index(db.set_aside, session.id, None)
                return None
            # A record that was damaged can become exactly what the index knows.
            news = _index_capture(session, now_known, captured, bool(problems)) or captured.status == "written"
            if problems:
                index(db.set_aside, session.id, db.Aside(problems, tries, until))
        except (sqlite3.OperationalError, db.NotUsable):
            raise
        except Exception as error:
            index(db.set_aside, session.id, db.Aside(said(error), tries, until))
            return Result(session.id, session.project, "failed", directory, said(error))
        if not news and not problems:
            return None
        return Result(session.id, session.project, "incomplete" if problems else _what_came(captured, now_known), directory, problems)


def _what_came(captured: pipeline.Captured, before: db.State | None) -> str:
    if not before:
        return "new"
    return "updated" if captured.status == "written" or not _is_known(captured, before) else PAGE_MADE


def _is_known(captured: pipeline.Captured, state: db.State | None) -> bool:
    """Whether the index has this record."""
    return state is not None and state.record_sha256 == captured.record_sha256


def _page_again(session: sources.Session, directory: Path, config: dict) -> pipeline.Captured | None:
    """Write the page of a session that Claude Code no longer has from its record alone.

    A capture would only note that every source is gone. None when there is something to capture, to repair or, by
    the rules of a newer version, to mask, and when something must now be shown as interrupted. Nothing of that is
    done for a session that is left out, which pipeline.capture_session gives its page.
    """
    if has_sources(session) or not (directory / paths.RECORD_NAME).exists() or pipeline.is_left_out(session, config):
        return None
    digest = record.sha256(directory)
    try:
        stored = record.load(directory / paths.RECORD_NAME)
    except record.Damaged:
        return None
    if stored.header["redaction"] != redact.VERSION:
        return None
    derived = model.derive(stored)
    facts = counted.compute(derived)
    page.write(derived, facts, digest, detail := directory / paths.DETAIL_NAME)
    return None if pipeline.ran_out(detail) else pipeline.Captured("unchanged", directory, digest, None, derived, facts)


def _index_capture(session: sources.Session, state: db.State | None, captured: pipeline.Captured, incomplete: bool) -> bool:
    """Bring summary.md and the index up to date. False if they were."""
    # The fingerprint is from before the capture: what was written since makes the session changed again.
    fingerprint = "" if incomplete else sources.fingerprint(session)
    look_at = page.running_until(captured.directory / paths.DETAIL_NAME)
    if _is_known(captured, state) and not captured.session:
        index(db.seen_unchanged, session.id, fingerprint, look_at)
        return False
    derived = captured.session or model.derive(record.load(captured.directory / paths.RECORD_NAME))
    facts = captured.facts or counted.compute(derived)
    # What Claude could not summarize is still the same, if only the page is another one.
    before = index(db.get_session, session.id).summary if _is_known(captured, state) else db.Summary()
    summary.refresh(captured.directory, facts, before.note)
    row, told, entries = _described(captured.directory, derived, facts, captured.record_sha256, session.project)
    row.fingerprint, row.look_at = fingerprint, look_at
    index(db.save_session, row, entries, replace(told, note=before.note, retry_at=before.retry_at))
    return True


def said(error: Exception) -> str:
    """An error in one line. One that nobody expected also names its place in the code."""
    if isinstance(error, sqlite3.OperationalError):
        return db.explain(error)
    text = " ".join(paths.told(error).split())
    if isinstance(error, (OSError, LibraryError, record.Damaged, db.NotUsable)):
        return text
    place = error.__traceback__
    while place and place.tb_next:
        place = place.tb_next
    where = f" ({Path(place.tb_frame.f_code.co_filename).name}, line {place.tb_lineno})" if place else ""
    return f"{type(error).__name__}: {text}{where}"


# --- Summaries ---

def summarize(directory: Path, *, automatic: bool = False, fresh: bool = False,
              before_call: Callable[[], None] = lambda: None) -> summary.Outcome:
    """summary.write, with the index told how it went. Takes minutes; several threads may do it at the same time.

    An error that concerns only this session comes back as an outcome with the state "failed".
    """
    def unwanted() -> str:
        """What the user turned off meanwhile holds from that moment, also between the parts of a long session."""
        if not automatic:
            return ""
        config = settings.load()
        if not config["summaries"]:
            return "automatic summaries were turned off"
        stored = index(db.get_session, directory.name)
        return "its project was left out" if stored and is_left_out(stored, config) else ""

    try:
        outcome = summary.write(directory, automatic=automatic, fresh=fresh, unwanted=unwanted, before_call=before_call)
    except (sqlite3.Error, db.NotUsable, settings.SettingsError):
        raise
    except Exception as error:
        outcome = summary.Outcome("failed", message=said(error))
    # Two threads that a signal stopped may come here together. What the index misses then is still in the files.
    with contextlib.suppress(Stopped), working():
        stored = index(db.get_session, directory.name)
        if outcome.state in ("deleted", "unwanted") or stored is None:
            return outcome
        directory = place(directory.name, stored.project)  # which may have changed meanwhile
        written = summary.read(directory)
        if written and written["record_sha256"] != stored.record_sha256:
            summary.refresh(directory, stored.facts)  # the session was captured again while Claude was working
        state = _state_of(written, stored.record_sha256)
        if outcome.state == "empty" and not written:
            state.state = "empty"
        elif outcome.state not in ("ok", "current", "empty"):
            state.retry_at = _retry_at(outcome)
            state.note = "" if outcome.state == claude_cli.Outcome.LOST else outcome.message  # that call did not fail
        index(db.save_summary, directory.name, state, _summary_entry(written).text if written else "")
    return outcome


def _retry_at(outcome: summary.Outcome) -> float:
    """When trying again by itself makes sense, infinite for not before the session changes."""
    if outcome.stops_all:
        return 0  # nothing is wrong with this session
    if outcome.state == "failed":
        return time.time() + RETRY_DELAYS[-1]
    if outcome.state != claude_cli.Outcome.TRANSIENT:
        return math.inf
    return outcome.not_before or time.time() + gate.RETRY_DELAYS[0]


def _state_of(written: dict | None, record_sha256: str) -> db.Summary:
    if written is None:
        return db.Summary()
    return db.Summary("ok" if written["record_sha256"] == record_sha256 else "stale", written["input_hash"], written["at"])


def _summary_entry(written: dict) -> db.Entry:
    decisions = [text for one in written["decisions"] for text in (one["what"], one["why"] or "", *one["alternatives"])]
    return db.Entry("summary", "\n".join((written["title"], written["outcome"], *written["what_happened"], *decisions,
                                          *written["open_items"])), at=written["at"])


# --- Finding ---

_LISTED = "last list"


def remember(ids: Iterable[str]) -> None:
    """Number these sessions from 1 on, in this order, for resolve()."""
    index(db.set_meta, _LISTED, json.dumps(list(ids)))


def resolve(text: str) -> db.Stored:
    """The stored session that `text` names: a number from the last list, the start of an id
    (4 characters or more), or words of its own title or of that of its summary. Raises NotFound or Ambiguous."""
    text = text.strip()
    listed = json.loads(index(db.get_meta, _LISTED) or "[]")
    if re.fullmatch(r"[1-9][0-9]*", text) and int(text) <= len(listed):
        found = index(db.get_session, listed[int(text) - 1])
        if not found:
            raise NotFound(f"number {text} of the last list is not stored any more")
        return found
    words = [] if paths.is_session_id(text.lower()) else text.split()
    candidates = index(db.sessions_by_id, text)
    if words and not candidates:
        stored = directories()
        candidates = [one for one in index(db.list_sessions) if any(db.holds(title, words) for title in _titles(one, stored.get(one.id)))]
    if not candidates:
        raise NotFound(f"no session fits {text!r}")
    if len(candidates) > 1:
        raise Ambiguous(text, candidates)
    return candidates[0]


def _titles(session: db.Stored, directory: Path | None) -> Iterator[str]:
    yield session.called
    with contextlib.suppress(OSError):  # one that cannot be read keeps no other session from being found
        if directory and (written := summary.read(directory)):
            yield written["title"]


# --- Removing ---

def remove(ids: Iterable[str], unless: Callable[[str], bool] = lambda _: False) -> dict[str, str]:
    """Delete sessions with everything the index holds of them. They are not captured again.

    Those stay for which `unless` says so once nobody can change them any more. Returns the ids that this did not work
    for, with the reason. The next scan deletes what is left of those that already have their marker.
    """
    problems = {}
    _remove_stale_temps()
    for session_id in ids:
        with working():
            try:
                if not unless(session_id):
                    deletions.mark(session_id)
                    _erase(session_id)
            except OSError as error:
                problems[session_id] = said(error)
    return problems


def removed() -> list[str]:
    """The ids of all sessions that remove() was used on."""
    return sorted(deletions.ids())


def why_gone() -> str:
    """Why a removed session that Claude Code does not show cannot come back."""
    folder = sources.out_of_reach()
    return f"{folder} cannot be read" if folder else "Claude Code no longer has its transcript"


def restore(text: str) -> db.Stored:
    """Capture a removed session again, named by its id or the first characters of it (4 or more)."""
    prefix = text.strip().lower()
    matching = [session_id for session_id in removed() if len(prefix) >= 4 and session_id.startswith(prefix)]
    if len(matching) != 1:
        raise NotFound(f"{len(matching) or 'no'} removed sessions have an id that starts with {text!r}")
    session_id, = matching
    session = next(iter(sources.discover(only=session_id)), None)
    if not session:
        raise NotFound(f"session {session_id} cannot come back: {why_gone()}")
    if pipeline.is_left_out(session, settings.load()):
        raise LibraryError(f"session {session_id} of {projects.called(session.project, sources.folders(session))} is or was in a project "
                           "that the setting skip_projects leaves out")
    with working():
        _erase(session_id)  # what a removal that was cut short left would pass for a whole session
        deletions.undo(session_id)
    results = scan(only=session_id).results
    stored = index(db.get_session, session_id)
    if not stored:
        raise LibraryError(f"session {session_id} could not be captured: {results[0].error if results else 'it is empty'}")
    return stored


def _finish_removals(known: dict[str, db.State], thorough: bool) -> None:
    """Delete what is left of removed sessions, whichever sessions a scan is for: the user wanted all of it gone."""
    left = known.keys() | (directories() if thorough else {})
    for session_id in left.intersection(removed()):
        with working(), contextlib.suppress(OSError):
            if paths.deleted_marker(session_id).exists():  # it was not restored while this waited
                _erase(session_id)


def _remove_stale_temps() -> None:
    """Delete what a killed process had begun to write. It may hold text of any session."""
    with contextlib.suppress(OSError):
        paths.remove_stale_temps(paths.home())
        for directory in (paths.sessions_dir(), paths.stories_dir(), paths.deleted_dir()):
            paths.remove_stale_temps(directory, below=True)


def _erase(session_id: str) -> None:
    for directory in list(paths.sessions_dir().glob(f"*/{session_id}")):
        shutil.rmtree(directory)
        with contextlib.suppress(OSError):
            directory.parent.rmdir()  # only if it was the last one of its project
            paths.sessions_dir().rmdir()  # and of all
    index(db.forget_session, session_id)


# --- Taking turns ---

_mine = threading.local()


@contextlib.contextmanager
def working() -> Iterator[None]:
    """The work lock, which a thread can take again while it has it. A signal ends the wait for it."""
    if getattr(_mine, "held", False):
        yield
        return
    while True:
        with locks.work_lock(wait=False) as free:
            if free:
                _mine.held = True
                try:
                    yield
                finally:
                    _mine.held = False
                return
        if claude_cli.stopping():
            raise Stopped
        time.sleep(0.05)
