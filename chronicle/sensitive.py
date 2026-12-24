"""Mask what came from files that hold secrets, or went into them.

Where a call read or wrote such a file, and in Claude Code's own copies of that call, its content is masked as a whole,
whatever it looks like. Elsewhere only those of its values are masked that are secrets by themselves: a word that also
stands in such a file is still a word.
"""
from __future__ import annotations

import contextlib
import json
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

from . import rows, sources
from .judge import is_credential, is_secret_alone

MASK = "[redacted:sensitive-file]"

# --- Which files, and which commands show or write them ---

_NAME = re.compile(
    r"(?i)\.env(?:rc|\.(?!(?:example|sample|template|dist|defaults?)$)[\w.-]+)?|.+\.env"
    r"|.+\.(?:pem|key|p12|pfx|jks|keystore|ppk|kdbx)"
    r"|id_|id_(?:rsa|dsa|ecdsa|ed25519)(?:[_.-](?!pub$)[\w.-]+)?"
    r"|\.?credentials?(?:[_-][\w-]+)*(?:\.(?:json|ya?ml|toml|ini|csv|txt|xml|cfg|conf|enc))?"
    r"|\.?secrets?\.(?:json|ya?ml|toml|ini|txt)"
    r"|cookies?\.txt|cookie[_-]?jar(?:\.txt)?|[._]netrc|\.npmrc|\.pypirc|\.pgpass|\.htpasswd|\.git-credentials"
    r"|\.dockercfg|\.vault-token"
    r"|kubeconfig|service[_-]?account[\w.-]*\.json")
_PATH = re.compile(
    r"/\.ssh/(?!(?:config|known_hosts|authorized_keys)|.*\.pub$)[^/]+$|/\.docker/config\.json$|/\.kube/config$")
_OF_PAIRS = re.compile(r"(?i)\.env(?:rc|\..+)?|.+\.env|\.npmrc")  # they hold lines of NAME=value

_WORD = re.compile(r"(?:[^\s\"'<>]|\"[^\"]*\"|'[^']*')+|<")
_READERS = frozenset("cat bat diff head tail less more tac nl strings xxd od hexdump base64 cut sort uniq".split())
_PATTERN_FIRST = frozenset("grep egrep fgrep rg ag sed awk gawk jq yq".split())
_SEARCHERS = frozenset("grep egrep fgrep rg ag diff show log stash".split())  # what tells from which file a line is
_QUIET = frozenset("cd set export source . true sleep".split())
_FOR_EACH = re.compile(r"\bxargs\b|\s-exec\s|\bfor\s")  # hands the files that it found to another command
_READS = re.compile(
    r"\b(?:open|Path|readFile(?:Sync)?|load_dotenv|dotenv_values|config)\(\s*(?:\{\s*path:\s*)?[\"']([^\"'\n]+)[\"']")
# One command, up to the ; or && that ends it; what quotes and brackets hold belongs to it.
_STATEMENT = re.compile(
    r"(?:\"(?:[^\"\\]|\\.)*\"|'[^']*'|\{[^{}]*\}|\([^()]*\)|\\.|\d?>&\d?|&>|[^;&\n\"'\\])+", re.S)
_WRITES_TO = re.compile(r"(?:(?<![=\-<>])>>?|\btee(?:\s+-a)?)\s*[\"']?([^\s\"'<>|;&()]+)")
_EDITOR = re.compile(r"\b(?:sed|perl)(?=\s)")
_IN_PLACE = re.compile(r"\s-\w*i\b")
_OPENS = re.compile(
    r"\bopen\(\s*[\"']([^\"'\n]+)[\"']\s*,\s*[\"'][wax]|\bPath\(\s*[\"']([^\"'\n]+)[\"']\s*\)\.write_text")
_WRITER = re.compile(r">|\btee\b|\b(?:sed|perl)\b|\bopen\(|\bPath\(")  # what every command has that writes one
_HEREDOC = re.compile(r"^[^\n]*<<-?\s*\\?[\"']?(\w+)[\"']?[^\n]*\n", re.M)
_SHELL = re.compile(r"\b(?:ba|da|k|z)?sh\b")

