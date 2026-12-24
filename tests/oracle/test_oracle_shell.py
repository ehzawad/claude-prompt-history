"""The oracle's reading of shell commands: what is a commit, a push or a test run, and how many there were."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from called import misquoted
from deeds import after, of_command, outcome
from running import MANY, commands
from shell import UNKNOWN, Unreadable

SURE = {
    "git commit -m one": (1, 0, 0),
    "cd place && git -C . -c user.name=x commit -qm one && git push -q": (1, 1, 0),
    "A=1 git commit -q -m one; git push origin main; git push --tags": (1, 2, 0),
    "for n in 1 2; do git commit -q -m \"$n\"; done": (2, 0, 0),
    "for n in {1..3} x; do git commit -q -m \"$n\"; done; pytest -q": (4, 0, 1),
    "for n in $(seq 1 3); do pytest -q; done": (0, 0, 3),
    "for n in 1 2 3; do git commit -q -m one && break; sleep 0; done": (1, 0, 0),
    "for n in 1 2 3; do git commit -q -F - <<'E' && break || sleep 0; done\nsubject\nE": (1, 0, 0),
    "c() { git commit -q -m \"$1\" && git push -q; }\nc one\nc two": (2, 2, 0),
    "function c { for n in 1 2; do git commit -q -m \"$1\" && return; done; }; c one; c two; c three": (3, 0, 0),
    "if true; then :; fi; if git commit -q -m one; then echo done; fi": (1, 0, 0),
    "bash -c 'git commit -m \"in quotes\"; pytest -q'": (1, 0, 1),
    "bash <<'E'\ngit commit -m one\nE": (1, 0, 0),
    "eval \"git push\"; (git push); { git push; }": (0, 3, 0),
    "out=$(git push 2>&1) || echo no; echo `pytest -q | tail -1`": (0, 1, 1),
    "timeout 60 env X=1 pytest -q | tail -3 &": (0, 0, 1),
    "git add . \\\n  && git commit -m 'a; git push' # git push": (1, 0, 0),
    "git commit -m \"$(cat <<'E'\nA subject (one)\n\ngit push\nE\n)\"": (1, 0, 0),
    "echo 'git commit' \"git push\"; cat > f <<E\npytest -q\ngit push\nE": (0, 0, 0),
    "grep pytest f; git log --grep commit; echo pytest; ls tests": (0, 0, 0),
    "git commit --dry-run; pytest --collect-only -q; pytest --version": (0, 0, 0),
    "case x in a|b) git push;; x) git commit -m one;; esac": None,
    "[ -f nothing ] && git commit -m one; false || git push; while false; do pytest; done": None,
    "case $# in 0) x=$((1+(2*3))) y=${x:-$(git push)} ;; esac; a=(1 2); [[ a == a* && 1 ]]; git push": (0, 1, 0),
}


def bounds(text: str) -> list[tuple[int, int]]:
    return [of_command(text).counts[kind] for kind in ("Commits", "Pushes", "Test runs")]


@pytest.mark.parametrize("script", SURE)
def test_reading_a_script(script):
    expected, found = SURE[script], bounds(script)
    if expected is None:
        assert any(least < most for least, most in found)
    else:
        assert found == [(times, times) for times in expected]


@pytest.mark.skipif(not shutil.which("bash"), reason="needs bash")
@pytest.mark.parametrize("script", SURE)
def test_bash_agrees(script, tmp_path):
    """The same scripts in a real shell, with programs in place of git and pytest that only write down their names."""
    for name in ("git", "pytest"):
        stub = tmp_path / "bin" / name
        stub.parent.mkdir(exist_ok=True)
        stub.write_text(f"""#!/bin/sh
for word in {name} "$@"; do
  case $word in commit|push|pytest) first=$word; break;; log) exit;; esac
