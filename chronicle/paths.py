"""Where Chronicle and Claude Code keep their files, and how files are written.

Every function reads the environment when called, so nothing is fixed at import.
"""
from __future__ import annotations

import codecs
import contextlib
import errno
import json
import os
import re
import secrets
import string
import sys
import tempfile
import unicodedata
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from urllib.parse import quote

SESSION_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)

WRITTEN_AGAIN = "*Chronicle writes everything above this line again. What you write below it stays.*"
END_OF_PAGE = re.compile(  # as an editor may write it when it formats the page
    rf"\n[*_]+{r'\s+'.join(map(re.escape, WRITTEN_AGAIN.strip('*').split()))}[*_]+")
_ENCODINGS = ((codecs.BOM_UTF8, "utf-8-sig"), (codecs.BOM_UTF32_LE, "utf-32"), (codecs.BOM_UTF32_BE, "utf-32"),
              (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16"))

RECORD_NAME = "record.jsonl.gz"
DETAIL_NAME = "detail.html"
SUMMARY_NAME = "summary.md"
SUMMARY_DATA_NAME = "summary.json"
FILES_NAME = "files"
TOLD_OF_NAME = ".chronicle-project"  # beside a story: Claude Code's name of the project that it is about

# Around the random part of the working directories of Chronicle's own `claude -p` calls. A transcript
# left behind by one of them is recognisable by its project name, which no folder of a user has by chance.
CALL_DIR_PREFIX, CALL_DIR_SUFFIX = "chronicle-call-", ".tmp"
CALL_PROJECT = re.compile(rf".*-{CALL_DIR_PREFIX}[a-z0-9-]{{8}}-tmp")

PROJECT_LENGTH = 200  # Claude Code cuts longer names of projects and appends a hash of the folder
_CHOSEN = re.compile(r"(?!(?:con|prn|aux|nul|(?:com|lpt)[0-9])$)[a-z0-9_-]{1,64}", re.I | re.A)  # it ignores other names


def is_session_id(text: str) -> bool:
    return SESSION_ID.fullmatch(text) is not None


class NoFolder(FileNotFoundError):
    """The current folder was deleted; the message says what to do."""


def absolute(path: str) -> Path:
    """What `path` means in the current folder. Raises NoFolder."""
    try:
        return Path(path).absolute()
    except FileNotFoundError:
        raise NoFolder("the current folder was deleted, so nothing tells which project or folder is meant. "
                       "Name it, or go to another folder") from None


def to_stay(path: Path) -> Path:
    """The same place without "..", which leads there only while the folder in front of it exists."""
    if ".." not in path.parts:
        return path
    end = len(path.parts) - path.parts[::-1].index("..")
    return Path(os.path.realpath(Path(*path.parts[:end])), *path.parts[end:])


# --- Chronicle's own files ---

class NoPlace(ValueError):
    """CHRONICLE_HOME does not name one place; the message says what to do."""


def home() -> Path:
    value = os.environ.get("CHRONICLE_HOME")
    if not value:
        return Path.home() / ".chronicle"
    place = os.path.expanduser(value)
    if not os.path.isabs(place):
        raise NoPlace(f"CHRONICLE_HOME is {value!r}, which is another place in every folder. Give it the whole path, "
                      "which begins with / or ~/.")
    return to_stay(Path(place))


def config_file() -> Path:
    return home() / "config.json"


def folders_file() -> Path:
    """Holds the names of the folders below `sessions/` that Chronicle uses. A copy that the user made there is not among them."""
    return home() / "chronicle-folders.json"


def folders_in_use() -> list[str]:
    try:
        return [name for name in json.loads(folders_file().read_text("utf-8")) if isinstance(name, str)]
    except (OSError, ValueError, TypeError):
        return []


def hooked_file() -> Path:
    """Holds the settings files of Claude Code that have Chronicle's hook."""
    return home() / "chronicle-hooked.json"


def database() -> Path:
    return home() / "chronicle.db"


def database_uri(query: str) -> str:
    """For sqlite3. Path.as_uri would load all of urllib.request."""
    return f"file://{quote(os.fsencode(database()))}?{query}"


LOG_MARK = "chronicle: "  # in each line, because users cut a log anywhere, and other programs have a daemon.log too


def daemon_log() -> Path:
    return home() / "daemon.log"


def daemon_pid() -> Path:
    return home() / "daemon.pid"


def lock_file() -> Path:
    return home() / "chronicle.lock"


def commands_lock() -> Path:
    return home() / "chronicle-commands.lock"


def runtime_dir() -> Path:
    return home() / "runtime"


def deleted_dir() -> Path:
    return home() / "deleted"


def deleted_marker(session_id: str) -> Path:
    return deleted_dir() / _checked(session_id)


def sessions_dir() -> Path:
    return home() / "sessions"


def stories_dir() -> Path:
    return home() / "stories"


def insight_page() -> Path:
    return stories_dir() / "insight.html"


def find_session_dir(session_id: str) -> Path | None:
    """The directory a session is already stored in, under whichever project."""
    _checked(session_id)
    try:
        projects = sorted(p for p in sessions_dir().iterdir() if p.is_dir())
    except FileNotFoundError:
        return None
    found = [p / session_id for p in projects if (p / session_id).is_dir()]
    return found[0] if len(found) == 1 else min(found, key=in_use_first(), default=None)


def in_use_first() -> Callable[[Path], tuple[bool, bool, Path]]:
    """Sorts the directories of one session, if the user left several: the first that holds a record is used, before all others one in a
    folder that was in use before."""
    known = set(folders_in_use())
    return lambda directory: (not (directory / RECORD_NAME).exists(), directory.parent.name not in known, directory)


def _checked(session_id: str) -> str:
    if not is_session_id(session_id):
        raise ValueError(f"not a session id: {session_id!r}")
    return session_id


# --- Claude Code's files (read only) ---

def claude_root() -> Path:
    # Claude Code does not expand "~" in this variable, so neither does this.
    value = os.environ.get("CLAUDE_CONFIG_DIR")
    return to_stay(absolute(value)) if value else Path.home() / ".claude"


def project_of(folder: str) -> str:
    """The name that Claude Code gives the project of a folder."""
    folder = unicodedata.normalize("NFC", folder)
    # It counts as JavaScript does, where a character beyond U+FFFF is two.
    dashes = re.sub("[^a-zA-Z0-9]", lambda other: "--" if other[0] > "\uffff" else "-", folder)
    return dashes if len(dashes) <= PROJECT_LENGTH else f"{dashes[:PROJECT_LENGTH]}-{_hash(folder)}"


def _hash(folder: str) -> str:
    """As in the Agent SDK, which looks for the same names. Older versions of Claude Code took another one."""
    units, value, digits = memoryview(folder.encode("utf-16-le", "surrogatepass")).cast("H"), 0, ""
    for unit in units:
        value = (value * 31 + unit) % (1 << 32)
    value = min(value, (1 << 32) - value)  # without the sign that the number has in JavaScript
    while value or not digits:
        value, digit = divmod(value, 36)
        digits = (string.digits + string.ascii_lowercase)[digit] + digits
    return digits


def chosen_project() -> str:
    """The name that Claude Code, started from here, gives every project instead of one from its folder; "" as a rule."""
    name = os.environ.get("CLAUDE_CODE_PROJECT_DIR_NAME", "") if os.environ.get("CLAUDE_CONFIG_DIR") else ""
    return name if _CHOSEN.fullmatch(name) else ""


def task_output_root() -> Path:
    """Holds <project>/<session>/tasks/*.output while background commands run."""
    base = os.environ.get("CLAUDE_CODE_TMPDIR") or ("/private/tmp" if sys.platform == "darwin" else "/tmp")
    return Path(base) / f"claude-{os.getuid()}"


# --- Writing ---

_users_umask: int | None = None


def keep_to_ourselves() -> None:
    """From now on nobody but the user can read what this process writes, even where no mode is given."""
    global _users_umask
    before = os.umask(0o077)
    if _users_umask is None:
        _users_umask = before


@contextlib.contextmanager
def as_the_user_would() -> Iterator[None]:
    """For starting a program that goes on by itself, such as a browser: what it saves gets the usual mode."""
    before = os.umask(0o077 if _users_umask is None else _users_umask)
    try:
        yield
    finally:
        os.umask(before)


class HomeRemoved(OSError):
    """Somebody deleted the home while this process worked, and so did not want what it still has to write."""


_seen: Path | None = None  # the home, once this process has used it


def make_dir(path: Path) -> Path:
    """Create a directory and its missing parents, each readable by the owner only."""
    global _seen
    if not path.is_dir():
        if path == _seen:
            raise HomeRemoved(f"{path} was removed. Nothing is written any more.")
        make_dir(path.parent)
        path.mkdir(mode=0o700, exist_ok=True)
    if path == home():
        _seen = path
    return path


def sync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


TEMP = re.compile(r"\..+\.(\d+)\.[0-9a-f]{8}\.tmp(-\w+)?")  # as the next function makes them; SQLite adds an ending to the names of its own files


def temp_name(path: Path) -> Path:
    return path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")


def private(path: str, flags: int) -> int:
    """An `open` opener whose new files only the owner can read."""
    return os.open(path, flags, 0o600)


FULL = {errno.ENOSPC, errno.EDQUOT}


def told(error: Exception, folder: Path | None = None) -> str:
    """The words of an error for the user. On a full disk they say what to do, and not the name of a temporary file.

    `folder`, or else the home, is where something was written, for an error that does not say so."""
    if not isinstance(error, OSError) or error.errno not in FULL:
        return str(error)
    name = error.filename2 or error.filename  # of a link the first is what it leads to
    folder = Path(name).parent if isinstance(name, str) else folder or home()
    return f"the disk is full, so nothing can be stored in {folder} ({error.strerror}). Make room, then try again."


def check_writable(directory: Path) -> None:
    """Raises an error that names the directory when nothing can be stored in it."""
    try:
        with tempfile.TemporaryFile(dir=directory) as out:
            out.write(b"x" * 4096)  # an empty file has a place on a full disk
    except OSError as error:
        if error.errno in FULL:
            raise OSError(error.errno, error.strerror, str(directory / "x")) from error
        raise OSError(f"cannot write to {directory}: {error.strerror}") from error


def read_edited(path: Path) -> str:
    """The text of a page that a person may have saved in another encoding. Bytes that are no UTF-8 can be written back."""
    data = path.read_bytes()
    marked = next((name for mark, name in _ENCODINGS if data.startswith(mark)), None)
    if not marked and b"\0" in data[:2]:  # a page begins with "#"
        marked = "utf-16-le" if data[1:2] == b"\0" else "utf-16-be"
    return data.decode(marked, "replace") if marked else data.decode("utf-8", "surrogateescape")


def page_and_notes(path: Path) -> tuple[str, str]:
    """A page of Chronicle, and what the user wrote below it; both empty when there is no file."""
    try:
        page, *notes = END_OF_PAGE.split(read_edited(path), 1)
    except FileNotFoundError:
        return "", ""
    return page, "".join(notes)


def with_notes(path: Path, text: str) -> bytes:
    """A new Markdown page for `path`, with what the user wrote below the one that is there."""
    return f"{text}\n{WRITTEN_AGAIN}{page_and_notes(path)[1] or '\n'}".encode("utf-8", "surrogateescape")


def write_atomic(path: Path, data: bytes | str | Iterable[bytes]) -> None:
    """Replace `path` with `data` in one step that survives a crash or power cut. A link stays one."""
    path = _behind_links(path)
    if isinstance(data, str):
        data = data.encode()
    if isinstance(data, bytes):
        data = (data,)
    temp = temp_name(path)
    try:
        with open(temp, "xb", opener=private) as out:
            for part in data:
                out.write(part)
            commit(out, temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _behind_links(path: Path) -> Path:
    """The file that a link at `path` leads to. One to a device is no place to write, such as systemd's to /dev/null."""
    target = Path(os.path.realpath(path))
    return target if target.is_file() or not target.exists() else path


def commit(out, temp: Path, path: Path) -> None:
    """Make the open file `out`, written at `temp`, become `path`."""
    out.flush()
    os.fsync(out.fileno())
    os.replace(temp, path)
    sync_dir(path.parent)


def remove_stale_temps(directory: Path, below: bool = False) -> None:
    """Delete temporary files left by a process that no longer runs, with `below` also in the directories inside."""
    for temp in (directory.rglob if below else directory.glob)(".*.tmp*"):
        named = TEMP.fullmatch(temp.name)
        if named and not _alive(int(named[1])):
            temp.unlink(missing_ok=True)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (PermissionError, OverflowError):
        return True
    return True
