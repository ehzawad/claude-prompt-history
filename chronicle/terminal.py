"""Text for a terminal: made harmless, measured in columns, cut, wrapped, and a line that shows progress.

What sessions hold may contain anything, so `say` and `warn` print nothing that a terminal would obey. What must
stay in its line goes through `one_line` or `cut` first.
"""
from __future__ import annotations

import os
import re
import shutil
import sys
import threading
import time
import unicodedata
from typing import TextIO

from . import claude_cli

# How commands end: well, with something that failed, with a command line that makes no sense, because the
# user has to do something first (sign in, wait for a limit, change a setting), or by a signal.
OK, SOME_FAILED, USAGE, NEEDS_USER, INTERRUPTED = 0, 1, 2, 3, 130

WIDEST = 100  # prose in longer lines is hard to read

ESCAPES = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]?|[\]PX^_][^\x07\x1b\n]*(?:\x07|\x1b\\)?|[ -/]*[0-~])")
# Everything a terminal would obey, also the marks that turn the direction of a text around.
_CONTROL = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069]")


def clean(text: str) -> str:
    """The text without anything that would move the cursor, change colours or title, or reverse a line."""
    return _CONTROL.sub("", ESCAPES.sub("", text).replace("\r\n", "\n")).expandtabs(4)


def one_line(text: str) -> str:
    return " ".join(clean(text).split())


# --- Columns ---

def width() -> int:
    """Of the terminal, or 80 where there is none."""
    return max(40, shutil.get_terminal_size().columns)


def columns(text: str) -> int:
    """How many columns a text takes: Chinese and emoji take two for a character, combining marks none."""
    return len(text) if text.isascii() else sum(map(_columns, text))


def _columns(character: str) -> int:
    if unicodedata.category(character) in ("Mn", "Me", "Cf"):
        return 0
    return 2 if unicodedata.east_asian_width(character) in "WF" else 1


def fitting(text: str, room: int) -> str:
    """As much of the start of the text as `room` columns hold."""
    for place, character in enumerate(text):
        room -= _columns(character)
        if room < 0:
            return text[:place]
    return text


def cut(text: str, room: int) -> str:
    """The text in one line of at most `room` columns."""
    line = one_line(text)
    return line if columns(line) <= room else fitting(line, room - 1).rstrip() + "…"


def pad(text: str, room: int) -> str:
    return text + " " * (room - columns(text))


# A path goes on after a space if one of the next words has a slash inside it.
_WHOLE_OR_CHARACTER = re.compile(r"""`(?:chronicle|claude) [^`]*`|(?<![^\s("'])~?/\S+(?:(?: [^\s/]+){0,3} [^\s/~]+/\S*)*|.""")


def wrap(text: str, first: str = "", rest: str | None = None) -> str:
    """The text in lines that fit: `first` stands before the first one, `rest`, by default as much space, before the others.

    A path stays whole, also one with spaces or longer than a line, and so does a command, because somebody may want to copy it. Of
    a command that is pasted in two lines, a shell would run the first one alone.
    """
    rest = " " * columns(first) if rest is None else rest
    room = min(width(), WIDEST)
    lines, line, begin = [], first, len(first)
    for word in _words(clean(text)):
        if columns(line) + columns(word) > room and len(line) > begin and word != " ":
            lines.append(line.rstrip())
            line, begin = rest, len(rest)
        if word != " " or len(line) > begin:
            line += word
    return "\n".join([*lines, line.rstrip()])


def _words(text: str) -> list[str]:
    """Spaces as one, words with paths, commands, and wide characters one by one, because a line can end after any of them."""
    words, word, joins = [], "", False
    for piece in _WHOLE_OR_CHARACTER.findall(" ".join(text.split())):
        wide = len(piece) == 1 and _columns(piece) == 2
        if joins and piece != " " and not wide or word and columns(piece) == 0:
            word += piece  # an item of the list would be copied each time, which is slow for a very long word
        else:
            words += [word] if word else []
            word = piece
        joins = piece != " " and not wide
    return [*words, word] if word else words


# --- Talking to the user ---

def is_terminal() -> bool:
    """Whether standard output is a screen on which a line can be written again."""
    return sys.stdout is not None and sys.stdout.isatty() and os.environ.get("TERM", "dumb") != "dumb"


def replace_what_the_locale_lacks() -> None:
    """A character that the user's locale does not know must not end a command."""
    for stream in (sys.stdout, sys.stderr):
        if stream:
            stream.reconfigure(errors="replace")


def fitted(text: str, stream: TextIO | None, first: str = "") -> str:
    """The text with `first` before each line. In a terminal the lines fit; elsewhere a program may look for a whole sentence."""
    in_terminal = stream is not None and stream.isatty()
    return "\n".join(_fitted(line, first) if in_terminal else first + line for line in clean(text).split("\n"))


def _fitted(line: str, first: str) -> str:
    if line.startswith(" ") or "  " in line:  # a table, or a command that somebody wants to copy
        return first + line
    point = "- " if line.startswith("- ") else ""
    return wrap(line.removeprefix(point), first + point)


class NoOutput(BrokenPipeError):
    """What is printed cannot be written, which has been told. As with a reader that is gone, nothing more is printed."""


def say(text: str = "", stream: TextIO | None = None) -> None:
    stream = stream or sys.stdout
    try:
        print(fitted(text, stream), file=stream, flush=True)
    except BrokenPipeError:
        raise
    except OSError as error:  # such as a full disk under `chronicle prompts > file`
        if stream is sys.stderr:
            raise
        warn(f"the output cannot be written: {error.strerror or error}")
        raise NoOutput from error


def warn(text: str) -> None:
    say(f"chronicle: {text}", sys.stderr)


def ask(question: str) -> bool | None:
    """Whether the user typed yes; None when there is nobody to ask."""
    if not (sys.stdin and sys.stdout and sys.stderr):  # input() needs all three
        return None
    try:
        return input(f"{question} Type yes to confirm: ").strip().lower() == "yes"
    except EOFError:
        say()
        return None
    except KeyboardInterrupt:
        say()
        raise


class Progress:
    """One line in a terminal with what is done, for how long already, and what goes on now. Elsewhere it shows nothing."""

    def __init__(self) -> None:
        self._done, self._now, self._since = "", "", time.monotonic()
        self._shown = ""
        self._writing = threading.Lock()
        self._over = threading.Event()
        self._thread = threading.Thread(target=self._draw, daemon=True) if is_terminal() else None

    def __enter__(self) -> Progress:
        if self._thread:
            self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        if self._thread:
            self._over.set()
            self._thread.join()

    def show(self, done: str, now: str = "") -> None:
        self._done, self._now = done, now

    def say(self, text: str) -> None:
        """Print something that stays, above the line."""
        with self._writing:
            if self._shown:
                self._write("\r\x1b[K")
            say(text)
            self._shown = ""

    def _draw(self) -> None:
        while not self._over.wait(0.1):
            passed = int(time.monotonic() - self._since)
            text = ", ".join(filter(None, (self._done, f"{passed} s" if passed >= 2 else "", self._now)))
            if claude_cli.stopping():
                text = "Stopping. Ctrl-C again does not wait for what is being stored."
            line = cut(text, width() - 1)
            with self._writing:
                if line != self._shown:
                    self._write(f"\r{line}\x1b[K")
                    self._shown = line
        self._write("\r\x1b[K")

    @staticmethod
    def _write(text: str) -> None:
        try:
            sys.stdout.write(text)
            sys.stdout.flush()
        except (OSError, ValueError):
            pass  # the terminal is gone; whoever prints next finds out
