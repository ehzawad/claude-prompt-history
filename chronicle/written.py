"""Mask what commands and code write into files that hold secrets."""
from __future__ import annotations

import re

from . import shell
from .secretfile import MASK, is_sensitive_path

# --- Commands ---

# One command, up to the ; or && that ends it; what quotes and brackets hold belongs to it.
_STATEMENT = re.compile(
    r"(?:\"(?:[^\"\\]|\\.)*\"|'[^']*'|\{[^{}]*\}|\([^()]*\)|\\.|\d?>&\d?|&>|[^;&\n\"'\\])+", re.S)
_WORD = re.compile(r"(?:[^\s\"'<>]|\"[^\"]*\"|'[^']*')+")
_WRITES_TO = re.compile(r"(?:(?<![=\-<>])>[>|]?|\bof=|/dev/stdin(?=\s))\s*[\"']?([^\s\"'<>|;&()]+)")
_TEE = re.compile(r"\b(?:tee|sponge|(?:Set|Add)-Content|Out-File)\s([^|;&<>\n]+)")
_EDITOR = re.compile(r"\b(?:sed|perl|yq)(?=\s)")
_TAKEN_AS_IT_IS = re.compile(r"<<-?[ \t]*[\\\"']")  # a here-document in which $PIN stands for itself
_MOVES = re.compile(r"\b(?:mv|cp|install)\s")
_GIVEN = re.compile(r"(?<![\w$\-])([A-Za-z_]\w*)=[\"']?(?:\$\{\w+:?[-=])?([\w./~-]+)")
_USED = re.compile(r"(?:\$ENV\.|\$\{?|\b(?:str)?env[(.])([A-Za-z_]\w*)")  # variables, in jq and yq too
_ASSIGNED = re.compile(r"(?<![\w$\-])(?!(?:if|of|bs)=)([A-Za-z_][\w.]*=)(\"(?:[^\"\\]|\\.)*\"|'[^']*'|[^\s\"'`;|&<>()]+)")
_FILLED = re.compile(  # for v in ...; read v <<< ...; v=$(echo ...)
    r"(\b(?:for\s+(\w+)\s+in|read\s+(?:-\w+\s+)*(\w+)\s*<<<|(\w+)=\$\((?:echo|printf))\s+)([^;\n)]+)")
_ARGUMENT = re.compile(r"\"(?:[^\"\\]|\\.)*+(?:\"|\Z)|'[^']*+(?:'|\Z)", re.S)
_HERE_STRING = re.compile(rf"(<<<\s*)({_ARGUMENT.pattern}|[^\s;|&<>()]+)")
_PRINTED = re.compile(
    r"(\b(?:echo|printf)\s+(?:-\w+\s+)*)((?:\"(?:[^\"\\]|\\.)*\"|'[^']*'|[^\"'|;&>\n])+?)(?=\s*(?:>|\|))")
_SETS = re.compile(  # a value in .env or in a file of sops
    rf"(\bdotenv\s(?:[^\n;|&]{{0,100}}\s)?set\s+\S+\s+|\bsops\s+set\s+\S+\s+'[^']*'\s+)({_ARGUMENT.pattern}|[^\s;|&<>()]+)", re.S)
_ARGUMENT_OF_JQ = re.compile(rf"(\s--arg(?:json)?\s+\w+\s+)({_ARGUMENT.pattern}|[^\s;|&<>()]+)", re.S)
# s/old/new/, and what sed adds or puts in the place of a line.
_SUBSTITUTES = re.compile(r"(?<![\w\\])([sy]([/|#,:@!%~+])(?:\^?[\w.-]+=)?)((?:\\.|(?!\2)[^\\\n])*\2(?:\\.|(?!\2)[^\\\n])*)\2\w*")
_INSERTS = re.compile(r"([\"'](?:[\d,$]+|/[^/\n]*/)?\s*[aic](?:\\\s*|\s+))([^\"'\n]+)")
_DELETES = re.compile(r"[^\w]*[dDpP]\W*")  # '/^PIN=/d'
_NOT_LITERAL = re.compile(r"\$\{?\w+\}?|\$\([^()]*\)|%\w|\\[nt]|\b\w+=|\bexport\b")


def masked_command(command: str, removed: list[str]) -> str:
    """A command without what it writes to sensitive files. That is added to `removed`."""
    return _Command(command, removed).masked() if _WRITER.search(command) else command


