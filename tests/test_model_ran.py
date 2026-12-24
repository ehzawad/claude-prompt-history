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


@pytest.mark.parametrize("command, output, passed, told", [
    ("cd beds; ./run.sh all | tail -2", "watering\n12 passed in 3.4s", True, "12 passed in 3.4s"),
    ("./grow smoke 2>&1 | tail -1", "== 1 failed, 11 passed in 3.4s (0:01:03) ==", False, "== 1 failed, 11 passed in 3.4s (0:01:03) =="),
    ("uv run python scripts/try_all.py", "3 passed in 0.1s\n2 failed in 0.2s", False, "3 passed in 0.1s · 2 failed in 0.2s"),
    ("npm run verify", " Test Files  2 passed (2)\n      Tests  45 passed (45)", True, "Tests  45 passed (45)"),
    ("./check > said.txt 2>&1; tail -1 said.txt", "Ran 4 tests in 0.002s\n\nOK", True, "OK"),
    ("for bed in north south; do echo \"$bed: $(./dig.sh $bed | tail -1)\"; done", "north: 2 passed in 1s\nsouth: 1 failed in 1s", False,
     "north: 2 passed in 1s · south: 1 failed in 1s"),
    ("make all", "ok  \tgarden/beds\t0.1s\nFAIL\tgarden/shed\t0.1s", False, "ok  \tgarden/beds\t0.1s · FAIL\tgarden/shed\t0.1s"),
    ("./ship app", "** TEST SUCCEEDED **", True, "** TEST SUCCEEDED **"),
    ("./water > new.log 2>&1; tail -1 new.log; grep ^FAILED new.log; tail -1 old.log", "3 passed in 0.1s\n1 failed in 9s", True,
     "3 passed in 0.1s"),
    ("SHED_KEY=$(cat shed/key) ./water north", "3 passed in 0.1s", True, "3 passed in 0.1s"),
])
def test_tests_that_a_script_ran_are_known_by_what_they_print(home, out, command, output, passed, told):
    run, = shell(home, out, (command, output))["tests"]
    assert (run["passed"], run["said"], run["named"]) == (passed, told, False)


@pytest.mark.parametrize("command, output", [
    ("cat beds.log", "3 passed in 0.1s"),
    ("sleep 5; grep passed beds.log | tail -1", "3 passed in 0.1s"),
    ("cd beds && git log -3 && gh run view 7 --log", "3 passed in 0.1s"),
    ("./water north; tail -1 beds.log", "wet\n3 passed in 0.1s"),
    ("./water north", "3 passed"),
    ("./list-replies", 'said "3 passed in 0.1s", then stopped'),
    ("python - <<E\nprint(open('beds.log').read())\nE", "3 passed in 0.1s"),
    ("./water > new.log; tail -1 old.log", "3 passed in 0.1s"),
    ("./water --help", "3 passed in 0.1s"),
])
def test_reading_about_tests_is_no_test_run(home, out, command, output):
    assert shell(home, out, (command, output))["tests"] == []


@pytest.mark.parametrize("command, output, passed, told", [
    ("pytest -q | tail -1; ./lint; grep failed old.log", "3 passed in 0.1s\nerror: 2 failed rules\n1 failed in 9s", True,
     "3 passed in 0.1s"),
    ("pytest -q | tail -1; tail -2 old.log", "3 passed in 0.1s\n..F.. [ 50%]\n..F.. [ 80%]", True, "3 passed in 0.1s"),
    ("tail -1 old.log; pytest -q | tail -1", "4 failed in 9s\n3 passed in 0.1s", True, "3 passed in 0.1s"),
    ("tail -1 old.log; pytest -q | tail -1; tail -1 older.log", "4 failed in 9s\n3 passed in 0.1s\n5 failed in 9s", True,
     "3 passed in 0.1s"),
    ("pytest -q > new.log 2>&1; tail -1 new.log; tail -1 old.log", "3 passed in 0.1s\n4 failed in 9s", True, "3 passed in 0.1s"),
    ("for b in n s; do pytest $b > new_$b.log; done; tail -1 new_*.log", "1 failed in 1s\n3 passed in 1s", False,
     "1 failed in 1s · 3 passed in 1s"),
    ("pytest -q | tail -1; grep -n said notes.py", '3 passed in 0.1s\n7: said = "1 failed in 0.1s"', True, "3 passed in 0.1s"),
    ("pytest -q | tail -1; ./doctor", "3 passed in 0.1s\nok       beds     all wet\nFAIL     peas     dry", True, "3 passed in 0.1s"),
    ("pytest -q --statistics | grep passing", "- 120 passing, 0 failing, and 11 invalid cases", None, None),
    ("pytest a | grep ^FAILED; pytest b | tail -1", "FAILED beds/test_a.py::test_wet\n6 passed in 0.5s", False,
     "FAILED beds/test_a.py::test_wet · 6 passed in 0.5s"),
    ("grep ^ERROR old.log; pytest -q > new.log; ls", "ERROR beds/test_a.py::test_wet\nnew.log", None, None),
    ("cat old.log; pytest a; cat older.log; ls", "4 failed in 9s\n3 passed in 0.1s", None, None),
    ("pytest a | tail -1; pytest b | tail -2; ls", "3 passed in 0.1s\nE   dry\nbeds", False, "E   dry · 3 passed in 0.1s"),
    ("pytest -q; sed -n '/passed/p' beds.md; grep -vE 'x|y' notes.txt | cut -c1-9", "3 passed in 0.1s", True, "3 passed in 0.1s"),
])
def test_only_what_the_tests_print_tells_how_they_ended(home, out, command, output, passed, told):
    run, = shell(home, out, (command, output))["tests"]
    assert (run["passed"], run["said"], run["named"]) == (passed, told, True)