# What of a result is masked: all of it, the values in lines of NAME=value, those in lines of any such form, or what is
# told to come from such a file: ".env:3:PIN=...", or its part in a diff.
WHOLE, PAIRS, LINES, TOLD = "whole", "pairs", "lines", "told"


def is_sensitive_path(path: str) -> bool:
    return bool(_NAME.fullmatch(_name(path)) or _PATH.search("/" + path))


def _name(path: str) -> str:
    """The name of a file, .env for .env* too."""
    return path.rsplit("/", 1)[-1].removesuffix("*").removesuffix(".")


def shows(tool_input: object) -> str:
    """What of the result of a call came from a sensitive file, "" when nothing did."""
    if not isinstance(tool_input, dict):
        return ""
    if any(map(_names_file, _dicts(tool_input))):
        return WHOLE
    command = tool_input.get("command")
    if not isinstance(command, str):
        return TOLD if "pattern" in tool_input else ""
    command = "".join(part for part, is_document in _parts(command) if not is_document)
    parts = [([word.strip("\"'") for word in _WORD.findall(part)], end)
             for part, end in re.findall(r"([^|;&\n]+)([|;&\n]*)", command)]
    shown = list(filter(is_sensitive_path, _READS.findall(command)))
    other, piped = bool(shown), False
    sourced: list[str] = []
    for words, end in parts:
        files, only = _files_shown(words)
        if words[:1] in (["source"], ["."]):
            sourced += filter(is_sensitive_path, words[1:])
        elif words[:1] in (["env"], ["printenv"]):
            files, only = sourced, False
        shown += files
        if files:
            other |= not only
        elif words and words[0] not in _QUIET and not piped:
            other = True
        piped = end == "|" and (piped or bool(files))
    all_words = [word for words, _ in parts for word in words]
    if not shown and _FOR_EACH.search(command) and not _READERS.isdisjoint(all_words):
        shown = list(filter(is_sensitive_path, all_words))
    if not shown:
        return "" if _SEARCHERS.isdisjoint(all_words) else TOLD
    if not other:
        return WHOLE
    return PAIRS if all(_OF_PAIRS.fullmatch(_name(file)) for file in shown) else LINES


def _parts(command: str) -> Iterator[tuple[str, bool]]:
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


def _files_shown(words: list[str]) -> tuple[list[str], bool]:
    """The sensitive files that a command prints, and whether it prints nothing else."""
    for at, word in enumerate(words):
        name = word.rsplit("/", 1)[-1]
        if name in _READERS or name in _PATTERN_FIRST or name == "git" and words[at + 1:at + 2] in (["diff"], ["show"]):
            files = [w for w in words[at + 1:] if not w.startswith("-") and not w.isdigit() and w != "<"]
            if name not in _READERS:
                files = [file.split(":", 1)[-1] for file in files[1:]] if name == "git" else files[1:]
            sensitive = [file for file in files if is_sensitive_path(file)]
            return sensitive, len(sensitive) == len(files) and name != "git"
    return [], False


def _writes(statement: str) -> bool:
    editor = _EDITOR.search(statement)
    option = _IN_PLACE.search(statement, editor.end()) if editor else None
    edited = [word.strip("\"'") for word in _WORD.findall(statement, option.end())] if option else []
    return any(map(is_sensitive_path, [*_WRITES_TO.findall(statement), *edited])) or _opens(statement)


def _opens(code: str) -> bool:
    """Whether code in Python writes to a sensitive file."""
    return any(map(is_sensitive_path, [path for paths in _OPENS.findall(code) for path in paths]))


# --- Masking a row ---

_PATH_KEYS = frozenset(
    "file_path filePath notebook_path filename path file paths file_paths files uri filepath file_name relative_path"
    " absolute_path target_file".split())
# Strings under these keys tell about a file or a call, not what is in it.
_ABOUT = re.compile(
    r"(?i).*(?:path|name|id|type|role|mode|status|pattern|glob|command|description|encoding|language|reason|stamp)s?")
