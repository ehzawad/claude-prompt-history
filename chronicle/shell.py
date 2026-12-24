"""Read what a shell command runs: its commands, their words, and where the output of each goes."""
from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from itertools import takewhile

_PIECE = re.compile(
    r"(?P<space>(?:[ \t]|\\\r?\n)+)|(?P<comment>(?<![^\s;&|()])#[^\n]*)"
    r"|(?P<document>\d?<<-?[ \t]*\\?[\"']?\w+[\"']?)|(?P<output>(?:\d|&)?>[>|&]?)|(?P<input>\d?<(?:<<|&|>)?)"
    r"|(?P<end>\n|&&|\|\||;+|\|&?|&|[()])|'(?P<single>[^']*)'|(?P<double>\")|(?P<opens>\$\(|`)"
    r"|\$\{(?P<long>\w+)[^{}]*\}|\$(?P<name>\w+)|\\(?P<escaped>.)|(?P<plain>[^\s\\'\"`$;&|<>()]+|.)", re.S)
_IN_QUOTES = re.compile(
    r"(?P<double>\")|(?P<opens>\$\(|`)|\$\{(?P<long>\w+)[^{}]*\}|\$(?P<name>\w+)|\\(?P<escaped>.)|(?P<plain>[^\\\"`$]+|.)", re.S)
_ASSIGNMENT = re.compile(r"(\w+)=(.*)", re.S)
_KEYWORDS = frozenset("do then else elif if while until ! { } time".split())
_DECLARES = frozenset("export declare local readonly typeset".split())
_HEREDOC = re.compile(r"^[^\n]*<<-?\s*\\?[\"']?(\w+)[\"']?[^\n]*\n", re.M)
_SHELL = re.compile(r"\b(?:ba|da|k|z|s)?sh\b")
INTERPRETER = re.compile(r"\b(?:python[\d.]*|node|ruby|perl|php|deno|bun)\b")
IN_PLACE = re.compile(r"\s-\w*i\b")  # sed and perl change a file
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
    return _Reader(script).until("")


class _Reader:
    def __init__(self, script: str):
        self._script = script
        self._at = 0
        self._depth = 0
        self._values: dict[str, list[str]] = {}  # of variables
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
        more = self._values.get(name) or [piece[piece.lastgroup] if not name else piece[0]]
        most = _MOST_VALUES if len(word[0]) < _LONGEST_VALUE else 1
        return [start + end for start in word for end in more][:most]

    def _remember(self, command: Command, before: list[Command]) -> None:
        """Take note of the variables that a command sets, and leave out what stands before its name."""
        words = command.words
        while words and words[0] in _KEYWORDS:
            del words[0]
        if words[:1] == ["for"] and words[2:3] == ["in"]:
            self._values[words[1]] = words[3:][:_MOST_VALUES]
        is_declared = bool(words) and words[0] in _DECLARES
        given = [match.groups() for match in takewhile(bool, map(_ASSIGNMENT.fullmatch, words[is_declared:]))]
        if not is_declared:
            del words[:len(given)]
        if words[:1] == ["read"] and command.is_piped:  # a line of what stands before it in the pipe
            pipe = [*takewhile(lambda one: one.is_piped, reversed(before[-_LONGEST_PIPE:]))]
            self._values[words[-1]] = [word for one in before[-len(pipe) - 1:] for word in one.words][:_MOST_VALUES]
        for name, value in given if is_declared or not words else ():
            self._outputs[name] = command.inner
            if len(value) < _LONGEST_VALUE:
                self._values[name] = [value]


def parts(command: str) -> Iterator[tuple[str, bool]]:
    """The commands and, marked with True, what a heredoc gives to one of them, unless that is a shell."""
    at = look = 0
    endless: set[str] = set()
    while start := _HEREDOC.search(command, look):
        look = start.end()
        if start[1] in endless:
            continue
        end = re.compile(rf"\n[ \t]*{start[1]}\b").search(command, look - 1)
        if not end:
            endless.add(start[1])
        elif not _SHELL.search(start[0]):
            yield command[at:look], False
            yield command[look:end.start()], True
            at = look = max(look, end.start())
    yield command[at:], False
