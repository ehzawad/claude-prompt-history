"""Facts that code counts from a derived session."""
import pytest

from chronicle import facts
from tests.support import sessions
from tests.support.models import calls, derive
from tests.support.sessions import MODEL, call


@pytest.fixture
def home(tmp_path):
    return sessions.Home(tmp_path)


@pytest.fixture
def out(tmp_path):
    return tmp_path / "out"


def tokens(given, made, written=0, read=0, thought=0):
    return {"input_tokens": given, "output_tokens": made, "cache_creation_input_tokens": written,
            "cache_read_input_tokens": read, "output_tokens_details": {"thinking_tokens": thought}}


def run(main, command, output="", *, error=False, structured=None, **given):
    made, = main.reply(call("Bash", command=command, **given))
    main.result(made, output, error=error, structured=structured)


def shell(home, out, *runs):
    """Facts of a session in which these (command, output[, error]) ran."""
    main = home.session().main
    main.prompt("Go")
    for command, output, *error in runs:
        run(main, command, output, error=bool(error))
    return facts.compute(derive(home, out))


def test_usage_counts_each_reply_once(home, out):
    main = home.session().main
    main.prompt("Plant")
    first, = main.reply(main.thinking("Hm"), "Planting.", call("Bash", command="ls"), usage=tokens(1, 10, 100, 1000, 5))
    main.result(first, "north")
    main.compact("Summary", preserve=2)
    main.reply("Done.", usage=tokens(2, 20, 200, 2000))
    found = facts.compute(derive(home, out))
    assert found["usage"] == {"input_tokens": 3, "output_tokens": 30, "cache_creation_input_tokens": 300,
                              "cache_read_input_tokens": 3000, "thinking_tokens": 5}
    assert found["models"] == [{"model": MODEL, "steps": 2, **found["usage"]}]
    assert (found["steps"], found["compactions"], found["prompts"]) == (2, 1, 1)


def test_forks_rewound_and_old_steps_are_counted_apart(home, out):
    session = home.session()
    main = session.main
    main.prompt("Plant")
    main.reply("Planted.", usage=tokens(1, 1))
    dead = main.prompt("Red")
    main.reply("Red.", usage=tokens(10, 10))
    main.rewind(dead)
    main.prompt("Compare")
    made, = main.reply(call("Agent", prompt="Compare"), usage=tokens(100, 100))
    child = session.agent(made, fork=True)
    child.reply("Moss.", usage=tokens(1000, 1000))
    found = facts.compute(derive(home, out))
    assert found["usage"]["input_tokens"] == 1101
    assert (found["main_usage"]["input_tokens"], found["agent_usage"]["input_tokens"]) == (101, 1000)
    assert {branch: (one["steps"], one["input_tokens"]) for branch, one in found["not_counted"].items()} == {
        "rewound": (1, 10), "inherited": (3, 111)}
    assert found["prompts"] == 2


def test_who_spoke_how_often(home, out):
    main = home.session().main
    main.prompt("Plant")
    main.midturn("Quickly")
    main.command("/model")
    main.notification("b1")
    main.reply(answered=False)
    main.queued("And water")
    found = facts.compute(derive(home, out))
    assert found["turns"] == {"typed": 1, "midturn": 1, "command": 1, "notification": 1}
    assert (found["prompts"], found["unanswered"]) == (3, 1)
    assert found["missing"] == {"queued texts of unknown fate": 1}


def test_tools_errors_and_denials(home, out):
    main = home.session().main
    main.prompt("Go")
    run(main, "ls", "north")
    run(main, "false", "Exit code 1", error=True)
    denied, waiting = main.reply(call("Edit", file_path="/bed"), call("Read", file_path="/bed"))
    main.result(denied, "No", error=True, toolDenialKind="user")
    found = facts.compute(derive(home, out))
    assert found["tools"] == [{"tool": "Bash", "calls": 2, "failed": 1}, {"tool": "Edit", "calls": 1, "failed": 1},
                              {"tool": "Read", "calls": 1, "failed": 0}]
    assert (found["calls"], found["failed_calls"], found["denied_calls"]) == (4, 2, 1)
    assert found["missing"] == {"calls without a result": 1}


