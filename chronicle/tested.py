"""The test runs of a session: commands that name a test program, and scripts that printed the report of one."""
from __future__ import annotations

import re
from fnmatch import fnmatch

from .bodies import dig
from .programs import READERS, STARTERS, is_script, is_tester, programs
from .ran import Ran
from .reports import Report, lines_of, reports
from .shell import Command

_BUILDERS = frozenset((
    "artisan", "bazel", "bun", "cargo", "dart", "deno", "dotnet", "flutter", "go", "gradle", "gradlew", "just", "make",
    "manage.py", "meson", "mix", "mvn", "mvnw", "ninja", "npm", "nx", "playwright", "pnpm", "rails", "rake", "sbt",
    "swift", "task", "turbo", "xcodebuild", "yarn", "zig"))
_TARGET = re.compile(r"(?::[\w:-]*:)?tests?(?:[-:_]\S*|[A-Z]\w*)?|nextest")
_NAMES_NEXT = frozenset(("-C", "-f", "-p", "-scheme", "-target", "--bin", "--package"))  # options before a name, not a target
_ONLY_ASKS = frozenset(("--help", "-h", "--version", "--collect-only", "--co", "--fixtures", "--markers", "--listTests"))

# What tells of failures where a report is missing: a test that failed, a line of an error, a sign for every test.
_FAILED_TEST = re.compile(r"(?:FAILED|ERROR|FAIL) +\S+\.\w+\b|--- FAIL: ")
_BROKEN = re.compile(r"E {3,}\S|[.sxX]*[FE][.sxXFE]* +\[ *\d+%\]$")
_ALL_DOTS = re.compile(r"[.sxX]+ +\[100%\]$")

_SEARCHERS = frozenset(("awk", "egrep", "fgrep", "gawk", "grep", "rg", "sed"))  # their first argument is no file
_NO_LOG = re.compile(
    r"\.(?:c|cc|cfg|cpp|css|go|h|hpp|html|ini|java|jsx?|json|kt|lock|md|mjs|php|py|rb|rs|sh|sql|swift|toml|tsx?|ya?ml)$")
_NO_NAME = re.compile(r"""["'(){}\[\]|\\^;,<>=\s]""")
_UNKNOWN = re.compile(r"\$(?:\w+|\{[^}]*\}|\([^)]*\))")

_Group = list[tuple[list[str], Command]]  # commands joined by pipes, each with the program it runs in the end


def tests(calls: list[Ran]) -> list[dict]:
    """One entry for each call that ran tests. `passed` is None when neither the output nor the exit code can tell, and
    `named` says whether the command names a test program."""
    return [entry for call in calls if (entry := _tested(call))]


def _tested(call: Ran) -> dict | None:
    groups: list[_Group] = []
    for one in programs(call.line):
        if groups and groups[-1][-1][1].after == "|":
            groups[-1].append(one)
        else:
            groups.append([one])
    named = [one for group in groups for one in group if _is_test(one[0])]
    runs = [group for group in groups if any(
        _is_test(words) if named else is_script(words) and _ONLY_ASKS.isdisjoint(words) for words, _ in group)]
    shown = _shown(groups, runs)
    if not named and not all(shown):  # a script need not print a report, so one beside a log is taken for that of the log
        runs = [group for group in runs if _kept(group)[1]]
        shown = _shown(groups, runs)
    if not runs:
        return None

    lines = lines_of(call.output)
    own = _own(reports(lines), shown, _expected(named, runs, shown), bool(named))
    failures, signs = [], []
    if len(own) < len(named) and all(shown):
        failures = [line for line in lines if _FAILED_TEST.match(line)]
        signs = [line for line in lines if _BROKEN.match(line)]
    # Claude Code itself notes a failure that a pipe hid.
    is_broken = bool(failures or signs) or dig(call.details, "hiddenRunFailure") == "tests"
    if not own and not is_broken and (not named or _never_started(named, call.line, lines)):
        return None

    has_failed = any(one.passed is False for one in own)
    if is_broken or has_failed:
        passed: bool | None = False
    else:
        has_passed = any(one.passed for one in own) or not own and all(shown) and any(map(_ALL_DOTS.match, lines))
        if call.succeeded is False:  # which may be the fault of what ran after the tests
            passed = False if groups[-1] is runs[-1] else has_passed or None
        else:
            passed = has_passed or bool(named and call.succeeded and all(one.decides for _, one in named)) or None
    said = _said([] if has_failed else (failures or own and signs)[-1:], own)
    return {"call": call.id, "passed": passed, "said": said, "named": bool(named)}


# --- Commands ---

