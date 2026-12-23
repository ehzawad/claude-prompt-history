"""Tests, commits, pushes and pull requests that a session ran in a shell."""
import pytest

from chronicle import facts
from tests.support import sessions
from tests.support.models import calls, derive
from tests.support.sessions import call


@pytest.fixture
def home(tmp_path):
    return sessions.Home(tmp_path)


@pytest.fixture
def out(tmp_path):
    return tmp_path / "out"


def run(main, command, output="", *, error=False, structured=None):
    made, = main.reply(call("Bash", command=command))
    main.result(made, output, error=error, structured=structured)


def shell(home, out, *runs):
    """Facts of a session in which these (command, output[, error]) ran."""
    main = home.session().main
    main.prompt("Go")
    for command, output, *error in runs:
        run(main, command, output, error=bool(error))
    return facts.compute(derive(home, out))


# --- Tests ---

@pytest.mark.parametrize("command, output, passed, told", [
    ("pytest -q", "3 passed in 0.1s", True, "3 passed in 0.1s"),
    ("cd beds && python3 -m pytest | tail -1", "1 failed, 2 passed in 1s", False, "1 failed, 2 passed in 1s"),
    ("npm test | cat", "nothing said", None, None),
    ("go test ./...", "ok  \tgarden/beds\t0.1s", True, "ok  \tgarden/beds\t0.1s"),
    ("CI=1 cargo test", "test result: FAILED. 1 passed; 2 failed; 0 ignored", False,
     "test result: FAILED. 1 passed; 2 failed; 0 ignored"),
    ("uv run pytest", "0 failed, 4 passed", True, "0 failed, 4 passed"),
    ("pytest beds 2>&1 | tail -3; git status", "2 passed in 0.1s\nM bed", True, "2 passed in 0.1s"),
    ("pytest -q | grep -E '^E '", "E   assert 1 == 2", False, None),
    ("pytest -qq | tail", "..s...  [100%]", True, None),
    ("pytest -qq | tail", "..F.. [ 50%]\n..... [100%]", False, None),
    ("node --test", "# pass 2\n# fail 1", False, "# fail 1"),
    ("mocha", "3 passing (1s)\n1 failing", False, "1 failing"),
])
def test_test_runs(home, out, command, output, passed, told):
    run, = shell(home, out, (command, output))["tests"]
    assert (run["passed"], run["said"]) == (passed, told)


@pytest.mark.parametrize("command, output, passed, told", [
    ("pytest a; pytest b", "1 failed, 1 passed in 1s\n3 passed in 2s", False, "1 failed, 1 passed in 1s · 3 passed in 2s"),
    ("for n in 1 2; do pytest -q | tail -2; done", "FAILED beds/test_a.py::test_b\n1 failed in 1s\n3 passed in 2s", False,
     "1 failed in 1s · 3 passed in 2s"),
    ("t() { (cd \"$1\" && uv run pytest -q); }; t a; t b", "2 passed in 1s\n3 passed in 2s", True, "2 passed in 1s · 3 passed in 2s"),
    ("pytest -x a; pytest b", "!!!! stopping after 1 failures !!!!\n1 failed in 1s\n3 passed in 2s", False,
     "1 failed in 1s · 3 passed in 2s"),
    ("go test ./...", "FAIL\tgarden/beds\t0.1s\nok  \tgarden/shed\t0.1s", False, "FAIL\tgarden/beds\t0.1s · ok  \tgarden/shed\t0.1s"),
])
def test_a_command_that_runs_tests_several_times(home, out, command, output, passed, told):
    run, = shell(home, out, (command, output))["tests"]
    assert (run["passed"], run["said"]) == (passed, told)


