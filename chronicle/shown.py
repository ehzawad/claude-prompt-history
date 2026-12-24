"""What the result of a call shows of files that hold secrets."""
from __future__ import annotations

import re
import shlex
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

from . import shell
from .secretfile import file_name, is_sensitive_path

# What of a result is masked: all of it, the values in lines of NAME=value, those in lines of any such form, or what is
# told to come from such a file: ".env:3:PIN=...", or its part in a diff.
WHOLE, PAIRS, LINES, TOLD = "whole", "pairs", "lines", "told"

COMMAND_KEYS = ("command", "cmd", "script")
CODE_KEY = "code"
_PATH_KEYS = frozenset(
    "file_path filePath notebook_path filename path file paths file_paths files uri filepath file_name relative_path"
    " absolute_path target_file".split())

_OF_PAIRS = re.compile(r"(?i)\.env(?:rc|\..+)?|.+\.env|\.npmrc")  # they hold lines of NAME=value
# Commands that print what files hold; some get a pattern before the files, and some print less than whole lines.
_READERS = frozenset(
    "cat bat diff head tail less more tac nl strings xxd od hexdump base64 cut paste rev sort uniq tr xargs column fold fmt pr"
    " expand comm join shuf look dd ed iconv xmllint type gc Get-Content".split())
_PATTERN_FIRST = frozenset("grep egrep fgrep rg ag sed awk gawk jq yq".split())
# Commands that print a file only when they are told so, unless it goes to another one.
_PRINTS_WHEN = {name: re.compile(told) for names, told in (
    ("perl ruby", r"^(?!(?:.* )?-\w*i)(?:.* )?-[\w.]*[np]\w*(?: |$)"),
    ("sops", r"^(?!.*(?: -i | --in-place ))(?:.* )?(?:-d|(?:--)?decrypt) "), ("gpg gpg2 age", r"(?:^| )(?:-d|--decrypt) "),
    ("ansible-vault", r"^view |^decrypt (?:.* )?--output[= ]-(?: |$)"), ("openssl", r"^(?:enc|rsa|dsa|ec|pkey|pkcs8|pkcs12) "), ("ssh-keygen", r"(?:^| )-y(?: |$)"),
    ("unzip", r"(?:^| )-p "), ("tar", r"(?:^|(?:^| )-)\w*O|--to-stdout"), ("dotenv", r"(?:^| )(?:list|get)(?: |$)"),
    ("python python3", r"(?:^| )-m json\.tool(?: |$)"), ("cp", r" /dev/(?:stdout|stderr|tty)$"), ("curl wget", "(?:^| )file://"))
    for name in names.split()}
_DECRYPT = frozenset(("sops", "ansible-vault"))  # what they print is secret whatever the name of the file
_OPTIONS = 50  # of its words are looked at for that
_TO_FILE = re.compile(r"(?:^| )(?:-o|-out|-noout|--output(?!=-(?: |$))\S*)(?: |$)(?!-(?: |$))")
_TELLERS = frozenset("diff grep egrep fgrep rg cmp".split())
_TELLS_ONLY = re.compile(r"(?:^| )(?:-q|--quiet|--brief)(?: |$)")  # whether files differ or hold something
_CHANGERS = _PRINTS_WHEN.keys() | frozenset("awk gawk jq yq cut tr base64 xxd od hexdump paste rev python python3 node perl ruby read done".split())
_SEARCHERS = frozenset("grep egrep fgrep rg ag diff show log stash".split())  # what tells from which file a line is
_SHELLS = frozenset("sh bash zsh dash ksh ssh su eval watch script exec-env".split())  # they run a word as a script
_QUIET = frozenset(
    "cd set export declare local readonly typeset source . true false sleep for done fi test [ [[ mkdir touch chmod rm cp mv ln unset"
    " read trap wait exit return".split())
_OPENS = (r"\b(?:f?open|read(?:Text)?File(?:Sync)?|createReadStream|load_dotenv|dotenv_values|file_get_contents|parse_ini_file"
          r"|(?:File|IO)\.(?:read|foreach)\w*|Bun\.file")