def test_files_that_were_changed(home, out):
    main = home.session().main
    main.prompt("Go")
    patch = [{"oldStart": 1, "lines": [" a", "-b", "+c", "+d"]}]

    def change(tool, output="The file has been updated", structured=None, error=False, **given):
        made, = main.reply(call(tool, **given))
        main.result(made, output, structured=structured or {}, error=error)

    change("Write", "File created successfully at: /new", file_path="/new", content="one\ntwo\n")
    change("Edit", structured={"filePath": "/new", "structuredPatch": patch}, file_path="/new")
    change("Edit", file_path="/plain", old_string="a\nb\nc", new_string="a\nx\ny\nc")
    change("Edit", file_path="/many", old_string="a", new_string="b", replace_all=True)
    change("Write", file_path="/replaced", content="one")
    change("Edit", "No match", error=True, file_path="/untouched", old_string="a", new_string="b")
    run(main, "sed -i s/b/c/ shell", structured={"bashEditDiff": {
        "changedFiles": ["/shell", "/big"], "deletedFiles": ["/gone"],
        "files": [{"filePath": "/shell", "hunks": patch}]}})
    session = derive(home, out)
    files = {one["path"]: one for one in facts.compute(session)["files"]}
    assert {path: (one["state"], one["added"], one["removed"], one["exact"]) for path, one in files.items()} == {
        "/new": ("created", 4, 1, True), "/plain": ("changed", 2, 1, True), "/many": ("changed", 0, 0, False),
        "/replaced": ("changed", 0, 0, False), "/shell": ("changed", 2, 1, True), "/big": ("changed", 0, 0, False),
        "/gone": ("deleted", 0, 0, False)}
    assert files["/new"]["calls"] == [one["id"] for one in calls(session)][:2]


def test_lines_that_claude_code_added_to_a_new_file_count(home, out):
    main = home.session().main
    main.prompt("Go")
    made, = main.reply(call("Write", file_path="/notes.md", content="one\ntwo\n"))
    main.result(made, "File created successfully at: /notes.md", structured={
        "type": "create", "filePath": "/notes.md", "content": "---\nkept: yes\n---\none\ntwo\n", "structuredPatch": [],
        "originalFile": None, "memdirStamped": True})
    file, = facts.compute(derive(home, out))["files"]
    assert (file["state"], file["added"], file["removed"], file["exact"]) == ("created", 5, 0, True)


def test_commits_and_pushes(home, out):
    found = shell(
        home, out,
        ("git add . && git commit -m 'Plant beans'", "[main 1a2b3c4] Plant beans\n 1 file changed"),
        ("git -C /work commit -m x", "[main (root-commit) 2b3c4d5] First"),
        ("git log", "[main 9999999] not a commit"),
        ("git commit -qm \"$(cat <<'EOF'\nWater peas\n\nLong story\nEOF\n)\"", ""),
        ("git commit -q -m \"Weed\"", "nothing to commit", "error"),
        ("cat > go.sh <<EOF\ngit commit -q -m \"Only text\"\nEOF", ""),
        ("git push", "To host\n   1a2b3c4..2b3c4d5  main -> main\n * [new branch]      peas -> peas"),
    )
    assert [(one["hash"], one["branch"], one["subject"]) for one in found["commits"]] == [
        ("1a2b3c4", "main", "Plant beans"), ("2b3c4d5", "main", "First"), (None, None, "Water peas")]
    assert [one["ref"] for one in found["pushes"]] == ["main", "peas"]