_SAID = re.compile(
    r"(?i)[^=]*(?:no such file or directory|does not exist|not found|permission denied|is a directory|successfully"
    r"|has been (?:created|updated|written)|in background with id|<tool_use_error>)[^=]*"
    r"|ok|done|file created|\(.{0,60}\)")
_SAVED_TO = re.compile(r"\s*<persisted-output>\n[^\n]*\n")
_LINE_NUMBER = re.compile(r"^\s*(?:[^\s:=]{1,200}:(?=\d+:))?\d+[\t\u2192:]", re.M)
_START = r"^([ \t]*(?:[^\s:=]{1,200}:)?(?:\d+[\t\u2192:-])?[ \t+\-<>]*(?:export[ \t]+)?[\"']?[A-Za-z_][\w.-]*[\"']?"
_LINE = {PAIRS: re.compile(_START + r"=)(?![=\s])(?![^\n]*\$[({])[^\n]+", re.M),
         LINES: re.compile(_START + r"[ \t]*[=:][ \t]*)[^\s{\[][^\n]*|^\S+$", re.M)}
_TOLD = re.compile(  # a line that grep found, or the changes of a file in a diff
    r"^(?P<place>(?:(?P<path>[^\s:]+?)(?::\d+:|-\d+-)|(?P<file>(?=[^\s:]*[./])[^\s:]++):))[^\n]+"
    r"|^(?P<diff>diff --git a/(?P<changed>\S+) [^\n]*\n).*?(?=\ndiff --git |\Z)", re.M | re.S)

_ASSIGNED = re.compile(r"(?<![\w$\-])([A-Za-z_][\w.]*=)(\"(?:[^\"\\]|\\.)*\"|'[^']*'|[^\s\"'`;|&<>()]+)")
_ARGUMENT = re.compile(r"\"(?:[^\"\\]|\\.)*\"|'[^']*'")
_PRINTED = re.compile(
    r"(\b(?:echo|printf)\s+(?:-\w+\s+)*)((?:\"(?:[^\"\\]|\\.)*\"|'[^']*'|[^\"'|;&>\n])+?)(?=\s*(?:>|\|))")
_NOT_LITERAL = re.compile(r"\$\{?\w+\}?|\$\([^()]*\)|%\w|\\[nt]|\b\w+=|\bexport\b")

_BY_USER = re.compile(r"<bash-input>(.*?)</bash-input>|(?<=<bash-stdout>)(.+?)(?=</bash-stdout>)", re.S)


@dataclass
class Sensitive:
    """What a session read from sensitive files or wrote to them."""
    calls: dict[str, str] = field(default_factory=dict)  # id of a call that shows such a file -> what of its result
    rows: dict[tuple[str, int], str] = field(default_factory=dict)  # (source, offset) of a row to mask -> `typed` there
    files: dict[str, str] = field(default_factory=dict)  # source that holds the output of such a call -> what of it
    values: set[str] = field(default_factory=set)  # secrets by themselves, to mask everywhere
    typed: str = ""  # what the last command shows that the user ran with "!"

    def mask(self, value: object, removed: list[str], how: str = "") -> object:
        """A row, or a part that shows `how` much of such a file, without its content. That is added to `removed`."""
        if isinstance(value, str):
            if how:
                return masked_text(value, how, removed)
            return _BY_USER.sub(lambda match: self._typed(match, removed), value) if "<bash-" in value else value
        if isinstance(value, list):
            return [self.mask(item, removed, how) for item in value]
        if not isinstance(value, dict):
            return value
        if not how:
            how = self.shown_by(value) if value.get("type") == "tool_result" else WHOLE if _names_file(value) else ""
        clean = {}
        for key, item in value.items():
            if isinstance(item, str) and key == "command":
                item = _masked_command(item, removed)
            elif isinstance(item, str) and not how and "<bash-" not in item:
                pass  # as nearly every string
            elif key == "toolUseResult":
                item = self.mask(item, removed, self.shown_in(value) or how)
            elif key == "rendered" and self.holds_content(value.get("attachment")):
                item = self.mask(item, removed, WHOLE)
            elif not how or not _is_about(key, item):
                item = self.mask(item, removed, how)
            clean[key] = item
        return clean

    def holds_content(self, attachment: object) -> bool:
        removed: list[str] = []
        self.mask(attachment, removed)
        return bool(removed)

    def _typed(self, match: re.Match, removed: list[str]) -> str:
        if match[1] is not None:
            self.typed = shows({"command": match[1]})
            return match[0]
        return masked_text(match[2], self.typed, removed) if self.typed else match[2]

    def shown_by(self, result: dict) -> str:
        return self.calls.get(str(result.get("tool_use_id")), "")

    def shown_in(self, row: dict) -> str:
        return next(filter(None, map(self.shown_by, _blocks(row, "tool_result"))), "")


