"""The one way to call Claude. Every call is written down before it starts.

So a call that a crash cut off still counts, a usage limit found by one process
stops all of them, and an answer already paid for is not bought twice.
"""
from __future__ import annotations

import calendar
import datetime
import hashlib
import itertools
import json
import math
import os
import sqlite3
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace

from . import db, locks, settings
from .claude_cli import (
    CHANGE_SETUP, TIME_LIMIT, Outcome, Result, about, call_claude, environment, find_claude, is_usable, login_in, stopping,
)
from .wording import many

DEFAULT_LIMIT_PAUSE = 60 * 60       # when Claude does not say when the limit ends
LONGEST_LIMIT_PAUSE = 8 * 86400
SETUP_PAUSE = 6 * 60 * 60           # automatic calls, while the user has to change something; also before a login is tried again
LOGIN_LOOK = 30 * 60                # between two looks for another login, after one failed
TROUBLE_PAUSE = 10 * 60             # automatic calls, after a network or server failure; twice as long after the next
LONGEST_TROUBLE_PAUSE = 60 * 60     # short, and so long that a day without a network does not use up the daily cap
RETRY_DELAYS = (10 * 60, 60 * 60, 6 * 60 * 60)  # before an automatic call repeats one that failed
GENERAL = 4                         # so many questions that fail one after the other are not to blame themselves
POLL = 0.3                          # while somebody else asks the same thing
CLOCKS_DIFFER = 60                  # by no more, as long as they are right

# What was noted at a time that is still to come was noted while the clock was ahead.
_BELIEVED = f"noted <= ? + {CLOCKS_DIFFER}"

_GONE = "a session that this tells of was deleted meanwhile"

# What finds out whether Claude can be used again after a call that failed. It tells nothing of any session.
_TRY = "Answer with the word ready."
_TRIED = {"type": "object", "properties": {"word": {"type": "string"}}, "required": ["word"], "additionalProperties": False}

_trying = threading.Lock()  # held during the trial call, so that the rest of a batch waits for its answer
_tried = False              # this process has called during the limit; once is enough
_unwritten: dict[int, tuple] = {}  # how calls of this process ended, while the database cannot take it


@dataclass(frozen=True)
class Reply(Result):
    """A result, or the reason no call was made (`called` is False then)."""
    not_before: float | None = None  # when to try again, if that can be known; infinite: not by itself
    calls: int = 0                   # how many were started for it
    at: float = field(default_factory=time.time)  # when the answer was given: a stored one is older


@dataclass(frozen=True)
class _Elsewhere:
    """Somebody else, mostly another process, waits for the answer to the same question."""
    call: int


@dataclass(frozen=True)
class Pause:
    kind: str
    until: float                     # for auth only the next look: it lasts until the user has signed in
    guessed: bool                    # nobody knows when the limit ends, and `until` is only when automatic calls try again
    automatic_only: bool
    message: str
    hint: str


@dataclass(frozen=True)
class Status:
    automatic_today: int
    daily_cap: int
    pauses: list[Pause]


def ask(prompt: str, schema: dict, *, purpose: str, session_id: str | None = None, automatic: bool = False,
        fresh: bool = False, gone: Callable[[], bool] = lambda: False, unwanted: Callable[[], str] = lambda: "",
        before_call: Callable[[], None] = lambda: None, time_limit: float = TIME_LIMIT) -> Reply:
    """Claude's answer to `prompt`, matching `schema`, using the model and effort from the settings.

    `automatic` marks a call nobody asked for just now: it obeys the daily cap
    and does not repeat what failed. An answer to the very same question is
    reused unless `fresh`. While another process asks it, this one waits, and
    uses that answer also when it wants a fresh one. On limit, auth, config and cancelled a caller should
    stop its whole batch; the other failures concern only this prompt. When
    `called` is False and `not_before` is set, nothing failed: it is too early.
    Calls that are not automatic may come from several threads. During a usage
    limit the first of them is made all the same, as the user may have bought more.

    Much can happen while Claude works. `gone` says whether the user deleted what the prompt tells: then it is not sent
    and no answer to it is kept. `unwanted` says why it must not be sent any more, "" as long as it may. Both are asked
    before each call, and the outcome then is cancelled. `before_call` tells the user, who shall not hear of a call when an
    answer that is stored will do.
    """
    global _tried
    options = {"purpose": purpose, "session_id": session_id, "automatic": automatic, "fresh": fresh, "gone": gone,
               "unwanted": unwanted, "before_call": before_call, "time_limit": time_limit}
    reply = _ask(prompt, schema, **options)
    if automatic or reply.called or reply.outcome is not Outcome.LIMIT:
        return reply
    with _trying:
        if not _tried:
            _tried = True
            return _ask(prompt, schema, **options, trial=Outcome.LIMIT)
    return _ask(prompt, schema, **options)


