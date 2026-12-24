"""Commits, pushes and test runs: what a shell command and what it printed say about them.

Quiet commits and pushes print nothing and tests are often cut to their last line, so the command decides whether
there was one, and the output whether it came to nothing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace

from running import ELSEWHERE, MANY, Ran, commands
from shell import UNKNOWN, Unreadable

PRINTED = re.compile(r"^\[[^\]\n]{1,200} ([0-9a-f]{7,40})\] (.*)", re.M)
SENT = re.compile(r"^ [ *+=-] ?(?:[0-9a-f]+\.{2,3}[0-9a-f]+|\[new [^\]\n]+\]|\[deleted\]) +(\S+)(?: -> (\S+))?", re.M)
# The last line of pytest, the only one whose words are sure to be the outcome.
SUMMARY = re.compile(r"^(?:=+ )?(\d+ [a-z]+(?:, \d+ [a-z]+)*) in [\d.]+s\b", re.M)
# Counts that a script printed among other words, and the last lines of other programs.
COUNTED = re.compile(r"\b\d+ (?:passed|failed|errors?|skipped|deselected|xfailed|xpassed)\b[^\n]* in [\d.]+s\b"
                     r"|^\*\* TEST (?:SUCCEEDED|FAILED) \*\*|^ *Tests  +\d+ \w+", re.M)
LOGGED = re.compile(r"^([0-9a-f]{7,40}) (\S.*)", re.M)
LONG_ENOUGH = 12
FAILED = re.compile(r"\b[1-9]\d* (?:failed|errors?)\b")
TESTED = re.compile(r"\b\d+ (?:passed|failed|errors?|skipped|deselected)\b|\bRan \d+ tests?\b|\bno tests ran\b"
                    r"|^\*\* TEST |^Test (?:Suite|Case) |^(?:FAILED|PASS|FAIL)\b", re.M)
CAME_TO_NOTHING = {
    "Commits": re.compile(r"nothing to commit|nothing added to commit|no changes added to commit|^(?:error|fatal): ",
                          re.M),
    "Pushes": re.compile(r"^ ! \[|failed to push|^Everything up-to-date|^(?:error|fatal): ", re.M),
    "Test runs": re.compile(r"No module named '?(?:pytest|unittest)|command not found|No such file or directory")}
ONLY_ASKED = set("--dry-run --help -h --version -V --collect-only --co --fixtures --markers --list --listTests "
                 "--list-tests --showConfig".split())
# Programs that do nothing but run tests, and words after others that make them do it.
TESTERS = set("pytest py.test vitest jest mocha ava tox nox ctest rspec phpunit bats nosetests nextest pest".split())
TESTING = {"swift": "test", "go": "test", "cargo": "test nextest", "deno": "test", "bun": "test", "dotnet": "test",
           "flutter": "test", "dart": "test", "mix": "test", "rake": "test spec", "rails": "test", "sbt": "test",
           "make": "test tests check", "just": "test tests", "npm": "test t", "pnpm": "test t", "yarn": "test",
           "playwright": "test", "cypress": "run", "mvn": "test verify", "gradle": "test check", "ng": "test",
           "gradlew": "test check", "xcodebuild": "test test-without-building", "node": "--test", "manage.py": "test"}
# Options that take the next word, which is then not the subcommand it stands in front of.
WITH_VALUE = {
    "npm": "--prefix -C --workspace -w --loglevel --cache --registry --userconfig", "yarn": "--cwd",
    "pnpm": "--dir -C --filter -F --loglevel --reporter", "bun": "--cwd --filter -F --env-file --config -c",
    "go": "-C", "cargo": "-C -Z --manifest-path --config --color", "flutter": "-d --device-id", "rake": "-f --rakefile"}
PUSH_WITH_VALUE = set("-o --push-option --repo --receive-pack --exec".split())
INTERPRETER = re.compile(r"python[\d.]*|node|bash|sh|zsh|ruby|perl|php|deno|bun|tsx")
NAMED_LIKE_TESTS = re.compile(r"(?:^|[-_./])(?:tests?|specs?|checks?)(?=$|[-_./])|\w[Tt]ests?\b")
GIT_OPTIONS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env"}


@dataclass(slots=True)
class Deeds:
    """(at least, at most) of each kind, and the first line of each commit message, with UNKNOWN in it."""
    counts: dict[str, tuple[int, int]] = field(default_factory=dict)
    subjects: list[str] = field(default_factory=list)
    # The branches each push names, with UNKNOWN for what it leaves to git or to a variable.
    branches: list[list[str]] = field(default_factory=list)
    # The kinds of which a command certainly was one, whether it ran or not.
    sure: set[str] = field(default_factory=set)
    # The words given to programs of someone's own, which may do anything.
    programs: list[str] = field(default_factory=list)
    # Whether a run of tests wrote to a file, so that a line of counts in the output may be about something else.
    away: bool = False


def of_command(text: str) -> Deeds:
    done = Deeds({kind: (0, 0) for kind in CAME_TO_NOTHING})
    try:
        found = commands(text)
    except (Unreadable, RecursionError):
        return Deeds({kind: (0, MANY) for kind in CAME_TO_NOTHING})
    for ran in found:
        kind, sure = kind_of(ran.words)
        if not kind and is_program(ran.words):
            done.programs += ran.words
        done.away |= kind == "Test runs" and ran.away
        if kind:
            least, most = done.counts[kind]
            done.counts[kind] = least + ran.least * sure, min(most + ran.most, MANY)
            done.sure |= {kind} if sure else set()
        if kind == "Commits":
            done.subjects.append(subject(ran))
        elif kind == "Pushes":
            done.branches.append(branches(ran.words))
    return done


def kind_of(words: list[str]) -> tuple[str, bool]:
    """Which of the kinds a command is, and whether that is sure."""
    name = words[0].rpartition("/")[2]
    if ONLY_ASKED & set(words[1:]):
        return "", False
    if name == "git":
        rest = words[1:]
        while rest and rest[0].startswith("-"):
            rest = rest[2 if rest[0] in GIT_OPTIONS else 1:]
        kind = {"commit": "Commits", "push": "Pushes", "cherry-pick": "Commits", "revert": "Commits"}.get(
            rest[0] if rest else "", "")
        # The last two stop at a conflict or on request, so only the line that git prints proves a commit.
        return kind, rest[:1] in (["commit"], ["push"])
    if name == "gh" and words[1:3] == ["repo", "create"] and "--push" in words:
        return "Pushes", False
    if runs_tests(words):
        return "Test runs", True
    if may_run_tests(words) or name in ELSEWHERE and any(runs_tests(words[at:]) for at in range(1, len(words))) \
            or UNKNOWN in name and len(words) > 1 and runs_tests(words[1:]) \
            or name.endswith((".sh", ".py", ".mjs", ".js", ".ts")) and NAMED_LIKE_TESTS.search(name) \
            or INTERPRETER.fullmatch(name) and any(NAMED_LIKE_TESTS.search(word) for word in words[1:3]
                                                   if not re.search(r"[\s;]", word)):
        return "Test runs", False
    return "", False


def is_program(words: list[str]) -> bool:
    folder, _, name = words[0].rpartition("/")
    return bool(folder) and not folder.endswith("/bin") or UNKNOWN in name or name in TESTING \
        or bool(INTERPRETER.fullmatch(name) or re.search(r"\.(?:sh|py|mjs|js|ts)$", name))


def without_options(words: list[str], with_value: set[str]) -> list[str]:
    """The words that are neither an option nor the value of one. With `--test` node runs tests, so that one stays."""
    return [word for before, word in zip(["", *words], words)
            if before not in with_value and (word == "--test" or not word.startswith("-"))]


def may_run_tests(words: list[str]) -> bool:
    """`tool --option X test`, where nobody here knows whether X belongs to the option."""
    name = words[0].rpartition("/")[2]
    wanted, rest = set(TESTING.get(name, "").split()), without_options(words[1:], set())
    return words[1:2] != rest[:1] and bool(wanted & set(rest[1:2]))


def runs_tests(words: list[str]) -> bool:
    name = words[0].rpartition("/")[2]
    rest = without_options(words[1:], set(WITH_VALUE.get(name, "").split()))
    if name == "yarn" and rest[:1] == ["workspace"]:
        rest = rest[2:]
    if "-m" in words and (re.fullmatch(r"python[\d.]*", name) or UNKNOWN in name):
        module = words[words.index("-m") + 1:][:1]
        return module in (["pytest"], ["unittest"], ["nose2"], ["tox"], ["nox"])
    if name in TESTERS:
        return True
    if name in ("npm", "pnpm", "yarn", "bun") and rest[:1] in (["run"], ["run-script"]):
        return bool(re.match(r"tests?\b", rest[1])) if len(rest) > 1 else False
    wanted = TESTING.get(name, "").split()
    return bool(set(wanted) & set(rest if name in ("xcodebuild", "make", "mvn", "gradle", "gradlew", "just")
                                  else rest[:1]))


def subject(ran: Ran) -> str:
    """The first line of the message of a `git commit`, or UNKNOWN when it stood in a file or an editor."""
    words = ran.words
    for place, word in enumerate(words):
        if word.startswith("--message="):
            message = word.partition("=")[2]
        elif word == "--message" or re.fullmatch(r"-[a-zA-Z]*m", word):
            message = words[place + 1] if place + 1 < len(words) else UNKNOWN
        elif found := re.fullmatch(r"-m(.+)", word, re.S):
            message = found[1]
        elif re.fullmatch(r"-[a-z]*F|--file", word) and words[place + 1:place + 2] == ["-"] or word == "--file=-":
            message = ran.given if ran.given is not None else UNKNOWN
        else:
            continue
        return next((line.strip() for line in message.splitlines() if line.strip()), UNKNOWN)
    return UNKNOWN


def branches(words: list[str]) -> list[str]:
    """What a `git push` names behind the repository, as it is called there."""
    given = without_options(words[words.index("push") + 1:], PUSH_WITH_VALUE) if "push" in words else []
    names = [spec.lstrip("+").rpartition(":")[2].removeprefix("refs/heads/") for spec in given[1:]]
    return [*names, *([UNKNOWN] if not names or {"HEAD", "@", ""} & set(names) or UNKNOWN in "".join(names) else [])]


def printed_commits(printed: str, given: list[str] = ()) -> dict[str, str]:
    """{hash: subject} of the commits git told of. One that it tells of again, as after an amend that changed
    nothing, is still one commit. A program that was given a subject made the commit that a log then shows with it."""
    found = {name: " ".join(words.split()) for name, words in PRINTED.findall(printed)}
    for name, words in LOGGED.findall(printed) if given else ():
        whole = next((text for text in given if len(words) >= LONG_ENOUGH and text.startswith(words.strip())), None)
        if whole and name not in found:
            found[name] = " ".join(whole.partition("\n")[0].split())
    return found


def after(done: Deeds, printed: str, failed: bool, background: bool) -> Deeds:
    """The same once the output is known: what it proves, and what it says did not happen."""
    counts = {}
    # What a program did that nobody here has read is told by the lines that only git and pytest print.
    told = {"Commits": len(printed_commits(printed, done.programs)), "Pushes": len(SENT.findall(printed)),
            "Test runs": int(bool(COUNTED.search(printed)))} if done.programs else {}
    for kind, (least, most) in done.counts.items():
        # Git prints a line for each commit. The words of tests are plain English, so there a command must be sure.
        proven = len(printed_commits(printed)) if kind == "Commits" and most else int(
            kind in done.sure and bool({"Pushes": SENT, "Test runs": TESTED}[kind].search(printed)))
        if failed or background and kind != "Test runs" or CAME_TO_NOTHING[kind].search(printed):
            least = 0
        counts[kind] = max(least, proven), max(most, proven, told.get(kind, 0))
    return replace(done, counts=counts)


def outcome(printed: str, runs: int = 1) -> str | None:
    """How the test runs of a call ended, when pytest itself says it of each."""
    found = SUMMARY.findall(printed)
    if not runs or len(found) != runs:
        return None
    if any(FAILED.search(line) for line in found):
        return "failed"
    return "passed" if all(" passed" in line for line in found) else None
