"""`chronicle doctor`: looks at everything Chronicle depends on and says what is wrong and what to do.

Nothing is repaired, except that a lost index is filled again from the stored sessions.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import time
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from functools import partial
from pathlib import Path

from . import (
    __version__, claude_cli, db, gate, install_hooks, library, locks, naming, page, paths, pipeline, process, projects, record, service,
    settings, sources,
)
from .bodies import seconds
from .claude_cli import Outcome
from .listing import when
from .terminal import Progress, one_line, say, wrap
from .wording import many

OK, NOTE, PROBLEM = "ok", "note", "problem"

LEAST_CLAUDE = (2, 1, 205)  # the first Claude Code with all options that a call uses
LEAST_SPACE = 1_000_000_000
LOGIN_ENDS_SOON = 7 * 86400
_SHOWN = 10  # sessions with the same kind of problem

_ELSEWHERE = {  # what sends the user's own sessions somewhere else than to their login with Claude
    "a cloud provider": re.compile("CLAUDE_CODE_USE_(BEDROCK|VERTEX|FOUNDRY|MANTLE|ANTHROPIC_AWS)"),
    "a gateway": re.compile("ANTHROPIC_(BASE_URL|AUTH_TOKEN)")}


@dataclass(frozen=True)
class Check:
    name: str
    state: str  # OK, NOTE (worth knowing) or PROBLEM
    text: str


def run(as_json: bool = False, verify: bool = False) -> int:
    """Print what was found. Returns 1 when there is a problem."""
    checks = []
    for part in (_settings, _index, _sessions, _space, _service, _hooks, _claude, _calls, *([_records] if verify else [])):
        try:
            checks += part()
        except settings.SettingsError:
            pass  # the check of the settings says so
        except (OSError, sqlite3.Error, db.NotUsable, library.LibraryError) as error:
            text = db.explain(error) if isinstance(error, sqlite3.Error) else library.said(error)
            if text not in (one.text for one in checks):
                checks.append(Check(part.__name__.strip("_"), PROBLEM, text))
    checks = [Check(one.name, one.state, one_line(one.text)) for one in checks]
    problems = sum(one.state == PROBLEM for one in checks)
    if as_json:
        say(json.dumps({"schema_version": 2, "ok": not problems, "version": __version__, "home": str(paths.home()),
                        "checks": [asdict(one) for one in checks]}, ensure_ascii=False, indent=2))
        return 1 if problems else 0
    say(f"Chronicle {__version__}, data in {paths.home()}\n")
    for one in checks:
        say(wrap(one.text, f"{one.state.upper() if one.state == PROBLEM else one.state:8} {one.name:9} "))
    say("\n" + (f"{many(problems, 'problem')} found." if problems else "No problem found."))
    return 1 if problems else 0


# --- Chronicle's own parts ---

def _settings() -> Iterator[Check]:
    try:
        config = settings.load()
    except settings.SettingsError as error:
        yield Check("settings", PROBLEM, f"{error} Until then nothing is recorded in the background.")
        return
    changed = [name for name, setting in settings.SETTINGS.items() if config[name] != setting.default]
    yield Check("settings", OK, f"{', '.join(changed)} changed, the others as they come" if changed else "all as they come")
    if config["skip_projects"]:
        yield from (Check("settings", state, text) for state, text in zip((OK, NOTE), left_out(config["skip_projects"])) if text)


def left_out(skipped: list[str]) -> tuple[str, str]:
    """What the entries of skip_projects leave out, and which of them nothing. "" where there is nothing to say."""
    known = naming.every_project().values()
    if not known:
        return "", ""
    each = [part for one in known for part in one.left_out(skipped).items()]
    names = [name for name, is_left_out in each if is_left_out]
    others = [entry for entry in skipped if not any(any(one.left_out([entry]).values()) for one in known)]
    passed = [entry for entry in others if _keeps_a_session(entry)]
    idle = [entry for entry in others if entry not in passed]
    more = f" and {len(names) - _SHOWN:,} more" if len(names) > _SHOWN else ""
    kept = [f"Left out by skip_projects: {len(names):,} of {many(len(each), 'project')} ({', '.join(names[:_SHOWN])}{more})."] if names else []
    kept += [f"No project fits {', '.join(passed)}, but sessions that were there for a time are left out."] if passed else []
    return " ".join(kept), f"Nothing is left out for {', '.join(idle)} in skip_projects: no project fits." if idle else ""


def _keeps_a_session(entry: str) -> bool:
    """Whether an entry of skip_projects that fits no project leaves out a session, because it was in such a folder for a time."""
    if any(library.is_left_out(one, {"skip_projects": [entry]}) for one in library.index(db.list_sessions)):
        return True
    known, removed = library.index(db.states), set(library.removed())
    return any(projects.leaves_out([entry], sources.been_in(session)) for session in sources.discover()
               if session.id not in removed and library.is_changed(session, known.get(session.id)))


def is_about_the_settings(problem: str) -> bool:
    """Whether what the service said is only that the settings, which are read here too, cannot be used."""
    try:
        settings.load()
    except settings.SettingsError as error:
        return one_line(str(error)) in problem
    return False


def _index() -> Iterator[Check]:
    with db.connect() as conn:
        lost, broken = db.needs_rebuild(conn), db.problems(conn)
    if broken:
        yield Check("index", PROBLEM, f"{paths.database()} is damaged ({broken[0]}). Delete it: it is built again from the stored sessions.")
        return
    stored = library.index(db.list_sessions)
    summarized = sum(one.summary.state == "ok" for one in stored)
    yield Check("index", NOTE if lost else OK, ("was lost and is built again; " if lost else "")
                + f"{many(len(stored), 'session')} recorded, {summarized:,} with an up-to-date summary")
    with locks.work_lock(wait=False) as free:  # else a session is being captured, and has that note until it is done
        failed = [(session_id, aside.why) for session_id, aside in library.index(db.asides).items()
                  if aside.tries and (free or aside.why != library.UNDERWAY)]
    for session_id, why in failed[:_SHOWN]:
        yield Check("index", PROBLEM, f"session {session_id} is not recorded completely: {why}")
    if len(failed) > _SHOWN:
        yield Check("index", PROBLEM, f"{many(len(failed) - _SHOWN, 'more session')} not recorded completely")


def _sessions() -> Iterator[Check]:
    folder = paths.claude_root() / "projects"
    if not folder.is_dir():
        yield Check("sessions", NOTE, f"{folder} does not exist. Claude Code makes it with its first session.")
    else:
        yield Check("sessions", OK, f"{many(len(process.discover()), 'session')} of Claude Code in {folder}")


def _space() -> Iterator[Check]:
    home = paths.home()
    free = shutil.disk_usage(next(folder for folder in (home, *home.parents) if folder.exists())).free
    yield Check("disk", PROBLEM if free < LEAST_SPACE else OK, f"{free / 1e9:,.1f} GB free where Chronicle keeps its data")


def _service() -> Iterator[Check]:
    found, now = service.problems(), service.status()
    if any(map(is_about_the_settings, found)):
        yield Check("service", NOTE, f"on, process {now.pid}, and waits until the settings are repaired")
        return
    yield from (Check("service", PROBLEM, text) for text in found)
    if not found:
        yield Check("service", OK, f"on, process {now.pid}") if now.installed else Check(
            "service", NOTE, f"off, but a daemon runs (process {now.pid})" if now.pid else
            "off: sessions are recorded only by `chronicle process --no-summaries`. `chronicle service on` turns it on.")
    if text := lacking():
        yield Check("service", PROBLEM, text)


def _hooks() -> Iterator[Check]:
    found = install_hooks.problems()
    yield from (Check("hooks", PROBLEM, text) for text in found)
    if not found:
        yield Check("hooks", OK, "Claude is shown the titles of recent sessions" if settings.load()["session_titles"] else "none needed")


# --- Claude ---

def _claude() -> Iterator[Check]:
    """Only summaries, stories and observations need Claude, so it is a problem only if they are automatic."""
    config = settings.load()
    missing = PROBLEM if config["summaries"] else NOTE
    for place, names in _ELSEWHERE.items():
        if found := sorted(filter(names.fullmatch, claude_cli.users_environment())):
            yield Check("claude", NOTE, f"{found[0]} is set. Summaries cannot use {place}, only a login to Claude. "
                                        "Everything else works without one.")
    claude = claude_cli.find_claude()
    if not claude:
        yield Check("claude", missing, "the `claude` command was not found. Summaries need it, recording does not.")
        return
    answer = claude_cli.about(claude, "--version", api_key_billing=config["api_key_billing"])
    version = re.match(r"(\d+)\.(\d+)\.(\d+)", answer.stdout) if answer else None
    if not version:
        yield Check("claude", missing, f"{claude} does not work: {_reason(answer)}")
        return
    if tuple(map(int, version.groups())) < LEAST_CLAUDE:
        yield Check("claude", missing, f"{claude} is version {version[0]}. Summaries need {'.'.join(map(str, LEAST_CLAUDE))} "
                                       "or newer: run `claude update`.")
        return
    yield Check("claude", OK, f"{claude}, version {version[0]}")
    yield _login(claude, missing, keys=config["api_key_billing"])


def _login(claude: str, missing: str, keys: bool) -> Check:
    answer = claude_cli.about(claude, "auth", "status", api_key_billing=keys)
    state = claude_cli.login_in(answer)
    if state is None:
        return Check("login", missing, f"`claude auth status` gave no answer: {_reason(answer)}")
    if not state.get("loggedIn"):
        return Check("login", missing, f"Claude Code is not signed in, which summaries need. {claude_cli.SIGN_IN}")
    method = state.get("authMethod", "unknown method")
    if not claude_cli.is_usable(state, keys):
        return Check("login", NOTE, f"Claude Code uses {_NO_LOGIN[method]} here, and summaries do not. They need a login, which `claude "
                                    "auth login` makes" + ("." if keys else ", or `chronicle config api_key_billing on`, which bills an API key."))
    ends = seconds(state.get("loginExpiresAt"))
    if ends and ends < time.time() + LOGIN_ENDS_SOON:
        return Check("login", NOTE, f"signed in, but only until {when(ends).strip()}. `claude auth login` renews it.")
    return Check("login", OK, f"signed in ({method})")


def lacking() -> str:
    """What the background service cannot use for automatic summaries although this shell can, "" if there is nothing."""
    config, given = settings.load(), service.given()
    if not (config["summaries"] and given and claude_cli.find_claude()):
        return ""
    shell = {name: value for name, value in os.environ.items() if name not in _SECRETS} | given
    claude = claude_cli.find_claude(shell)
    if claude is None:
        return ("The background service does not find `claude`, because it looks where the PATH led when the service was turned on. "
                "`chronicle service on` tells it the PATH of now.")
    keys = config["api_key_billing"]
    only_here = [name for name in _SECRETS if name in claude_cli.environment(keys) and name not in claude_cli.environment(keys, shell)]
    if not only_here:
        return ""
    login = claude_cli.login_in(claude_cli.about(claude, "auth", "status", api_key_billing=keys, shell=shell))
    if login and claude_cli.is_usable(login, keys):
        return ""
    return (f"The background service is not signed in: it does not get the {only_here[0]} of this shell. Sign in with `claude auth login`, "
            f"or put {only_here[0]} under `env` in {paths.claude_root() / 'settings.json'}.")


_SECRETS = ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY")  # which no service file holds
_NO_LOGIN = {"third_party": "another provider", "api_key": "an API key", "api_key_helper": "the API key of a helper"}


def _reason(answer: subprocess.CompletedProcess | None) -> str:
    if answer is None:
        return "it could not be started or did not answer"
    return (answer.stderr or answer.stdout).strip()[-300:] or f"exit code {answer.returncode}"


def _calls() -> Iterator[Check]:
    config, state = settings.load(), gate.status()
    if config["summaries"]:
        yield Check("calls", OK, f"{state.automatic_today} of at most {many(state.daily_cap, 'automatic Claude call')} made today")
    for pause in state.pauses:
        if config["summaries"] or not pause.automatic_only:
            yield Check("calls", PROBLEM if pause.hint else NOTE,
                        f"{'automatic calls' if pause.automatic_only else 'calls'} to Claude {waiting(pause)}")
        elif pause.hint:  # nothing waits, but whatever asks Claude next may fail for the same reason
            yield Check("calls", PROBLEM, f"Claude could not be used the last time: {pause.message.rstrip('.')}. {pause.hint} "
                                          "`chronicle process` tries again.")


def waiting(pause: gate.Pause) -> str:
    """How long calls wait, why, and what to do."""
    end = "Claude accepts your login again (`chronicle process` tries at once)" if pause.kind == Outcome.AUTH else when(pause.until).strip()
    return f"wait until {end}: {pause.message.rstrip('.')}. {process.NO_END if pause.guessed else pause.hint}"


# --- --verify ---

def _records() -> Iterator[Check]:
    here = {session_id: directory.parent.name for session_id, directory in library.directories().items()}  # the user may have moved it
    known = {f"{here.get(session_id, state.project)}/{session_id}": state.record_sha256
             for session_id, state in library.index(db.states).items()}
    stored = {f"{directory.parent.name}/{directory.name}" for directory in paths.sessions_dir().glob("*/*")
              if paths.is_session_id(directory.name)}
    for name in sorted(copies := stored - {f"{project}/{session_id}" for session_id, project in here.items()}):
        yield Check("records", NOTE, f"{name} is a second folder of a session that is kept in {here[name.partition('/')[2]]}. It is not "
                                     "used. `chronicle delete` would remove both.")
    in_claude_code = {session.id: session for session in sources.discover()}
    damaged = 0
    with Progress() as progress:
        for number, name in enumerate(names := sorted(known.keys() | stored - copies), 1):
            progress.show(f"Checking record {number} of {len(names)}")
            directory = paths.sessions_dir() / name
            harm, whole = record.damage(directory), page.is_whole(directory / paths.DETAIL_NAME)
            problems = [*harm.said, *([] if whole else [f"{paths.DETAIL_NAME} is damaged or missing"])]
            if not problems and not (page.is_made_from(directory / paths.DETAIL_NAME, digest := record.sha256(directory))
                                     and known.get(name) == digest):
                problems = [f"a capture was cut off, so {paths.DETAIL_NAME} or the index lacks what the record has"]
            if problems:
                damaged += 1
                yield Check("records", PROBLEM, f"{name}: {'; '.join(problems[:5])}. "
                            + _what_helps(directory, in_claude_code.get(directory.name), harm, whole))
    yield Check("records", OK, f"{len(names) - damaged:,} of {many(len(names), 'record')} complete and undamaged")


_REPAIR = "`chronicle process --force --no-summaries`"


def _what_helps(directory: Path, session: sources.Session | None, harm: record.Damage, whole: bool) -> str:
    """Whether the damage to a stored session can be repaired, and how. `whole` says that of its page."""
    is_gone = session is None  # its page can still be made from its record
    session = session or sources.Session(directory.name, directory.parent.name, (), paths.claude_root(), paths.task_output_root())
    if harm.said and pipeline.is_left_out(session, settings.load()):
        return "The setting skip_projects leaves this session out, so it is not repaired."
    loss = record.beyond_repair(session, directory, harm, partial(page.sources, directory / paths.DETAIL_NAME)) \
        if harm.said else record.Loss([])
    if loss.names != [] and (folder := sources.out_of_reach()):
        return (f"{folder} cannot be read, so Claude Code's files are out of reach. Once they are back, {_REPAIR} repairs what they hold."
                + (f" Until then {paths.DETAIL_NAME} still shows everything." if whole and harm.record else ""))
    if loss.names is None:
        return f"Nothing says any more what the record held. {_REPAIR} records what Claude Code's files hold and keeps what is left beside it."
    if not (lost := loss.names):
        return f"{_REPAIR} repairs it."
    folder = paths.claude_root() / "projects"
    if harm.record:
        named = lost[0] + (f" and {len(lost) - 1} more" if len(lost) > 1 else "")
        said = f"It cannot be recorded again, because {folder} does not hold all of {named}."
        if whole:
            return f"{said} {paths.DETAIL_NAME} still shows everything."
        if (directory / paths.DETAIL_NAME).exists():
            return said
        if not loss.is_total:
            return f"{said} {_REPAIR} saves what can still be read of it."
        is_listed = is_gone and library.index(db.get_session, session.id)
        return said + (f" If no other folder of Claude Code's does, `chronicle delete {session.id}` removes what is left of it."
                       if is_listed else "")
    return f"No transcript in {folder} holds {', '.join(lost)}" + (
        "." if whole and len(lost) == len(harm.files) else f", so {_REPAIR} repairs only the rest.")