class _Command:
    def __init__(self, command: str, removed: list[str]):
        self._command = command
        self._removed = removed
        self._variables = shell.variables(command) if "$" in command else {}
        for name, value in _GIVEN.findall(command) if "$" in command else ():  # also in what another shell runs
            self._variables.setdefault(name, [value])
        # Files that become sensitive ones: jq ... credentials.json > new && mv new credentials.json
        self._moved = {word for one in (shell.commands(command) if _MOVES.search(command) else ())
                       if one.words[:1] and one.words[0] in ("mv", "cp", "install") and is_sensitive_path(one.words[-1])
                       for word in one.words[1:-1]}
        self._paths: set[str] = set()  # variables in the paths of such files
        self._written: set[str] = set()  # variables in what is written to them

    def masked(self) -> str:
        out, writer = [], ""
        for part, is_document in shell.parts(self._command):
            if not is_document:
                writer = part.rstrip("\n").rsplit("\n", 1)[-1]
                part = _STATEMENT.sub(self._masked_statement, part)
            elif part and any(map(self._writes, _STATEMENT.findall(writer))):
                self._removed.append(part)
                self._written.update(_USED.findall(part) if not _TAKEN_AS_IT_IS.search(writer) else ())
                part = MASK
            else:
                part = masked_code(part, self._removed)
            out.append(part)
        text = "".join(out)
        names = self._written - self._paths
        made_of: dict[str, set[str]] = {}
        for given, value in _ASSIGNED.findall(text) if names else ():
            made_of.setdefault(given[:-1], set()).update(_USED.findall(value))
        found = list(names)
        while found:
            more = made_of.get(found.pop(), set()) - self._paths - names
            names |= more
            found += more
        if not names:
            return text
        text = _ASSIGNED.sub(lambda given: self._hide(given) if given[1][:-1] in names else given[0], text)
        return _FILLED.sub(lambda given: given[0] if names.isdisjoint(given.groups()) else self._hide(given), text)

    def _writes(self, statement: str) -> bool:
        editor = _EDITOR.search(statement)
        option = shell.IN_PLACE.search(statement, editor.end()) if editor else None
        named = [statement[option.end():] if option else "", *_TEE.findall(statement)]
        words = [word.strip("\"'") for words in named for word in _WORD.findall(words)]
        for word in (*_WRITES_TO.findall(statement), *words):
            if any(path in self._moved or is_sensitive_path(path.lstrip("\\")) for path in shell.expanded(word, self._variables)):
                self._paths.update(_USED.findall(word))
                return True
        return False

    def _hide(self, match: re.Match) -> str:
        """What stands before a value, which is the last group, and a mask in its place."""
        value = match[match.lastindex]
        self._written.update(_USED.findall(value))
        if len(re.sub(r"\W", "", _NOT_LITERAL.sub("", value))) < 3:
            return match[0]
        self._removed.append(match[0])
        return match[1] + MASK

    def _masked_statement(self, match: re.Match) -> str:
        statement = _SETS.sub(self._hide, match[0])
        if shell.INTERPRETER.search(statement):
            statement = _ARGUMENT.sub(lambda code: code[0][0] + masked_code(code[0][1:], self._removed), statement)
        if not self._writes(statement):
            return statement
        if "envsubst" in statement:
            self._written.update(name for name, _ in _GIVEN.findall(self._command))
        for pattern in (_SUBSTITUTES, _INSERTS) if _EDITOR.search(statement) else ():
            statement = pattern.sub(self._hide, statement)
        for pattern in (_HERE_STRING, _PRINTED, _ARGUMENT_OF_JQ, _ASSIGNED):
            statement = pattern.sub(self._hide, statement)
        return _ARGUMENT.sub(self._masked_argument, statement)

    def _masked_argument(self, quoted: re.Match) -> str:
        """A text in quotes without the values in it: 's/^PIN=.*/PIN=.../', "PIN=...", '{pin: "..."}'."""
        self._written.update(_USED.findall(quoted[0]))
        head, equals, rest = quoted[0].partition("=")
        if not equals:
            return quoted[0][0] + _masked_line(quoted[0][1:], self._removed)
        if MASK in quoted[0] or not _NOT_LITERAL.sub("", quoted[0]).strip("\"' ") or _DELETES.fullmatch(rest):
            return quoted[0]
        self._removed.append(quoted[0][1:-1])
        return head + equals + MASK + quoted[0][0]


