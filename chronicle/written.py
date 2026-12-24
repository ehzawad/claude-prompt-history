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
_TEE = re.compile(r"\btee\s([^|;&<>\n]+)")
_EDITOR = re.compile(r"\b(?:sed|perl)(?=\s)")
_ASSIGNED = re.compile(r"(?<![\w$\-])([A-Za-z_][\w.]*=)(\"(?:[^\"\\]|\\.)*\"|'[^']*'|[^\s\"'`;|&<>()]+)")
_ARGUMENT = re.compile(r"\"(?:[^\"\\]|\\.)*+(?:\"|\Z)|'[^']*+(?:'|\Z)", re.S)
_HERE_STRING = re.compile(rf"(<<<\s*)({_ARGUMENT.pattern}|[^\s;|&<>()]+)")
_PRINTED = re.compile(
    r"(\b(?:echo|printf)\s+(?:-\w+\s+)*)((?:\"(?:[^\"\\]|\\.)*\"|'[^']*'|[^\"'|;&>\n])+?)(?=\s*(?:>|\|))")
# s/old/new/, and what sed adds or puts in the place of a line.
_SUBSTITUTES = re.compile(r"(?<![\w\\])([sy]([/|#,:@!%~+])(?:\^?[\w.-]+=)?)((?:\\.|(?!\2)[^\\\n])*\2(?:\\.|(?!\2)[^\\\n])*)\2\w*")
_INSERTS = re.compile(r"([\"'](?:[\d,$]+|/[^/\n]*/)?\s*[aic](?:\\\s*|\s+))([^\"'\n]+)")
_DELETES = re.compile(r"[^\w]*[dDpP]\W*")  # '/^PIN=/d'
_NOT_LITERAL = re.compile(r"\$\{?\w+\}?|\$\([^()]*\)|%\w|\\[nt]|\b\w+=|\bexport\b")


def masked_command(command: str, removed: list[str]) -> str:
    """A command without what it writes to sensitive files. That is added to `removed`."""
    if not _WRITER.search(command):
        return command
    out, writer = [], ""
    variables = shell.variables(command) if "$" in command else {}
    for part, is_document in shell.parts(command):
        if not is_document:
            writer = part.rstrip("\n").rsplit("\n", 1)[-1]
            part = _masked_statements(part, variables, removed)
        elif part and any(_writes(statement, variables) for statement in _STATEMENT.findall(writer)):
            removed.append(part)
            part = MASK
        else:
            part = masked_code(part, removed)
        out.append(part)
    return "".join(out)


def _writes(statement: str, variables: dict[str, list[str]]) -> bool:
    editor = _EDITOR.search(statement)
    option = shell.IN_PLACE.search(statement, editor.end()) if editor else None
    named = [statement[option.end():] if option else "", *_TEE.findall(statement)]
    words = [word.strip("\"'") for words in named for word in _WORD.findall(words)]
    return any(is_sensitive_path(path) for word in (*_WRITES_TO.findall(statement), *words)
               for path in shell.expanded(word, variables))


def _masked_statements(command: str, variables: dict[str, list[str]], removed: list[str]) -> str:
    def hide(match: re.Match) -> str:
        if len(re.sub(r"\W", "", _NOT_LITERAL.sub("", match[match.lastindex]))) < 3:
            return match[0]
        removed.append(match[0])
        return match[1] + MASK

    def masked(match: re.Match) -> str:
        statement = match[0]
        if shell.INTERPRETER.search(statement):
            statement = _ARGUMENT.sub(lambda code: code[0][0] + masked_code(code[0][1:], removed), statement)
        if not _writes(statement, variables):
            return statement
        for pattern in (_SUBSTITUTES, _INSERTS) if _EDITOR.search(statement) else ():
            statement = pattern.sub(hide, statement)
        for pattern in (_HERE_STRING, _PRINTED, _ASSIGNED):
            statement = pattern.sub(hide, statement)
        return _ARGUMENT.sub(lambda argument: _masked_argument(argument, removed), statement)

    return _STATEMENT.sub(masked, command)


