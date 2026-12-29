"""`chronicle process`: records the sessions that are new or changed, then summarizes the newest. All of them, or only
those of one project, or one session.

A signal ends it between two sessions, or in the middle of a call to Claude, with everything
stored so far intact.
"""
from __future__ import annotations

import contextlib
import math
import threading
from collections import Counter, defaultdict
from collections.abc import Collection
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field, replace

from . import claude_cli, db, gate, library, locks, naming, paths, pipeline, settings, sources, summary
from .claude_cli import Outcome
from .listing import folder, has_content, project_called, when
from .terminal import INTERRUPTED, NEEDS_USER, OK, SOME_FAILED, Progress, cut, is_terminal, one_line, say, width, wrap
from .wording import many

NEWEST = 10  # sessions summarized when the user names no number
AT_ONCE = 2  # calls to Claude
GIVE_UP = 4  # after so many failures in a row, for example without a network
_FOLDERS_SHOWN = 10
_LONG = ", more only if a session is too long to be read at once"
_EXTRA = "Note: the usage of your plan is used up, so calls are billed as extra usage now."
_PERHAPS_EXTRA = "Note: at the last call the usage of your plan was used up. As long as it is, calls are billed as extra usage."

_TRYING = "One short question finds out whether Claude can be used again."

NO_END = "It is not known when it ends."


@dataclass(frozen=True)
class Wanted:
    """What the user asked for."""
    project: str | None = None  # only its sessions are recorded and summarized
    limit: int | None = NEWEST  # of summaries; None is all, 0 is none
    force: bool = False
    failed: bool = False  # only summaries that failed before
    session: str | None = None  # only this one is recorded and summarized, whatever speaks for waiting

    def means(self, session_id: str, project: str) -> bool:
        return self.session in (None, session_id) and self.project in (None, project)


@dataclass
class Choice:
    """The sessions to summarize now, and why the others are not among them."""
    now: list[db.Stored]
    later: int = 0     # beyond the limit
    given_up: int = 0  # Claude cannot summarize them
    empty: int = 0
    left_out: int = 0  # by the setting skip_projects
    busy: list[str] = field(default_factory=list)  # still being written to


def run(wanted: Wanted, dry_run: bool = False) -> int:
    """Do it and say how it went, and last in which folders the sessions are. Returns the exit code."""
    code, where = _run(wanted, dry_run)
    if code == OK and wanted.limit != 0 and not dry_run:
        code = try_claude()
    if where and code != INTERRUPTED:
        _say_where(*where)
    return code


def _run(wanted: Wanted, dry_run: bool) -> tuple[int, tuple[list[str], Wanted] | None]:
    """The exit code and, where there is something to say about their folders, the ids of the sessions of which something was saved,
    with what was asked for."""
    config = settings.load()
    found, stored, known = discover(), library.directories(), library.index(db.states)
    found += library.left_behind(stored, found, known)  # a scan finishes these too
    project = None if wanted.project is None else naming.project(wanted.project, found)
    if wanted.session is None:
        wanted = replace(wanted, project=project)
    else:
        session = naming.session_to_record(wanted.session, found)
        if project not in (None, session.project):
            raise library.NotFound(f"session {session.id[:8]} belongs to {naming.typed(session.project)}, not to "
                                   f"{naming.typed(project)}. Leave out --project")
        project, wanted = session.project, replace(wanted, project=None, session=session.id)
    for_claude = with_named(project, config) if wanted.limit != 0 else config
    others = [session for session in found if not wanted.means(session.id, session.project)]
    found = [session for session in found if wanted.means(session.id, session.project)]
    if wanted.force:  # every byte of these is read
        first = library.first_projects(stored, known)
        meant = {one: directory for one, directory in stored.items() if wanted.means(one, first.get(one, directory.parent.name))}
        found += library.left_behind(meant, found, known, force=True)
    due, pages, left_out = look(found, config, wanted.force)
    most, choice = _foreseen(found, due, wanted, for_claude)
    if dry_run:
        _preview(found, due, pages, most, config, wanted)
        _say_not_recorded(left_out)
        _say_skipped(replace(choice, now=[], later=0, empty=0), wanted)
        if wanted.limit != 0 and not most and gate.failed():
            say(wrap(_TRYING))
        return OK, None
    if not _in_claude_code(found):
        say(wrap(f"Claude Code no longer has session {wanted.session[:8]}." if wanted.session and not sources.out_of_reach() else
                 f"Claude Code has no sessions{_of(wanted)} in {paths.claude_root() / 'projects'}."))
        if not found and not library.index(db.list_sessions):
            return OK, None
    if due:
        then = f", then writing up to {_count(most)}, {_one_each(most, 'Claude call')}" if most and claude_cli.find_claude() else ""
        count = many(len(due), "session")
        say(wrap((f"Looking into {count}, changed or not" if wanted.force else
                  f"Recording {count} that {'is' if len(due) == 1 else 'are'} new or changed") + f"{then}."))
    if pages:
        say(wrap(f"Making {many(pages, 'detail page')} again, {_why_again(pages)}."))
    with claude_cli.stop_on_signals():
        try:
            scan = _capture(len(due) + pages, wanted)
            if scan.stopped:
                say(wrap("Stopped before everything was recorded." + ("" if wanted.force else " The same command goes on where it stopped.")))
                return INTERRUPTED, None
            _say_waiting(others, config)
            code = SOME_FAILED if any(result.error for result in scan.results) else OK
            if not (scan.results or scan.left_out or library.index(db.list_sessions)):
                say(nothing_waits(found))
                return code, None
            saved = [result.id for result in scan.results if result.status != "failed"]
            code = max(code, _summaries(wanted, scan, for_claude, saved)) if wanted.limit != 0 else code
            return code, (saved, wanted) if saved or not scan.results else None
        except BrokenPipeError:
            return INTERRUPTED, None  # whoever read the output has left


