"""What a shell command line runs, as opposed to what it only mentions.

`commands` reads a line in three passes: words and operators, then commands and their groups, then
the functions and variables that the line itself defines are put in. It never fails: what it does
not know, such as $(date) or a variable set elsewhere, stays in a word as it was written.
"""
from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field, replace

_SPACE = re.compile(r"(?:[ \t\r]|\\\n)+")
_COMMENT = re.compile(r"#[^\n]*")
_OPERATOR = re.compile(r"&&|\|\||;;|\|&|\(\s*\)|[\n;&|()]")
_REDIRECT = re.compile(r"(\d*)(<<<|<<-?|<>|>>|>\||[<>]&|[<>])(?!\()|(&)(>>?)")
_CONDITION = re.compile(r"\[\[\s[^\n]{0,1000}?\s\]\](?=[\s;&|)]|\Z)")
_PLAIN = re.compile(r"[^ \t\r\n'\"\\$`<>;&|()]+")  # a no-break space separates nothing
_SINGLE = re.compile(r"'([^']*)'?")
_ANSI = re.compile(r"\$'((?:\\.|[^'\\])*)'?", re.S)
_IN_DOUBLE = re.compile(r'[^"\\$`]+')
_ESCAPE = re.compile(r"\\(.?)", re.S)
_BACKTICKS = re.compile(r"`((?:\\.|[^`\\])*)`?", re.S)
_ARITHMETIC = re.compile(r"\$\(\([^\n;]*?\)\)")
_VALUE = re.compile(r"\$(?:\{[^}]*\}?|\w+|[@*#?$!-])?")
_VARIABLE = re.compile(r"\$(?:(\w+|[@*])|\{(\w+|[@*])(?:\[[@*]\])?\})")
_ASSIGNMENT = re.compile(r"(\w+)=(.*)", re.S)

_CLOSED_BY = {"if": "fi", "while": "done", "until": "done", "for": "done", "select": "done", "case": "esac", "{": "}"}
_BETWEEN = frozenset(("then", "else", "elif", "do", "!", "time"))
_DECLARE = frozenset(("local", "export", "declare", "typeset", "readonly"))
_SHOWN = frozenset(("/dev/stdout", "/dev/stderr", "/dev/tty"))
_DOLLAR = "\ue024"  # a dollar sign that names no variable, while the words are put together
_DEEPEST = 20  # substitutions inside each other
_CALLS = 100  # calls of functions that are followed, because a function may call itself for ever


@dataclass
class Command:
    words: list[str]  # without quotes and without the variables set for it
    text: str = ""  # what a heredoc gives it to read
    after: str = ""  # the operator behind it, "done" at the end of a loop, "" at the end of the line
    decides: bool = False  # the whole line can succeed only when this command does
    repeats: bool = False  # it stands in a loop
    redirects: list[tuple[str, str]] = field(default_factory=list)  # (stream, where it goes), in their order

    def hides(self, stream: str) -> bool:
        """Whether what it writes to stream "1" or "2" goes to a file or another command."""
        places = {"1": "", "2": ""}
        for name, place in self.redirects:
            places[name] = places.get(place[1:], "") if place.startswith("&") else place
        return places[stream] not in ("", *_SHOWN)

    @property
    def files(self) -> list[str]:
        """The files that take what it prints."""
        return [place for stream, place in self.redirects
                if stream == "1" and place not in ("|", "$(", *_SHOWN) and not place.startswith("&")]


def commands(line: str) -> list[Command]:
    """The commands of a line in order, those of a function where it is called."""
    lexer = _Lexer(line)
    found = _run(_Parser(lexer.functions).parse(lexer.tokens()), lexer.functions, {}, iter(range(_CALLS)))
    if found and found[-1].after == ";":
        found[-1].after = ""
    joined = True
    for one in reversed(found):
        one.words = [word.replace(_DOLLAR, "$") for word in one.words]
        one.decides = joined and one.after in ("&&", "")
        joined = joined and one.after in ("&&", "|", "")
    return found


# --- Words and operators ---

@dataclass
class _Token:
    kind: str  # "word", "operator", "redirect" or "heredoc"
    text: str = ""
    bare: bool = True  # not quoted, so it may be a keyword
    stream: str = ""  # of a redirect
    inside: list[Command] = field(default_factory=list)  # what the substitutions in it run