# --- Code ---

# A text in quotes; those of code in an argument may have backslashes before them.
_LITERAL = (r"(?P<quote>\\{0,4}(?:(?P<long>\"{3}|'{3}|`)|[\"']))"
            r"(?P<text>(?:(?!(?P=quote))(?:\\.|(?(long).|[^\n])))*+)(?P=quote)")
_IN_QUOTES = re.compile(_LITERAL, re.S)
_TOKEN = re.compile(rf"{_LITERAL}|(?P<comment>(?:#|//)[^\n]*)|(?P<open>[(\[{{])|(?P<close>[)\]}}])|(?P<end>[;\n])|\w+|.", re.S)
_FIRST = r"\(\s*((?:[^(),]|\((?:[^()]|\([^()]*\))*\))*+)"  # argument of a call
_WRITES_FILE = re.compile(  # with the path as an argument
    rf"\b(?:open{_FIRST}(?=,\s*(?:mode\s*=\s*)?\\{{0,4}}[\"'](?:[wax]|r\+))"
    rf"|(?:(?:write|append|output)\w*(?:File|Json|JSON)\w*|(?:File|Bun)\.write|createWriteStream|set_key|file_put_contents){_FIRST})")
_WRITES_IT = re.compile(r"\.(?:write\w*|open\(\s*(?:mode\s*=\s*)?\\{0,4}[\"'][wax])")  # with the path or the file before it
_WRITES_LAST = re.compile(r"\b(?:dump\([^\n]*?,\s*(\w+)\s*[,)]|print\([^\n]*?\bfile\s*=\s*(\w+)|(?:fwrite|os\.write|writeSync)\(\s*\$?(\w+))"
                          r"|\.write\(\s*(\w+)\s*[,)]")
_WRITER = re.compile(  # every command that writes has it
    rf">|\bof=|/dev/stdin|\b(?:tee|sponge|(?:Set|Add)-Content|Out-File|sed|perl|yq|dotenv|sops)\b|{_WRITES_FILE.pattern}|{_WRITES_IT.pattern}")
_BINDS = re.compile(r"^\s*(?:(?:const|let|var|my)\s+)?\$?(\w+)\s*(?::[^=\n]*)?=(?!=)|\bas\s+(\w+)|\bfor\s+(\w+)\s+in\b", re.M)
_CHANGES = re.compile(
    r"(?:^|[;)])\s*(?:(?:const|let|var|my)\s+)?\$?(\w+)(?:\[[^\]\n]*\])*\s*"
    r"(?:[+|.]?=(?!=)|\.(?:append|update|extend|insert|push|set\w*|add)\()", re.M)
_LOOPS = re.compile(r"\bfor\b[\s(]+(?:(?:const|let|var)\s+)?([\w\s,()\[\]]+?)\s+(?:in|of)\b")
_CALLS = re.compile(  # whose result is no path and no open file
    r"\b(?!(?:Path|PurePath|str|open|join|joinpath|resolve|abspath|expanduser|expandvars|with_name|createWriteStream|fopen)\()\w+\(")
_INNER_CALL = re.compile(r"(?<![\w.)\]])[\w.]*\w\([^()]*\)")
_FUNCTION = re.compile(r"\b(?:def|function|func)\s+(\w+)\s*\(\s*(?:self\s*,\s*)?(\w+)")
_NAME = re.compile(r"[A-Za-z_]\w*")
_IN_BRACES = re.compile(r"\{(\w+)")
# The values that code writes, assigns, or puts in the place of others, and a setting in any text.
_VALUES = re.compile(
    r"(?:\b(?:re\w*place\w*|g?subn?|\w*write\w*|\w*append\w*|set\w*|update|print|insert|push|extend|add|file_put_contents|dedent)\("
    r"|(?<![=!<>])[=:](?!=))"
    rf"(?:\s*+,?+\s*+(?:[rbfu]{{0,2}}+{_LITERAL}|[\w.]++(?!\()|[{{\[(]))++", re.S)
_SETTING = re.compile(r"([\"'`\n]\s*(?:export\s+)?[A-Za-z_]\w*=)(?!\\{0,4}[\"'`]|\{)([^\"'`\n\\]+)")
_NO_VALUE = re.compile(r"(?i)utf-?8|(?:\\+[nrt]|\W)*|.{0,2}", re.S)