def discover() -> list[sources.Session]:
    """Claude Code's sessions, or an error when their folder cannot be read, which is not the same as none."""
    if (folder := sources.out_of_reach()) and folder.is_dir():
        raise library.LibraryError(f"the sessions of Claude Code cannot be read: this user may not open {folder}")
    return library.discover()


def _say_where(saved: list[str], wanted: Wanted) -> None:
    """The folders of the sessions that something was saved of or, if that is none, of those that were asked for."""
    if not saved and (wanted.session or wanted.project):
        saved = [one.id for one in library.index(db.list_sessions, wanted.project) if wanted.session in (None, one.id)]
        if not saved:
            return
    stored = library.directories()  # some may have been deleted or moved while Claude was writing
    folders = sorted({stored[one] if wanted.session else stored[one].parent for one in saved if one in stored})
    if not saved or len(folders) > _FOLDERS_SHOWN:
        folders = [paths.sessions_dir()] if stored else []
    if folders:
        say("\n".join(("Saved in:", *(f"  {folder}" for folder in folders))))


# --- Recording ---

def _in_claude_code(found: list[sources.Session]) -> int:
    """How many of these Claude Code still has."""
    return sum(bool(session.files) for session in found)


def _of(wanted: Wanted) -> str:
    return f" of {project_called(wanted.project, '')}" if wanted.project else ""


def _say_waiting(others: list[sources.Session], config: dict) -> None:
    """Tell of the sessions that were not asked for and that nobody records, because Claude Code deletes them in time."""
    if others and locks.running_daemon() is None and (count := len(look(others, config)[0])):
        say(wrap(f"{many(count, 'other session')} {'is' if count == 1 else 'are'} new or changed. "
                 f"`chronicle process --no-summaries` records {'it' if count == 1 else 'them'} too."))


def look(found: list[sources.Session], config: dict, force: bool = False) -> tuple[list[sources.Session], int, int]:
    """What a scan will do: the sessions that it will record, newest first; of how many it will only make the page again; and how
    many it will not record because of skip_projects."""
    known, asides, removed = library.index(db.states), library.asides_now(config), set(library.removed())
    stored, due, pages, left_out = library.directories(), [], 0, 0
    for session in sorted(found, key=lambda session: -session.last_write_ns):
        state, aside = known.get(session.id), asides.get(session.id)
        if session.id in removed:
            continue
        lacking, is_there = library.lacking(state, stored.get(session.id)), bool(session.files)
        changed = library.is_changed(session, state) and library.has_sources(session)
        records = force or changed or lacking == "record" or library.is_overdue(state)
        if records and (library.is_unwanted(aside, config) or pipeline.is_left_out(session, config)):
            left_out += changed and is_there
            records = not is_there and (force or lacking == "record")  # what is in its record already is not left out
            if force and not lacking:
                lacking = library.lacking(state, stored.get(session.id), every_byte=True)
        due += [session] if records else []
        pages += lacking == "page" and not records
    return due, pages, left_out


