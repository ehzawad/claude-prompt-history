"""A `claude` command for tests. It speaks the real stream-json and never the network.

    fake = FakeClaude(tmp_path)
    monkeypatch.setenv("PATH", f"{fake.bin}:/usr/bin:/bin")
    fake.plan("limit", "ok")       # one mode per call; the last one repeats
    fake.answer = {...}            # else an answer is made up from the schema
    ...
    fake.calls                     # what each call got: args, env, prompt, cwd, pid

Modes are the methods of `_Run` below. Event shapes follow Claude Code 2.1.357.
"""
from __future__ import annotations

import io
import json
import os
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

RESETS_IN = 3600
MODEL = "claude-example-5"


# What is not a call is answered at once and is not among the calls.
_COMMAND = """#!/bin/sh
case "$1" in
    --version) echo "2.1.357 (Claude Code)"; exit ;;
    auth) echo >> {looks}; cat {login}; grep -q '"loggedIn": true' {login}; exit ;;
esac
exec {call} "$@"
"""


class FakeClaude:
    def __init__(self, root: Path):
        self.state = Path(root) / "fake-claude"
        self.bin = self.state / "bin"
        self.bin.mkdir(parents=True)
        self.command = self.bin / "claude"
        self.command.write_text(_COMMAND.format(login=shlex.quote(str(self.state / "auth")),
                                                looks=shlex.quote(str(self.state / "looks")),
                                                call=shlex.join([sys.executable, "-I", __file__, str(self.state)])))
        self.command.chmod(0o755)
        self.plan("ok")
        self.signed_in()

    def plan(self, *modes: str) -> None:
        (self.state / "plan").write_text(json.dumps(modes))
        (self.state / "turn").write_text("")

    def signed_in(self, yes: bool = True, **more: object) -> None:
        """What `claude auth status` says, whatever becomes of a call."""
        self.state.joinpath("auth").write_text(json.dumps({"loggedIn": yes} | ({"authMethod": "claude.ai"} if yes else {}) | more))

    @property
    def looks(self) -> int:
        """How often `claude auth status` was asked."""
        return (self.state / "looks").stat().st_size

    @property
    def answer(self) -> object:
        return json.loads((self.state / "answer").read_text())

    @answer.setter
    def answer(self, value: object) -> None:
        (self.state / "answer").write_text(json.dumps(value))

    @property
    def calls(self) -> list[dict]:
        log = self.state / "calls"
        return [json.loads(line) for line in log.read_text().split("\n")[:-1]] if log.exists() else []  # the last line may be half written


def example(schema: dict) -> object:
    """A small value that fits `schema`."""
    if "enum" in schema:
        return schema["enum"][0]
    if "anyOf" in schema:
        return example(schema["anyOf"][0])
    kind = schema.get("type", "string")
    match kind[0] if isinstance(kind, list) else kind:
        case "object":
            return {name: example(part) for name, part in schema.get("properties", {}).items()}
        case "array":
            return [example(schema.get("items", {})) for _ in range(max(1, schema.get("minItems", 0)))]
        case "integer" | "number":
            return 1
        case "boolean":
            return True
        case "null":
            return None
    return "An invented sentence."