def _is_test(words: list[str]) -> bool:
    if not words or not _ONLY_ASKS.isdisjoint(words):
        return False
    name, rest = words[0].partition("@")[0], words[1:]
    return is_tester(name) or name == "node" and "--test" in rest \
        or name in _BUILDERS and (name == "npm" and rest[:1] == ["t"] or any(
            _TARGET.fullmatch(word) for before, word in zip(words, rest) if before not in _NAMES_NEXT))


def _shown(groups: list[_Group], runs: list[_Group]) -> list[bool]:
    """Whose reports the output may hold, in the order of the line: True for the tests that ran, False for another log."""
    kept = [place for group in runs for place in _kept(group)[0]]
    shown = []
    for group in groups:
        if group in runs:
            shown += [] if _kept(group)[1] else [True] * max(1, sum(_is_test(words) for words, _ in group))
        elif logs := _logs(group[0][0]):
            is_own = all(any(_are_same(log, place) for place in kept) for log in logs)
            if is_own or ("1", "$(") not in group[-1][1].redirects:  # such as `--key=$(cat key)`
                shown.append(is_own)
    return shown


def _kept(group: _Group) -> tuple[list[str], bool]:
    """The files that take what a group prints, and whether it prints nothing else."""
    into = [place for _, one in group for place in one.files]
    return into + [word for words, _ in group if words[:1] == ["tee"] for word in words[1:]], bool(into)


def _logs(words: list[str]) -> list[str]:
    """The files that a command shows and that may be logs."""
    if not words or words[0] not in READERS or words[0] == "tr" or any(re.match(r"-\w*[riR]", word) for word in words[1:]):
        return []
    files = [word for word in words[1:] if not re.match(r"-|[+\d]\d*$|\s*$", word)]
    files = files[words[0] in _SEARCHERS and "-e" not in words:]
    return [file for file in files if not _NO_LOG.search(file) and not _NO_NAME.search(_UNKNOWN.sub("", file))]


def _are_same(log: str, place: str) -> bool:
    """Whether two names may be of one file. The value of a variable is not known."""
    one, other = (_UNKNOWN.sub("*", name).rsplit("/", 1)[-1] for name in (log, place))
    return fnmatch(one, other) or fnmatch(other, one)


def _never_started(named: _Group, line: str, lines: list[str]) -> bool:
    """Whether every test program was missing, or was refused by what should have started it."""
    refusals = ["missing script: ", "no rule to make target ", "no such command: "]
    refusals += [f"^{word}: " for word in {*line.split()} & STARTERS.keys()]
    for words, _ in named:
        name = re.escape(words[0])
        refusals += [rf"(?:command not found|no such file or directory): \S*{name}$", rf"no module named '?{name}\b",
                     rf"\b{name}: (?:command not found|not found|no such file)", rf"failed to spawn: \W{name}\b"]
    refused = re.compile("|".join(refusals), re.I)
    return len([line for line in lines if refused.search(line)]) >= len(named)


# --- Reports ---

def _expected(named: _Group, runs: list[_Group], shown: list[bool]) -> int | None:
    """How many reports the runs print, or None when that cannot be said."""
    is_repeated = any(one.repeats for group in runs for _, one in group) or any("xargs" in one.words for _, one in named)
    if is_repeated or not named and all(shown):
        return None
    return len(named) or len(runs)


def _own(found: list[Report], shown: list[bool], expected: int | None, is_named: bool) -> list[Report]:
    """The reports of the tests that ran, without those of older logs that the same command showed."""
    if not is_named:
        found = [one for one in found if one.sure >= 2]
    if any(one.is_one_of_many for one in found):
        expected = None
    for sure in (3, 2, 1) if expected else ():
        if len(best := [one for one in found if one.sure >= sure]) >= expected:
            found = best
            break
    if all(shown) or any(shown) and (expected is None or len(found) <= expected):
        return found
    if len(found) == len(shown):
        return [one for one, is_own in zip(found, shown) if is_own]
    if any(shown) and expected:
        before, after = shown.index(True), shown[::-1].index(True)  # logs shown before the first run and after the last
        if all(shown[before:len(shown) - after]) and not (before and after):
            return found[:expected] if after else found[-expected:]
    return []


def _said(failures: list[str], own: list[Report]) -> str | None:
    """The line that tells how the tests ended, or one of each run."""
    lines = list(dict.fromkeys((*failures, *(one.line for one in own))))
    if len(text := " · ".join(lines)) > 200:
        text = " · ".join((*failures, *(one.line for one in own if one.passed is False))) or text
    return text[:200] or None