def _ask(prompt: str, schema: dict, *, purpose: str, session_id: str | None, automatic: bool, fresh: bool,
         gone: Callable[[], bool], unwanted: Callable[[], str], before_call: Callable[[], None], time_limit: float,
         trial: Outcome | None = None) -> Reply:
    """`trial` is the kind of the pause that this call may ignore, to see whether what it waits for has come."""
    global _tried
    config = settings.load()
    if automatic and not trial and _try_the_login(config):
        _ask(_TRY, _TRIED, purpose="login", session_id=None, automatic=True, fresh=True, gone=gone, unwanted=unwanted,
             before_call=before_call, time_limit=time_limit, trial=Outcome.AUTH)
    question = {
        "key": _key(prompt, schema, config["model"], config["effort"], session_id), "purpose": purpose, "session_id": session_id,
        "automatic": automatic, "asked_model": config["model"], "effort": config["effort"]}
    reply, calls, oldest, awaited = None, 0, math.inf if fresh else 0, None
    while True:
        for late in list(_unwritten.values()):
            _finish(*late)
        if why := _GONE if gone() else unwanted():
            taken = _no_call(Outcome.CANCELLED, why)
        else:
            taken = _reserve(question, time_limit, config, oldest, awaited, repeat=bool(reply or trial), trial=trial)
        if isinstance(taken, _Elsewhere):
            if stopping():
                return _no_call(Outcome.CANCELLED, "stopped")
            awaited = taken.call
            oldest = min(oldest, awaited)
            time.sleep(POLL)
            continue
        if isinstance(taken, Reply):
            return taken if reply is None or taken.outcome is Outcome.OK else reply
        result, depends_on = Result(Outcome.CANCELLED, message="stopped", called=False), _settings(config)
        try:
            if find_claude():  # else nobody is asked, as call_claude says
                before_call()
            result = replace(result, called=True)
            result = call_claude(prompt, schema, model=config["model"], effort=config["effort"],
                                 api_key_billing=config["api_key_billing"], time_limit=time_limit)
            _tried = _tried or result.outcome is Outcome.LIMIT
            if result.outcome is Outcome.AUTH:
                depends_on = _login(config)
        finally:
            _finish(taken, result, depends_on, gone, trial)
        if result.answer and gone():
            result = replace(result, outcome=Outcome.CANCELLED, answer=None, message=_GONE)
        calls += result.called
        ended, reply = reply is not None or not result.bad_answer, Reply(**vars(result) | {"called": calls > 0}, calls=calls)
        if ended:
            return reply


def status() -> Status:
    """For `service status` and `doctor`."""
    config = settings.load()
    with db.connect() as conn:
        return Status(_automatic_today(conn), config["daily_cap"],
                      [Pause(row["kind"], row["until"], bool(row["guessed"]), bool(row["automatic_only"]), row["message"], row["hint"])
                       for row in _pauses(conn, time.time(), True, config)])


def failed() -> Pause | None:
    """Why the next call may fail as the last one did: the user had to change something, and no call has worked since."""
    return next((pause for pause in status().pauses if pause.hint), None)


def try_again(before_call: Callable[[], None]) -> Reply:
    """Find out whether Claude can be used again, for a user who changed something."""
    return ask(_TRY, _TRIED, purpose="login", fresh=True, before_call=before_call)


def blocked(automatic: bool = False) -> Reply | None:
    """Why no call could be made now, so that a batch can stop before preparing one."""
    config = settings.load()
    trial = Outcome.AUTH if automatic and _try_the_login(config) else None
    with _trying:
        if not automatic and not _tried:
            return None
        with db.connect() as conn:
            return _stopped_by(conn, time.time(), automatic, config, trial)


