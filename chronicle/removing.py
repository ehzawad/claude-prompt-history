"""`chronicle delete` and `chronicle restore`."""
from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from . import claude_cli, db, legacy, library, listing, naming, paths, process, projects, sources
from .story import many
from .terminal import INTERRUPTED, OK, SOME_FAILED, USAGE, Progress, ask, cut, say, warn, width, wrap


def delete(ids: list[str], all_empty: bool = False, sure: bool = False) -> int:
    """Delete the named sessions, or all in which nothing was asked or done, once the user agrees."""
    if all_empty:
        chosen = [one for one in library.index(db.list_sessions) if not listing.has_content(one)]
    else:
        chosen = list({one.id: one for one in map(_recorded, ids)}.values())
    if not chosen:
        say("No recorded session is empty.")
        return OK
    say(f"This deletes what Chronicle keeps of {many(len(chosen), 'session')}:")
    for one in chosen:
        begin = f"  {one.id[:8]}  {listing.when(one.ended_at):12}  {_size(one):>8}  "
        say(begin + cut(f"{listing.folder(one)}: {one.title or 'without a title'}", width() - len(begin)))
    lost = [one.id[:8] for one in chosen if not sources.discover(only=one.id)]
    say(wrap("Claude Code's own transcripts stay as they are. As long as they exist, `chronicle restore ID` can record a session "
             "again."))
    if lost:
        say(wrap(f"No transcript is left of {', '.join(lost)}: deleting {'it' if len(lost) == 1 else 'them'} cannot be undone."))
    if noted := [one.id[:8] for one in chosen if paths.notes_below(paths.session_dir(one.id, one.project) / paths.SUMMARY_NAME).strip()]:
        say(wrap(f"What you wrote below the summary of {', '.join(noted)} is deleted too, and nothing brings it back."))
    agreed = sure or ask("Delete?")
    if not agreed:
        say(wrap("Nothing was deleted." + (" There was nobody to ask; `--yes` deletes without asking." if agreed is None else "")))
        return OK if agreed is False else USAGE
    old = {one.id: one.path for one in legacy.sessions(covered=True)}
    process.say_if_waiting()
    begun: list[db.Stored] = []
    with claude_cli.stop_on_signals():
        problems = library.remove(_until_stopped(chosen, begun))
    for session_id, why in problems.items():
        warn(f"{session_id} is not deleted completely: {why}")
    if gone := [one for one in begun if one.id not in problems]:
        say(f"Deleted {many(len(gone), 'session')}.")
        for path in _still_told(gone, old):
            say(wrap(f"Still tells of what you deleted: {path}"))
    if len(begun) < len(chosen):
        say(f"Stopped. Not deleted: {many(len(chosen) - len(begun), 'session')}.")
        return INTERRUPTED
    return SOME_FAILED if problems else OK


def _until_stopped(chosen: list[db.Stored], begun: list[db.Stored]) -> Iterator[str]:
    for one in chosen:
        if claude_cli.stopping():
            return
        begun.append(one)
        yield one.id


def _recorded(text: str) -> db.Stored:
    session = naming.session(text)
    if isinstance(session, legacy.Old):
        raise library.LibraryError(f"session {session.id} was written by Chronicle 0.12, whose files this version never changes. "
                                   f"Delete it yourself: {session.path}")
    return session


def _size(session: db.Stored) -> str:
    directory = paths.sessions_dir() / session.project / session.id
    size = sum(file.stat().st_size for file in directory.rglob("*") if file.is_file())
    return f"{size / 1e6:,.1f} MB" if size >= 100_000 else f"{size / 1e3:,.1f} kB"


def _still_told(gone: list[db.Stored], old: dict[str, Path]) -> Iterator[str]:
    """What was written from several sessions, or by 0.12, and names one of these."""
    for path in sorted(paths.stories_dir().rglob("*.*")):
        # An editor's lock is a link with such a name that leads nowhere.
        if path.suffix in (".md", ".html") and path.is_file() and any(
                one.id in paths.read_edited(path) for one in gone):
            command = "story" if path.suffix == ".md" else "insight"
            project = "" if path == paths.insight_page() else f" {path.parent.name}"
            yield f"{path} Delete this file, or write it again with `chronicle {command}{project}`."
    for one in gone:
        if path := old.get(one.id) or old.get(one.id[:8]):
            yield f"{path} Chronicle 0.12 wrote this file, and this version never changes those. Delete it yourself."


def restore(text: str | None) -> int:
    """Record a deleted session again, or without a name list what was deleted."""
    if text is None:
        return _list_deleted()
    process.say_if_waiting()
    with claude_cli.stop_on_signals(), Progress() as progress:
        progress.show("Recording")
        try:
            session = library.restore(naming.numbered(text) or text)
        except library.LibraryError:
            if claude_cli.stopping():
                return INTERRUPTED
            raise
    say(f"Recorded again: {session.id[:8]}  " + cut(f"{listing.folder(session)}: {session.title}", width() - 26))
    return OK


def _list_deleted() -> int:
    deleted = library.removed()
    if not deleted:
        say("No session was deleted.")
        return OK
    say("Deleted sessions:")
    for session_id in deleted:
        there = next(iter(sources.discover(only=session_id)), None)
        if there:
            name = projects.called(there.project, [sources.folder(there)])
            say(f"  {session_id[:8]}  {listing.when(there.last_write_ns / 1e9):12}  " + cut(name, width() - 26))
        else:
            say(f"  {session_id[:8]}  cannot come back: Claude Code no longer has its transcript")
    return OK