class _Lexer:
    def __init__(self, line: str, functions: dict[str, list[Command]] | None = None, depth: int = 0):
        self.line, self.at, self.depth = line, 0, depth
        self.functions = {} if functions is None else functions
        self._heredocs: list[tuple[_Token, str, bool]] = []  # their text begins on the next line

    def tokens(self, inside: bool = False) -> list[_Token]:
        """Everything up to the end, or up to the bracket that ends the substitution this is inside of."""
        found, brackets = [], 0
        while self.at < len(self.line):
            if self._take(_SPACE) or self._take(_COMMENT):
                continue
            if match := self._take(_REDIRECT):
                found.append(self._redirect(match[1] or match[3], match[2] or match[4]))
            elif match := self._take(_CONDITION):
                found.append(_Token("word", match[0], bare=False))
            elif match := self._take(_OPERATOR):
                if match[0] == ")" and inside and not brackets:
                    break
                brackets += (match[0] == "(") - (match[0] == ")" and brackets > 0)
                found.append(_Token("operator", "()" if match[0][0] == "(" and len(match[0]) > 1 else match[0]))
                if match[0] == "\n":
                    self._read_heredocs()
            else:
                found.append(self._word())
        return found

    def _nested(self) -> list[_Token]:
        self.depth += 1
        tokens = self.tokens(inside=True)
        self.depth -= 1
        return tokens

    def _take(self, pattern: re.Pattern) -> re.Match | None:
        if match := pattern.match(self.line, self.at):
            self.at = match.end()
        return match

    def _word(self) -> _Token:
        word = _Token("word")
        while self.at < len(self.line):
            if match := self._take(_PLAIN):
                word.text += match[0]
            elif match := self._take(_ESCAPE):
                word.text += _literal(match[1].replace("\n", ""))
                word.bare = False
            elif match := self._take(_SINGLE):
                word.text += _literal(match[1])
                word.bare = False
            elif match := self._take(_ANSI):
                word.text += _literal(match[1].replace("\\n", "\n").replace("\\'", "'"))
                word.bare = False
            elif self.line[self.at] == '"':
                self._double(word)
            elif self.line[self.at] in "$`" or not word.text and self.line.startswith(("<(", ">("), self.at):
                self._expansion(word)
            elif self.line[self.at] == "(" and word.text.endswith("=") and self.depth < _DEEPEST:
                self.at += 1
                word.text += " ".join(token.text for token in self._nested())
            else:
                break
        return word

    def _double(self, word: _Token) -> None:
        word.bare = False
        self.at += 1
        while self.at < len(self.line) and self.line[self.at] != '"':
            if match := self._take(_IN_DOUBLE):
                word.text += match[0]
            elif match := self._take(_ESCAPE):
                word.text += _literal(match[1].replace("\n", "") if match[1] in '"\\$`\n' else match[0])
            else:
                self._expansion(word)
        self.at += 1

    def _expansion(self, word: _Token) -> None:
        start = self.at
        if match := self._take(_BACKTICKS):
            inner = _Lexer(match[1].replace("\\`", "`"), self.functions, self.depth + 1)
            ran = self._inside(inner, inner.tokens()) if self.depth < _DEEPEST else []
        elif self.line[start + 1:start + 2] == "(" and self.depth < _DEEPEST and not self._take(_ARITHMETIC):
            self.at += 2
            ran = self._inside(self, self._nested())
        else:
            if self.at == start and not self._take(_VALUE):
                self.at += 1
            word.text += self.line[start:self.at]
            return
        if len(ran) == 1 and ran[0].words == ["cat"] and ran[0].text:
            word.text += _literal(ran[0].text.strip("\n"))  # the usual way to write a long argument
        else:
            word.text += self.line[start:self.at]
            word.inside += ran

    @staticmethod
    def _inside(lexer: _Lexer, tokens: list[_Token]) -> list[Command]:
        ran = _Parser(lexer.functions).parse(tokens)
        for one in ran:
            one.redirects.insert(0, ("1", "$("))
        if ran:
            ran[-1].after = ran[-1].after or ")"
        return ran

    def _redirect(self, stream: str, form: str) -> _Token:
        self._take(_SPACE)
        target = self._word()
        if form in ("<<", "<<-"):
            token = _Token("heredoc")
            self._heredocs.append((token, target.text, form == "<<-"))
            return token
        if "<" in form:
            return _Token("redirect", stream="0", inside=target.inside)
        place = f"&{target.text}" if form == ">&" and target.text.isdigit() else target.text
        return _Token("redirect", place, stream=stream or ("&" if form == ">&" and place[:1] != "&" else "1"),
                      inside=target.inside)

    def _read_heredocs(self) -> None:
        for token, end, tabs in self._heredocs:
            lines = []
            while self.at < len(self.line):
                stop = self.line.find("\n", self.at)
                stop = len(self.line) if stop < 0 else stop
                line, self.at = self.line[self.at:stop], stop + 1
                if (line.lstrip("\t") if tabs else line) == end:
                    break
                lines.append(line)
            token.text = "\n".join(lines)
        self._heredocs = []


def _literal(text: str) -> str:
    return text.replace("$", _DOLLAR)


# --- Commands and groups ---

