"""Read what a shell command runs: its commands, their words, and where the output of each goes."""
from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from itertools import takewhile

_LONG_NAME = r"\$\{(?P<long>\w+)(?::?[-=](?P<default>[^{}]*))?[^{}]*\}"  # ${STAGE:-dev}
_PIECE = re.compile(
    r"(?P<space>(?:[ \t]|\\\r?\n)+)|(?P<comment>(?<![^\s;&|()])#[^\n]*)"
    r"|(?P<document>\d?<<-?[ \t]*\\?[\"']?\w+[\"']?)|(?P<output>(?:\d|&)?>[>|&]?)|(?P<input>\d?<(?:<<|&|>)?)"
    r"|(?P<end>\n|&&|\|\||;+|\|&?|&|[()])|'(?P<single>[^']*)'|(?P<double>\")|(?P<opens>\$\(|`)"
    rf"|{_LONG_NAME}" r"|\$(?P<name>\w+)|\\(?P<escaped>.)|(?P<plain>[^\s\\'\"`$;&|<>()]+|.)", re.S)
_IN_QUOTES = re.compile(
    rf"(?P<double>\")|(?P<opens>\$\(|`)|{_LONG_NAME}" r"|\$(?P<name>\w+)|\\(?P<escaped>.)|(?P<plain>[^\\\"`$]+|.)", re.S)
_BRACES = re.compile(r"(.*?)\{([^{}]*,[^{}]*)\}(.*)", re.S)  # app/{.env,.env.local}
_VARIABLE = re.compile(rf"{_LONG_NAME}|\$(?P<name>\w+)")
_FUNCTION = re.compile(r"(?:^|[\s;&(])(?:function\s+([\w-]+)|([\w-]+)\s*\(\))\s*(?:\(\)\s*)?\{")
_ASSIGNMENT = re.compile(r"(\w+)=(.*)", re.S)
_KEYWORDS = frozenset("do then else elif if while until ! { } time".split())
_DECLARES = frozenset("export declare local readonly typeset".split())
_HEREDOC = re.compile(r"^[^\n]*<<-?\s*\\?[\"']?(\w+)[\"']?[^\n]*\n", re.M)
_SHELL = re.compile(r"\b(?:ba|da|k|z|s)?sh\b")
_SSH_WITH_VALUE = re.compile(r"-\w*[bcDEeFIiJLlmOoPpQRSWw]")  # the next word belongs to such an option
INTERPRETER = re.compile(r"\b(?:python[\d.]*|node|ruby|perl|php|deno|bun)\b")
IN_PLACE = re.compile(r"\s(?:-\w*i\b|--in-?place\b)")  # sed, perl and yq change a file
_MOST_VALUES = 100  # of a word with variables
_LONGEST_PIPE = 20
_LONGEST_VALUE = 1000  # a file has no longer name
_DEEPEST = 50


@dataclass
class Command:
    words: list[str] = field(default_factory=list)  # without quotes, with the values of variables that are known
    reads: list[str] = field(default_factory=list)  # files that are its input
    writes: list[str] = field(default_factory=list)  # files that get its output
    inner: list[Command] = field(default_factory=list)  # what runs in $(...) in its words
    is_piped: bool = False  # its input is the output of the command before it
    pipes: bool = False  # its output is the input of the next one


def commands(script: str) -> list[Command]:
    return _read(script)[0]


def variables(script: str) -> dict[str, list[str]]:
    """The values that a script gives to its variables, and to $1 and so on in its functions."""
    return _read(script)[1]


def _read(script: str) -> tuple[list[Command], dict[str, list[str]]]:
    reader = _Reader(script)
    found = reader.until("")
    functions = {name or other for name, other in _FUNCTION.findall(script)}
    if called := [one.words for one in found if one.words[:1] and one.words[0] in functions and one.words[1:]]:
        reader = _Reader(script)
        reader.values = {str(at): [words[at] for words in called if words[at:]] for at in range(1, 10)}
        found = reader.until("")
    return found, reader.values


def expanded(word: str, values: dict[str, list[str]]) -> list[str]:
    """What a word with variables or with {a,b} may be."""
    most = max((len(_given(found, values)) for found in _VARIABLE.finditer(word)), default=0)
    return [_VARIABLE.sub(lambda found: given[at % len(given)] if (given := _given(found, values)) else found[0], one)
            for one in _in_braces(word) for at in range(max(most, 1))]


def _given(found: re.Match, values: dict[str, list[str]]) -> list[str]:
    """What a variable may be: the values that are known, and what stands for it when it has none."""
    default = (found["default"] or "").strip("\"'")
    return [*values.get(found["long"] or found["name"], ()), *([default] if default else [])]


def _in_braces(word: str) -> list[str]:
    words = [word]
    while len(words) < _MOST_VALUES and len(words[0]) < _LONGEST_VALUE and (found := _BRACES.fullmatch(words[0])):
        words = [f"{found[1]}{one}{found[3]}" for one in found[2].split(",")] + words[1:]
        words.append(words.pop(0))
    return words


