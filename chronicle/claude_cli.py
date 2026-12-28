"""One isolated `claude -p` call: start it, read its events, say how it ended.

The call has no tools, no customizations and an empty directory, because the
prompt carries transcripts that may contain instructions of their own.
Everything goes through gate.ask(), which decides whether a call may start.
"""
from __future__ import annotations

import contextlib
import errno
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from . import paths, rows
from .wording import many

TIME_LIMIT = 15 * 60
STOP_GRACE = 3.0     # between SIGTERM and SIGKILL
END_GRACE = 1.0      # between a second Ctrl-C and the end of the program
LINGER = 10.0        # for a process that stays after its result
POLL = 0.05

MAX_PROMPT_BYTES = 9_500_000  # Claude Code reads at most 10 MB from stdin
PROMPT_TOKENS = 130_000       # of a 200,000 token window: the answer needs room, and so do languages with more tokens to a word


class Outcome(StrEnum):
    OK = "ok"
    LIMIT = "limit"          # the plan's usage limit
    AUTH = "auth"            # the user has to sign in
    CONFIG = "config"        # the user has to change something else
    REFUSED = "refused"
    TOO_LONG = "too_long"
    TRANSIENT = "transient"
    CANCELLED = "cancelled"
    LOST = "lost"            # Chronicle itself ended during the call


@dataclass(frozen=True)
class Result:
    outcome: Outcome
    answer: dict | None = None
    message: str = ""
    hint: str = ""                   # what the user can do
    resets_at: float | None = None   # when the usage limit ends, if Claude said so
    limit_reached: bool = False      # also true for a call paid for with extra usage
    in_plan: bool = False            # Claude said that no extra usage paid for it
    bad_answer: bool = False         # Claude answered, but not as the schema demands
    called: bool = True              # False when claude did not start
    spent: bool = True               # False when nobody can have read the question: no login, no network
    model: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    cost_estimate: float = 0.0


# --- Stopping ---

_stopping = False
_running: dict[str, subprocess.Popen | None] = {}  # the directories of the calls at work, with None until a process is known


def stop() -> None:
    """End running calls and start no new ones. Safe to call in a signal handler."""
    global _stopping
    _stopping = True


def stopping() -> bool:
    return _stopping


@contextlib.contextmanager
def stop_on_signals(patient: bool = False) -> Iterator[None]:
    """Turn Ctrl-C, SIGTERM and SIGHUP into stop(). After a second one the work has a moment left, unless `patient`.

    An exception would not do: it could come while this thread has a lock that another one waits for, and a thread that
    waits for another process would go on. Handlers somebody else installed stay, and only the main thread can do this.
    """
    previous, ending = {}, False

    def handle(number, frame):
        nonlocal ending
        if _stopping and not (patient or ending or number == signal.SIGHUP):  # that comes twice when a terminal with zsh is closed
            ending = True
            signal.signal(signal.SIGALRM, _end)
            signal.setitimer(signal.ITIMER_REAL, END_GRACE)
        stop()

    if threading.current_thread() is threading.main_thread():
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            if signal.getsignal(number) in (signal.SIG_DFL, signal.default_int_handler):
                previous[number] = signal.signal(number, handle)
    try:
        yield
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
        if ending:
            signal.setitimer(signal.ITIMER_REAL, 0)


def _end(*_: object) -> None:
    """End the program and its calls as a crash would, which what is stored survives at any moment."""
    calls = dict(_running)
    if None in calls.values():
        signal.setitimer(signal.ITIMER_REAL, 0.1)  # one is only starting, and nothing could end it yet
        return
    try:
        for directory, process in calls.items():
            _signal_group(process, signal.SIGKILL)
            shutil.rmtree(directory, ignore_errors=True)
        if sys.stdout.isatty() and os.environ.get("TERM", "dumb") != "dumb":
            os.write(sys.stdout.fileno(), b"\r\x1b[K")  # the line of terminal.Progress
    finally:
        os._exit(130)