class _Run:
    def __init__(self, state: Path, args: list[str], prompt: str):
        self.state, self.args, self.prompt = state, args, prompt
        self.limited = False
        self.schema = json.loads(args[args.index("--json-schema") + 1]) if "--json-schema" in args else {}

    # --- events ---

    def say(self, event: dict) -> None:
        print(json.dumps(event | {"session_id": "00000000-0000-4000-8000-000000000001"}), flush=True)

    def init(self, key_source: str = "none") -> None:
        self.say({"type": "system", "subtype": "init", "cwd": os.getcwd(), "tools": ["StructuredOutput"], "mcp_servers": [],
                  "model": MODEL, "permissionMode": "default", "apiKeySource": key_source, "claude_code_version": "2.1.357"})

    def limits(self, status: str, overage: bool = False) -> None:
        self.say({"type": "rate_limit_event", "rate_limit_info": {
            "status": status, "resetsAt": int(time.time()) + RESETS_IN, "rateLimitType": "five_hour",
            "overageStatus": "allowed" if overage else "rejected", "isUsingOverage": overage}})

    def stay(self) -> None:
        """Until a signal comes, or whoever called has been gone for a while because a test killed it."""
        caller = os.getppid()
        while os.getppid() == caller:
            time.sleep(0.2)
        time.sleep(3)

    def usage(self) -> dict:
        def use(output: int, cost: float) -> dict:
            return {"inputTokens": 12, "outputTokens": output, "cacheReadInputTokens": 1000, "cacheCreationInputTokens": 200,
                    "webSearchRequests": 0, "costUSD": cost, "contextWindow": 200000, "maxOutputTokens": 64000}
        return {"modelUsage": {"claude-helper-1": use(3, 0.001), MODEL: use(150, 0.02)}, "total_cost_usd": 0.021}

    def finish(self, code: int = 0, **fields) -> None:
        self.say({"type": "result", "subtype": "success", "is_error": False, "duration_ms": 900, "num_turns": 2,
                  "stop_reason": "tool_use", "api_error_status": None, "terminal_reason": "completed", "result": "",
                  "permission_denials": []} | self.usage() | fields)
        sys.exit(code)

    def fail(self, text: str, status: int | None, category: str, **fields) -> None:
        """A request that failed without using tokens, as Claude Code reports it."""
        self.say({"type": "assistant", "error": category, "parent_tool_use_id": None, "message": {
            "id": "msg_invented", "role": "assistant", "model": "<synthetic>", "content": [{"type": "text", "text": text}]}})
        self.finish(1, **{"is_error": True, "stop_reason": "stop_sequence", "api_error_status": status, "result": text,
                          "terminal_reason": "api_error", "modelUsage": {}, "total_cost_usd": 0} | fields)

    def made_up(self) -> object:
        stored = self.state / "answer"
        return json.loads(stored.read_text()) if stored.exists() else example(self.schema)

    # --- modes: answers ---

    def ok(self, key_source: str = "none") -> None:
        self.init(key_source)
        answer = self.made_up()
        self.say({"type": "assistant", "parent_tool_use_id": None, "message": {
            "id": "msg_invented", "role": "assistant", "model": MODEL,
            "content": [{"type": "tool_use", "id": "toolu_invented", "name": "StructuredOutput", "input": answer}]}})
        if not self.limited:
            self.limits("allowed")
        self.finish(structured_output=answer, result=json.dumps(answer))

    def warning(self) -> None:
        self.limits("allowed_warning")
        self.ok()

    def extra_usage(self) -> None:
        self.limited = True
        self.limits("rejected", overage=True)
        self.ok()

    def overage(self) -> None:
        """The same, told in another way."""
        self.limited = True
        self.limits("allowed", overage=True)
        self.ok()

    def slow(self) -> None:
        self.init()
        time.sleep(1)
        self.ok()

    def waits(self) -> None:
        """Answers when a test makes the file `go`."""
        self.init()
        while not (self.state / "go").exists():
            time.sleep(0.02)
        self.ok()

    def lingers(self) -> None:
        """The result is out, the process stays."""
        answer = self.made_up()
        try:
            self.finish(structured_output=answer, result=json.dumps(answer))
        except SystemExit:
            self.stay()

    # --- modes: answers that must not be used ---

    def empty(self) -> None:
        self.finish(structured_output={}, result="{}")

    def blank(self) -> None:
        parts = self.schema.get("properties", {})
        self.finish(structured_output={name: [] if part.get("type") == "array" else " " for name, part in parts.items()}, result="{}")

    def invalid(self) -> None:
        self.finish(structured_output={"unexpected": 1}, result='{"unexpected": 1}')

    def limit_and_invalid(self) -> None:
        self.limits("rejected")
        self.invalid()

    def overage_and_invalid(self) -> None:
        self.limits("rejected", overage=True)
        self.invalid()

    def overage_and_refusal(self) -> None:
        self.limits("rejected", overage=True)
        self.refusal()

    def no_answer(self) -> None:
        self.finish(result="Here is what happened, in plain words.", stop_reason="end_turn")

    def cut_off(self) -> None:
        self.finish(result="First they renamed\nAPI Error: Connection lost mid-response", stop_reason=None)

    def schema_enforcement(self) -> None:
        self.finish(stop_reason="schema_enforcement_failed")

    def schema_retries(self) -> None:
        self.finish(1, subtype="error_max_structured_output_retries", is_error=True, result=None,
                    errors=["Failed to provide valid structured output after 5 attempts"])

    # --- modes: failures ---

    def limit(self) -> None:
        self.init()
        self.limits("rejected")
        self.fail("You've hit your session limit · resets 3:45pm", 429, "rate_limit")

    def limit_without_time(self) -> None:
        self.fail("You've hit your monthly spend limit · raise it in the settings", 429, "rate_limit")

    def throttled(self) -> None:
        self.fail("API Error: Server is temporarily limiting requests (not your usage limit)", 429, "rate_limit")

    def overloaded(self) -> None:
        self.init()
        self.finish(1, is_error=True, stop_reason="stop_sequence", api_error_status=529, terminal_reason="api_error",
                    result="API Error: Repeated 529 Overloaded errors")

    def offline(self) -> None:
        self.fail("API Error: Unable to connect to API (ENOTFOUND)", None, "unknown")

    def organization_out_of_reach(self) -> None:
        self.finish(1, subtype="error_during_execution", is_error=True, result=None, modelUsage={}, stop_reason=None,
                    startup_failure_reason="org_config_required_unavailable", errors=[
                        "Claude Code couldn't reach Anthropic to load your organization's settings (could not connect). "
                        "Example Garden requires them before a session can start."])

    def signed_out(self) -> None:
        print("warning: an unrelated notice", file=sys.stderr)
        self.fail("Not logged in · Please run /login", None, "authentication_failed")

    def login_expired(self) -> None:
        self.fail("Failed to authenticate: OAuth session expired and could not be refreshed", 401, "authentication_failed")

    def bad_model(self) -> None:
        self.fail("There's an issue with the selected model (nope). It may not exist or you may not have access to it.",
                  404, "model_not_found", api_error_type="not_found_error")

    def no_credit(self) -> None:
        self.fail("Credit balance is too low", 400, "billing_error")

    def bad_schema(self) -> None:
        print("Error: --json-schema is not a valid JSON Schema: data/type must be equal to one of the allowed values", file=sys.stderr)
        sys.exit(1)

    def old_version(self) -> None:
        print("error: unknown option '--safe-mode'", file=sys.stderr)
        sys.exit(1)

    def startup_failure(self) -> None:
        self.finish(1, subtype="error_during_execution", is_error=True, result=None, modelUsage={}, stop_reason=None,
                    startup_failure_reason="config_file_invalid", errors=["The configuration file is not valid JSON"])

    def api_key(self) -> None:
        self.init("apiKeyHelper")
        time.sleep(1)
        self.ok("apiKeyHelper")

    def api_key_at_once(self) -> None:
        """All is said before anybody can have read it."""
        sys.stdout = held = io.StringIO()
        try:
            self.ok("apiKeyHelper")
        finally:
            os.write(1, held.getvalue().encode())

    def refusal(self) -> None:
        self.finish(1, is_error=True, stop_reason="refusal",
                    result="API Error: Example 5 can't help with this. Start a new session to continue.")

    def quiet_refusal(self) -> None:
        self.finish(stop_reason="refusal")

    def quiet_failure(self) -> None:
        self.finish(1, is_error=True, stop_reason=None)

    def too_long(self) -> None:
        self.fail("Prompt is too long", 400, "invalid_request", terminal_reason="prompt_too_long")

    def crash(self) -> None:
        self.init()
        print("internal trouble", file=sys.stderr)
        sys.exit(70)

    def broken_output(self) -> None:
        print("not json\n[1, 2]\nnull\n{\"type\": \"result\", \"subty", end="", flush=True)
        sys.exit(1)

    def terminated(self) -> None:
        os.kill(os.getpid(), signal.SIGTERM)

    # --- modes: for stopping ---

    def hangs(self) -> None:
        self.init()
        self.stay()

    def stubborn(self) -> None:
        """Ignores SIGTERM and has started a process of its own, whose id is in `child`."""
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        child = subprocess.Popen(["/bin/sleep", "300"])
        (self.state / "child").write_text(str(child.pid))
        self.init()
        self.stay()


def take_turn(state: Path) -> int:
    """The number of this call since the last plan, from 1."""
    turns = os.open(state / "turn", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    os.write(turns, b".")
    return os.lseek(turns, 0, os.SEEK_CUR)  # behind its own mark, whatever others wrote since


def _main() -> None:
    state, args = Path(sys.argv[1]), sys.argv[2:]
    prompt = sys.stdin.buffer.read().decode("utf-8")
    entry = json.dumps({"args": args, "prompt": prompt, "env": dict(os.environ), "cwd": os.getcwd(),
                        "files": os.listdir("."), "pid": os.getpid(), "at": time.time()}) + "\n"
    plan = json.loads((state / "plan").read_text())
    mode = plan[min(take_turn(state), len(plan)) - 1]
    # After its turn, because a test that knows of this call may end it at once, or make another plan.
    log = os.open(state / "calls", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    os.write(log, entry.encode())
    getattr(_Run(state, args, prompt), mode)()


if __name__ == "__main__":
    _main()