done
case " $* " in *" --dry-run "*|*" --collect-only "*|*" --version "*) exit;; esac
echo "$first" >> "{tmp_path}/log"
""")
        stub.chmod(0o755)
    for name in ("timeout", "seq"):
        if not shutil.which(name):
            (tmp_path / "bin" / name).write_text('#!/bin/sh\nshift; exec "$@"\n')
            (tmp_path / "bin" / name).chmod(0o755)
    (tmp_path / "work/place").mkdir(parents=True)
    subprocess.run(["bash", "-c", f"{script}\nwait"], cwd=tmp_path / "work", timeout=20, capture_output=True,
                   env={"PATH": f"{tmp_path}/bin:/usr/bin:/bin", "HOME": str(tmp_path)})
    ran = Path(tmp_path / "log").read_text().split() if (tmp_path / "log").exists() else []
    for word, (least, most) in zip(("commit", "push", "pytest"), bounds(script)):
        assert least <= ran.count(word) <= most, word


@pytest.mark.parametrize("command, sure", [
    ("$PY -W error -m pytest -q", True), ("/x/bin/python3.14 -m unittest", True), ("npx -y vitest run a", True),
    ("uv run --with pytest --python 3.13 pytest -q", True), ("npm run test:unit", True), ("swift test", True),
    ("xcodebuild -scheme A test", True), ("go test ./...", True), ("node --test", True), ("make check", True),
    ("npm --prefix web test", True), ("npm run --prefix web test:unit -- --run", True), ("npm test --prefix web", True),
    ("env -u A npm --prefix web --loglevel=error test", True), ("yarn workspace web test", True),
    ("cargo --config test.toml test", True), ("go -C web test ./...", True), ("npm --unheard-of web test", False),
    ("docker exec box pytest -q", False), ("./test-all.sh", False), ("python tests/test_all.py", False),
    ("./box.sh bash -lc 'cd x && pytest -q'", False)])
def test_what_runs_tests(command, sure):
    assert bounds(command)[2] == (int(sure), 1)


@pytest.mark.parametrize("command", [
    "uv pip install pytest", "npm run build", "npm install", "make", "swift build", "python -m venv x", "cat test_a.py",
    "npm --prefix test install", "yarn --cwd test build", "go -C test build", "npm --prefix web run build -- test",
    "python -c 'import pytest; print(1)'", "ps | grep 'pytest-of'", "git checkout test", "rm -r tests"])
def test_what_does_not(command):
    assert bounds(command)[2] == (0, 0)


@pytest.mark.parametrize("command, away", [
    ("pytest -q", False), ("pytest -q 2>&1 | tail -1", False), ("pytest -q 2>/dev/null", False),
    ("pytest -q > log", True), ("pytest -q &> log", True), ("pytest -q 1>>log 2>&1", True), ("pytest | tail > log", True),
    ("(cd x; pytest -q) > log", True), ("for n in 1 2; do pytest; done >| log", True),
    ("pytest >&2; ls > log", False)])
def test_where_the_output_of_tests_goes(command, away):
    assert of_command(command).away == away


@pytest.mark.parametrize("command, printed, expected", [
    ("./all-of-it", "== 2 passed in 1.2s ==", (0, 0, 1)), ("make release", "** TEST SUCCEEDED **", (0, 0, 1)),
    ("python run.py", "a: 1 failed, 2 passed in 1.2s", (0, 0, 1)), ("python run.py", "2 passed", (0, 0, 0)),
    ("cat log", "2 passed in 1.2s", (0, 0, 0)), ("/bin/cat log", "2 passed in 1.2s", (0, 0, 0)),
    ("./ship 'A long subject'", "abc1234 A long subject", (1, 0, 0)), ("./ship", "abc1234 A long subject", (0, 0, 0)),
    ("./ship 'A long subject'", "abc1234 Another subject", (0, 0, 0)), ("./ship a", "[main abc1234] a", (1, 0, 0)),
    ("./ship", "   1..2  a -> a\n   3..4  b -> b", (0, 2, 0)), ("git log", "abc1234 A long subject", (0, 0, 0))])
def test_what_a_script_may_have_done(command, printed, expected):
    done = after(of_command(command), printed, False, False)
    assert [done.counts[kind] for kind in ("Commits", "Pushes", "Test runs")] == [(0, most) for most in expected]


def test_cut_and_strange_scripts_are_unreadable_at_worst():
    for script in [*SURE, "f() { f; f; }; f", "eval eval eval eval git push", "((", "$(" * 5000, "case", "`"]:
        for end in range(0, len(script), 1 if len(script) < 500 else 4999):
            assert all(least <= most for least, most in bounds(script[:end]))


def test_loops_of_unknown_length_and_scripts_nobody_can_read():
    assert bounds("for f in *.txt; do git commit -m \"$f\"; done")[0] == (0, MANY)
    assert bounds('for f in "$a" "$b"; do git push; done')[1] == (2, 2)
    assert bounds("git commit -m 'an open quote") == [(0, MANY)] * 3
    with pytest.raises(Unreadable):
        commands("if git push; then")


@pytest.mark.parametrize("command, subject", [
    ("git commit -am 'One line' -m 'More'", "One line"), ("git commit --message='One line'", "One line"),
    ("git commit -m \"cost \\$5\"", "cost $5"), ("git commit -m \"$words\"", UNKNOWN), ("git commit --amend", UNKNOWN),
    ("git commit -m \"$(cat <<'E'\nDon't lose `this` and $that\n\nBody\nE\n)\"", "Don't lose `this` and $that"),
    ("git commit -F - <<E\nFor $that\nE", f"For {UNKNOWN}"), ("git commit -F message.txt", UNKNOWN)])
def test_subjects(command, subject):
    assert of_command(command).subjects == [subject]


@pytest.mark.parametrize("command, names", [
    ("git push origin main", ["main"]), ("git push -q", [UNKNOWN]), ("git push -u origin", [UNKNOWN]),
    ("git -C x push -q origin a b", ["a", "b"]), ("git push origin +a:refs/heads/b", ["b"]),
    ("git push -o ci.skip origin :old", ["old"]), ("git push origin HEAD", ["HEAD", UNKNOWN]),
    ("git push origin HEAD:topic", ["topic"]), ("git push origin \"$name\"", [UNKNOWN, UNKNOWN])])
def test_branches_that_a_push_names(command, names):
    assert of_command(command).branches == [names]


@pytest.mark.parametrize("command, printed, how, expected", [
    ("git commit -q -m a", "", "", [(1, 1), (0, 0), (0, 0)]),
    ("git commit -q -m a; git push -q", "nothing to commit, working tree clean", "", [(0, 1), (1, 1), (0, 0)]),
    ("git push 2>&1 | tail -1", "Everything up-to-date", "", [(0, 0), (0, 1), (0, 0)]),
    ("git push 2>&1 | tail -4", " ! [rejected]   main -> main (fetch first)", "", [(0, 0), (0, 1), (0, 0)]),
    ("git commit -m a && git push && pytest", "[main (root-commit) abc1234] a\n1 failed in 0.1s", "failed",
     [(1, 1), (0, 1), (1, 1)]),
    ("cd nowhere && pytest -q", "cd: no such file or directory: nowhere", "failed", [(0, 0), (0, 0), (0, 1)]),
    ("git cherry-pick abc", "[main abc1234] a", "", [(1, 1), (0, 0), (0, 0)]),
    ("git cherry-pick a b", "[main abc1234] a\n[main abc1235] b\n[main abc1234] a", "", [(2, 2), (0, 0), (0, 0)]),
    ("git log", "[main abc1234] a", "", [(0, 0)] * 3), ("cat log", "3 passed", "", [(0, 0)] * 3),
    ("python -m pytest", "No module named pytest", "", [(0, 0), (0, 0), (0, 1)]),
    ("pytest -q; git push", "Command running in background", "background", [(0, 0), (0, 1), (1, 1)])])
def test_what_the_output_says(command, printed, how, expected):
    done = after(of_command(command), printed, how == "failed", how == "background")
    assert [done.counts[kind] for kind in ("Commits", "Pushes", "Test runs")] == expected


@pytest.mark.parametrize("printed, expected", [
    ("....\n4 passed in 0.10s", "passed"), ("== 1 failed, 3 passed, 2 warnings in 61.02s (0:01:01) ==", "failed"),
    ("1 error in 0.2s", "failed"), ("5 passed, 0 failed in 1s", "passed"), ("2 skipped in 0.1s", None),
    ("1 failed in 0.1s\n1 passed in 0.1s", None), ("It said 4 passed in 0.1s", None), ("ok", None)])
def test_outcome_that_pytest_states(printed, expected):
    assert outcome(printed) == expected


@pytest.mark.parametrize("printed, runs, expected", [
    ("1 passed in 1s\n2 passed in 1s", 2, "passed"), ("1 passed in 1s\n2 failed in 1s", 2, "failed"),
    ("1 passed in 1s\n2 failed in 1s", 3, None), ("1 passed in 1s", 0, None)])
def test_outcome_of_several_runs(printed, runs, expected):
    assert outcome(printed, runs) == expected


@pytest.mark.parametrize("cell, printed, runs, wrong", [
    ("4 passed in 0.1s", "..\n4 passed in 0.1s\nDone", 1, None), ("4 passed", "4 passed in 0.1s", 1, None),
    ("4 passed", "14 passed", 0, "cut inside a word"), ("4 passed", "4 passedly", 0, "cut inside a word"),
    ("4 passed in 0.1", "4 passed in 0.12s", 1, "cut inside a word"),
    ("4 passed in 0\u2026", "4 passed in 0.12s", 1, None),
    ("5 passed", "4 passed in 0.1s", 1, "the call does not say so"),
    ("1 passed in 1s \u00b7 2 passed in 1s", "1 passed in 1s\n2 passed in 1s", 2, None),
    ("1 passed in 1s", "1 passed in 1s\n2 passed in 1s", 2, "leaves out a line with counts"),
    ("1 passed in 1s", "1 passed in 1s\n1 passed in 1s", 2, None),
    ("2 failed in 1s", "1 passed in 1s\n2 failed in 1s\n3 passed in 1s", 3, None),
    ("2 failed in 1s", "1 failed in 1s\n2 failed in 1s\n3 passed in 1s", 3, "leaves out a line with counts"),
    ("1 passed in 1s", "1 passed in 1s\n2 failed in 1s", 1, "leaves out lines of unknown runs"),
    ("2 passed in 1s \u00b7 1 passed in 1s", "1 passed in 1s\n2 passed in 1s", 2, "in another order"),
    ("1 passed in 1s \u00b7 2 pass\u2026", "1 passed in 1s\n2 passed in 1s\n3 passed in 1s", 3, None),
    ("1 passed in 1s \u00b7 3 pass\u2026", "1 passed in 1s\n2 passed in 1s\n3 passed in 1s", 3,
     "leaves out a line with counts"),
    ("see 3 failed there", "4 passed in 1s\nsee 3 failed there", 1, "leaves out a line with counts"),
    ("key [redacted:key] of 4 passed", "key abc of 4 passed", 0, None),
    ("key [redacted:key] of 5 passed", "key abc of 4 passed", 0, "the call does not say so")])
def test_quoting_the_lines_with_counts(cell, printed, runs, wrong):
    assert misquoted(cell, printed, runs) == wrong
