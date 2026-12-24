"""What each command does. It gets the parsed command line, prints, and returns the exit code."""
from __future__ import annotations

import webbrowser
from argparse import Namespace
from collections.abc import Callable
from functools import partial
from pathlib import Path

from . import (claude_cli, db, doctor, gate, insight, install_hooks, legacy, library, listing, naming, paths, process, removing, service,
               settings, story)
from .claude_cli import Outcome
from .terminal import INTERRUPTED, NEEDS_USER, OK, SOME_FAILED, USAGE, Progress, is_terminal, say, warn, wrap
from .wording import many


# --- Looking ---

def list_sessions(given: Namespace) -> int:
    project = naming.project(given.project) if given.project is not None else None
    limit = None if given.all else given.limit or listing.LISTED
    count, without = listing.sessions(project, limit)
    if count == 0:
        say(_nothing_yet())
        return OK
    more = [f"{limit} of {count:,} sessions. `chronicle list{_for(project)} --all` shows all of them."] if limit and count > limit else []
    if without and (hint := _how_to_summarize(project, without)):
        more.append(hint)
    if more:
        say("\n" + "\n".join(map(wrap, more)))
    return OK


def _for(project: str | None) -> str:
    """The option that keeps a command to the same project."""
    return f" --project={project}" if project else ""


def _how_to_summarize(project: str | None, without: set[str]) -> str:
    """The command for sessions without a summary, "" when the service writes them, or nobody may."""
    try:
        config = settings.load()
    except settings.SettingsError:
        return ""  # `chronicle doctor` tells of those
    if config["summaries"] or all(library.is_left_out(one, config) for one in library.index(db.list_sessions, project) if one.id in without):
        return ""
    return f"`chronicle process{_for(project)}` summarizes the newest {process.NEWEST} without one, a Claude call each."


def _nothing_yet() -> str:
    found = process.discover()
    if not found:
        return wrap(f"Nothing is recorded yet, and Claude Code has no sessions in {paths.claude_root() / 'projects'}.")
    waiting, left_out = process.look(found, settings.load())
    there = len(waiting)
    if not there:
        return process.nothing_waits(found, left_out)
    if service.status().pid:
        return wrap(f"Nothing is recorded yet. Claude Code has {many(there, 'session')} here. The background service "
                    "records them within a minute, or `chronicle process --no-summaries` does so now.")
    return "\n".join((wrap(f"Nothing is recorded yet. Claude Code has {many(there, 'session')} here:"),
                      wrap("`chronicle process` records them and summarizes the newest.", "  "),
                      wrap("`chronicle process --no-summaries` only records them, without using Claude.", "  ")))


def show(given: Namespace) -> int:
    session = naming.session(given.id)
    if given.diff is not None:
        other = naming.session(given.diff) if given.diff else None
        if isinstance(session, legacy.Old) or isinstance(other, legacy.Old):
            raise library.NotFound("Chronicle 0.12 kept no figures of its sessions that could be compared")
        first, second = (session, other) if other else (listing.before(session), session)
        say(listing.compared(first, second))
    elif isinstance(session, legacy.Old):
        say(listing.told_by_0_12(session))
    else:
        say(listing.told(session, process.why_none(session)))
    return OK


def open_page(given: Namespace) -> int:
    session = naming.session(given.id)
    if isinstance(session, legacy.Old):
        raise library.LibraryError(f"Chronicle 0.12 made no page of this session. `chronicle show {session.id[:8]}` prints what it wrote.")
    page = paths.sessions_dir() / session.project / session.id / paths.DETAIL_NAME
    if not page.exists():
        raise library.LibraryError(f"{page} is missing. `chronicle process --no-summaries` makes it again.")
    return _browse(page)


def _browse(page: Path) -> int:
    with paths.as_the_user_would():
        opened = webbrowser.open(page.as_uri())
    if opened:
        say(f"Opened {page}")
        return OK
    warn(f"no browser could be started. The page is {page}")
    return SOME_FAILED