def _why_again(pages: int) -> str:
    return f"because {'it is' if pages == 1 else 'they are'} missing, damaged or from another version of Chronicle"


def nothing_waits(found: list[sources.Session], left_out: int = 0) -> str:
    """Why nothing is recorded, although no session that Claude Code has is still to be recorded."""
    deleted = len({session.id for session in found}.intersection(library.removed()))
    return wrap("; ".join(filter(None, (
        f"Nothing is recorded, and nothing waits to be. Claude Code has {many(_in_claude_code(found), 'session')} here",
        left_out and f"the setting skip_projects leaves out {left_out:,}",
        deleted and (f"{deleted:,} {'was' if deleted == 1 else 'were'} deleted from Chronicle, and `chronicle restore` lists "
                     f"{'it' if deleted == 1 else 'them'}")))) + ".")


def with_named(project: str | None, config: dict) -> dict:
    """The settings for a command in which the user named this project, after saying so where they are others."""
    wanted = library.with_named(config, project)
    if wanted == config or not library.index(db.list_sessions, project):
        return config
    say(wrap(f"The setting skip_projects leaves out {project_called(project, '')}. Nothing new of it is recorded, but "
             "what is recorded may go to Claude, because you named it."))
    return wanted


def _say_not_recorded(left_out: int) -> None:
    if left_out:
        say(wrap(f"Not recorded: {many(left_out, 'session')} that the setting skip_projects leaves out."))


def say_if_waiting() -> None:
    """Explain the wait that follows when another process records or deletes just now."""
    with locks.work_lock(wait=False) as free:
        if not free:
            say(wrap("Another Chronicle process, perhaps the background service, is recording. This one waits for it."))


def _capture(expected: int, wanted: Wanted) -> library.Scan:
    say_if_waiting()
    with Progress() as progress:
        done = 0

        def so_far() -> str:
            if wanted.force:  # the scan does not tell of sessions that are as they were
                return f"Looking into {many(expected, 'session')}: {done} changed"
            return f"Recording: {done} of {expected} done" if done < expected else "Recording: checking the rest"

        def tell(result: library.Result) -> None:
            nonlocal done
            done += 1
            progress.show(so_far())
            if not is_terminal():
                say(one_line(f"{result.status}: {result.name}" + (f": {result.error}" if result.error else "")))

        progress.show(so_far())
        scan = library.scan(only=wanted.session, within=wanted.project, force=wanted.force, on_result=tell)
    states = Counter(result.status for result in scan.results)
    if recorded := states.total() - states["failed"] - states[library.PAGE_MADE]:
        say(wrap(f"Recorded {many(recorded, 'session')}: " + ", ".join(
            f"{states[state]:,} {word}" for state, word in (("new", "new"), ("updated", "changed"), ("incomplete", "with gaps"))
            if states[state]) + "."))
    if states[library.PAGE_MADE]:
        say(f"Made {many(states[library.PAGE_MADE], 'detail page')} again.")
    if not states and not scan.stopped and (recorded := scan.found - scan.left_out):
        say(wrap("Nothing new: the session is recorded already." if wanted.session else
                 f"Nothing new: every session{_of(wanted)} is recorded already ({recorded:,})."))
    _say_not_recorded(scan.left_out)
    if is_terminal():
        for result in scan.results:
            if result.error:
                what = "Not recorded" if result.status == "failed" else "Recorded with a gap"
                say(wrap(f"{what}: {result.name}: {result.error}"))
    return scan


# --- Summaries ---

