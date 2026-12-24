"""Reads a shell script into nested tuples, the way a shell reads it. Nothing is ever run."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# In place of a value that only the running shell knew.
UNKNOWN = "\0"
REDIRECT = re.compile(r"(?:\d+|\{\w+\}|&)?(<<<|<<-?|<>|<&|>&|>>|>\||<(?!\()|>(?!\())")


class Unreadable(ValueError):
    """The text is no shell script that this reader understands."""


@dataclass(slots=True)
class Word:
    text: str = ""
    # Without any quotes, so that patterns in it count.
    bare: bool = True
    # Whether a shell may make several words of it, or none.
    several: bool = False
    inner: list = field(default_factory=list)


class Given(list):
    """The texts that a command reads from, and whether what it prints goes to a file."""
    away = False


class Script:
    """Reads a script into nested tuples, each with the name of its kind first."""

    def __init__(self, text: str):
        self.text, self.at = text.replace("\r\n", "\n"), 0
        # Here-documents whose text begins on the next line.
        self.waiting: list[tuple[list, str, bool, bool]] = []

    def whole(self) -> list:
        found = self.list(set())
        if self.at < len(self.text):
            raise Unreadable(f"stopped at {self.at}")
        return found

    def ahead(self, text: str) -> bool:
        return self.text.startswith(text, self.at)

    def need(self, text: str) -> None:
        self.blanks(lines=True)
        if not self.ahead(text):
            raise Unreadable(f"no {text}")
        self.at += len(text)

    def blanks(self, lines: bool = False) -> None:
        while self.at < len(self.text):
            if self.ahead("\\\n"):
                self.at += 2
            elif self.text[self.at] in " \t":
                self.at += 1
            elif self.text[self.at] == "#":
                end = self.text.find("\n", self.at)
                self.at = len(self.text) if end < 0 else end
            elif self.text[self.at] == "\n" and lines:
                self.at += 1
                self.documents()
            else:
                return

    def documents(self) -> None:
        for given, end, tabs, open_ in self.waiting:
            lines = []
            while self.at < len(self.text):
                stop = self.text.find("\n", self.at)
                stop = len(self.text) if stop < 0 else stop
                line = self.text[self.at:stop].lstrip("\t") if tabs else self.text[self.at:stop]
                self.at = min(stop + 1, len(self.text))
                if line == end:
                    break
                lines.append(line)
            given.append(expanded("\n".join(lines)) if open_ else "\n".join(lines))
        self.waiting = []

    def keyword(self) -> str:
        """The plain word that stands next, without reading it."""
        found = re.compile(r"[^\s;&|()<>\"'`$\\]+").match(self.text, self.at)
        return found[0] if found and (found.end() == len(self.text) or self.text[found.end()] in " \t\n;&|()<>") else ""

    def list(self, until: set[str]) -> list:
        found = []
        while True:
            self.blanks(lines=True)
            if self.at >= len(self.text):
                if until:
                    raise Unreadable("ends too early")
                return found
            if until & {self.keyword(), self.text[self.at]} or self.ahead(";;") or self.ahead(";&"):
                return found
            if self.text[self.at] == ";" or self.text[self.at] == "&":
                self.at += 1
                continue
            before = self.at
            found.append(self.chain())
            if self.at == before:
                raise Unreadable(f"stuck at {before}")

    def chain(self) -> tuple:
        parts, sign = [], ""
        while True:
            parts.append((sign, self.pipeline()))
            self.blanks()
            sign = self.text[self.at:self.at + 2]
            if sign not in ("&&", "||"):
                return "chain", parts
            self.at += 2
            self.blanks(lines=True)

    def pipeline(self) -> tuple:
        parts, turned = [], False
        self.blanks()
        while (word := self.keyword()) in ("!", "time"):
            self.at += len(word)
            turned |= word == "!"
            self.blanks()
        while True:
            parts.append(self.command())
            self.blanks()
            if not self.ahead("|") or self.ahead("||"):
                return "pipe", parts, turned
            self.at += 2 if self.ahead("|&") else 1
            self.blanks(lines=True)

    def command(self) -> tuple:
        self.blanks()
        if self.ahead("(("):
            self.closed("(", ")")
            return "run", [Word("((")], Given()
        if self.ahead("("):
            self.at += 1
            return self.after(("group", self.block(")")))
        word = self.keyword()
        if word == "[[" and (end := re.compile(r"\s\]\]").search(self.text, self.at)):
            self.at = end.end()
            return "run", [Word("[[")], Given()
        read = {"{": self.braces, "if": self.condition, "for": self.loop, "select": self.loop, "while": self.repeat,
                "until": self.repeat, "case": self.cases, "function": self.function}.get(word)
        if not read:
            return self.simple()
        self.at += len(word)
        return self.after(read())

    def after(self, node: tuple) -> tuple:
        """Redirections that stand behind a block."""
        given = Given()
        while True:
            self.blanks()
            if not REDIRECT.match(self.text, self.at):
                return ("away", node) if given.away else node
            self.redirect(given)

    def block(self, end: str) -> list:
        found = self.list({end})
        self.need(end)
        return found

    def braces(self) -> tuple:
        return "group", self.block("}")

    def condition(self) -> tuple:
        tests, bodies = [self.list({"then"})], []
        self.need("then")
        while True:
            bodies.append(self.list({"elif", "else", "fi"}))
            word = self.keyword()
            self.at += len(word)
            if word == "elif":
                tests.append(self.list({"then"}))
                self.need("then")
            elif word == "fi":
                return "if", tests, bodies

    def loop(self) -> tuple:
        self.blanks()
        if self.ahead("(("):
            self.closed("(", ")")
            items = None
        else:
            self.word()
            self.blanks(lines=True)
            items = None
            if self.keyword() == "in":
                self.at += 2
                items = []
                self.blanks()
                while self.at < len(self.text) and self.text[self.at] not in ";\n":
                    items.append(self.word())
                    self.blanks()
        self.blanks(lines=True)
        if self.ahead(";"):
            self.at += 1
            self.blanks(lines=True)
        if self.keyword() == "{":
            self.at += 1
            return "for", items, self.block("}")
        self.need("do")
        return "for", items, self.block("done")

    def repeat(self) -> tuple:
        test = self.list({"do"})
        self.need("do")
        return "while", test, self.block("done")

    def cases(self) -> tuple:
        bodies = []
        self.blanks()
        self.word()
        self.need("in")
        while True:
            self.blanks(lines=True)
            if self.keyword() == "esac":
                self.at += 4
                return "case", bodies
            if self.ahead("("):
                self.at += 1
            while not self.ahead(")"):
                self.blanks(lines=True)
                if self.ahead("|"):
                    self.at += 1
                elif not self.ahead(")"):
                    self.word()
            self.at += 1
            bodies.append(self.list({"esac"}))
            if self.text[self.at:self.at + 2] in (";;", ";&"):
                self.at += 3 if self.ahead(";;&") else 2

    def function(self) -> tuple:
        self.blanks()
        name = self.word().text
        self.blanks()
        if self.ahead("()"):
            self.at += 2
        self.blanks(lines=True)
        return "function", name, self.command()

    def simple(self) -> tuple:
        words: list[Word] = []
        given = Given()
        while True:
            self.blanks()
            if self.at >= len(self.text) or self.text[self.at] in "\n;|)":
                break
            if REDIRECT.match(self.text, self.at):
                self.redirect(given)
            elif self.text[self.at] == "&":
                break
            elif len(words) == 1 and re.compile(r"\(\s*\)").match(self.text, self.at):
                self.at = self.text.index(")", self.at) + 1
                self.blanks(lines=True)
                return "function", words[0].text, self.command()
            else:
                words.append(self.word())
        return "run", words, given

    def redirect(self, given: Given) -> None:
        found = REDIRECT.match(self.text, self.at)
        self.at = found.end()
        self.blanks()
        if found[1] in ("<<", "<<-"):
            word = self.word()
            self.waiting.append((given, word.text, found[1] == "<<-", word.bare))
            return
        word = self.word()
        if found[1] == "<<<":
            given.append(word.text)
        elif found[1] in (">", ">>", ">|") and found[0][:-len(found[1])] in ("", "1", "&"):
            given.away = True

    def word(self) -> Word:
        """One word with its quotes undone. What the shell would put in is UNKNOWN, except the text of a `cat`."""
        word, start = Word(), self.at
        while self.at < len(self.text):
            char = self.text[self.at]
            if char in " \t\n;&|)" or char in "<>" and not self.ahead(char + "("):
                break
            if char in "<>":
                self.at += 2
                word.inner.append(self.block(")"))
                word.text, word.bare = word.text + UNKNOWN, False
            elif char == "(":
                # An array or a pattern, unless this is the name of a function.
                if self.at == start:
                    raise Unreadable("a bracket")
                if not word.text.endswith("=") and re.compile(r"\(\s*\)").match(self.text, self.at):
                    break
                self.closed("(", ")")
                word.text += UNKNOWN
            elif char == "\\":
                word.text += self.text[self.at + 1:self.at + 2].replace("\n", "")
                word.bare = False
                self.at += 2
            elif char == "'":
                word.text += self.until("'", self.at + 1)
                word.bare = False
            elif char == '"':
                word.bare = False
                self.at += 1
                while not self.ahead('"'):
                    if self.at >= len(self.text):
                        raise Unreadable("an open quote")
                    if self.ahead("\\") and self.text[self.at + 1:self.at + 2] in tuple('"\\$`\n'):
                        word.text += self.text[self.at + 1].replace("\n", "")
                        self.at += 2
                    elif self.text[self.at] in "$`":
                        self.value(word)
                    else:
                        word.text += self.text[self.at]
                        self.at += 1
                self.at += 1
            elif char in "$`":
                self.value(word)
                word.several = True
            else:
                word.text += char
                self.at += 1
        if self.at == start:
            raise Unreadable(f"no word at {start}")
        return word

    def value(self, word: Word) -> None:
        """What stands after a dollar sign or between backquotes."""
        if self.ahead("$'"):
            word.text += self.until("'", self.at + 2, escaped=True)
        elif self.ahead("$(("):
            self.at += 1
            self.closed("(", ")")
            word.text += UNKNOWN
        elif self.ahead("$("):
            self.at += 2
            inner = self.block(")")
            word.inner.append(inner)
            word.text += printed(inner)
        elif self.ahead("`"):
            inner = Script(self.until("`", self.at + 1, escaped=True)).whole()
            word.inner.append(inner)
            word.text += printed(inner)
        elif self.ahead("${"):
            start = self.at
            self.at += 1
            self.closed("{", "}")
            word.several |= "[@]" in self.text[start:self.at]
            word.text += UNKNOWN
        elif found := re.compile(r"\$(?:\w+|[@*#?$!-])").match(self.text, self.at):
            self.at = found.end()
            word.several |= found[0] == "$@"
            word.text += UNKNOWN
        else:
            word.text += self.text[self.at]
            self.at += 1

    def until(self, end: str, start: int, escaped: bool = False) -> str:
        at = start
        while (at := self.text.find(end, at)) >= 0 and escaped and backslashes(self.text, at) % 2:
            at += 1
        if at < 0:
            raise Unreadable("an open quote")
        self.at = at + 1
        return re.sub(r"\\(.)", lambda m: "\n" if m[1] == "n" and end == "'" else m[1], self.text[start:at]) \
            if escaped else self.text[start:at]

    def closed(self, opening: str, closing: str) -> None:
        """Steps over nested brackets, whatever is in them."""
        depth = 0
        while self.at < len(self.text):
            char = self.text[self.at]
            if char in "'\"" and (end := self.text.find(char, self.at + 1)) > 0:
                self.at = end
            elif char == "\\":
                self.at += 1
            depth += (char == opening) - (char == closing)
            self.at += 1
            if not depth:
                return
        raise Unreadable("an open bracket")


def backslashes(text: str, at: int) -> int:
    return len(text[:at]) - len(text[:at].rstrip("\\"))


def expanded(text: str) -> str:
    """A here-document whose mark had no quotes: what the shell would put in is not known."""
    return re.sub(r"(?<!\\)(?:\$\([^()]*(?:\([^()]*\)[^()]*)*\)|\$\{[^}]*\}|\$\w+|`[^`]*`)", UNKNOWN, text)


def printed(script: list) -> str:
    """What `$(...)` stands for: the text itself when it is `cat` with a here-document."""
    match script:
        case [("chain", [(_, ("pipe", [("run", [Word(text="cat")], [text])], False))])]:
            return text
    return UNKNOWN