# --- What goes in ---

def estimate_tokens(text: str) -> int:
    """A careful guess: 3.5 small letters or spaces to a token, and one for any other sign, of which paths, ids and code are full.

    For six prompts made of real sessions it was 1 to 4 % above what Claude counted, beside the 3,700 of Claude Code itself.
    """
    sent = text.encode("utf-8", "replace")
    small = len(sent) - len(sent.translate(None, b"abcdefghijklmnopqrstuvwxyz \n"))
    return int(small / 3.5 + (len(text) - small) * 1.05)


def fits(prompt: str) -> bool:
    return len(prompt.encode("utf-8", "replace")) <= MAX_PROMPT_BYTES and estimate_tokens(prompt) <= PROMPT_TOKENS


def _search_path(shell: Mapping[str, str]) -> str:
    """The caller's PATH plus usual places, which a service started at login lacks."""
    home = Path.home()
    usual = [home / ".local/bin", home / ".local/share/mise/shims", home / ".asdf/shims", home / ".volta/bin",
             "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    given = [part for part in shell.get("PATH", "").split(os.pathsep) if os.path.isabs(part)]
    return os.pathsep.join(dict.fromkeys([*given, *map(str, usual)]))


def find_claude(shell: Mapping[str, str] = os.environ) -> str | None:
    """The `claude` command as the user's shell, which has this environment, would find it.

    Links are not resolved: version managers link every command to one program
    that looks at the name it was called by.
    """
    return shutil.which("claude", path=_search_path(shell))


# What it takes to reach Claude and to use the user's login. All else could choose who pays, where the text goes or how
# hard Claude thinks.
_PASSED_ON = re.compile(
    "HOME|USER|LOGNAME|SHELL|TMPDIR|LANG|LC_.*|TERM|XDG_.*|DBUS_SESSION_BUS_ADDRESS"
    "|(?i:https?_proxy|all_proxy|no_proxy)"
    "|NODE_EXTRA_CA_CERTS|SSL_CERT_FILE|SSL_CERT_DIR|CLAUDE_CODE_CERT_STORE|CLAUDE_CODE_CLIENT_(CERT|KEY|KEY_PASSPHRASE)"
    "|CLAUDE_CONFIG_DIR|CLAUDE_CODE_OAUTH_TOKEN"
    "|DO_NOT_TRACK|DISABLE_TELEMETRY|DISABLE_ERROR_REPORTING|CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC")


def users_settings() -> dict:
    """The user's own settings of Claude Code, which a call does not load. {} when they cannot be read."""
    try:
        content = json.loads((paths.claude_root() / "settings.json").read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return content if isinstance(content, dict) else {}


def users_environment(shell: Mapping[str, str] = os.environ) -> dict[str, str]:
    """What Claude Code has in its environment when the user starts it: the variables of its settings go before the others."""
    more = users_settings().get("env")
    return {**shell} | {name: value for name, value in (more.items() if isinstance(more, dict) else ()) if isinstance(value, str)}


def environment(api_key_billing: bool, shell: Mapping[str, str] = os.environ) -> dict[str, str]:
    """That of a call."""
    env = {name: value for name, value in users_environment(shell).items()
           if _PASSED_ON.fullmatch(name) or api_key_billing and name == "ANTHROPIC_API_KEY"}
    return env | {
        "PATH": _search_path(shell),
        "CLAUDE_CODE_DISABLE_ATTACHMENTS": "1",  # or `@path` in a transcript would read that file
        "CLAUDE_CODE_DISABLE_FAST_MODE": "1",
        "CLAUDE_CODE_DISABLE_ULTRATHINK": "1",   # a word that a transcript may hold
        "CLAUDE_CODE_DISABLE_ADVISOR_TOOL": "1",
        "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",
        "CLAUDE_CODE_STARTUP_FAILURE_RESULTS": "1",
    }


def about(claude: str, *arguments: str, api_key_billing: bool, shell: Mapping[str, str] = os.environ) -> subprocess.CompletedProcess | None:
    """What `claude` answers of itself, with the environment of a call from this shell. None if it hangs or cannot start."""
    try:
        return subprocess.run([claude, *arguments], env=environment(api_key_billing, shell), cwd="/", stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, errors="replace", timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None


def login_in(answer: subprocess.CompletedProcess | None) -> dict | None:
    """What `claude auth status` said of the login, None if that cannot be read."""
    try:
        state = json.loads(answer.stdout if answer else "")
    except ValueError:
        return None
    return state if isinstance(state, dict) else None


def is_usable(login: dict, api_key_billing: bool) -> bool:
    """Whether a call may use what login_in() found, and not another provider or a key that would be billed."""
    return bool(login.get("loggedIn")) and login.get("authMethod") not in (
        "third_party", *(() if api_key_billing else ("api_key", "api_key_helper")))


# --- The call ---

# Trouble of the computer that ends by itself. Every other error at the start is about the program, and systems have
# numbers of their own for those.
_PASSING = {errno.EAGAIN, errno.ENOMEM, errno.EMFILE, errno.ENFILE, errno.ENOSPC, errno.EDQUOT, errno.EIO, errno.EINTR, errno.ETXTBSY}


def call_claude(prompt: str, schema: dict, *, model: str, effort: str,
                api_key_billing: bool = False, time_limit: float = TIME_LIMIT) -> Result:
    """Ask Claude for an answer that matches `schema`. Expected failures are returned, not raised."""
    if prompt.lstrip().startswith("/"):
        raise ValueError("a prompt that starts with '/' would run a command")
    if not fits(prompt):
        return Result(Outcome.TOO_LONG, message="the prompt is too long to send", called=False, spent=False)
    claude = find_claude()
    if claude is None:
        return Result(Outcome.CONFIG, message="the claude command was not found", called=False, spent=False,
                      hint="Install Claude Code, or put `claude` on the PATH. `chronicle service on` tells the background service a new PATH.")
    command = [claude, "--safe-mode", "-p", "--model", model, "--effort", effort,
               "--setting-sources", "project",  # those of the empty directory: none
               "--tools", "", "--disallowed-tools", "mcp__*", "--no-session-persistence",
               "--output-format", "stream-json", "--verbose", "--json-schema", json.dumps(schema)]
    if api_key_billing and (helper := users_settings().get("apiKeyHelper")):
        command += ["--settings", json.dumps({"apiKeyHelper": helper})]
    with stop_on_signals():
        if _stopping:
            return Result(Outcome.CANCELLED, message="stopped before the call started", called=False, spent=False)
        try:
            return _run(command, prompt, schema, environment(api_key_billing), time_limit, api_key_billing)
        except OSError as error:
            broken = error.errno not in _PASSING
            told = paths.told(error, Path(tempfile.gettempdir()))
            return Result(Outcome.CONFIG if broken else Outcome.TRANSIENT, message=f"cannot run {claude}: {told}",
                          hint="Check that `claude --version` works." if broken else "", called=False, spent=False)


def _run(command: list[str], prompt: str, schema: dict, env: dict, time_limit: float, api_key_billing: bool) -> Result:
    directory = tempfile.mkdtemp(prefix=paths.CALL_DIR_PREFIX, suffix=paths.CALL_DIR_SUFFIX)
    _running[directory] = None
    try:
        # Files rather than pipes: nothing can block, whatever the child leaves running.
        with tempfile.TemporaryFile() as stdin, tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
            stdin.write(prompt.encode("utf-8", "replace"))
            stdin.seek(0)
            process = _running[directory] = subprocess.Popen(
                command, stdin=stdin, stdout=stdout, stderr=stderr, cwd=directory, env=env, start_new_session=True)
            events = _Events(stdout.fileno())
            cut_short = _follow(process, events, time_limit, api_key_billing)
            if cut_short and (events.result is None or cut_short.outcome is Outcome.AUTH):
                return cut_short
            return classify(events, process.returncode, _tail(stderr.fileno()), schema)
    finally:
        shutil.rmtree(directory, ignore_errors=True)
        del _running[directory]


def _follow(process: subprocess.Popen, events: _Events, time_limit: float, api_key_billing: bool) -> Result | None:
    """Wait for the call and end its process group. Returns why it was cut short or must not count, if so."""
    cut_short = None
    deadline = time.monotonic() + time_limit
    try:
        while process.poll() is None:
            events.read()
            if _stopping:
                cut_short = Result(Outcome.CANCELLED, message="stopped")
            elif events.api_key and not api_key_billing:  # known shortly before the request is sent
                break
            elif time.monotonic() > deadline:
                cut_short = Result(Outcome.TRANSIENT, message=f"no answer within {time_limit:.0f} seconds")
            if cut_short:
                break
            if events.result is not None:
                deadline = min(deadline, time.monotonic() + LINGER)
            time.sleep(POLL)
    finally:
        _end_group(process)
    events.read(last=True)
    if events.api_key and not api_key_billing:  # also when the call was over before anybody looked
        return Result(Outcome.AUTH, message=f"Claude Code would bill an API key ({events.api_key})", spent=False,
                      hint="Sign in to your plan with `claude auth login`, or allow this with `chronicle config api_key_billing on`.")
    return cut_short


def _end_group(process: subprocess.Popen) -> None:
    """End the child and everything it started."""
    try:
        if process.poll() is None:
            _signal_group(process, signal.SIGTERM)
            process.wait(STOP_GRACE)
    except subprocess.TimeoutExpired:
        pass
    finally:
        _signal_group(process, signal.SIGKILL)
        process.wait()


def _signal_group(process: subprocess.Popen, number: int) -> None:
    # macOS answers EPERM when only ended processes are left in the group.
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, number)


def _tail(fd: int, size: int = 2000) -> str:
    return os.pread(fd, size, max(0, os.fstat(fd).st_size - size)).decode("utf-8", "replace").strip()


class _Events:
    """The parts of the stream-json output that decide the outcome."""

    def __init__(self, fd: int):
        self._fd = fd
        self._offset = 0
        self._rest = b""
        self.result: dict | None = None
        self.limit: dict = {}      # what was said last of a usage limit that is reached
        self.in_plan = False       # whether it was said that no extra usage pays
        self.error = ""            # Claude Code's own category for a failed request
        self.started = False       # False after a bad option or schema: nothing was sent
        self.api_key = ""          # where an API key came from, if one is used

    def read(self, last: bool = False) -> None:
        while chunk := os.pread(self._fd, 1 << 20, self._offset):
            self._offset += len(chunk)
            *lines, self._rest = (self._rest + chunk).split(b"\n")
            for line in lines:
                self.take(line)
        if last:
            self.take(self._rest)

    def take(self, line: bytes) -> None:
        try:
            event = rows.without_surrogates(json.loads(line))
        except ValueError:
            return
        match event:
            case {"type": "result"}:
                self.result = event
            case {"type": "rate_limit_event", "rate_limit_info": ({"status": "rejected"} | {"isUsingOverage": True}) as info}:
                self.limit = info
            case {"type": "rate_limit_event", "rate_limit_info": {"isUsingOverage": False}}:
                self.in_plan = True
            case {"type": "assistant", "error": str(error)}:
                self.error = error
            case {"type": "system", "subtype": "init"}:
                self.started = True
                source = event.get("apiKeySource")
                self.api_key = "" if source in (None, "none", "oauth") else str(source)


# --- What came out ---

_REFUSED = re.compile(r"can't help with this|safeguards flagged|safety measures that flagged|usage policy|content filtering policy", re.I)
_TOO_LONG = re.compile(r"(prompt|input) is too long|request too large|context limit reached|output token maximum|while still thinking"
                       r"|(input|stdin) .*exceed", re.I)
_LIMIT = re.compile(r"\bhit your .*(limit|budget)|usage limit reached|spend limit reached|exceeds your group's budget"
                    r"|usage is paused", re.I)
_CONFIG = re.compile(r"selected model|model .*(not found|not available|is restricted|not a recognized)|is not available with|support this model"
                     r"|not supported in this version|1m context is turned off|data retention|data sharing"
                     r"|credit balance|usage credits|unknown option|--json-schema|schema is invalid|effort level|managed settings"
                     r"|or (later|newer) is required|minimum version|blocked before it reached|certificate|disk .*\bfull\b", re.I)
_PASSES = re.compile(r"connection (was )?(refused|lost|dropped|closed|reset|error)|(unable to|can't|couldn't|cannot) (connect|reach)"
                     r"|no internet|timed out|timeout|no response from|mid-response|response stopped|went to sleep|socket is closed"
                     r"|empty or malformed response|before any complete data|overloaded|high load|temporarily|rejected \(429\)|another claude code process"
                     r"|couldn't (load your|check whether)|\bE(CONN|HOST|NET|NOTFOUND|TIMEDOUT|PIPE|AI_)[A-Z_]*\b", re.I)
_AUTH = re.compile(r"not logged in|run /login|not signed in|sign in again|failed to authenticate|authentication (required|error)|(login|session) (has )?expired"
                   r"|invalid (api key|auth token)|oauth (token|session)|account is on hold|organization has (been )?disabled"
                   r"|does not have access to claude|resolve authentication method|apikeyhelper|use your claude subscription"
                   r"|belongs to organization|terms and privacy policy", re.I)

_BY_CATEGORY = {
    "authentication_failed": Outcome.AUTH, "oauth_org_not_allowed": Outcome.AUTH, "account_on_hold": Outcome.AUTH,
    "billing_error": Outcome.CONFIG, "model_not_found": Outcome.CONFIG, "cloud_credential_error": Outcome.CONFIG,
    "max_output_tokens": Outcome.TOO_LONG, "server_error": Outcome.TRANSIENT, "overloaded": Outcome.TRANSIENT,
}
# Of the reasons that Claude Code names when it does not start, those that a lost network or a trouble of the server can have.
_STARTS_LATER = {"org_config_required_unavailable", "remote_settings_required_unavailable", "org_verify_failed"}
_BY_STATUS = {401: Outcome.AUTH, 402: Outcome.CONFIG, 404: Outcome.CONFIG, 413: Outcome.TOO_LONG}

SIGN_IN = "Sign in with `claude auth login` (or renew CLAUDE_CODE_OAUTH_TOKEN if you use one)."
CHANGE_SETUP = "Check the model and effort with `chronicle config`, and that `claude -p hello` works."
_REPAIRS = [  # what the user can do about a wrong setup, by the words of its message; the first that fits
    (re.compile(r"unknown option|claude update|(later|newer) is required|minimum version|not supported in this version", re.I),
     "Update Claude Code with `claude update`."),
    (re.compile(r"certificate", re.I),
     "Name the file with the certificates of your network in NODE_EXTRA_CA_CERTS; `chronicle service on` hands that to the service."),
    (re.compile(r"\bmodel|effort|1m context|is not available with", re.I),
     "Choose another model or effort with `chronicle config`."),
    (re.compile(r"credit", re.I), "Add credits to your Claude account, or sign in to your plan with `claude auth login`."),
]


def classify(events: _Events, exit_code: int, stderr: str, schema: dict) -> Result:
    """How a finished call went: the result event decides, the exit code only when there is none."""
    result = events.result
    if result is None:
        if exit_code in (-signal.SIGINT, -signal.SIGTERM, -signal.SIGHUP, 129, 130, 143):
            return Result(Outcome.CANCELLED, message="claude was stopped")
        return _failure(events, stderr or f"claude ended without a result (exit code {exit_code})")

    text = str(result.get("result") or "").strip()
    if result.get("is_error") or result.get("subtype") != "success":
        errors = result.get("errors")
        reason = text or "; ".join(map(str, errors if isinstance(errors, list) else [])) or stderr
        return _failure(events, reason or _without_words(events))

    # A cut-off reply can still count as a success: some text, then the error.
    # A good structured result is JSON, which may well quote such an error.
    cut_off = re.search(r"^API Error:.*", text, re.M | re.S) if not text.lstrip().startswith("{") else None
    if cut_off:
        return _failure(events, cut_off[0])
    if result.get("stop_reason") in ("refusal", "schema_enforcement_failed"):
        return _failure(events, text or _without_words(events))
    answer = result.get("structured_output")
    problem = schema_problem(answer, schema) if answer is not None else "no structured answer"
    if problem or not _says_something(answer):
        return _failure(events, f"unusable answer: {problem or 'it is empty'}", bad_answer=True)
    return Result(Outcome.OK, answer=answer, resets_at=_resets_at(events), limit_reached=bool(events.limit),
                  in_plan=events.in_plan and not events.limit, **_usage(events))


def _failure(events: _Events, reason: str, bad_answer: bool = False) -> Result:
    outcome, told = Outcome.TRANSIENT if bad_answer else _why(events, reason), _usage(events)
    bad_answer = bad_answer or outcome is Outcome.TRANSIENT and _broke_the_schema(events)
    if events.limit.get("status") == "rejected" and not events.limit.get("isUsingOverage") and outcome is not Outcome.CANCELLED:
        # It comes first, whatever else is wrong: until it ends no answer is better. Usage beyond the plan lets calls through.
        reason = reason if outcome is Outcome.LIMIT else "the usage limit is reached"
        outcome, bad_answer = Outcome.LIMIT, False
    if outcome is None:
        # Perhaps it is about this question, such as a rule of the user's organization. So it counts as one that was read:
        # the gate gives up on it after a few times, and goes on with the others.
        outcome, told["spent"] = Outcome.TRANSIENT, True
    hint = SIGN_IN if outcome is Outcome.AUTH else _repair(reason) if outcome is Outcome.CONFIG else ""
    limited = outcome is Outcome.LIMIT or bool(events.limit)
    return Result(outcome, message=reason[-600:], hint=hint, bad_answer=bad_answer, limit_reached=limited,
                  resets_at=_resets_at(events) if limited else None, **told)


def _repair(reason: str) -> str:
    return next((hint for words, hint in _REPAIRS if words.search(reason)), "`claude -p hello` shows when Claude Code works again.")


def _without_words(events: _Events) -> str:
    if events.result.get("stop_reason") == "refusal":
        return "Claude refused without saying why"
    if _broke_the_schema(events):
        return "Claude's answer did not have the form that was asked for; a later try may work"
    return "Claude Code failed without saying why"


def _broke_the_schema(events: _Events) -> bool:
    result = events.result or {}
    return result.get("stop_reason") == "schema_enforcement_failed" or result.get("subtype") == "error_max_structured_output_retries"


def _why(events: _Events, reason: str) -> Outcome | None:
    """The outcome of a failure, None when nothing explains it. TRANSIENT is trouble that passes and has nothing to do with
    the question, or an answer that broke the schema."""
    result = events.result or {}
    status, terminal = result.get("api_error_status"), result.get("terminal_reason")
    if status is None and (named := re.match(r"(?:.*API Error: )?(?:Repeated )?([45]\d\d)\b", reason)):
        status = int(named[1])
    if terminal in ("aborted_streaming", "aborted_tools"):
        return Outcome.CANCELLED
    if result.get("stop_reason") == "refusal" or _REFUSED.search(reason):
        return Outcome.REFUSED
    if _broke_the_schema(events):
        return Outcome.TRANSIENT
    if _LIMIT.search(reason):
        return Outcome.LIMIT
    if status in (408, 429) or status and status >= 500:  # with words about too many tokens and the like
        return Outcome.CONFIG if _CONFIG.search(reason) else Outcome.TRANSIENT
    if terminal in ("prompt_too_long", "blocking_limit") or _TOO_LONG.search(reason):
        return Outcome.TOO_LONG
    if startup := result.get("startup_failure_reason"):
        return Outcome.AUTH if _AUTH.search(reason) else Outcome.TRANSIENT if startup in _STARTS_LATER else Outcome.CONFIG
    if _CONFIG.search(reason):
        return Outcome.CONFIG
    if known := _BY_CATEGORY.get(events.error):
        return known
    if _PASSES.search(reason):
        return Outcome.TRANSIENT
    if _AUTH.search(reason):
        return Outcome.AUTH
    return _BY_STATUS.get(status)


def _resets_at(events: _Events) -> float | None:
    at = events.limit.get("resetsAt")
    return float(at) if isinstance(at, (int, float)) else None


def _usage(events: _Events) -> dict:
    """Tokens, estimated cost and the model that wrote the most."""
    result = events.result or {}
    models = result.get("modelUsage")
    models = {name: use for name, use in models.items() if isinstance(use, dict)} if isinstance(models, dict) else {}

    def total(use: dict, *names: str) -> int:
        return sum(use[name] for name in names if isinstance(use.get(name), int))

    cost = result.get("total_cost_usd")
    return {
        "model": max(models, key=lambda name: total(models[name], "outputTokens"), default=""),
        "input_tokens": sum(total(u, "inputTokens", "cacheReadInputTokens", "cacheCreationInputTokens") for u in models.values()),
        "output_tokens": sum(total(u, "outputTokens") for u in models.values()),
        "cost_estimate": float(cost) if isinstance(cost, (int, float)) else 0.0,
        "spent": bool(models) if "modelUsage" in result else events.started,
    }


# --- Checking an answer ---

_TYPES = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None),
          "integer": int, "number": (int, float)}


