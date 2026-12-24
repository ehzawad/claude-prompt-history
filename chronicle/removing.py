"""`chronicle delete` and `chronicle restore`."""
from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from . import claude_cli, db, legacy, library, listing, naming, paths, process, projects, remains, sources
from .terminal import INTERRUPTED, OK, SOME_FAILED, USAGE, Progress, ask, cut, say, warn, width, wrap
from .wording import many


def delete(ids: list[str], all_empty: bool = False, sure: bool = False) -> int:
    """Delete the named sessions, or all in which nothing was asked or done, once the user agrees."""
    kept: dict[str, str] = {}

    def stays(one: str) -> bool:
        if all_empty and (why := remains.why_not_empty(one)):
            kept[one] = why
        return one in kept

    if all_empty:
        chosen = [one for one in library.index(db.list_sessions) if not listing.has_content(one) and not stays(one.id)]
    else:
        chosen = list({one.id: one for one in map(_recorded, ids)}.values())
    _say_kept(kept)
    if not chosen:
        say("No recorded session is empty.")
        return OK
    say(wrap(f"This deletes what Chronicle keeps of {many(len(chosen), 'session')}:"))
    for one in chosen:
        begin = f"  {one.id[:8]}  {listing.when(one.ended_at):12}  {_size(one):>8}  "
        say(begin + cut(f"{listing.folder(one)}: {one.called}", width() - len(begin)))
    linked = {one.id: _behind_links(one) for one in chosen}
    _say_what_is_lost(chosen, linked)
    agreed = sure or ask("Delete?")
    if not agreed:
        say(wrap("Nothing was deleted." + (" There was nobody to ask; `--yes` deletes without asking." if agreed is None else "")))
        return OK if agreed is False else USAGE
    old = legacy.files()
    process.say_if_waiting()
    begun: list[db.Stored] = []
    kept.clear()
    with claude_cli.stop_on_signals():
        problems = library.remove(_until_stopped(chosen, begun), unless=stays)
    _say_kept(kept)
    for session_id, why in problems.items():
        warn(f"{session_id} is not deleted completely: {why}")
    if gone := [one for one in begun if one.id not in problems and one.id not in kept]:
        say(f"Deleted {many(len(gone), 'session')}.")
        for path in (*_still_told(gone, old), *(f"{path} Chronicle only had a link to it. Delete it yourself."
                                                for one in gone for path in linked[one.id])):
            say(wrap(f"Still tells of what you deleted: {path}"))
    if len(begun) < len(chosen):
        say(f"Stopped. Not deleted: {many(len(chosen) - len(begun), 'session')}.")
        return INTERRUPTED
    return SOME_FAILED if problems else OK


def _say_kept(kept: dict[str, str]) -> None:
    for session_id, why in kept.items():
        say(wrap(f"Kept {session_id[:8]}, although it looks empty: {why}."))


def _say_what_is_lost(chosen: list[db.Stored], linked: dict[str, list[Path]]) -> None:
    """What `restore` brings back and what not."""
    say(wrap("Claude Code's own transcripts stay as they are. Chronicle records nothing more of a deleted session, even if it goes on, "
             "until you type `chronicle restore ID`."
             + (" Its summary does not come back then." if any(one.summary.state in ("ok", "stale") for one in chosen) else "")))
    only_here = {one.id[:8]: remains.only_here(one) for one in chosen}
    if lost := [name for name, much in only_here.items() if much == "all"]:
        names, is_one = ", ".join(lost), len(lost) == 1
        folder = sources.out_of_reach()
        say(wrap(f"Deleting {names} cannot be undone, unless {folder}, which cannot be read, still holds {'its' if is_one else 'their'} "
                 "transcripts." if folder else
                 f"No transcript is left of {names}: deleting {'it' if is_one else 'them'} cannot be undone."))
    if lost := [name for name, much in only_here.items() if much == "some"]:
        say(wrap(f"Claude Code no longer has everything of {', '.join(lost)}: what only Chronicle still holds is lost for good."))
    if noted := [one.id[:8] for one in chosen if remains.notes(one) and not linked[one.id]]:
        say(wrap(f"What you wrote below the summary of {', '.join(noted)} is deleted too, and nothing brings it back."))


def _until_stopped(chosen: list[db.Stored], begun: list[db.Stored]) -> Iterator[str]:
    for one in chosen:
        if claude_cli.stopping():
            return
        begun.append(one)
        yield one.id


def _recorded(text: str) -> db.Stored:
    session = naming.session(text)
    if isinstance(session, legacy.Old):
        files = [str(old.path) for old in legacy.files() if old.id == session.id]
        raise library.LibraryError(f"session {session.id} was written by Chronicle 0.12, whose files this version never changes. "
                                   f"Delete {'it' if len(files) == 1 else 'them'} yourself: {', '.join(files)}")
    return session


def _size(session: db.Stored) -> str:
    directory = paths.sessions_dir() / session.project / session.id
    size = sum(file.stat().st_size for file in directory.rglob("*") if file.is_file())
    return f"{size / 1e6:,.1f} MB" if size >= 100_000 else f"{size / 1e3:,.1f} kB"


def _behind_links(session: db.Stored) -> list[Path]:
    """Files of the session that the user keeps elsewhere, such as a summary among other notes."""
    directory = paths.session_dir(session.id, session.project)
    return [file.resolve() for file in sorted(directory.glob("*")) if file.is_symlink() and file.is_file()]


def _still_told(gone: list[db.Stored], old: list[legacy.Old]) -> Iterator[str]:
    """What was written from several sessions, or by 0.12, and names one of these."""
    for path in sorted(paths.stories_dir().rglob("*.*")):
        # An editor's lock is a link with such a name that leads nowhere.
        if path.suffix in (".md", ".html") and path.is_file() and any(
                one.id in paths.read_edited(path) for one in gone):
            command = "story" if path.suffix == ".md" else "insight"
            project = None if path == paths.insight_page() else path.parent.name
            left = library.index(db.list_sessions, project) or legacy.sessions(project)
            again = f", or write it again with `chronicle {command}{f' {project}' if project else ''}`" if left else ""
            yield f"{path} Delete this file{again}."
    for one in old:
        if any(one.id == session.id for session in gone):
            yield f"{one.path} Chronicle 0.12 wrote this file, and this version never changes those. Delete it yourself."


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
    say(f"Recorded again: {session.id[:8]}  " + cut(f"{listing.folder(session)}: {session.called}", width() - 26))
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
            say(f"  {session_id[:8]}  cannot come back: {library.why_gone()}")
    return OK