def search(given: Namespace) -> int:
    # What the shell gives as one word was typed in quotes: these words stay together.
    text = " ".join(f'"{word}"' if " " in word and '"' not in word else word for word in map(db.plain, given.text))
    if not db.terms(text):
        raise library.NotFound("there is nothing to look for")
    project = naming.project(given.project) if given.project is not None else None
    found, without_page = listing.hits(text, project, given.full)
    if found:
        told = [f"{many(found, 'session')}."]
        if found > without_page:
            told.append("`chronicle open ID` opens one; the page has a search of its own.")
            told += [f"{without_page:,} of them {'has' if without_page == 1 else 'have'} no page:"] if without_page else []
        told += ["`chronicle show ID` prints what Chronicle 0.12 wrote."] if without_page else []
        say("\n" + wrap(" ".join(told)))
        return OK
    if not library.index(db.list_sessions):
        say(_nothing_yet())
        return OK
    say(wrap(f"Nothing found for {text}."))
    if len(given.text) == 1 and '"' in text:
        say(wrap("Without the quotes, the words need not stand together."))
    if not given.full:
        say(wrap("`--full` also looks through what tools printed and what Claude noted for itself."))
    return OK


def print_prompts(given: Namespace) -> int:
    old: list[legacy.Old] = []
    if given.session is not None:
        session = naming.session(given.session)
        if isinstance(session, legacy.Old):
            raise library.LibraryError(f"Chronicle 0.12 recorded this session. `chronicle show {session.id[:8]}` prints all that it wrote, "
                                       "the prompts at the end.")
        sessions = [session]
    else:
        project = None if given.all else naming.project(naming.HERE if given.project is None else given.project)
        sessions, old = library.index(db.list_sessions, project), legacy.sessions(project)
        if not sessions and not old:
            say(_nothing_yet())
            return OK
    count, asked_in, unread = listing.prompts(sessions)
    told = [f"{many(count, 'prompt')} in {many(asked_in, 'session')}." if count else "No prompt was found."]
    if old:
        told.append(f"{many(len(old), 'session')} more {'is' if len(old) == 1 else 'are'} known from Chronicle 0.12 only: "
                    "`chronicle show ID` prints what was asked there.")
    say(("\n" if count else "") + wrap(" ".join(told)))
    return SOME_FAILED if unread else OK


# --- Working ---

def record_and_summarize(given: Namespace) -> int:
    limit = 0 if given.no_summaries else None if given.all else given.limit or process.NEWEST
    code = process.run(process.Wanted(given.project, limit, given.force, given.failed, given.session), given.dry_run)
    return code if code or limit == 0 or given.dry_run else process.try_claude()


def write_story(given: Namespace) -> int:
    project = naming.project(naming.HERE if given.project is None else given.project)
    _say_left_out(project)
    return _written(partial(story.write, project), f"the story of {project}: one call, more for a long history")


def write_insight(given: Namespace) -> int:
    project = naming.project(given.project) if given.project is not None else None
    if not library.index(db.list_sessions):
        say(_nothing_yet())
        return OK
    _say_left_out(project)
    return _written(partial(insight.write, project), "observations on the charts: one call")


def _say_left_out(project: str | None) -> None:
    config = process.with_named(project, settings.load())
    if count := sum(library.is_left_out(one, config) for one in library.index(db.list_sessions, project)):
        say(wrap(f"Without {many(count, 'session')} that the setting skip_projects keeps from Claude."))


def _written(write: Callable[..., story.Written], wanted: str) -> int:
    config = settings.load()
    with claude_cli.stop_on_signals(), Progress() as progress:
        calls = process.Calls(progress, f"Asking Claude ({config['model']}, effort {config['effort']}) for {wanted}.")

        def before_call() -> None:
            calls.begin()
            progress.show("Waiting for Claude")

        progress.show("Reading what is stored")
        done = write(before_call=before_call)
    calls.end()
    if done.outcome is Outcome.CANCELLED and claude_cli.stopping():
        return INTERRUPTED
    if done.message:
        limited = process.after_the_limit() if done.outcome is Outcome.LIMIT else ""
        say(wrap(f"{done.message[:1].upper()}{done.message[1:].rstrip('.')}. {done.hint} {limited}"))
    if done.path is None:
        return OK
    say(f"{'Wrote' if done.outcome is Outcome.OK else 'What there is without that:'} {done.path}")
    if done.path.suffix == ".html" and is_terminal():
        _browse(done.path)
    if done.outcome in (Outcome.LIMIT, Outcome.AUTH, Outcome.CONFIG):
        return NEEDS_USER
    return OK if done.outcome is Outcome.OK else INTERRUPTED if done.outcome is Outcome.CANCELLED else SOME_FAILED