_READS = re.compile(rf"{_OPENS}|Path|config)\(((?:[^()]|\((?:[^()]|\([^()]*\))*\)){{0,400}})")
_READ_AFTER = re.compile(r"[\"']([^\"'\s]+)[\"']\s*\)+\.(?:read|open\()")  # (root / ".env").read_text()
_BOUND = re.compile(r"\b(\w+)\s*(?:=|\bin\b)([^\n;=]{0,300})")  # a variable of code, and perhaps the path in it
_IN_QUOTES = re.compile(r"[\"'`]([^\"'`\n]+)[\"'`]")
_READS_BOUND = re.compile(rf"{_OPENS})\(\s*(\w+)|\b(\w+)\.(?:read_|open\()")
_OF_ENVIRONMENT = re.compile(r"\benviron\b|\bgetenv\b|\bprocess\.env\b|\bENV\b")
_ENV_FILE = re.compile(r"(?:--env-file[= ]|\bexec-env |\bdotenvx? (?:\S+ ){0,5}?-[ef] ?)(\S+)")
# What takes the settings of .env into its environment without naming the file, in Python and in Node.
_LOADS = re.compile(r"\b(?:(?:load|find)_dotenv|dotenv_values)\(\s*\)|\bdotenv\b[\"')\\]*\.config\(\s*\)|\bdotenv/config\b")
_PRINTED = re.compile(r"\b(?:p?print|p?puts|stdout\.write|console\.\w+)\b([^\n;]+)")  # by code
_PART = r"(?:\[(?!\d*:)|\.get\()"  # of what a file holds, not a slice of the text
_COMPOSED = frozenset(("config", "convert"))  # docker compose config shows the settings with their values, but not with these
_WITHOUT_VALUES = frozenset("-q --quiet --services --images --volumes --profiles --networks".split())
_TERMINAL = frozenset(("/dev/stdout", "/dev/stderr", "/dev/tty", "/dev/fd/1", "/dev/fd/2", "/proc/self/fd/1", "/proc/self/fd/2"))
_VARIABLE = re.compile(r"\$\{?[A-Za-z_]")
_ONLY_NAMES = re.compile(  # of the settings in a file
    r"\bcut (?:-s )?-d ?= -f ?1(?![\d,-])|\bawk -F ?=(?: [^{]*)? ?\{ ?print \$1 ?;? ?\}|\bsed (?:-\w+ )*s/=\.\*/[^/]*/")
_SCRIPT = re.compile(r"[\s;|&]")
_EXPANDED = re.compile(r"(?:^|[;&|\n])[ \t]*cat[ \t]*<<-?[ \t]*\w+[ \t]*\n\Z")  # cat <<EOF prints what the variables and commands in it stand for
_EXPANDS = re.compile(r"\$\((?:[^()]|\([^()]*\))*\)|`[^`]*`|\$\{?\w+\}?")
_TRACES = re.compile(r"-\w*x\w*")  # set -x, bash -x: a shell prints each command


def shows(tool_input: object) -> str:
    """What of the result of a call came from a sensitive file, "" when nothing did."""
    if not isinstance(tool_input, dict):
        return ""
    if any(map(names_file, _dicts(tool_input))):
        return WHOLE
    script = "\n".join(_scripts(tool_input))
    if not script:
        return TOLD if "pattern" in tool_input else ""
    parts, code = list(shell.parts(script)), [script]
    for (head, _), (document, is_document) in zip(parts, parts[1:]):
        if is_document and not shell.INTERPRETER.search(head.rstrip("\n").rsplit("\n", 1)[-1]):
            code = [text for text, is_document in parts if not is_document]
    shown = _Shown()
    shown.add(shell.commands("".join(text for text, is_document in parts if not is_document)))
    for (head, _), (document, is_document) in zip(parts, parts[1:]):
        if is_document and _EXPANDED.search(head):
            shown.add(shell.commands("echo " + " ".join(_EXPANDS.findall(document))))
    if opened := [path for text in code for path in _opened(text) if is_sensitive_path(path)]:
        shown.files += opened
        shown.other = True
        shown.is_changed |= any(map(_prints_values, code))
    if not shown.files:
        return LINES if shown.is_names else TOLD if shown.is_search else ""
    if not shown.is_names and (not shown.other or shown.is_changed):
        return WHOLE
    return PAIRS if not shown.is_names and all(_OF_PAIRS.fullmatch(file_name(file)) for file in shown.files) else LINES


def _opened(code: str) -> Iterator[str]:
    """The files that code reads."""
    read = {name for names in _READS_BOUND.findall(code) for name in names}
    given = [*_READS.findall(code), *(path for name, path in _BOUND.findall(code) if name in read)]
    yield from (path for one in given for path in _IN_QUOTES.findall(one))
    yield from _READ_AFTER.findall(code)
    if _LOADS.search(code) and _PRINTED.search(code):
        yield ".env"