def test_a_push_that_only_claude_code_noted(home, out):
    main = home.session().main
    main.prompt("Go")
    run(main, "git push -q", structured={"gitOperation": {"push": {"branch": "main"}}})
    main.note("pr-link", prNumber=3, prUrl="https://example.test/pull/3", prRepository="garden")
    found = facts.compute(derive(home, out))
    assert [one["ref"] for one in found["pushes"]] == ["main"]
    assert [one["number"] for one in found["pull_requests"]] == [3]


@pytest.mark.parametrize("command, output, passed, told", [
    ("pytest -q", "3 passed in 0.1s", True, "3 passed in 0.1s"),
    ("cd beds && python3 -m pytest | tail -1", "1 failed, 2 passed in 1s", False, "1 failed, 2 passed in 1s"),
    ("npm test | cat", "nothing said", None, None),
    ("go test ./...", "ok  \tgarden/beds\t0.1s", True, "ok  \tgarden/beds\t0.1s"),
    ("CI=1 cargo test", "test result: FAILED. 1 passed; 2 failed; 0 ignored", False,
     "test result: FAILED. 1 passed; 2 failed; 0 ignored"),
    ("uv run pytest", "0 failed, 4 passed", True, "0 failed, 4 passed"),
])
def test_test_runs(home, out, command, output, passed, told):
    run, = shell(home, out, (command, output))["tests"]
    assert (run["passed"], run["said"]) == (passed, told)


@pytest.mark.parametrize("command", ["ls tests", "echo pytest", "cat pytest.ini", "git commit -m 'npm test'",
                                     "cat > run.sh <<'EOF'\npytest\nEOF"])
def test_other_commands_are_no_test_runs(home, out, command):
    assert shell(home, out, (command, "3 passed"))["tests"] == []


def test_a_failed_test_command(home, out):
    run, = shell(home, out, ("make test", "Error", "error"))["tests"]
    assert run["passed"] is False


def test_agents_workflows_and_everything_else(home, out):
    sessions.everything(home)
    found = facts.compute(derive(home, out))
    assert found["agents"] == {"count": 10, "in_workflows": 6, "outcomes": {"completed": 8, "killed": 1, "running": 1}}
    assert found["workflows"]["count"] == 3
    assert (found["title"], found["recorded_cost_usd"], found["api_errors"]) == ("Garden work", 0.25, 1)
    assert found["directories"] == ["/work/garden"]
    assert found["requests"] == {"verified": found["steps"]}
    assert found["missing"]["saved outputs that are gone"] == 1


def test_every_title_and_permission_mode_is_told(home, out):
    session = home.session()
    main = session.main
    main.prompt("Go")
    for kind, name, value in (
            ("ai-title", "aiTitle", "Planting"), ("ai-title", "aiTitle", "Planting beans"), ("custom-title", "customTitle", "Beans"),
            ("ai-title", "aiTitle", "Planting beans"), ("custom-title", "customTitle", ""),
            ("permission-mode", "permissionMode", "plan"), ("permission-mode", "permissionMode", "acceptEdits"),
            ("permission-mode", "permissionMode", "plan")):
        main.note(kind, **{name: value})
    session.title("Garden")
    found = facts.compute(derive(home, out))
    assert (found["title"], found["other_titles"]) == ("Garden", ["Planting", "Planting beans", "Beans"])
    assert found["permission_modes"] == ["default", "plan", "acceptEdits"]  # a prompt names its mode too


def test_requests_that_claude_code_made_itself(home, out):
    session = sessions.small(home)
    session.model_calls()
    log = session.dir / "subagents" / "model-calls" / "calls.jsonl.record"
    sessions.Transcript(session, log).linked("attachment", attachment={
        "type": "model_call", "source": "compact", "came": {"isAnswered": True, "usage": tokens(7, 8)}})
    own = facts.compute(derive(home, out))["own_requests"]
    assert (own["count"], own["input_tokens"], own["output_tokens"]) == (1, 7, 8)