def delete(given: Namespace) -> int:
    if given.prune != given.empty or bool(given.ids) == given.prune:
        warn("name the sessions to delete, or type `chronicle delete --prune --empty` for all in which nothing was asked or done")
        return USAGE
    return removing.delete(given.ids, all_empty=given.prune, sure=given.yes)


# --- Setting up ---

def switch_service(given: Namespace) -> int:
    if given.state == "off":
        say(wrap("The background service is off. `chronicle process --no-summaries` records sessions.") if service.turn_off() else
            "The background service was not on.")
        return OK
    if given.state == "on":
        try:
            service.turn_on()
        except service.ManagerUnavailable as error:
            raise service.ServiceError(f"{error}. `chronicle process --no-summaries` records sessions without the service") from error
    now, found = service.status(), service.problems()
    if found:
        for problem in found:
            say(wrap(problem))
        if any(map(doctor.is_about_the_settings, found)):
            return NEEDS_USER
        settings.load()  # says what the user has to repair, if the daemon has not noticed it yet
        return SOME_FAILED
    if given.state == "on":
        say(wrap(f"The background service is on (process {now.pid}). It records sessions on this computer as they go quiet and starts "
                 "again when you log in."))
    elif now.pid:
        say(wrap(f"The background service is on (process {now.pid})." if now.installed else
                 f"The service is off, but a daemon runs (process {now.pid})."))
        say(f"What it does is in {paths.daemon_log()}")
    else:
        say(wrap("The background service is off. `chronicle service on` turns it on."))
    _say_summaries()
    return OK


def _say_summaries() -> None:
    if not settings.load()["summaries"]:
        say(wrap("Automatic summaries are off. `chronicle config summaries on` turns them on; they use your Claude plan."))
        return
    state = gate.status()
    say(wrap(f"Automatic summaries are on: {state.automatic_today} of at most {many(state.daily_cap, 'Claude call')} made today."))
    for pause in state.pauses:
        say(wrap(f"They {doctor.waiting(pause)}"))
    if lacking := doctor.lacking():
        say(wrap(lacking))


def configure(given: Namespace) -> int:
    if given.key is None:
        config = settings.load()
        for name, setting in settings.SETTINGS.items():
            say(wrap(setting.help, f"{name:16} {_shown(config[name]) or '(none)':10} "))
        say(f"\n`chronicle config KEY VALUE` changes one. They are kept in {paths.config_file()}")
        return OK
    if given.value is None and given.key in settings.SETTINGS:
        say(_shown(settings.load()[given.key]))
        return OK
    try:
        value = settings.parse(given.key, given.value or "")
    except settings.SettingsError as error:
        warn(str(error))
        return USAGE
    settings.save(given.key, value)
    say(f"{given.key} = {_shown(value) or '(none)'}")
    if given.key == "session_titles":
        try:
            install_hooks.sync(here=True)
        except install_hooks.HooksError as error:
            raise install_hooks.HooksError(f"the setting is saved, but Claude Code's own settings could not be changed: {error}") from error
        say(wrap(f"Claude Code sessions that start from now on {'get' if value else 'no longer get'} the titles of earlier ones."))
    if given.key == "skip_projects" and (effect := " ".join(filter(None, doctor.left_out(value)))):
        say(wrap(effect))
    if given.key == "summaries" and value:
        cap = settings.load()["daily_cap"]
        say(wrap(f"The background service summarizes quiet sessions, the newest first, with at most {many(cap, 'Claude call')} a day "
                 "(`chronicle config daily_cap N`)."))
        if not service.status().pid:
            say(wrap("The service is off now: `chronicle service on` turns it on."))
        if lacking := doctor.lacking():
            say(wrap(lacking))
    return OK


def _shown(value: object) -> str:
    return ("on" if value else "off") if isinstance(value, bool) else ", ".join(value) if isinstance(value, list) else str(value)