def _prints_values(code: str) -> bool:
    """Whether code prints single values that it takes from its environment or from a file of secrets."""
    said = "\n".join(_PRINTED.findall(code))
    if _OF_ENVIRONMENT.search(said) or re.search(rf"\){_PART}", said) and any(map(is_sensitive_path, _IN_QUOTES.findall(said))):
        return True
    return any(
        re.search(rf"\b{name}\b", said) if _OF_ENVIRONMENT.search(taken) else
        re.search(rf"\b{name}{_PART}", said) and (_LOADS.search(taken) or any(map(is_sensitive_path, _IN_QUOTES.findall(taken))))
        for name, taken in _BOUND.findall(code))


def _scripts(tool_input: dict) -> Iterator[str]:
    """The commands and the code that a call runs."""
    for key in (*COMMAND_KEYS, CODE_KEY):
        given = tool_input.get(key)
        if isinstance(given, str):
            yield given
        elif isinstance(given, list) and all(isinstance(word, str) for word in given):
            yield shlex.join(given)


@dataclass
class _Shown:
    """What the commands of a script print."""
    files: list[str] = field(default_factory=list)  # the sensitive files among it
    other: bool = False  # anything else too
    is_changed: bool = False  # a file is not printed line by line as it is
    is_names: bool = False  # the names of the settings in such a file, without their values
    is_search: bool = False
    sourced: list[str] = field(default_factory=list)  # sensitive files that set variables
    copies: dict[str, str] = field(default_factory=dict)  # of such files under other names
    is_traced: bool = False  # the shell prints each command that it runs

    def add(self, commands: list[shell.Command]) -> None:
        in_pipe: list[str] = []  # words of the commands before in the same pipe
        fed: int | None = None  # how many files were found before the first of them that prints one
        for command in commands:
            if not command.is_piped:
                in_pipe, fed = [], None
            if self.copies:
                command.words, command.reads = ([self.copies.get(word, word) for word in words] for words in (command.words, command.reads))
            found = self._found(command, in_pipe)
            in_pipe += command.words
            name = _program(command.words)
            if name == "cp" and any(map(is_sensitive_path, command.words[1:-1])):
                self.copies[command.words[-1]] = command.words[-2]
            if name == "set":
                self.is_traced = any(map(_TRACES.fullmatch, command.words[1:]))
            self.is_search |= found.is_search or not _SEARCHERS.isdisjoint(command.words)
            if name in ("source", "."):
                files = list(filter(is_sensitive_path, command.words[1:]))
                self.sourced += files
                self.files += files * self.is_traced
            if command.writes and _TERMINAL.isdisjoint(command.writes + command.words * (name == "tee")):
                self.copies |= dict.fromkeys(command.writes, found.files[0]) if found.files else {}
                continue
            self.is_names |= found.is_names
            self.other |= found.other and fed is None
            if fed is None and found.files:
                fed = len(self.files)
            self.files += found.files
            if fed is not None and _ONLY_NAMES.search(" ".join(command.words)):
                del self.files[fed:]
                self.is_names = True
            else:
                self.is_changed |= found.is_changed or fed is not None and _changes(command.words)

    def _found(self, command: shell.Command, in_pipe: list[str]) -> _Shown:
        """What one command prints."""
        words, name, inner = command.words, _program(command.words), _Shown(sourced=self.sourced)
        inner.add(command.inner)
        given = [*self.sourced, *(inner.files if name == "env" else ()),
                 *filter(is_sensitive_path, _ENV_FILE.findall(" ".join(words)))]  # what sets variables for it
        found = _Shown(sourced=given if len(given) > len(self.sourced) else self.sourced)
        if name in ("echo", "printf"):
            found.files += inner.files or (self.sourced if any(map(_VARIABLE.search, words)) else ())
            found.other, found.is_changed = not found.files, bool(found.files)
            found.is_names, found.is_search = inner.is_names, inner.is_search
        elif name in ("export", "eval") and inner.files:
            self.sourced += inner.files
        elif words == ["set"] or _lists_variables(words):
            found.files += given
            found.other = not given or "printenv" not in words[:-1]
            found.is_changed = bool(given) and "printenv" in words[:-1]
        elif given and not _COMPOSED.isdisjoint(words) and _WITHOUT_VALUES.isdisjoint(words):
            found.files += given
            found.is_changed = True
        elif name in ("done", ""):  # the input of a loop, or the whole file in $(< .env)
            found.files += filter(is_sensitive_path, command.reads)
        elif not _SHELLS.isdisjoint(words) and (scripts := list(filter(_SCRIPT.search, words))):
            found.is_traced = any(map(_TRACES.fullmatch, words))
            for script in scripts:
                found.add(shell.commands(script))
        elif given and shell.INTERPRETER.fullmatch(name) and any(map(_OF_ENVIRONMENT.search, words)):
            found.files += given
            found.is_changed = any(map(_prints_values, words))
            found.other = not found.is_changed
        else:
            found.files, is_all = _files_shown(words, command.reads)
            if not found.files and ("xargs" in words or "-exec" in words) and not (_READERS | _PATTERN_FIRST).isdisjoint(words):
                found.files += filter(is_sensitive_path, [*in_pipe, *words])
            if not found.files and not (_READERS | _PATTERN_FIRST).isdisjoint(words):  # cat $(find . -name .env)
                found.files += (word for one in command.inner for word in one.words if is_sensitive_path(word))
            found.other = not is_all and bool(words) and name not in _QUIET
        return found