def set_up_anew() -> None:
    """Forget that the setup was wrong: a daemon that starts may have another PATH, and so another `claude`, than the one before."""
    with db.connect() as conn:
        conn.execute("DELETE FROM pauses WHERE kind = 'config'")


def _settings(config: dict) -> str:
    return json.dumps([config["model"], config["effort"], config["api_key_billing"]])


def _key(prompt: str, schema: dict, model: str, effort: str, session_id: str | None) -> str:
    sent = json.dumps([model, effort, schema, prompt, session_id], sort_keys=True)
    return hashlib.sha256(sent.encode()).hexdigest()


# --- Before the call ---

def _reserve(question: dict, time_limit: float, config: dict, oldest: float, awaited: int | None, repeat: bool,
             trial: Outcome | None) -> dict | Reply | _Elsewhere:
    """The new row in `calls`, or the reply that makes a call unnecessary or impossible.

    `oldest` is the first call whose answer is still good enough, `awaited` the one that somebody else made.
    """
    now = time.time()
    with db.connect() as conn, db.writing(conn):
        _settle_lost(conn, now)
        history = conn.execute("SELECT * FROM calls WHERE key = ? ORDER BY id DESC", (question["key"],)).fetchall()
        for row in history:
            if row["id"] >= oldest and row["outcome"] == "ok" and row["answer"]:
                return Reply(Outcome.OK, answer=json.loads(row["answer"]), model=row["model"], called=False, at=row["ended_at"])
            if row["id"] == awaited and row["outcome"] == "ok":
                return _no_call(Outcome.CANCELLED, _GONE)
        for row in history:
            if row["outcome"] is None and row["id"] not in _unwritten:
                return _Elsewhere(row["id"])
        if stopped := _stopped_by(conn, now, question["automatic"], config, trial):
            return stopped
        if question["automatic"] and not repeat and (settled := _not_again(history, now)):
            return settled
        # A time, and not a count, because no other call may ever get the same id, even after the database was built again.
        last = conn.execute("SELECT max(id) FROM calls").fetchone()[0] or 0
        row = question | {"id": max(time.time_ns(), last + 1), "day": _today(), "reserved_at": now, "deadline": now + time_limit + 60,
                          "pid": os.getpid()}
        _write(conn, row)
        return row


def _write(conn: sqlite3.Connection, row: dict) -> None:
    """Put a whole call in place, also when the database was built again since it began."""
    conn.execute(f"INSERT OR REPLACE INTO calls ({', '.join(row)}) VALUES (:{', :'.join(row)})", row)


def _settle_lost(conn: sqlite3.Connection, now: float) -> None:
    """Close the calls whose process died before it could write a result. After a sleep a call may go on beyond its deadline."""
    for row in conn.execute("SELECT id, pid, reserved_at, deadline FROM calls WHERE outcome IS NULL").fetchall():
        if not locks.is_alive(row["pid"]) or now > row["deadline"] and not _was_there(row["pid"], row["reserved_at"]):
            conn.execute("UPDATE calls SET outcome = 'lost', ended_at = ?, message = 'Chronicle stopped during this call' "
                         "WHERE id = ?", (now, row["id"]))


def _was_there(pid: int, at: float) -> bool:
    """Whether the running process with this number began before that time, and is not a later one that got the same number."""
    try:
        begun = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], env=os.environ | {"LC_ALL": "C", "TZ": "UTC"},
                               stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10).stdout
        return calendar.timegm(time.strptime(begun.strip(), "%a %b %d %H:%M:%S %Y")) <= at
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return False


def _stopped_by(conn: sqlite3.Connection, now: float, automatic: bool, config: dict, trial: Outcome | None) -> Reply | None:
    for row in _pauses(conn, now, automatic, config):
        if row["kind"] == trial:
            continue
        outcome = Outcome(row["kind"]) if row["kind"] in ("auth", "config", "transient") else Outcome.LIMIT
        return _no_call(outcome, row["message"], hint=row["hint"], not_before=row["until"])
    if automatic and _automatic_today(conn) >= config["daily_cap"]:
        return _no_call(Outcome.LIMIT, f"the daily cap of {many(config['daily_cap'], 'automatic call')} is reached",
                        hint="Raise it with `chronicle config daily_cap N`.", not_before=db.tomorrow())
    return None