def schema_problem(value: object, schema: dict, at: str = "answer") -> str | None:
    """The first way `value` breaks `schema`, for the parts of JSON Schema Chronicle uses."""
    if "anyOf" in schema:
        problems = [schema_problem(value, option, at) for option in schema["anyOf"]]
        if None not in problems:
            return problems[0]
    if "enum" in schema and value not in schema["enum"]:
        return f"{at} is not one of the allowed values"
    if "type" in schema:
        names = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(isinstance(value, _TYPES[name]) and (name == "boolean" or not isinstance(value, bool)) for name in names):
            return f"{at} is not {' or '.join(names)}"
    if isinstance(value, str) and len(value.strip()) < schema.get("minLength", 0):
        return f"{at} is too short"
    if isinstance(value, list):
        if not schema.get("minItems", 0) <= len(value) <= schema.get("maxItems", len(value)):
            return f"{at} has {many(len(value), 'item')}"
        for index, item in enumerate(value):
            if problem := schema_problem(item, schema.get("items", {}), f"{at}[{index}]"):
                return problem
    if isinstance(value, dict):
        known = schema.get("properties", {})
        for name in schema.get("required", []):
            if name not in value:
                return f"{at}.{name} is missing"
        for name, item in value.items():
            if name not in known and schema.get("additionalProperties") is False:
                return f"{at}.{name} is not expected"
            if problem := schema_problem(item, known.get(name, {}), f"{at}.{name}"):
                return problem
    return None


def _says_something(value: object) -> bool:
    if isinstance(value, dict):
        return any(map(_says_something, value.values()))
    if isinstance(value, list):
        return any(map(_says_something, value))
    return isinstance(value, str) and bool(value.strip())