def _masked_argument(quoted: re.Match, removed: list[str]) -> str:
    """A text in quotes without the values in it: 's/^PIN=.*/PIN=.../', "PIN=..."."""
    head, equals, rest = quoted[0].partition("=")
    if not equals or MASK in quoted[0] or not _NOT_LITERAL.sub("", quoted[0]).strip("\"' ") or _DELETES.fullmatch(rest):
        return quoted[0]
    removed.append(quoted[0][1:-1])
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
_WRITES_LAST = re.compile(r"\b(?:dump\([^\n]*?,\s*(\w+)\s*[,)]|print\([^\n]*?\bfile\s*=\s*(\w+)|fwrite\(\s*\$?(\w+))")
_WRITER = re.compile(rf">|\btee\b|\bof=|/dev/stdin|\b(?:sed|perl)\b|{_WRITES_FILE.pattern}|{_WRITES_IT.pattern}")  # every command that writes has it
_BINDS = re.compile(r"^\s*(?:(?:const|let|var|my)\s+)?\$?(\w+)\s*(?::[^=\n]*)?=(?!=)|\bas\s+(\w+)|\bfor\s+(\w+)\s+in\b", re.M)
_CHANGES = re.compile(
    r"(?:^|[;)])\s*(?:(?:const|let|var|my)\s+)?\$?(\w+)(?:\[[^\]\n]*\])*\s*"
    r"(?:[+|.]?=(?!=)|\.(?:append|update|extend|insert|push|set\w*|add)\()", re.M)
_LOOPS = re.compile(r"\bfor\b[\s(]+(?:(?:const|let|var)\s+)?([\w\s,()\[\]]+?)\s+(?:in|of)\b")
_CALLS = re.compile(  # whose result is no path and no open file
    r"\b(?!(?:Path|PurePath|str|open|join|joinpath|resolve|abspath|expanduser|expandvars|with_name|createWriteStream|fopen)\()\w+\(")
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
    paths: set[str] = set()  # variables that hold the path of such a file, or the open file
    writing = set()
    for at, line in enumerate(lines):
        if not (_names_secret_file(line) or paths and not paths.isdisjoint(_NAME.findall(line))):
            continue
        if any(_names_secret_file(place) or not paths.isdisjoint(_NAME.findall(place)) for place in _places(line)):
            writing.add(at)
        if not _CALLS.search(line):
            paths.update(name for names in _BINDS.findall(line) for name in names if name)
    values: set[str] = set()  # variables that hold what is written
    for at in reversed(range(len(lines))) if writing else ():
        changed = [*_CHANGES.findall(lines[at]), *(name for names in _LOOPS.findall(lines[at]) for name in _NAME.findall(names))]
        if at in writing or not values.isdisjoint(changed):
            values.update(_NAME.findall(_IN_QUOTES.sub(" ", lines[at])))
            values.update(name for text in _IN_QUOTES.finditer(lines[at]) for name in _IN_BRACES.findall(text["text"]))
            values -= paths
            lines[at] = _masked_line(lines[at], removed)
    return "".join(lines)


def _names_secret_file(code: str) -> bool:
    return any(not re.search(r"\s", text["text"]) and is_sensitive_path(text["text"]) for text in _IN_QUOTES.finditer(code))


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


def _masked_line(line: str, removed: list[str]) -> str:
    def hide(literal: re.Match) -> str:
        text = literal["text"]
        if MASK in text or is_sensitive_path(text) or _NO_VALUE.fullmatch(text):
            return literal[0]
        removed.append(text)
        name = re.match(r"\^?\w+=", text)
        return literal["quote"] + (name[0] if name else "") + MASK + literal["quote"]

    def hide_setting(setting: re.Match) -> str:
        if MASK in setting[0]:
            return setting[0]
        removed.append(setting[0][1:])
        return setting[1] + MASK

    return _SETTING.sub(hide_setting, _VALUES.sub(lambda values: _IN_QUOTES.sub(hide, values[0]), line))