def _choose(wanted: Wanted, config: dict, busy: Collection[str] = (), changed: Collection[str] = ()) -> Choice:
    """`changed` holds the ids of sessions to pass over, because they are recorded again first."""
    choice, removed = Choice([]), library.removed()  # a deletion that was cut short left its row
    states = None if wanted.force else ("none", "stale", "empty")
    for session in library.index(db.list_sessions, wanted.project, states):
        if (session.id in changed or session.id in removed or wanted.session not in (None, session.id)
                or wanted.failed and not session.summary.failed):
            continue
        if not has_content(session):
            choice.empty += 1
        elif library.is_left_out(session, config):
            choice.left_out += 1
        elif wanted.force or wanted.failed or wanted.session:
            choice.now.append(session)
        elif session.id in busy:
            choice.busy.append(session.id)
        elif session.summary.given_up:
            choice.given_up += 1
        else:
            choice.now.append(session)
    if wanted.limit is not None:
        choice.later = max(0, len(choice.now) - wanted.limit)
        choice.now = choice.now[:wanted.limit]
    return choice


def _summaries(wanted: Wanted, scan: library.Scan, config: dict, saved: list[str]) -> int:
    """Write them and add the sessions of those that were written to `saved`."""
    choice = _choose(wanted, config, scan.busy)
    if not choice.now:
        skipped = choice.busy or choice.given_up or choice.left_out or scan.left_out or wanted.failed
        written = any(wanted.session in (None, one.id) for one in library.index(db.list_sessions, wanted.project, ("ok",)))
        say(wrap(f"{'The' if wanted.session else 'Every'} session{_of(wanted)} has its summary.") if written and not skipped else
            "No summary to write.")
        _say_skipped(choice, wanted)
        return OK
    if claude_cli.stopping():
        say(wrap(f"Stopped before the summaries: {_count(len(choice.now))} not begun. The same command goes on from there."))
        return INTERRUPTED
    if not claude_cli.find_claude():
        _say_no_claude(len(choice.now))
        return NEEDS_USER
    with Progress() as progress:
        calls = Calls(progress, f"Writing {_count(len(choice.now))} with Claude ({config['model']}, effort {config['effort']}), "
                                f"{_one_each(len(choice.now))}{_LONG}.")
        outcomes = _ask_for_all(choice.now, wanted.force, progress, calls)
    saved += [one for one, outcome in outcomes.items() if outcome.state == "ok"]
    code = _report(choice, outcomes, wanted)
    calls.end()
    return code


class Calls:
    """Tells the user that Claude is asked, once and right before the first call, and not when every answer is there already."""

    def __init__(self, progress: Progress, text: str):
        self._progress, self._text = progress, text
        self._lock = threading.Lock()  # summaries are asked for in several threads
        self._begun = self._extra = False

    def begin(self) -> None:
        with self._lock:
            if self._begun:
                return
            self._begun = True
            pauses = {pause.kind: pause for pause in gate.status().pauses}
            said = [self._text]
            if "extra" in pauses:
                self._extra = True
                said.append(_PERHAPS_EXTRA)
            if "limit" in pauses:
                ends = ", and it is not known when it ends" if pauses["limit"].guessed else f" and ends {when(pauses['limit'].until).strip()}"
                said.append(f"The usage limit of your plan was reached before{ends}. One call is tried all the same, in case that has changed.")
            try:
                self._progress.say("\n".join(map(wrap, said)))
            except BrokenPipeError:
                claude_cli.stop()  # whoever read this has left

    def end(self) -> None:
        """Say so if calls began to cost extra meanwhile."""
        if self._begun and not self._extra and any(pause.kind == "extra" for pause in gate.status().pauses):
            say(wrap(_EXTRA))


def _ask_for_all(sessions: list[db.Stored], fresh: bool, progress: Progress, calls: Calls) -> dict[str, summary.Outcome]:
    """How the summary of each session went, without those that were not begun because no call can work now."""
    outcomes: dict[str, summary.Outcome] = {}
    waiting = iter(sessions)
    running: dict[Future, db.Stored] = {}
    hopeless, failures = False, 0
    with ThreadPoolExecutor(AT_ONCE) as pool:
        try:
            while True:
                while len(running) < AT_ONCE and not hopeless and (session := next(waiting, None)):
                    directory = library.place(session.id, session.project)
                    running[pool.submit(library.summarize, directory, fresh=fresh, before_call=calls.begin)] = session
                if not running:
                    return outcomes
                progress.show(f"Summaries: {len(outcomes)} of {len(sessions)} done",
                              "now " + "; ".join(f"{folder(one)}: {one.called}" for one in running.values()))
                for future in wait(running, timeout=0.2, return_when=FIRST_COMPLETED).done:
                    session = running.pop(future)
                    outcome = outcomes[session.id] = future.result()
                    failures = failures + 1 if outcome.state == Outcome.TRANSIENT else 0
                    hopeless |= outcome.stops_all or failures >= GIVE_UP or claude_cli.stopping()
                    if not is_terminal():
                        said = outcome.message or (outcome.data or {}).get("title", "")
                        name = library.place(session.id, session.project).parent.name
                        say(one_line(f"summary {outcome.state}: {name}/{session.id}" + (f": {said}" if said else "")))
        except BaseException:
            claude_cli.stop()  # or the pool would wait until Claude has answered
            raise