@pytest.mark.parametrize("command, output, passed, told", [
    ("pytest -q", "..F\n1 failed, 2 passed in 0.1s\n\n[exited with code 1]\n", False, "1 failed, 2 passed in 0.1s"),
    ("pytest -q", "3 passed in 0.1s\n", True, "3 passed in 0.1s"),
    ("./run.sh", "3 passed in 0.1s\n", True, "3 passed in 0.1s"),
    ("pytest -q > log", "[exited with code 0]\n", True, None),
    ("pytest -q > log", "[exited with code 1]\n", False, None),
    ("pytest -q > log; ls", "[exited with code 0]\n", None, None),
    ("pytest -q > log", "[exited with code 144]\n", None, None),
    ("pytest -q > log", "[killed]\n", None, None),
    ("pytest -q > log", "", None, None),
])
def test_tests_in_the_background_end_in_their_kept_output(home, out, command, output, passed, told):
    session = home.session()
    session.main.prompt("Go")
    made, = session.main.reply(call("Bash", command=command, run_in_background=True))
    session.main.result(made, "Command running in background with ID: b1", structured={"backgroundTaskId": "b1"})
    session.task_output("b1", output)
    run, = facts.compute(derive(home, out))["tests"]
    assert (run["passed"], run["said"]) == (passed, told)


def test_an_output_that_was_too_long_is_read_to_its_end(home, out):
    main = home.session().main
    main.prompt("Go")
    made, = main.reply(call("Bash", command="pytest"))
    main.persisted(made, "watering\n" * 5000 + "1 failed, 2 passed in 0.1s\n")
    run, = facts.compute(derive(home, out))["tests"]
    assert (run["passed"], run["said"]) == (False, "1 failed, 2 passed in 0.1s")


def test_tests_that_were_interrupted_did_not_fail(home, out):
    main = home.session().main
    main.prompt("Go")
    run(main, "pytest", "...", error=True, structured={"interrupted": True})
    assert [one["passed"] for one in facts.compute(derive(home, out))["tests"]] == [None]


@pytest.mark.parametrize("command, output, error", [
    ("ls beds | xargs -Q 4 pytest -q", "xargs: illegal option -- Q", "error"),
    ("cat list | xargs -P 6 pytest -q; ls", "xargs: command line cannot be assembled, too long\nlist", ""),
    ("cat list | xargs -P 6 -I{} sh -c 'pytest -q {}'; ls", "xargs: command line cannot be assembled, too long\nlist", ""),
    ("pytest -q", "zsh: command not found: pytest", "error"),
    (".venv/bin/pytest -q", "(eval):1: no such file or directory: .venv/bin/pytest", "error"),
    ("python3 -m pytest -q", "/usr/bin/python3: No module named pytest", "error"),
    ("uv run pytest", "error: Failed to spawn: `pytest`\n  Caused by: No such file or directory", "error"),
    ("npm test", 'npm error Missing script: "test"', "error"),
    ("make test", "make: *** No rule to make target `test'.  Stop.", "error"),
])
def test_tests_that_never_started(home, out, command, output, error):
    assert shell(home, out, (command, output, *filter(None, [error])))["tests"] == []


def test_only_one_of_two_ways_to_run_the_tests_was_there(home, out):
    run, = shell(home, out, ("pytest || python -m pytest", "zsh: command not found: pytest\n3 passed in 0.1s"))["tests"]
    assert (run["passed"], run["said"]) == (True, "3 passed in 0.1s")


def test_colours_do_not_hide_how_tests_ended(home, out):
    run, = shell(home, out, ("pytest", "\x1b[31m\x1b[1m1 failed\x1b[0m, \x1b[32m2 passed\x1b[0m\x1b[31m in 0.1s\x1b[0m"))["tests"]
    assert (run["passed"], run["said"]) == (False, "1 failed, 2 passed in 0.1s")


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