class _Parser:
    def __init__(self, functions: dict[str, list[Command]]):
        self.functions = functions
        self.found: list[Command] = []
        self._now = Command([])
        self._groups: list[tuple[str, int, str]] = []  # what closes it, its first command, the function it defines
        self._ended: int | None = None  # the first command of a group that has just been closed
        self._defines = ""

    def parse(self, tokens: list[_Token]) -> list[Command]:
        for token in tokens:
            self.found += token.inside
            if token.kind == "word":
                self._word(token)
            elif token.kind == "heredoc":
                self._now.text = token.text
            elif token.kind == "redirect":
                self._redirect(token)
            else:
                self._operator(token.text)
        self._end("")
        return self.found

    def _word(self, token: _Token) -> None:
        words, word = self._now.words, token.text
        if words == ["function"]:
            self._defines, self._now = word, Command([])
        elif words or not token.bare:
            words.append(word)
        elif word in _CLOSED_BY:
            self._open(_CLOSED_BY[word])
            if word in ("for", "select", "case"):
                words.append(word)
        elif word in _CLOSED_BY.values():
            self._close(word)
        elif word not in _BETWEEN:
            words.append(word)

    def _operator(self, text: str) -> None:
        if text == "()":
            self._defines, self._now = "".join(self._now.words[:1]) or self._defines, Command([])
        elif text == "(":
            self._end("")
            self._open(")")
        elif text == ")" and self._groups and self._groups[-1][0] == "esac":
            self._now = Command([])  # a pattern of the case
        else:
            self._end({"\n": ";", ";;": ";", ")": ""}.get(text, text))
            if text == ")":
                self._close(")")

    def _redirect(self, token: _Token) -> None:
        for stream in ("1", "2") if token.stream == "&" else (token.stream,):
            if self._now.words or self._ended is None:
                self._now.redirects.append((stream, token.text))
            else:
                for one in self.found[self._ended:]:
                    one.redirects.insert(0, (stream, token.text))

    def _end(self, operator: str) -> None:
        if self._now.words:
            self._now.after = operator.removesuffix("&") if operator == "|&" else operator
            self.found.append(self._now)
            piped = [self._now]
            self._defines = ""
        elif self._ended is not None:
            piped = self.found[self._ended:]
            if piped and operator and piped[-1].after in ("", ";"):
                piped[-1].after = operator
        else:
            piped = []
        for one in piped if operator in ("|", "|&") else ():
            one.redirects.insert(0, ("1", "|"))
            if operator == "|&":
                one.redirects.append(("2", "&1"))
        self._now, self._ended = Command([]), None

    def _open(self, close: str) -> None:
        self._groups.append((close, len(self.found), self._defines))
        self._defines = ""

    def _close(self, close: str) -> None:
        if close not in (group[0] for group in self._groups):
            return
        ends = ""
        while ends != close:
            ends, first, name = self._groups.pop()
        self._ended = first
        if name:
            self.functions[name] = self.found[first:]
            del self.found[first:]
        elif close == "done" and len(self.found) > first:
            self.found[-1].after = "done"
            for one in self.found[first:]:
                one.repeats = True


# --- Functions and variables ---

def _run(found: list[Command], functions: dict[str, list[Command]], known: dict[str, str],
         calls: Iterator[int]) -> list[Command]:
    ran = []
    for one in found:
        words = [_VARIABLE.sub(lambda name: known.get(name[1] or name[2], name[0]).replace("\0", " ").lstrip(), word)
                 for word in _split(one.words, known)]
        prefix = next((place for place, word in enumerate(words) if not _ASSIGNMENT.fullmatch(word)), len(words))
        if words and (prefix == len(words) or words[0] in _DECLARE):
            known |= dict(match.groups() for word in words if (match := _ASSIGNMENT.fullmatch(word)))
            continue
        words = words[prefix:]
        if words[:1] == ["shift"]:
            _give(known, known.get("@", "").split("\0")[2:])
        elif words and words[0] in functions and next(calls, None) is not None:
            inner = dict(known)
            _give(inner, words[1:])
            body = _run([replace(part, redirects=one.redirects + part.redirects) for part in functions[words[0]]],
                        functions, inner, calls)
            if body and body[-1].after in ("", ";"):
                body[-1].after = one.after
            ran += body
        elif words:
            ran.append(replace(one, words=words))
    return ran


def _give(known: dict[str, str], arguments: list[str]) -> None:
    for name in [name for name in known if name.isdigit()]:
        del known[name]
    known |= {str(place): word for place, word in enumerate(arguments, 1)}
    known["@"] = known["*"] = "".join(f"\0{word}" for word in arguments)


def _split(words: list[str], known: dict[str, str]) -> list[str]:
    """`$RUN tests` with RUN="uv run pytest" is four words, and "$@" one for each argument."""
    split = []
    for place, word in enumerate(words):
        name = _VARIABLE.fullmatch(word)
        name = name and (name[1] or name[2])
        if name in ("@", "*") and name in known:
            split += known[name].split("\0")[1:]
        elif name in known and not place:
            split += known[name].split()
        else:
            split.append(word)
    return split