def _is_about(key: str, value: object) -> bool:
    if isinstance(value, str) and is_sensitive_path(value):
        return True
    return not isinstance(value, dict) and bool(_ABOUT.fullmatch(key))


def masked_text(text: str, how: str, removed: list[str]) -> str:
    """A text from a sensitive file without its content. What a tool says about the file stays."""
    if how == TOLD:
        def hide_told(match: re.Match) -> str:
            if not is_sensitive_path(match["path"] or match["file"] or match["changed"]):
                return match[0]
            head = match["place"] or match["diff"]
            removed.append(match[0][len(head):])
            return head + MASK
        return _TOLD.sub(hide_told, text)
    if how != WHOLE:
        def hide(match: re.Match) -> str:
            if match[1] is None and not is_credential(match[0]):
                return match[0]
            removed.append(match[0])
            return (match[1] or "") + MASK
        return _LINE[how].sub(hide, text)
    if all(map(_SAID.fullmatch, text.strip().splitlines())):
        return text
    removed.append(text)
    saved = _SAVED_TO.match(text)
    return (saved[0] if saved else "") + MASK


def _masked_command(command: str, removed: list[str]) -> str:
    """A command without what it writes to sensitive files."""
    if not _WRITER.search(command):
        return command
    out, writer = [], ""
    for part, is_document in _parts(command):
        if not is_document:
            writer = part.rstrip("\n").rsplit("\n", 1)[-1]
            part = _masked_statements(part, removed)
        elif part and any(map(_writes, _STATEMENT.findall(writer))):
            removed.append(part)
            part = MASK
        elif _opens(part):
            part = _ARGUMENT.sub(lambda match: _masked_argument(match, removed), part)
        out.append(part)
    return "".join(out)


def _masked_statements(command: str, removed: list[str]) -> str:
    def hide(match: re.Match) -> str:
        if len(re.sub(r"\W", "", _NOT_LITERAL.sub("", match[2]))) < 3:
            return match[0]
        removed.append(match[0])
        return match[1] + MASK

    def masked(match: re.Match) -> str:
        if not _writes(match[0]):
            return match[0]
        statement = _ASSIGNED.sub(hide, _PRINTED.sub(hide, match[0]))
        return _ARGUMENT.sub(lambda argument: _masked_argument(argument, removed), statement)

    return _STATEMENT.sub(masked, command)


def _masked_argument(quoted: re.Match, removed: list[str]) -> str:
    """A text in quotes without the values in it: 's/^PIN=.*/PIN=.../', "PIN=..."."""
    head, equals, _ = quoted[0].partition("=")
    if not equals or MASK in quoted[0] or not _NOT_LITERAL.sub("", quoted[0]).strip("\"' "):
        return quoted[0]
    removed.append(quoted[0][1:-1])
    return head + equals + MASK + quoted[0][0]


def _names_file(value: dict) -> bool:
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


def _blocks(row: dict, kind: str) -> list[dict]:
    message = row.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    content = content if isinstance(content, list) else []
    return [block for block in content if isinstance(block, dict) and block.get("type") == kind]


# --- Finding all of it before anything is stored ---