def _report(choice: Choice, outcomes: dict[str, summary.Outcome], wanted: Wanted) -> int:
    states = Counter(outcome.state for outcome in outcomes.values())
    stopped = next((outcome for outcome in outcomes.values() if outcome.stops_all), None)
    left = len(choice.now) - sum(not outcome.stops_all for outcome in outcomes.values())
    calls, wrote = sum(one.calls for one in outcomes.values()), states["ok"]
    say(wrap(f"Wrote {_count(wrote) if wrote else 'no summary'}"
             + (f" with {many(calls, 'Claude call')}" if calls else ", without a new Claude call" if wrote else "")
             + (f"; {states['current']:,} needed no change" if states["current"] else "") + "."))
    failed: dict[str, list[db.Stored]] = defaultdict(list)
    for session in choice.now:
        outcome = outcomes.get(session.id)
        if outcome and not outcome.stops_all and outcome.state not in ("ok", "current", "empty", "deleted"):
            failed[outcome.message].append(session)
    for why, sessions in failed.items():
        say(wrap(f"{_missing(len(sessions))}: {why}"))
        for session in sessions:
            say(f"  {session.id[:8]}  " + cut(f"{folder(session)}: {session.called}", width() - 12))
    if stopped and not claude_cli.stopping():
        say(wrap(_why_stopped(stopped.state, stopped.message, stopped.hint)))
    if left:
        say(wrap(f"{'Not begun or not finished' if claude_cli.stopping() else 'Left to write'}: {_count(left)}."
                 + ("" if wanted.force else " The same command goes on from there.")))
    _say_skipped(choice, wanted)
    if claude_cli.stopping() or states[Outcome.CANCELLED]:
        return INTERRUPTED
    return NEEDS_USER if stopped else SOME_FAILED if failed else OK


def try_claude() -> int:
    """After a call that failed, when no summary needed another one: find out whether Claude can be used again, as `doctor` promises."""
    if not (failed := gate.failed()):
        return OK
    with claude_cli.stop_on_signals(), Progress() as progress:
        calls = Calls(progress, f"Claude could not be used the last time: {failed.message.rstrip('.')}. {_TRYING}")
        progress.show("Waiting for Claude")
        reply = gate.try_again(calls.begin)
    calls.end()
    if reply.outcome is Outcome.CANCELLED:
        return INTERRUPTED
    say(wrap("Claude can be used again." if reply.outcome is Outcome.OK else _why_stopped(reply.outcome, reply.message, reply.hint)))
    return OK if reply.outcome is Outcome.OK else NEEDS_USER if reply.outcome in (Outcome.LIMIT, Outcome.AUTH, Outcome.CONFIG) else SOME_FAILED


def _why_stopped(outcome: str, message: str, hint: str) -> str:
    """What the user has to know and do when no call to Claude can work now."""
    said = message.rstrip(".")
    if outcome == Outcome.LIMIT:
        return f"The usage limit of your Claude plan is reached ({said}). {after_the_limit()}"
    if outcome == Outcome.AUTH:
        return f"Claude Code's sign-in does not work ({said}). {hint}"
    return f"Claude cannot be used now: {said}. {hint}".strip()


def after_the_limit() -> str:
    limit = next((pause for pause in gate.status().pauses if pause.kind == "limit"), None)
    if limit is None:
        return "Try again when it has ended."
    then = when(limit.until).strip()
    return f"{NO_END} Automatic calls wait until {then}, the next command tries at once." if limit.guessed else f"Try again after {then}."