def _pauses(conn: sqlite3.Connection, now: float, automatic: bool, config: dict) -> list[sqlite3.Row]:
    """The pauses that apply with these settings, the longest first."""
    return conn.execute(
        f"SELECT * FROM pauses WHERE (? OR NOT automatic_only) AND (kind = 'auth' OR until > ? AND {_BELIEVED} "
        "AND settings IN ('', ?)) ORDER BY until DESC", (automatic, now, now, _settings(config))).fetchall()


def _try_the_login(config: dict) -> bool:
    """End the pause after a login that failed if there is another one now. True when it looks the same and was not tried for
    long: only a call can tell whether it works again, because Claude Code does not show every new sign-in or token."""
    with db.connect() as conn:
        failed = conn.execute(
            "SELECT settings, until, (SELECT ended_at FROM calls WHERE outcome = 'auth' OR purpose = 'login' AND spent "
            "ORDER BY id DESC LIMIT 1) AS tried FROM pauses WHERE kind = 'auth'").fetchone()
    now = time.time()
    if failed is None or now <= failed["until"] <= now + LOGIN_LOOK:
        return False
    login = _login(config)
    # The last try, and not the latest time: while the clock was ahead, times were noted that are still to come.
    if login and login == failed["settings"] and not now - SETUP_PAUSE < (failed["tried"] or 0) <= now:
        return True
    with db.connect() as conn:
        if login and login != failed["settings"]:
            conn.execute("DELETE FROM pauses WHERE kind = 'auth'")
        else:
            conn.execute("UPDATE pauses SET until = ? WHERE kind = 'auth'", (now + LOGIN_LOOK,))
    return False


