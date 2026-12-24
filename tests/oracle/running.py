"""Which commands a shell script runs, and how often, as far as its text says.

`git commit` inside quotes, a comment or a here-document is no commit, and one inside a loop, a function or
`bash -c '...'` is.
"""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass, replace

from shell import Script, Unreadable, Word

MANY = 10 ** 6
ASSIGNED = re.compile(r"[A-Za-z_]\w*(?:\[[^\]]*\])?\+?=")
SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}
# Commands that run another one: the options of theirs that take a value, and how many words come before it.
WRAPPERS = {"sudo": ("-u -g -C -h -p", 0), "env": ("-u -C -S", 0), "time": ("-f -o", 0), "nice": ("-n", 0),
            "nohup": ("", 0), "timeout": ("-k -s", 1), "gtimeout": ("-k -s", 1), "command": ("", 0),
            "builtin": ("", 0), "exec": ("-a", 0), "caffeinate": ("-t -w", 0), "stdbuf": ("-i -o -e", 0),
            "arch": ("", 0), "xcrun": ("--sdk --toolchain", 0), "npx": ("-p --package", 0), "bunx": ("", 0),
            "xargs": ("-n -P -I -L -d -s -E -J -R", 0)}
RUNNERS = {("uv", "run"), ("uvx",), ("poetry", "run"), ("pipenv", "run"), ("pdm", "run"), ("hatch", "run"),
           ("rye", "run"), ("pnpm", "exec"), ("pnpm", "dlx"), ("npm", "exec"), ("yarn", "exec"), ("yarn", "dlx"),
           ("bundle", "exec"), ("coverage", "run")}
RUNNER_OPTIONS = set("--with --with-requirements --with-editable --python -p --extra --group --only-group --env-file "
                     "--directory --project --package --index-url --from --source -C --rcfile".split())
ASKING = {"[", "[[", "((", "test", "false"}
SAYING = {"echo", "printf", "grep", "rg"}
# Programs that run another one in a box of its own.
ELSEWHERE = {"docker", "podman", "kubectl", "docker-compose"}
LEAVES = {"break", "return", "exit", "continue"}


@dataclass(slots=True)
class Ran:
    """A command with the least and the greatest number of times it ran, if nothing failed on the way to it."""
    words: list[str]
    least: int
    most: int
    given: str | None = None
    # Whether what it prints goes to a file and not into the result of the call.
    away: bool = False


def commands(text: str) -> list[Ran]:
    """The commands of a script in order, those of its functions where they are called."""
    return list(Walk().walk(Script(text).whole(), 1, 1))


def times(items: list[Word] | None) -> int | None:
    """How often a loop over these words turns, or None when only the shell knew."""
    count = 0
    for item in items if items is not None else [Word(several=True)]:
        numbers = re.fullmatch(r"\{(-?\d+)\.\.(-?\d+)\}", item.text) if item.bare else None
        match item.inner:
            case [[("chain", [(_, ("pipe", [("run", [Word(text="seq"), *limits], _)], _))])]]:
                numbers = re.fullmatch(r"(?:(\d+) )?(\d+)", " ".join(word.text for word in limits))
        if numbers:
            count += abs(int(numbers[2]) - int(numbers[1] or 1)) + 1
        elif item.several or item.bare and re.search(r"[*?\[{]", item.text):
            return None
        else:
            count += 1
    return count


def leaves(node) -> bool:
    """Whether a loop with this in it may end before its last turn."""
    if isinstance(node, Word):
        return False
    if isinstance(node, tuple) and node[0] == "run":
        return bool(node[1]) and node[1][0].text in LEAVES
    return isinstance(node, (list, tuple)) and any(leaves(item) for item in node)