def _say_skipped(choice: Choice, wanted: Wanted) -> None:
    command = f"chronicle process{naming.option(wanted.project)}" + "".join(
        f" --{option}" for option in ("force", "failed") if getattr(wanted, option))
    these = f"{'it' if choice.later == 1 else 'them'} too, {_one_each(choice.later, 'Claude call')}"
    if wanted.force:  # begins with the newest every time
        these = f"all {len(choice.now) + choice.later:,} again, one Claude call each"
    busy, who = (choice.busy[0][:8], "it") if len(choice.busy) == 1 else ("ID", "they")
    for count, why in (
            (len(choice.busy), f"written to in the last 5 minutes, because {who} may still go on. `chronicle process --session {busy}` "
                               "does not wait"),
            (choice.given_up, f"that Claude could not summarize before. `chronicle show ID` says why, `{command} --failed` tries again"),
            (choice.empty, "in which nothing was asked or done"),
            (choice.left_out, "that the setting skip_projects keeps from Claude"),
            (choice.later, f"{'' if wanted.force else 'without an up-to-date summary, '}to stay within the limit of {wanted.limit}. "
                           f"`{command} --all` summarizes {these}")):
        if count:
            say(wrap(f"Skipped {many(count, 'session')} {why}."))


def _say_no_claude(summaries: int) -> None:
    say(wrap(f"{_missing(summaries)}, because Claude Code's `claude` command was not found. Install Claude Code or put `claude` on "
             "your PATH. The same command with `--no-summaries` only records and does not need it."))


def _count(summaries: int) -> str:
    return many(summaries, "summary", "summaries")


def _one_each(summaries: int, call: str = "call") -> str:
    return f"one {call}{'' if summaries == 1 else ' each'}"


def _missing(count: int) -> str:
    return f"{_count(count)} could not be written"


def why_none(session: db.Stored) -> str:
    """Why a session has no summary, as far as summary.render cannot know it."""
    with contextlib.suppress(settings.SettingsError):  # any command that asks Claude tells of those
        if has_content(session) and library.is_left_out(session, library.with_named(settings.load(), session.project)):
            return "the setting skip_projects keeps this session from Claude"
    note = session.summary.note.rstrip(".")
    return f"{note}. `chronicle process --session {session.id[:8]}` tries again" if note else ""


# --- Before it begins ---

def _foreseen(found: list[sources.Session], due: list[sources.Session], wanted: Wanted, config: dict) -> tuple[int, Choice]:
    """How many summaries there can be at most, as what is recorded only now may turn out to be empty, and which."""
    if wanted.limit == 0:
        return 0, Choice([])
    known, stored, busy = library.index(db.states), library.directories(), {session.id for session in found if library.is_busy(session)}
    # What failed before fails no more once its session is another one, but only its recording finds out whether it is.
    changed = set() if wanted.failed else {
        session.id for session in due if library.is_changed(session, state := known.get(session.id)) or library.is_overdue(state)
        or library.lacking(state, stored.get(session.id)) == "record"}
    choice = _choose(replace(wanted, limit=None), config, busy, changed)
    if not (wanted.force or wanted.session):
        choice.busy += changed & busy
        changed -= busy
    return min(len(changed) + len(choice.now), wanted.limit or math.inf), choice


def _preview(found: list[sources.Session], due: list[sources.Session], pages: int, most: int, config: dict, wanted: Wanted) -> None:
    known = {session.id: session for session in library.index(db.list_sessions)}
    there = "" if wanted.session else f"Claude Code has {many(_in_claude_code(found), 'session')}{_of(wanted) or ' here'}. "
    say(wrap(f"{there}{many(len(due), 'session')} would be "
             + ("looked into, changed or not" if wanted.force else "recorded") + (":" if due else ".")))
    for session in due:
        stored = known.get(session.id)
        begin = f"  {session.id[:8]}  {when(session.last_write_ns / 1e9 or stored and stored.ended_at):12}  "
        name = project_called(session.project, sources.folder(session))
        say(begin + cut(f"{folder(stored)}: {stored.called}" if stored else f"{name} (new)", width() - len(begin)))
    if pages:
        say(wrap(f"{many(pages, 'detail page')} would be made again, {_why_again(pages)}."))
    if most and not claude_cli.find_claude():
        _say_no_claude(most)
        return
    say(wrap(f"Then up to {_count(most)} would be written with Claude ({config['model']}, effort {config['effort']}), "
             f"{_one_each(most)}{_LONG}." if most else "No summary would be written."))