HASH = "3c854e62a8803b78cbf811b99232d217274883a3"


@pytest.mark.parametrize("command, output, made", [
    ("git commit -q -m 'Plant beans'; git log --stat -1",
     f"commit {HASH}\nAuthor: Ann <ann@example.test>\nDate:   Fri Mar 14 09:00:00 2031\n\n    Plant beans\n\n bed | 2 +-",
     [(HASH, "Plant beans")]),
    ("git commit -qm Plant && git commit -qm Dig; git log -2",
     f"commit {HASH}\nAuthor: Ann\n\n    Dig\n\ncommit {HASH[::-1]}\nAuthor: Ann\n\n    Plant", [(HASH[::-1], "Plant"), (HASH, "Dig")]),
    ("git commit -qm 'Plant beans'; git log -1 --format='%h %an%n%B' --stat", "1a2b3c4 Ann\nPlant beans\n\n bed | 2 +-",
     [("1a2b3c4", "Plant beans")]),
    ("git commit -qm 'Plant beans' && git log -1 --format='%h %an <%ae>' && git push -q", "1a2b3c4 Ann <ann@example.test>",
     [("1a2b3c4", "Plant beans")]),
    ("git commit -qm 'Plant beans'; git rev-parse --short HEAD", "1a2b3c4", [("1a2b3c4", "Plant beans")]),
    ("git rev-parse HEAD; git commit -qm 'Plant beans'", HASH, [(None, "Plant beans")]),
    ("git rev-parse HEAD; git commit -qm 'Plant beans'; git log -1 --format=%s%n%h | tail -1", f"{HASH}\n1a2b3c4", [(None, "Plant beans")]),
    ("git commit -qm 'Plant beans'; git log -1 --format=%h other", "1a2b3c4", [(None, "Plant beans")]),
    ("git commit -qm 'Plant beans'; git log -1 --format=%h > last; cat beds", "1a2b3c4", [(None, "Plant beans")]),
    ("git commit -qm 'Plant beans'; git log -3", "1a2b3c4 Dig\n" + "\n" * 20 + "Plant beans", [(None, "Plant beans")]),
])
def test_the_hash_of_a_quiet_commit_that_a_log_printed(home, out, command, output, made):
    assert [(one["hash"], one["subject"]) for one in shell(home, out, (command, output))["commits"]] == made


@pytest.mark.parametrize("command, output, made", [
    ('../ship.sh "Plant beans" bed peas', "1a2b3c4 Plant beans\n 2 files changed, 10 insertions(+)", [("1a2b3c4", "Plant beans")]),
    ('../ship.sh "Plant beans" bed; git log --oneline -2', "1a2b3c4 Plant beans\n1a2b3c4 (HEAD -> main) Plant beans\n0b1c2d3 Dig",
     [("1a2b3c4", "Plant beans")]),
    ("./release 2.0", "[main 1a2b3c4] Version 2.0\n 1 file changed", [("1a2b3c4", "Version 2.0")]),
    ("git revert --no-edit HEAD", '[main 1a2b3c4] Revert "Dig"\n 1 file changed', [("1a2b3c4", 'Revert "Dig"')]),
    ('./ship.sh "Plant beans"', "0b1c2d3 Dig", []),
    ("./count.py 2 beds", "2612000292 2\n1a2b3c4 beds", []),
    ('git log --grep "Plant beans" --oneline', "1a2b3c4 Plant beans", []),
    ("cat log", "[main 1a2b3c4] Plant beans", []),
])
def test_commits_that_a_script_made(home, out, command, output, made):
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
    ("git push -q shed peas; git push shed peas:beans", "To shed\n * [new branch]      peas -> beans", ["peas", "beans"]),
    ("git push -q shed peas; git push shed peas; git push shed peas:beans",
     "Everything up-to-date\nTo shed\n * [new branch]      peas -> beans", ["peas", "beans"]),
    ("gh repo create garden --source . --push 2>&1 | tail -2", " * [new branch]      HEAD -> main\nbranch 'main' set up", ["main"]),
    ("gh repo create garden", " * [new branch]      HEAD -> main", []),
    ("./send-it", "To example.test:garden.git\n   1a2b3c4..2b3c4d5  main -> main\n * [new tag]  v2 -> v2\nDone", ["main", "v2"]),
    ("./fetch-it", "From example.test:garden\n   1a2b3c4..2b3c4d5  main -> origin/main", []),
    ("git fetch; cat sent", "To example.test:garden.git\n   1a2b3c4..2b3c4d5  main -> main", []),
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