class Walk:
    """Follows a script that was read, with how often each part of it ran."""

    def __init__(self) -> None:
        self.functions: dict[str, tuple] = {}
        # Functions that are being followed: one that calls itself is not followed again.
        self.inside: list[str] = []

    def walk(self, node, least: int, most: int, around: tuple[int, int] | None = None):
        """`around` is how often the innermost loop itself ran."""
        around = around or (least, most)
        if isinstance(node, list):
            for item in node:
                yield from self.walk(item, least, most, around)
            return
        kind, *parts = node
        if kind == "chain":
            yield from self.chain(parts[0], least, most, around)
        elif kind == "pipe":
            *_, last = parts[0]
            away = last[0] == "away" or last[0] == "run" and last[2].away
            for item in parts[0]:
                yield from self.sent_away(self.walk(item, least, most, around), away)
        elif kind == "away":
            yield from self.sent_away(self.walk(parts[0], least, most, around), True)
        elif kind == "group":
            yield from self.walk(parts[0], least, most, around)
        elif kind == "if":
            yield from self.walk(parts[0][0], least, most, around)
            for item in [*parts[0][1:], *parts[1]]:
                yield from self.walk(item, 0, most, around)
        elif kind == "for":
            turns = times(parts[0])
            for item in parts[0] or []:
                yield from self.within(item, least, most)
            lowest = 0 if turns is None else min(turns, 1) if leaves(parts[1]) else turns
            yield from self.walk(parts[1], least * lowest, min(most * (MANY if turns is None else turns), MANY),
                                 (least * min(lowest, 1), most))
        elif kind == "while":
            yield from self.walk(parts[0], least, MANY, (least, most))
            yield from self.walk(parts[1], 0, MANY, (0, most))
        elif kind == "case":
            yield from self.walk([item for body in parts[0] for item in body], 0, most, around)
        elif kind == "function":
            self.functions[parts[0]] = parts[1]
        elif kind == "run":
            yield from self.run(*parts, least, most)

    @staticmethod
    def sent_away(found, away: bool):
        return (replace(ran, away=True) if away else ran for ran in found)

    def chain(self, parts: list, least: int, most: int, around: tuple[int, int]):
        for place, (sign, part) in enumerate(parts):
            if sign == "||" or sign == "&&" and is_test(parts[place - 1][1]):
                least, around = 0, (0, around[1])
            # What a loop is left after, when it went well, went well once.
            later = itertools.takewhile(lambda item: item[0] == "&&", parts[place + 1:])
            last = any(leaves(item) for _, item in later)
            yield from self.walk(part, *(min(least, around[0]), around[1]) if last else (least, most), around)

    def within(self, word: Word, least: int, most: int):
        for inner in word.inner:
            yield from self.walk(inner, least, most)

    def run(self, words: list[Word], given: list[str], least: int, most: int):
        for word in words:
            yield from self.within(word, least, most)
        texts = [word.text for word in words]
        while texts and ASSIGNED.match(texts[0]):
            texts.pop(0)
        texts = unwrapped(texts)
        if not texts:
            return
        if texts[0] in self.functions and texts[0] not in self.inside:
            self.inside.append(texts[0])
            yield from self.walk(self.functions[texts[0]], least, most)
            self.inside.pop()
            return
        yield Ran(texts, least, most, given[-1] if given else None, given.away)
        script, sure = passed_on(texts, given)
        if script is not None:
            try:
                yield from self.walk(Script(script).whole(), least * sure, most)
            except Unreadable:
                pass


def is_test(pipeline: tuple) -> bool:
    """A command that is asked and not told: it says no without anything having gone wrong."""
    _, parts, turned = pipeline
    kind, *rest = parts[-1]
    texts = [word.text for word in rest[0]] if kind == "run" else []
    return turned or bool(texts) and (texts[0] in ASKING or bool({"-q", "--quiet"} & set(texts[1:])) and
                                      (texts[0].endswith("grep") or texts[0] == "git" and "diff" in texts))


def unwrapped(words: list[str]) -> list[str]:
    """The command that `timeout 60 uv run ...` and the like run."""
    while words:
        name = words[0].rpartition("/")[2]
        runner = next((runner for runner in RUNNERS if (name, *words[1:len(runner)]) == runner), None)
        if name in WRAPPERS:
            options, before = WRAPPERS[name]
            rest = after_options(words[1:], set(options.split()))[before:]
        elif runner:
            rest = after_options(words[len(runner):], RUNNER_OPTIONS)
        else:
            return words
        while rest and ASSIGNED.match(rest[0]):
            rest = after_options(rest[1:], set())
        words = rest
    return words


def after_options(words: list[str], with_value: set[str]) -> list[str]:
    while words and words[0].startswith("-") and words[0] != "-":
        words = words[2 if words[0] in with_value else 1:]
    return words


def passed_on(words: list[str], given: list[str]) -> tuple[str | None, bool]:
    """A script that this command hands to a shell, and whether that shell is sure to run it."""
    names = [word.rpartition("/")[2] for word in words]
    if names[0] == "eval":
        return " ".join(words[1:]), True
    if names[0] == "ssh":
        rest = after_options(words[1:], set("-i -p -l -o -F -J -L -R -D -W -b -c -m".split()))
        return " ".join(rest[1:]) or None, True
    if names[0] in SHELLS and given and all(word.startswith("-") and not word.endswith("c") for word in words[1:]):
        return given[-1], True
    for place, (name, flag) in enumerate(zip(names, words[1:])):
        # `docker exec box bash -c '...'`, or a program of the user's own that does the like.
        if name in SHELLS and re.fullmatch(r"-\w*c", flag) and len(words) > place + 2 and names[0] not in SAYING:
            return words[place + 2], not place or names[0] in ELSEWHERE
    return None, False