def masked_code(code: str, removed: list[str]) -> str:
    """Code without the texts that it writes to sensitive files. They are added to `removed`."""
    if not (_WRITES_FILE.search(code) or _WRITES_IT.search(code)) or not _names_secret_file(code):
        return code
    lines = _lines(code)
    given = _given_to_writers(code)
    paths: set[str] = set()  # variables that hold the path of such a file, or the open file
    writing, calling = set(), set()
    for at, line in enumerate(lines):
        if not (_names_secret_file(line) or paths and not paths.isdisjoint(_NAME.findall(line))):
            continue
        if any(_names_secret_file(place) or not paths.isdisjoint(_NAME.findall(place)) for place in _places(line)):
            writing.add(at)
        if given and any(_names_secret_file(path) or not paths.isdisjoint(_NAME.findall(path)) for path in given.findall(line)):
            writing.add(at)
            calling.add(at)
        if not _CALLS.search(_without_inner_calls(line, paths)):
            paths.update(name for names in _BINDS.findall(line) for name in names if name)
    values: set[str] = set()  # variables that hold what is written
    for at in reversed(range(len(lines))) if writing else ():
        changed = [*_CHANGES.findall(lines[at]), *(name for names in _LOOPS.findall(lines[at]) for name in _NAME.findall(names))]
        if at in writing or not values.isdisjoint(changed):
            values.update(_NAME.findall(_IN_QUOTES.sub(" ", lines[at])))
            values.update(name for text in _IN_QUOTES.finditer(lines[at]) for name in _IN_BRACES.findall(text["text"]))
            values -= paths
            lines[at] = _masked_line(lines[at], removed, at in calling)
    return "".join(lines)


def _names_secret_file(code: str) -> bool:
    return any(not re.search(r"\s", text["text"]) and is_sensitive_path(text["text"]) for text in _IN_QUOTES.finditer(code))


def _given_to_writers(code: str) -> re.Pattern | None:
    """The first argument in calls of those functions of this code that write to the file it names."""
    parts = _FUNCTION.split(code)
    names = [name for name, path, body in zip(parts[1::3], parts[2::3], parts[3::3])
             if any(path in _NAME.findall(place) for line in _lines(body) for place in _places(line))]
    return re.compile(rf"(?<!def )\b(?:{'|'.join(names)}){_FIRST}") if names else None


def _without_inner_calls(line: str, paths: set[str]) -> str:
    """A statement without the calls in it that get no path of a sensitive file: join(getcwd(), ".env")."""
    def shorter(call: re.Match) -> str:
        return call[0] if _names_secret_file(call[0]) or not paths.isdisjoint(_NAME.findall(call[0])) else "x"

    for _ in range(4):
        line = _INNER_CALL.sub(shorter, line)
    return line


def _lines(code: str) -> list[str]:
    """Code in statements. One goes on while a bracket is open."""
    lines, start, depth = [], 0, 0
    for token in _TOKEN.finditer(code):
        if token["open"]:
            depth += 1
        elif token["close"]:
            depth = max(depth - 1, 0)
        elif token["end"] and not depth:
            lines.append(code[start:token.end()])
            start = token.end()
    return [*lines, code[start:]]


def _places(line: str) -> list[str]:
    """What tells to which file a statement writes."""
    named = [first or other for first, other in _WRITES_FILE.findall(line)]
    named += [line[:match.start()] for match in _WRITES_IT.finditer(line)][-1:]
    return named + ["".join(match) for match in _WRITES_LAST.findall(line)]


def _masked_line(line: str, removed: list[str], is_whole: bool = False) -> str:
    """A statement without the texts that it gives to something, or without all its texts."""
    def hide(literal: re.Match) -> str:
        text = literal["text"]
        name = re.match(r"(?:\^?\w+=)?", text)[0]
        if MASK in text or is_sensitive_path(text) or _NO_VALUE.fullmatch(text, len(name)):
            return literal[0]
        removed.append(text)
        return literal["quote"] + name + MASK + literal["quote"]

    def hide_setting(setting: re.Match) -> str:
        if MASK in setting[0] or _NO_VALUE.fullmatch(setting[2]):
            return setting[0]
        removed.append(setting[0][1:])
        return setting[1] + MASK

    line = _IN_QUOTES.sub(hide, line) if is_whole else _VALUES.sub(lambda values: _IN_QUOTES.sub(hide, values[0]), line)
    return _SETTING.sub(hide_setting, line)