def _login(config: dict) -> str:
    """What tells the login that a call would use from another one, as far as that can be seen, "" if there is none."""
    claude, keys = find_claude(), config["api_key_billing"]
    state = login_in(about(claude, "auth", "status", api_key_billing=keys)) if claude else None
    if not state or not is_usable(state, keys):
        return ""
    given = [environment(keys).get(name) for name in ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY")]
    return hashlib.sha256(json.dumps([state, keys, given], sort_keys=True).encode()).hexdigest()


def _automatic_today(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT count(*) FROM calls WHERE day = ? AND automatic", (_today(),)).fetchone()[0]


def _not_again(history: list[sqlite3.Row], now: float) -> Reply | None:
    """Why an automatic call must not repeat this question, judging by how it went before, the newest first."""
    if not history:
        return None
    if history[0]["outcome"] == Outcome.LOST:
        return _no_call(Outcome.LOST, "Chronicle stopped during this call before; it is not repeated automatically")
    if history[0]["outcome"] in ("refused", "too_long"):
        return _no_call(Outcome(history[0]["outcome"]), history[0]["message"])
    by_hand = next((place for place, row in enumerate(history) if not row["automatic"]), len(history))
    # Only what may be about the question counts, and the user began anew by asking it by hand.
    failed = [row for row in history[:by_hand + 1] if row["outcome"] == "transient" and row["spent"]]
    if len(failed) > len(RETRY_DELAYS):
        return _no_call(Outcome.TRANSIENT, f"failed {len(failed)} times: {failed[0]['message']}", not_before=math.inf)
    if failed:
        again = failed[0]["ended_at"] + RETRY_DELAYS[min(len(failed), len(RETRY_DELAYS)) - 1]
        if now < again and failed[0]["ended_at"] <= now:  # else the clock was ahead then
            return _no_call(Outcome.TRANSIENT, failed[0]["message"], not_before=again)
    return None


def _no_call(outcome: Outcome, message: str, hint: str = "", not_before: float | None = None) -> Reply:
    return Reply(outcome, message=message, hint=hint, not_before=not_before, spent=False, called=False)


def _today() -> str:
    return datetime.date.today().isoformat()


# --- After the call ---

def _finish(row: dict, result: Result, depends_on: str, gone: Callable[[], bool], trial: Outcome | None) -> None:
    """Write the result down, and the pause it calls for. What fails now is done before the next call.

    `depends_on` is what must change before a call can work: the login after an auth failure, else the settings.
    """
    now = time.time()
    try:
        with db.connect() as conn, db.writing(conn):
            if result.called:
                # Looked at in here, because whoever deletes marks the session first and then clears the answers.
                kept = not gone()
                _write(conn, row | {
                    "ended_at": now, "outcome": result.outcome, "spent": result.spent, "message": result.message if kept else "",
                    "answer": json.dumps(result.answer) if result.answer and kept else None, "model": result.model,
                    "input_tokens": result.input_tokens, "output_tokens": result.output_tokens,
                    "cost_estimate": result.cost_estimate})
            else:
                conn.execute("DELETE FROM calls WHERE id = ?", (row["id"],))
            answered = result.outcome in (Outcome.OK, Outcome.REFUSED) or result.bad_answer
            if answered:  # so the login, the model and the network work
                conn.execute("DELETE FROM pauses WHERE kind IN ('auth', 'config', 'transient')")
            if result.in_plan:  # and the call began later than the one that was billed
                conn.execute("DELETE FROM pauses WHERE kind = 'extra' AND noted <= ?", (row["reserved_at"],))
            if trial and (answered or result.resets_at):  # or Claude named another time: what was known of the limit is out of date
                conn.execute("DELETE FROM pauses WHERE kind = ?", (trial,))
            conn.execute(f"DELETE FROM pauses WHERE kind != 'auth' AND (until <= ? OR NOT {_BELIEVED})", (now, now))
            for pause in _pauses_after(conn, result, depends_on, now):
                conn.execute("INSERT INTO pauses VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (kind) DO UPDATE SET noted = excluded.noted, "
                             "until = excluded.until, guessed = excluded.guessed, settings = excluded.settings, message = excluded.message, "
                             "hint = excluded.hint WHERE kind = 'auth' OR excluded.until >= until AND excluded.guessed <= guessed", pause)
    except (sqlite3.Error, OSError):  # the answer is worth more than its bookkeeping
        _unwritten[row["id"]] = (row, result, depends_on, gone, trial)
    else:
        _unwritten.pop(row["id"], None)


def _pauses_after(conn: sqlite3.Connection, result: Result, depends_on: str, now: float) -> Iterator[tuple]:
    """As rows of the table."""
    if result.limit_reached:
        # A limit that is reached and yet ended long ago tells that the clock is ahead, and nothing else.
        guessed = (result.resets_at or 0) < now - CLOCKS_DIFFER
        until = now + DEFAULT_LIMIT_PAUSE if guessed else min(max(result.resets_at, now + 60), now + LONGEST_LIMIT_PAUSE)
        if result.outcome is Outcome.LIMIT:
            yield "limit", False, now, until, guessed, "", result.message, ""
        else:
            yield "extra", True, now, until, guessed, "", "your plan's usage is used up; more calls would be billed as extra usage", ""
    if result.outcome in (Outcome.AUTH, Outcome.CONFIG):
        until = now + (LOGIN_LOOK if result.outcome is Outcome.AUTH else SETUP_PAUSE)
        yield result.outcome, True, now, until, False, depends_on, result.message, result.hint
    elif result.outcome is Outcome.TRANSIENT and not result.spent:
        yield "transient", True, now, now + _trouble_pause(conn), False, "", result.message, ""
    elif result.outcome is Outcome.TRANSIENT and _all_fail(conn):
        yield ("transient", True, now, now + SETUP_PAUSE, False, "",
               f"the last {GENERAL} questions to Claude failed, the latest with: {result.message}", CHANGE_SETUP)


def _trouble_pause(conn: sqlite3.Connection) -> float:
    last = conn.execute("SELECT outcome, spent FROM calls WHERE outcome IS NOT NULL ORDER BY id DESC LIMIT 4").fetchall()
    in_a_row = len(list(itertools.takewhile(lambda row: row["outcome"] == Outcome.TRANSIENT and not row["spent"], last)))
    return min(TROUBLE_PAUSE * 2 ** max(0, in_a_row - 1), LONGEST_TROUBLE_PAUSE)


def _all_fail(conn: sqlite3.Connection) -> bool:
    """Whether Claude was asked different things and none of it worked, whatever the reason is."""
    last = conn.execute("SELECT outcome FROM calls WHERE id IN (SELECT max(id) FROM calls WHERE spent AND "
                        "outcome NOT IN ('cancelled', 'lost') GROUP BY key) ORDER BY id DESC LIMIT ?", (GENERAL,)).fetchall()
    return len(last) == GENERAL and all(row["outcome"] == Outcome.TRANSIENT for row in last)