def _program(words: list[str]) -> str:
    return words[0].rsplit("/", 1)[-1] if words else ""


def _lists_variables(words: list[str]) -> bool:
    """Whether a command prints variables: printenv PIN, env, export -p, declare -p PIN, also behind docker run."""
    return ("printenv" in words or words[-1:] == ["env"]
            or words[:1] and words[0] in ("export", "declare", "typeset", "readonly") and "-p" in words)


def _changes(words: list[str]) -> bool:
    """Whether a command prints less than whole lines of what it reads."""
    return not _CHANGERS.isdisjoint(words) or "-o" in words or "sed" in words and "-n" not in words


def _is_told_to_print(name: str, rest: list[str]) -> bool:
    options = " ".join(rest)
    return bool(_PRINTS_WHEN[name].search(options)) and not _TO_FILE.search(options)


def _files_shown(words: list[str], reads: list[str]) -> tuple[list[str], bool]:
    """The sensitive files that a command prints, and whether it prints nothing else."""
    git = words.index("git") if "git" in words else len(words)
    for at, word in enumerate(words):
        name, is_git = word.rsplit("/", 1)[-1], at > git and word in ("diff", "show")
        is_told = name in _PRINTS_WHEN and _is_told_to_print(name, words[at + 1:][:_OPTIONS])
        if name in _READERS or name in _PATTERN_FIRST or is_git or is_told:
            files = [w for w in words[at + 1:] if not w.startswith("-") and not w.isdigit()]
            if name == "dd":
                files = [w[3:] for w in files if w.startswith("if=")]
                if any(w.startswith("of=") for w in words):
                    return [], True
            if name in _TELLERS and _TELLS_ONLY.search(" ".join(words)):
                return [], False
            if is_git:
                files = [file.split(":", 1)[-1] for file in files]
            elif name in _PATTERN_FIRST or name.startswith("python"):  # behind python3 -m stands the module
                files = files[1:] or (files if any(map(str.isdigit, words[at + 1:])) else [])  # a number may be the pattern
            elif is_told and name in _DECRYPT:
                return files[-1:], True
            elif name == "dotenv":
                files = list(filter(is_sensitive_path, files)) or [".env"]
            files += reads
            if name == "sed" and shell.IN_PLACE.search(" ".join(words)):
                return [], True
            sensitive = list(filter(is_sensitive_path, files))
            return sensitive, bool(sensitive) and len(sensitive) == len(files) and not is_git
    return [], False


def names_file(value: dict) -> bool:
    """Whether an object is about a sensitive file: the input of a call, a file that was read, a change."""
    for key in () if _PATH_KEYS.isdisjoint(value) else _PATH_KEYS & value.keys():
        named = value[key]
        if isinstance(named, str) and is_sensitive_path(named):
            return True
        if isinstance(named, list) and any(isinstance(name, str) and is_sensitive_path(name) for name in named):
            return True
    return False


def _dicts(value: object) -> Iterator[dict]:
    if isinstance(value, dict):
        yield value
        value = list(value.values())
    if isinstance(value, list):
        for item in value:
            yield from _dicts(item)
