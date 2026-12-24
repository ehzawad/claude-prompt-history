"""The closing lines that test programs print, such as `3 passed in 0.1s`, found in the output of a command."""
from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field

_WORDS = r"(?:passed|failed|errors?|skipped|deselected|xfailed|xpassed|warnings?|reruns?|subtests passed)"
_COUNTS = rf"\d+ {_WORDS}(?:, \d+ {_WORDS})*"
_PYTEST = rf"(?:no tests ran|{_COUNTS}) in [\d.]+ ?s(?: \(\d[\d:]*\))?"
_IN_A_LINE = re.compile(rf"(?<![\w\"'`(])({_PYTEST})(?![\w\"'`])")
# Forms that take a whole line, with the name of the program or the part of its report that the line is.
# One that repeats a part begins another report.
_PARTS = [(program, re.compile(form)) for program, form in (
    ("jest", r"(Test Files|Test Suites|Tests):? +\d+ (?:failed|passed|skipped|todo)\b.*(?:\(\d+\)|\d+ total)"),
    ("node", r"[#ℹ] (pass|fail) \d+"),
    ("mocha", r"\d+ (passing|failing) *(?:\([\d.]+\w+\))?"),
    ("bun", r"\d+ (pass|fail)"),
    ("bun", r"(Ran) \d+ tests? across \d+ files?\..*"),
    ("unittest", r"(Ran) \d+ tests? in [\d.]+s"),
    ("unittest", r"(?:OK|FAILED)(?: \(\w+=\d+.*\))?()"),
    ("playwright", r"\d+ (passed|failed|flaky|skipped|did not run)(?: \([\d.]+\w+\))?"),
)]
# Forms of which each line is a report, however many a program prints.
_LINES = re.compile("|".join((
    r"(?:ok|FAIL)\s+\S+\s+(?:[\d.]+s\b|\(cached\)|\[[\w ]+\]).*", r"test result: (?:ok|FAILED)\. \d+ passed; .*",
    r"Summary \[ *[\d.]+s\] .*\d+ tests? run: .*", r"(?:\[\w+\] )?Tests run: \d+, Failures: \d+.*",
    r"(?:Passed|Failed)! +- Failed: +\d+, Passed: +\d+.*", r"Executed \d+ tests?, with .*\d+ failures?.*",
    r".*\bTest run with \d+ tests?\b.* (?:passed|failed) after .*", r"\*\* TEST(?: [A-Z]+)* (?:SUCCEEDED|FAILED) \*\*",
    r"\d+ (?:examples?|tests?|doctests?), .*\d+ failures?.*", r"\d+ tests completed, \d+ failed.*",
    r"OK \(\d+ tests?, \d+ assertions?\)", r"Tests: \d+, Assertions: \d+.*", r"\d+% tests passed, \d+ tests failed out of \d+",
    r"(?:ok|FAILED) \| \d+ passed.* \(.+\)", r"\d\d:\d\d \+\d+(?: [~-]\d+)*: (?:All tests passed!|Some tests failed\.)")))
_SHORT = re.compile(rf"(?:\d+ )?{_COUNTS}")  # without a time, perhaps counted by `uniq -c`

_BAD = re.compile(
    r"\b[1-9]\d* (?:tests? )?(?:failed|failing|failures?|errors?|fail)\b|\bFAIL|[#ℹ] fail [1-9]"
    r"|(?:Failed|Failures|Errors): +[1-9]|Some tests failed|^\S? ?Test run .* failed after")
_NOTHING_RAN = re.compile(r"no tests ran|(?:\d+ (?:deselected|warnings?)[, ]*)+in ")
_COLOUR = re.compile(r"\x1b\[[\d;]*m")


@dataclass
class Report:
    passed: bool | None  # None when no test ran
    said: list[str]
    sure: int  # 3: a line that only a test program prints, 2: the end of a line, 1: inside a line, 0: a line others print too
    is_one_of_many: bool = False  # each line of such a program is a report, however many it prints
    _program: str = ""
    _parts: set[str] = field(default_factory=set)

    @property
    def line(self) -> str:
        """The line that tells most: of a failure, or of the tests that passed."""
        told = [line for line in self.said if (_BAD.search(line) if self.passed is False else "pass" in line)]
        return (told or self.said)[-1]


def lines_of(output: str) -> list[str]:
    return [line.strip() for line in _COLOUR.sub("", output).splitlines()]


def reports(lines: list[str]) -> list[Report]:
    """Every report in these lines, in their order."""
    found: list[Report] = []
    for line in lines:
        for program, part, text, sure in _forms(line):
            is_bad, last = _BAD.search(text) is not None, found[-1] if found else None
            if last and part is not None and program == last._program and part not in last._parts:
                last.said.append(line)
                last._parts.add(part)
                last.passed, last.sure = bool(last.passed) and not is_bad, max(last.sure, sure)
            else:
                passed = False if is_bad else None if _NOTHING_RAN.match(text) else True
                found.append(Report(passed, [line if len(line) <= 200 else text], sure, program == "lines", program,
                                    set() if part is None else {part}))
    return found


def _forms(line: str) -> Iterator[tuple[str, str | None, str, int]]:
    """(program, part, the words of the form, how sure it is) for each form in a line."""
    bare = line.strip("= ")
    if re.fullmatch(_PYTEST, bare):
        yield "pytest", None, bare, 3
        return
    for program, form in _PARTS:
        if match := form.fullmatch(line):
            yield program, match[1], line, 3 if "(" in line or program in ("jest", "node") or match[1] == "Ran" else 0
            return
    if _LINES.fullmatch(line):
        yield "lines", None, line, 3
    elif _SHORT.fullmatch(bare):
        yield "pytest", None, bare, 0
    else:
        for match in _IN_A_LINE.finditer(line):
            yield "pytest", None, match[1], 2 if match.end() == len(line) else 1
