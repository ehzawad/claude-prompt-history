"""chronicle.db: the index of stored sessions, the search text and the history of Claude calls.

Only the call history exists nowhere else. Everything else is rebuilt from
`sessions/` when the file is missing or damaged. Open the database for one piece
of work and close it again, so that a replaced file is noticed.
"""
from __future__ import annotations

import bisect
import collections
import contextlib
import datetime
import json
import math
import os
import re
import shutil
import sqlite3
import stat
import time
import unicodedata
from collections.abc import Callable, Iterable, Iterator
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from . import locks, paths

VERSION = 1
APPLICATION = int.from_bytes(b"Chrc")  # SQLite keeps such a number in the head of a file, to tell whose it is
BUSY_SECONDS = 20
LEAST_SPACE = 1_000_000  # bytes; with less even reading fails, because SQLite makes files beside the database for it

_SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;

CREATE TABLE sessions (
  id TEXT PRIMARY KEY,
  project TEXT NOT NULL,          -- directory under sessions/
  cwd TEXT NOT NULL,
  title TEXT NOT NULL,
  started_at TEXT NOT NULL,       -- ISO 8601 UTC, '' when unknown
  ended_at TEXT NOT NULL,
  captured_at TEXT NOT NULL,
  open INTEGER NOT NULL,
  prompts INTEGER NOT NULL,
  replies INTEGER NOT NULL,
  tool_calls INTEGER NOT NULL,
  errors INTEGER NOT NULL,
  agents INTEGER NOT NULL,
  workflows INTEGER NOT NULL,
  facts TEXT NOT NULL,            -- JSON object: models, tokens, files and so on
  fingerprint TEXT NOT NULL,
  record_sha256 TEXT NOT NULL,
  look_at REAL NOT NULL,          -- epoch seconds, 0 for never
  summary_state TEXT NOT NULL DEFAULT 'none',
  summary_hash TEXT NOT NULL DEFAULT '',
  summary_at TEXT NOT NULL DEFAULT '',
  summary_note TEXT NOT NULL DEFAULT '',
  summary_retry_at REAL NOT NULL DEFAULT 0
) WITHOUT ROWID;
CREATE INDEX sessions_by_time ON sessions (ended_at);

CREATE TABLE aside (              -- sessions that scans leave alone for a while
  session_id TEXT PRIMARY KEY,
  why TEXT NOT NULL,
  tries INTEGER NOT NULL,
  until REAL NOT NULL
) WITHOUT ROWID;

CREATE TABLE calls (
  id INTEGER PRIMARY KEY,
  key TEXT NOT NULL,              -- hash of everything sent
  purpose TEXT NOT NULL,
  session_id TEXT,
  automatic INTEGER NOT NULL,
  day TEXT NOT NULL,              -- local date, for the daily cap
  reserved_at REAL NOT NULL,
  deadline REAL NOT NULL,         -- by time.monotonic(), which stands still while the computer sleeps
  pid INTEGER NOT NULL,
  ended_at REAL,
  outcome TEXT,                   -- NULL while reserved, 'lost' if its process died
  spent INTEGER NOT NULL DEFAULT 1,
  message TEXT NOT NULL DEFAULT '',
  asked_model TEXT NOT NULL,
  effort TEXT NOT NULL,
  model TEXT NOT NULL DEFAULT '',
  input_tokens INTEGER NOT NULL DEFAULT 0,
  output_tokens INTEGER NOT NULL DEFAULT 0,
  cost_estimate REAL NOT NULL DEFAULT 0,
  answer TEXT
);
CREATE INDEX calls_by_key ON calls (key);
CREATE INDEX calls_by_day ON calls (day);

CREATE TABLE pauses (
  kind TEXT PRIMARY KEY,
  automatic_only INTEGER NOT NULL,
  noted REAL NOT NULL,            -- when, by a clock that may have been wrong
  until REAL NOT NULL,
  guessed INTEGER NOT NULL,       -- nobody knows when the limit ends
  settings TEXT NOT NULL,         -- applies only to calls with these settings, '' to all; for auth the login that failed
  message TEXT NOT NULL,
  hint TEXT NOT NULL
) WITHOUT ROWID;

CREATE TABLE entries (
  id INTEGER PRIMARY KEY,
  session_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  ref TEXT NOT NULL,
  at TEXT NOT NULL,
  text TEXT NOT NULL
);
CREATE INDEX entries_by_session ON entries (session_id, kind);