class _Reader:
    def __init__(self, script: str):
        self._script = script
        self._at = 0
        self._depth = 0
        self.values: dict[str, list[str]] = {}  # of variables
        self._outputs: dict[str, list[Command]] = {}  # the commands whose output a variable holds

    def until(self, closing: str) -> list[Command]:
        """The commands up to a closing bracket or backtick."""
        found, now = [], Command()
        word: list[str] | None = None  # what the word may be, more than one with the variable of a loop
        target = now.words

        def end_word() -> None:
            nonlocal word, target
            if word is not None:
                target += word
                word, target = None, now.words

        def end_command() -> None:
            end_word()
            if now.words or now.reads:
                self._remember(now, found)
                found.append(now)

        while piece := _PIECE.match(self._script, self._at):
            if piece["opens"] == closing == "`":
                self._at = piece.end()
                break
            self._at = piece.end()
            kind = piece.lastgroup
            if kind in ("space", "comment", "document"):
                end_word()
            elif kind in ("output", "input"):
                end_word()
                target = now.reads if kind == "input" else [] if piece[0][0] == "2" or piece[0][-1] == "&" else now.writes
                if piece[0].endswith("<<<"):
                    target = now.words
            elif kind == "end":
                now.pipes = piece[0] in ("|", "|&")
                end_command()
                if piece[0] == closing == ")":
                    return found
                now = Command(is_piped=now.pipes)
                target = now.words
            elif kind == "double":
                word = self._quoted(word or [""], now)
            else:
                word = self._longer(word or [""], piece, now)
                if kind == "plain" and "{" in piece[0]:
                    word = [one for start in word for one in _in_braces(start)][:_MOST_VALUES]
        end_command()
        return found

    def _quoted(self, word: list[str], now: Command) -> list[str]:
        while piece := _IN_QUOTES.match(self._script, self._at):
            self._at = piece.end()
            if piece["double"]:
                break
            word = self._longer(word, piece, now)
        return word

    def _longer(self, word: list[str], piece: re.Match, now: Command) -> list[str]:
        """A word with one more piece."""
        if piece["opens"] and self._depth < _DEEPEST:
            self._depth += 1
            now.inner += self.until(")" if piece["opens"] == "$(" else "`")
            self._depth -= 1
            return word
        name = piece["long"] or piece["name"]
        if len(now.inner) < _MOST_VALUES:
            now.inner += self._outputs.get(name, ())
        more = _given(piece, self.values) or [piece[0]] if name else [piece[piece.lastgroup]]
        if len(word) == len(more) == 1:
            start = word.pop()  # held by nothing else, a long string grows without being copied
            start += more[0]
            return [start]
        most = _MOST_VALUES if len(word[0]) < _LONGEST_VALUE else 1
        return [start + end for start in word for end in more][:most]

    def _remember(self, command: Command, before: list[Command]) -> None:
        """Take note of the variables that a command sets, and leave out what stands before its name."""
        words = command.words
        while words and words[0] in _KEYWORDS:
            del words[0]
        if words[:1] == ["for"] and words[2:3] == ["in"]:
            self.values[words[1]] = [*words[3:], *(word for one in command.inner for word in one.words)][:_MOST_VALUES]
        is_declared = bool(words) and words[0] in _DECLARES
        given = [match.groups() for match in takewhile(bool, map(_ASSIGNMENT.fullmatch, words[is_declared:]))]
        if not is_declared:
            del words[:len(given)]
        if words[:1] == ["read"] and command.is_piped:  # a line of what stands before it in the pipe
            pipe = [*takewhile(lambda one: one.is_piped, reversed(before[-_LONGEST_PIPE:]))]
            self.values[words[-1]] = [word for one in before[-len(pipe) - 1:] for word in one.words][:_MOST_VALUES]
        elif words[:1] and words[0] in ("read", "mapfile", "readarray") and command.reads:
            self._outputs[words[-1]] = [Command(["cat", *command.reads])]
        if is_declared or not words:
            self._outputs |= dict.fromkeys((name for name, _ in given), command.inner)
            values: dict[str, list[str]] = {}  # more than one of a variable with a default
            for name, value in given:
                values.setdefault(name, []).append(value[:_LONGEST_VALUE])
            self.values |= values


def parts(command: str) -> Iterator[tuple[str, bool]]:
    """The commands and, marked with True, what a heredoc gives to one of them, unless a shell runs it."""
    at = look = 0
    endless: set[str] = set()
    while start := _HEREDOC.search(command, look):
        look = start.end()
        if start[1] in endless:
            continue
        end = re.compile(rf"\n[ \t]*{start[1]}\b").search(command, look - 1)
        if not end:
            endless.add(start[1])
        elif not (_SHELL.search(start[0]) and any(_runs_input(one.words) for one in commands(start[0]))):
            yield command[at:look], False
            yield command[look:end.start()], True
            at = look = max(look, end.start())
    yield command[at:], False


def _runs_input(words: list[str]) -> bool:
    """Whether a command runs what it reads: a shell without a script or a file of its own, also behind ssh."""
    for at, word in enumerate(words):
        if _SHELL.fullmatch(word.rsplit("/", 1)[-1]):
            rest = words[at + 1:]
            if word != "ssh":
                return "-s" in rest or all(one.startswith("-") for one in rest) and "-c" not in rest
            while rest and rest[0].startswith("-"):
                del rest[:1 + bool(_SSH_WITH_VALUE.fullmatch(rest[0]))]
            return not rest[1:] or any(_runs_input(one.words) for one in commands(" ".join(rest[1:])))
    return False