_SEARCHED = 4 << 20  # of a saved output, for values to mask elsewhere
_REMINDER = re.compile(r"</?system-reminder>")
_RESULT_OF = re.compile(rb'"tool_use_id"\s*:\s*"([^"]+)"')
_NAME_VALUE = re.compile(r"^[ \t+\-]*(?:export\s+)?[\"']?([A-Za-z_][\w.-]*)[\"']?\s*[=:]\s*[\"']?([^\s\"',]+)", re.M)


def collect(files: Iterable[sources.SourceFile]) -> Sensitive:
    """Everything that calls of a session read from sensitive files or wrote to them."""
    found = Sensitive()
    outputs = [file for file in files if file.kind in ("tool-result", "task-output")]
    for file in files:
        if file.kind in sources.ROW_KINDS:
            try:
                _collect_rows(file, outputs, found)
            except OSError:
                continue
    return found


def _collect_rows(file: sources.SourceFile, outputs: list[sources.SourceFile], found: Sensitive) -> None:
    found.typed = ""
    with sources.open_file(file) as handle:
        for start, _, line in rows.lines(handle, file.size):
            if not _concerns(line, found):
                continue
            row, removed, typed = rows.parse(line)[0], [], found.typed
            with contextlib.suppress(RecursionError):  # such a row is kept as text
                if isinstance(row, dict):
                    _collect_calls(row, found)
                    found.mask(row, removed)
                    removed += _outputs(row, line, outputs, found)
                    found.values |= _attached(row, found)
            is_torn = isinstance(row, str) and any(found.calls.get(call, TOLD) != TOLD for call in _results_in(line))
            if removed or is_torn:
                found.rows[file.rel, start] = typed
            for text in removed:
                found.values |= secrets_in(text)


def _collect_calls(row: dict, found: Sensitive) -> None:
    for made in _blocks(row, "tool_use"):
        given = made.get("input")
        if how := shows(given) or _shown_again(found.files, given):
            found.calls[str(made.get("id"))] = how


def _outputs(row: dict, line: bytes, outputs: list[sources.SourceFile], found: Sensitive) -> list[str]:
    """What is masked in files that hold what a result does not show, because it is long or was not there yet."""
    removed: list[str] = []
    if not (how := found.shown_in(row)):
        return removed
    for output in outputs:
        if output.rel not in found.files and output.path.stem.encode() in line:
            found.files[output.rel] = how
            with sources.open_file(output) as saved:
                masked_text(saved.read(_SEARCHED).decode("utf-8", "replace"), how, removed)
    return removed


def _concerns(line: bytes, found: Sensitive) -> bool:
    if b'"tool_use"' in line or b'"attachment"' in line or b"<bash-" in line:
        return True
    return bool(found.calls) and any(call in found.calls for call in _results_in(line))


def _results_in(line: bytes) -> Iterator[str]:
    return (call.decode("utf-8", "replace") for call in _RESULT_OF.findall(line))


def _attached(row: dict, found: Sensitive) -> set[str]:
    """What Claude Code told Claude about an attached file. Its log of requests repeats it word for word."""
    if "rendered" not in row or not found.holds_content(row.get("attachment")):
        return set()
    parts = row["rendered"] if isinstance(row["rendered"], list) else []
    texts = [part["content"] for part in parts if isinstance(part, dict) and isinstance(part.get("content"), str)]
    return _in_json(_REMINDER.sub("", text).strip() for text in texts)


def _shown_again(outputs: dict[str, str], tool_input: object) -> str:
    """What is shown by a call that reads the output of an earlier one."""
    given = json.dumps(tool_input) if outputs else ""
    return next((how for output, how in outputs.items() if output.rsplit("/", 1)[-1].partition(".")[0] in given), "")


def secrets_in(text: str) -> set[str]:
    """The values in a sensitive file that are secrets wherever they stand."""
    pairs = _NAME_VALUE.findall(_LINE_NUMBER.sub("", text))
    return _in_json(value for name, value in pairs if is_secret_alone(name, value))


def _in_json(texts: Iterable[str]) -> set[str]:
    """The texts, as they are and as they stand in JSON."""
    return {form for text in texts if text for form in (text, json.dumps(text, ensure_ascii=False)[1:-1])}