-- Trigrams find any part of a word, in any language.
CREATE VIRTUAL TABLE search USING fts5(text, content='entries', content_rowid='id', tokenize='trigram');
CREATE TRIGGER entries_added AFTER INSERT ON entries BEGIN
  INSERT INTO search (rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER entries_removed AFTER DELETE ON entries BEGIN
  INSERT INTO search (search, rowid, text) VALUES ('delete', old.id, old.text);
END;
"""


class NotUsable(RuntimeError):
    """The file was made by a newer Chronicle or by another program, and is left alone."""


class _Damaged(sqlite3.DatabaseError):
    pass


class _Connection(sqlite3.Connection):
    inode = 0


@dataclass
class Session:
    """What the index holds about one captured session."""
    id: str
    project: str
    cwd: str = ""
    title: str = ""
    started_at: str = ""
    ended_at: str = ""
    captured_at: str = ""
    open: bool = False
    prompts: int = 0
    replies: int = 0
    tool_calls: int = 0
    errors: int = 0
    agents: int = 0
    workflows: int = 0
    facts: dict = field(default_factory=dict)
    fingerprint: str = ""
    record_sha256: str = ""
    look_at: float = 0.0  # when to capture it again though no file changes, 0 for never

    @property
    def called(self) -> str:
        """The title, or what stands in for it everywhere when nobody said a word that could be one."""
        return self.title.strip() or f"Session {self.id[:8]}"


@dataclass
class Summary:
    """`state`: ok, stale (the session changed since), none or empty (there is nothing to summarize)."""
    state: str = "none"
    hash: str = ""
    at: str = ""
    note: str = ""  # why the last attempt failed, if it did
    retry_at: float = 0.0  # when another attempt may go better; infinite: not before the session changes

    @property
    def failed(self) -> bool:
        """Whether the last attempt failed. After a limit or without a login, which stop every session, there is no time to wait for."""
        return bool(self.note and self.retry_at)

    @property
    def given_up(self) -> bool:
        """Whether Claude is asked again only when somebody says so."""
        return self.failed and self.retry_at == math.inf


@dataclass
class Stored(Session):
    summary: Summary = field(default_factory=Summary)


@dataclass(frozen=True)
class State:
    """The part of a session that tells whether it has to be captured again."""
    project: str
    captured_at: str
    open: bool
    fingerprint: str
    record_sha256: str
    look_at: float


@dataclass(frozen=True)
class Aside:
    """A session that scans leave alone until `until`: capturing it failed `tries` times, or is not wanted (0)."""
    why: str
    tries: int
    until: float


@dataclass(frozen=True)
class Entry:
    """One searchable text. `ref` is its id in detail.html."""
    kind: str  # prompt, reply, command, file, error, title or summary
    text: str
    ref: str = ""
    at: str = ""


@dataclass(frozen=True)
class Hit:
    session_id: str
    project: str
    title: str
    kind: str
    ref: str
    at: str
    snippet: str
    in_session: int  # how many entries of the session match


# --- Opening ---

@contextlib.contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    """The database, created if missing. A damaged file is replaced by an empty one.

    Damage found later, while the connection is used, is raised to the caller;
    the next connect() then gets a new file. Ask needs_rebuild() after connecting.
    """
    paths.make_dir(paths.home())
    try:
        conn = _open()
    except FileNotFoundError:
        _create()
        conn = _open()
    except sqlite3.DatabaseError as error:
        if not is_damage(error):
            raise
        _create(replacing=error.inode)
        conn = _open()
    try:
        yield conn
    except sqlite3.DatabaseError as error:
        if is_damage(error):
            conn.close()
            _create(replacing=conn.inode)
        raise
    finally:
        conn.close()


@contextlib.contextmanager
def writing(conn: sqlite3.Connection) -> Iterator[None]:
    """One transaction that holds the write lock from the start."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def _open() -> _Connection:
    path = paths.database()
    # The shared lock keeps _create() from swapping files between opening the
    # database and opening its write-ahead log.
    with locks.directory_lock(path.parent, shared=True):
        inode = path.stat().st_ino
        if os.access(path, os.R_OK) and is_of_others():
            raise NotUsable(f"{path} is not a database of Chronicle. Move it away, or give Chronicle another CHRONICLE_HOME.")
        _make_private(path)
        conn = sqlite3.connect(path, timeout=BUSY_SECONDS, isolation_level=None, factory=_Connection)
        conn.inode = inode
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA synchronous = FULL")
            conn.execute("PRAGMA secure_delete = ON")
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                raise _Damaged("the database is empty")
            if version != VERSION:
                raise NotUsable(f"{path} was made by a newer Chronicle. Update Chronicle, or delete the file to build it again.")
        except BaseException as error:
            conn.close()
            error.inode = inode
            raise
    return conn


def is_of_others() -> bool:
    """Whether another program made the file with the name of the database. Asking makes no file beside it.

    A file that tells nothing, because it is empty, no database or cannot be opened, is Chronicle's only where sessions are
    recorded, which nothing does without the database.
    """
    uri = paths.database_uri("mode=ro&immutable=1")
    with contextlib.suppress(sqlite3.Error), contextlib.closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.execute("PRAGMA writable_schema = ON")  # or SQLite does not look at the head when pages are missing, as also while the file grows
        if conn.execute("PRAGMA page_count").fetchone()[0]:
            return conn.execute("PRAGMA application_id").fetchone()[0] != APPLICATION
    return not any(paths.sessions_dir().glob(f"*/*/*{paths.RECORD_NAME}"))


def _create(replacing: int | None = None) -> None:
    """Put a complete, empty database in place, unless another process already did."""
    path = paths.database()
    with locks.directory_lock(path.parent):
        try:
            if path.stat().st_ino != replacing:
                return
            os.replace(path, _damaged_copy())
        except FileNotFoundError:
            pass
        new = paths.temp_name(path)
        os.close(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        try:
            conn = sqlite3.connect(new, isolation_level=None)
            try:
                conn.execute("PRAGMA journal_mode = WAL")
                conn.executescript(f"BEGIN; {_SCHEMA} PRAGMA application_id = {APPLICATION}; PRAGMA user_version = {VERSION}; COMMIT;")
                if replacing or any(paths.sessions_dir().glob("*/*")):
                    _expect_rebuild(conn)
            finally:
                conn.close()
            # A log left behind by a deleted database would be replayed into this one.
            for log in _files(path)[1:]:
                log.unlink(missing_ok=True)
            os.replace(new, path)
        finally:
            for file in _files(new):
                file.unlink(missing_ok=True)
        paths.sync_dir(path.parent)


def _expect_rebuild(conn: sqlite3.Connection) -> None:
    set_meta(conn, "rebuild", "1")
    conn.execute("INSERT INTO pauses VALUES ('rebuilt', 1, ?, ?, 0, '', ?, '')",
                 (time.time(), tomorrow(), "the index was rebuilt and today's calls are no longer known; automatic calls wait until tomorrow"))


def tomorrow() -> float:
    """When the next local day starts."""
    return datetime.datetime.combine(datetime.date.today() + datetime.timedelta(days=1), datetime.time()).timestamp()


def _files(path: Path) -> list[Path]:
    return [path, path.with_name(path.name + "-wal"), path.with_name(path.name + "-shm")]


def _damaged_copy() -> Path:
    return paths.database().with_suffix(".damaged")


def _make_private(path: Path) -> None:
    """Nobody else may read the database. SQLite gives the files beside it the mode that it had then, even when nobody could write."""
    mode = path.stat().st_mode & 0o700
    for file in _files(path):
        with contextlib.suppress(FileNotFoundError):
            if stat.S_IMODE(file.stat().st_mode) != mode:
                file.chmod(mode)


def is_damage(error: sqlite3.DatabaseError) -> bool:
    """Whether the file is broken. connect() has replaced it by then, so the work can be done again."""
    code = getattr(error, "sqlite_errorcode", 0) & 0xFF
    return isinstance(error, _Damaged) or code in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)


def explain(error: sqlite3.Error) -> str:
    """What an error means for the user. SQLite names a full disk only when it fails late."""
    name = getattr(error, "sqlite_errorname", "")  # which of the many "disk I/O error" it was
    text = f"{error}, {name}" if name else str(error)
    with contextlib.suppress(OSError):
        if shutil.disk_usage(paths.home()).free < LEAST_SPACE:
            return f"the disk is full, so {paths.database()} cannot be used ({text}). Make room, then try again."
    if paths.database().exists() and not os.access(paths.database(), os.W_OK):
        return f"{paths.database()} can only be read ({text}). Make the file writable, then try again."
    return f"{paths.database()} cannot be used now: {text}"


def check_writable(conn: sqlite3.Connection) -> None:
    """Raises an error when nothing can be stored: a file that can only be read opens like any other."""
    with writing(conn):
        set_meta(conn, "written_at", str(time.time()))


def problems(conn: sqlite3.Connection) -> list[str]:
    """A full check of the file, for `doctor`. Empty when all is well."""
    try:
        found = [row[0] for row in conn.execute("PRAGMA integrity_check(5)") if row[0] != "ok"]
        conn.execute("INSERT INTO search (search, rank) VALUES ('integrity-check', 1)")
    except sqlite3.DatabaseError as error:
        if not is_damage(error):
            raise
        found = [str(error)]
    return found


# --- Rebuilding ---

def needs_rebuild(conn: sqlite3.Connection) -> bool:
    return get_meta(conn, "rebuild") is not None


def rebuild(conn: sqlite3.Connection, describe: Callable[[Path], tuple[Session, Summary, Iterable[Entry]]]) -> list[tuple[Path, Exception]]:
    """Fill the index from `sessions/`, which `describe` reads one directory at a time.

    Rows that exist are newer than what a rebuild reads and are kept. Returns
    the directories that could not be read, each with its error.
    """
    failed = []
    for directory in sorted(paths.sessions_dir().glob("*/*")):
        if not (paths.is_session_id(directory.name) and (directory / paths.RECORD_NAME).is_file()):
            continue
        if paths.deleted_marker(directory.name).exists() or get_session(conn, directory.name):
            continue
        try:
            session, summary, entries = describe(directory)
            save_session(conn, session, entries, summary, replace=False)
        except sqlite3.Error:
            raise
        except Exception as error:
            failed.append((directory, error))
    conn.execute("DELETE FROM meta WHERE key = 'rebuild'")
    return failed


# --- Sessions ---

_COLUMNS = [f.name for f in fields(Session)]


def save_session(conn: sqlite3.Connection, session: Session, entries: Iterable[Entry],
                 summary: Summary | None = None, replace: bool = True) -> None:
    """Store a captured session, how its summary stands and everything that can be searched.

    It is not set aside any longer then.
    """
    values = asdict(session) | {"facts": json.dumps(session.facts, ensure_ascii=False)}
    rows = [(session.id, e.kind, e.ref, e.at, plain(e.text)) for e in entries if e.text.strip()]
    changes = ", ".join(f"{name} = excluded.{name}" for name in _COLUMNS if name != "id")
    with writing(conn):
        if not replace and get_session(conn, session.id):
            return
        conn.execute(
            f"INSERT INTO sessions ({', '.join(_COLUMNS)}) VALUES ({', '.join('?' * len(_COLUMNS))}) "
            f"ON CONFLICT (id) DO UPDATE SET {changes}",
            [_clean(v) if isinstance(v, str) else v for v in (values[name] for name in _COLUMNS)])
        _set_summary(conn, session.id, summary or Summary())
        conn.execute("DELETE FROM aside WHERE session_id = ?", (session.id,))
        # Most of a session is unchanged when it is captured again, and indexing is the slow part.
        gone = collections.defaultdict(list)
        for old in conn.execute("SELECT * FROM entries WHERE session_id = ?", (session.id,)):
            gone[tuple(old)[1:]].append(old["id"])
        new = [row for row in rows if not (gone[row] and gone[row].pop())]
        conn.executemany("DELETE FROM entries WHERE id = ?", [(number,) for left in gone.values() for number in left])
        conn.executemany("INSERT INTO entries (session_id, kind, ref, at, text) VALUES (?, ?, ?, ?, ?)", new)


def save_summary(conn: sqlite3.Connection, session_id: str, summary: Summary, text: str | None = None) -> None:
    """Store how summarizing went. `text`, when given, replaces the searchable summary."""
    with writing(conn):
        _set_summary(conn, session_id, summary)
        if text is not None:
            conn.execute("DELETE FROM entries WHERE session_id = ? AND kind = 'summary'", (session_id,))
            conn.execute("INSERT INTO entries (session_id, kind, ref, at, text) VALUES (?, 'summary', '', ?, ?)",
                         (session_id, summary.at, plain(text)))


def _set_summary(conn: sqlite3.Connection, session_id: str, summary: Summary) -> None:
    conn.execute("UPDATE sessions SET summary_state = ?, summary_hash = ?, summary_at = ?, summary_note = ?, "
                 "summary_retry_at = ? WHERE id = ?",
                 (summary.state, summary.hash, summary.at, _clean(summary.note), summary.retry_at, session_id))


def states(conn: sqlite3.Connection, session_id: str | None = None) -> dict[str, State]:
    """Every stored session, or one, by its id."""
    names = [f.name for f in fields(State)]
    rows = conn.execute(f"SELECT id, {', '.join(names)} FROM sessions WHERE ? IS NULL OR id = ?", (session_id, session_id))
    return {row["id"]: State(**{name: row[name] for name in names} | {"open": bool(row["open"])}) for row in rows}


def set_projects(conn: sqlite3.Connection, projects: dict[str, str]) -> None:
    """The project below whose directory each session is stored now, by its id."""
    moved = [(project, session_id) for session_id, state in states(conn).items()
             if (project := _clean(projects.get(session_id, state.project))) != state.project]
    if moved:
        with writing(conn):
            conn.executemany("UPDATE sessions SET project = ? WHERE id = ?", moved)


def seen_unchanged(conn: sqlite3.Connection, session_id: str, fingerprint: str, look_at: float) -> None:
    """Like save_session, for files that have other times but the content that was captured."""
    with writing(conn):
        conn.execute("UPDATE sessions SET fingerprint = ?, look_at = ? WHERE id = ?", (fingerprint, look_at, session_id))
        conn.execute("DELETE FROM aside WHERE session_id = ?", (session_id,))


def asides(conn: sqlite3.Connection) -> dict[str, Aside]:
    return {row["session_id"]: Aside(row["why"], row["tries"], row["until"]) for row in conn.execute("SELECT * FROM aside")}


def set_aside(conn: sqlite3.Connection, session_id: str, aside: Aside | None) -> None:
    """Leave a session alone for a while, or no longer."""
    if aside is None:
        conn.execute("DELETE FROM aside WHERE session_id = ?", (session_id,))
    else:
        conn.execute("INSERT OR REPLACE INTO aside VALUES (?, ?, ?, ?)",
                     (session_id, _clean(aside.why), aside.tries, aside.until))


def get_session(conn: sqlite3.Connection, session_id: str) -> Stored | None:
    row = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
    return _stored(row) if row else None


def list_sessions(conn: sqlite3.Connection, project: str | None = None, states: Iterable[str] | None = None,
                  limit: int | None = None) -> list[Stored]:
    """Newest first. `states` keeps only those summary states: ("none", "stale") still need one."""
    states = list(states) if states is not None else None
    where, values = ["1"], []
    if project is not None:
        where.append("project = ?")
        values.append(project)
    if states is not None:
        where.append(f"summary_state IN ({', '.join('?' * len(states))})")
        values += states
    rows = conn.execute(f"SELECT * FROM sessions WHERE {' AND '.join(where)} ORDER BY ended_at DESC, id LIMIT ?",
                        [*values, -1 if limit is None else limit])
    return [_stored(row) for row in rows]


def folders(conn: sqlite3.Connection, project: str) -> list[str]:
    """Where the sessions of a project ran, as far as that is known."""
    return [row["cwd"] for row in conn.execute("SELECT cwd FROM sessions WHERE project = ? AND cwd != ''", (project,))]


def sessions_by_id(conn: sqlite3.Connection, start: str) -> list[Stored]:
    """Those whose id starts so, if that is 4 characters or more."""
    if not re.fullmatch(r"[0-9a-f-]{4,36}", start := start.lower()):
        return []
    return [_stored(row) for row in conn.execute("SELECT * FROM sessions WHERE id GLOB ? ORDER BY ended_at DESC", (start + "*",))]


def forget_session(conn: sqlite3.Connection, session_id: str) -> None:
    """Remove a session and every text that may come from it, also from the file's free space."""
    with writing(conn):
        conn.execute("DELETE FROM entries WHERE session_id = ?", (session_id,))
        conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        conn.execute("DELETE FROM aside WHERE session_id = ?", (session_id,))
        # Calls without a session are stories and the like: they may quote any session.
        conn.execute("UPDATE calls SET answer = NULL, message = '' WHERE session_id = ? OR session_id IS NULL", (session_id,))
    # Until its parts are merged, the search index keeps deleted text.
    conn.execute("INSERT INTO search (search) VALUES ('optimize')")
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    _damaged_copy().unlink(missing_ok=True)


def _stored(row: sqlite3.Row) -> Stored:
    values = {name: row[name] for name in _COLUMNS}
    values |= {"facts": json.loads(row["facts"]), "open": bool(row["open"])}
    return Stored(**values, summary=Summary(**{f.name: row[f"summary_{f.name}"] for f in fields(Summary)}))


def _clean(text: str) -> str:
    """Text SQLite can store, with accents written the one way a search will use."""
    return unicodedata.normalize("NFC", text.encode("utf-8", "replace").decode())


# --- Search ---

def search(conn: sqlite3.Connection, text: str, project: str | None = None, per_session: int = 5) -> list[Hit]:
    """Entries that hold every word of `text`, the first few of every session, newest session first. "Quoted words" stay together."""
    wanted = terms(text)
    if not wanted:
        return []
    long = [term for term in wanted if len(term) >= 3]  # the index cannot look up less than a trigram
    where, values = [], []
    if long:
        where.append("e.id IN (SELECT rowid FROM search WHERE search MATCH ?)")
        values.append(" AND ".join('"' + term.replace('"', '""') + '"' for term in long))
    conn.create_function("folded_in", 2, lambda term, body: term in body.casefold(), deterministic=True)
    for term in wanted:
        if term not in long:
            where.append("folded_in(?, e.text)")
            values.append(folded(term))
    if project is not None:
        where.append("s.project = ?")
        values.append(project)
    rows = conn.execute(
        "SELECT * FROM (SELECT e.*, s.project, s.title, s.ended_at, count(*) OVER session AS in_session, "
        "row_number() OVER (session ORDER BY e.id) AS place FROM entries e JOIN sessions s ON s.id = e.session_id "
        f"WHERE {' AND '.join(where)} WINDOW session AS (PARTITION BY s.id)) "
        "WHERE place <= ? ORDER BY ended_at DESC, session_id, id", [*values, per_session])
    return [Hit(row["session_id"], row["project"], row["title"], row["kind"], row["ref"], row["at"],
                snippet(row["text"], wanted[0]), row["in_session"]) for row in rows]


def entries(conn: sqlite3.Connection, session_id: str, kinds: Iterable[str]) -> list[Entry]:
    """The searchable texts of these kinds that a session has."""
    kinds = list(kinds)
    rows = conn.execute(f"SELECT kind, text, ref, at FROM entries WHERE session_id = ? AND kind IN ({', '.join('?' * len(kinds))}) "
                        "ORDER BY id", [session_id, *kinds])
    return [Entry(*row) for row in rows]


def terms(text: str) -> list[str]:
    """What a search looks for: words, and "quoted words" together."""
    return [term for quoted, word in re.findall(r'"([^"]+)"|(\S+)', text) if (term := plain(quoted or word))]


def plain(text: str) -> str:
    """Text as it is searched: accents written the one way, and one space for any number of spaces and line breaks."""
    text = _clean(text).replace("\0", " ")  # behind it older versions of SQLite, such as that of the Linux release, index nothing
    return " ".join(text.split())


def folded(text: str) -> str:
    """Text as a search compares it, where upper and lower case are the same."""
    return plain(text).casefold()


def holds(text: str, terms: Iterable[str]) -> bool:
    body = folded(text)
    return all(folded(term) in body for term in terms)


def snippet(text: str, term: str, around: int = 60) -> str:
    """The first place of a term, with some of what stands around it, in one line."""
    text = plain(text)
    place = text.casefold().find(folded(term))
    begin = bisect.bisect_left(range(len(text)), place, key=lambda end: len(text[:end].casefold()))  # ß was made two letters
    start, end = max(0, begin - around), begin + len(term) + around
    return ("…" if start else "") + text[start:end].strip() + ("…" if end < len(text) else "")


# --- Small values ---

def get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    """Keep a small value, such as the numbering of the last `list`."""
    conn.execute("INSERT INTO meta VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value", (key, value))