@pytest.mark.parametrize("command", [
    "uv run --python 3.14 pytest -q", "uv run -q --with pytest -p 3.14 --project beds python -m pytest", "uv run -m pytest",
    "uvx --from pytest-kit pytest", "$PY -m pytest -q", '"$PY" -W ignore -m pytest', "${VENV}/bin/python -Im pytest beds",
    'P="uv run pytest"; $P -q', 'WET="a b" timeout -k 5 60 .venv/bin/pytest', "env -u WET DRY=1 pytest", "time (pytest)",
    "if dry; then ls; else pytest; fi", "bash -lc 'cd beds && pytest'", "ssh -p 22 shed 'cd beds; npm test'",
    "docker compose exec -T web pytest -q", "docker exec -i box bash <<E\nmake test\nE", "npx --yes vitest@4 run",
    "pnpm --filter beds test", "npm --prefix beds run test:unit", "yarn jest", "pnpm exec playwright test",
    "./gradlew :beds:testDebugUnitTest", "xcodebuild -scheme Beds test", "cargo nextest run", "coverage run -m pytest",
    "python3 manage.py test", 'out=$(pytest -q 2>&1); echo "$out"', "find . -name '*_test.py' | xargs -n 4 pytest",
])
def test_every_way_to_run_tests(home, out, command):
    assert [one["said"] for one in shell(home, out, (command, "3 passed"))["tests"]] == ["3 passed"]


@pytest.mark.parametrize("command", [
    "ls tests", "echo pytest", "cat pytest.ini", "git commit -m 'npm test'", "cat > run.sh <<'EOF'\npytest\nEOF",
    "ps | grep -iE 'a|b|pytest'", "python -c 'x = 1; pytest | y'", "python - <<E\nsays = '''\npytest\n'''\nE", "command -v pytest",
    "pytest --version", "uv run pytest --collect-only -q", "uv pip install pytest", "uv run --with pytest ruff check",
    "npm install", "make -C test all", "ls # ; pytest",
])
def test_other_commands_are_no_test_runs(home, out, command):
    assert shell(home, out, (command, "3 passed"))["tests"] == []


@pytest.mark.parametrize("command, output, passed", [
    ("make test", "Error", False), ("make test; ls /none", "Error", None), ("pytest && git push", "3 passed in 1s", True),
    ("pytest --cov-fail-under 90", "3 passed in 1s", False), ("pytest; false", "1 failed in 1s", False),
])
def test_a_test_command_that_ended_with_an_error(home, out, command, output, passed):
    run, = shell(home, out, (command, output, "error"))["tests"]
    assert run["passed"] is passed


def test_tests_that_failed_behind_a_pipe_as_claude_code_saw(home, out):
    main = home.session().main
    main.prompt("Go")
    run(main, "vitest run | tail -1", "Duration 2s", structured={"hiddenRunFailure": "tests"})
    denied, = main.reply(call("Bash", command="pytest"))
    main.result(denied, "No", error=True, toolDenialKind="user")
    assert [one["passed"] for one in facts.compute(derive(home, out))["tests"]] == [False]


def test_shells_that_run_shells(home, out):
    found = shell(home, out, ("eval " * 5 + "pytest", "3 passed"), ("eval " * 5000 + "pytest", "3 passed"))
    assert [one["said"] for one in found["tests"]] == ["3 passed"]


# --- Commits ---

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


@pytest.mark.parametrize("command, output, made", [
    ('commit() { local m="$1"; shift; git add "$@" && git commit -q -m "$m" -- "$@"; }\ncommit "Plant beans" a; commit "Dig" b',
     "", [(None, "Plant beans"), (None, "Dig")]),
    ("git commit -qm 'Plant beans'\ngit commit -q -m Dig", "", [(None, "Plant beans"), (None, "Dig")]),
    ("if test -f wet; then echo wet; else git commit -q --message='Plant beans'; fi", "", [(None, "Plant beans")]),
    ("for n in 1 2; do git add bed && git commit -q -F - -- bed <<'E' && break || sleep 1; done\nPlant: beans\n\nIn rows\nE\nls",
     "bed", [(None, "Plant: beans")]),
    ("cat > said <<E\n\nPlant beans\nE\ngit commit --quiet --file said", "", [(None, "Plant beans")]),
    ('git commit -q -m "$WHAT"', "", [(None, None)]),
    ("git commit -qm 'Plant beans' && git log --oneline -2", "1a2b3c4 Plant beans\n0b1c2d3 Dig", [("1a2b3c4", "Plant beans")]),
    ("git commit -m 'Plant beans' > /dev/null; git commit -m Dig", "[main 2b3c4d5] Dig\n 1 file changed",
     [("2b3c4d5", "Dig"), (None, "Plant beans")]),
    ("git commit -qm 'Plant beans' && git log --oneline --graph", "* 1a2b3c4 (HEAD -> main) Plant beans\n* 0b1c2d3 Dig",
     [("1a2b3c4", "Plant beans")]),
    ("git commit -m 'Plant beans' | head -1", "[main 2b3c4d5] Plant beans", [("2b3c4d5", "Plant beans")]),
    ("git commit -m 'Plant quickly'", "nothing to commit, working tree clean", []),
    ("git commit -q --dry-run; rg -q 'x|git commit -q'; python -c 'x; git commit -q'", "", []),
])
def test_commits_that_print_nothing(home, out, command, output, made):
    assert [(one["hash"], one["subject"]) for one in shell(home, out, (command, output))["commits"]] == made


def test_a_quiet_commit_in_a_call_that_ended_with_an_error(home, out):
    found = shell(
        home, out,
        ("git commit -q -m Plant; false", "Exit code 1", "error"),
        ("git commit -q -m Dig && false", "Exit code 1", "error"),
        ("git commit -q -m Rake && git log --oneline -1 && false", "Exit code 1\n1a2b3c4 Rake", "error"))
    assert [(one["hash"], one["subject"]) for one in found["commits"]] == [(None, "Plant"), ("1a2b3c4", "Rake")]


# --- Pushes and pull requests ---

@pytest.mark.parametrize("command, output, refs", [
    ("git commit -qm x && git push -q && git log -1", "commit 1a2b3c4", ["branch not printed"]),
    ("git push -q -u origin peas", "", ["peas"]),
    ("git push --quiet origin HEAD:refs/heads/peas", "", ["peas"]),
    ('git push -q origin HEAD; git push -q origin "$BED"', "", ["branch not printed"]),
    ("git push origin peas 2>/dev/null", "", ["peas"]),
    ("git push 2>&1 | cat", "Everything up-to-date", []),
    ("git push -q origin peas; ls", " ! [rejected]   peas -> peas (fetch first)", []),
    ("git push -q --dry-run; git push -q origin --delete peas; echo 'x; git push -q'", "", []),
])
def test_pushes_that_print_nothing(home, out, command, output, refs):
    assert [one["ref"] for one in shell(home, out, (command, output))["pushes"]] == refs


def test_a_quiet_push_that_failed(home, out):
    assert shell(home, out, ("git push -q", "Exit code 1", "error"))["pushes"] == []


def test_a_push_that_only_claude_code_noted(home, out):
    main = home.session().main
    main.prompt("Go")
    run(main, "git push -q", structured={"gitOperation": {"push": {"branch": "main"}}})
    run(main, "./send", structured={"gitOperation": {"push": {"branch": "peas"}}})
    assert [one["ref"] for one in facts.compute(derive(home, out))["pushes"]] == ["main", "peas"]


def test_pull_requests_that_were_linked_or_noted_with_a_call(home, out):
    main = home.session().main
    main.prompt("Go")
    main.note("pr-link", prNumber=3, prUrl="https://example.test/bed/garden/pull/3", prRepository="bed/garden")
    for number, output in ((2, ""), (3, ""), (4, "Merged pull request bed/garden#4 (Dig)"),
                           (5, "https://example.test/bed/garden/pull/5"), (2, "again")):
        run(main, f"gh pr merge {number}", output, structured={"gitOperation": {"pr": {"number": number, "action": "merged"}}})
    session = derive(home, out)
    found = facts.compute(session)["pull_requests"]
    assert [(one["number"], one["url"], one["repository"], one["action"]) for one in found] == [
        (3, "https://example.test/bed/garden/pull/3", "bed/garden", "merged"), (2, "#2", None, "merged"),
        (4, "bed/garden#4", "bed/garden", "merged"), (5, "https://example.test/bed/garden/pull/5", "bed/garden", "merged")]
    ids = [one["id"] for one in calls(session)]
    assert found[1]["calls"] == [ids[0], ids[4]]
