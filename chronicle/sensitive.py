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
from .plain import places
from .secretfile import MASK, is_sensitive_path
from .shown import CODE_KEY, COMMAND_KEYS, LINES, PAIRS, TOLD, WHOLE, names_file, shows
from .written import masked_code, masked_command

# Strings under these keys tell about a file or a call, not what is in it.
_ABOUT = re.compile(
    r"(?i).*(?:path|name|id|type|role|mode|status|pattern|glob|command|description|encoding|language|reason|stamp)s?")
_SAID = re.compile(
    r"(?i)Exit code \d+|[^=]*(?:no such file or directory|does not exist|not found|permission denied|is a directory|successfully"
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
            how = self.shown_by(value) if value.get("type") == "tool_result" else WHOLE if names_file(value) else ""
        clean = {}
        for key, item in value.items():
            if key == CODE_KEY and isinstance(item, str):
                item = masked_code(item, removed)
            elif key in COMMAND_KEYS and isinstance(item, str):
                item = masked_command(item, removed)
            elif key in COMMAND_KEYS and isinstance(item, list):
                item = [masked_command(word, removed) if isinstance(word, str) else word for word in item]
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


def _blocks(row: dict, kind: str) -> list[dict]:
    message = row.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    content = content if isinstance(content, list) else []
    return [block for block in content if isinstance(block, dict) and block.get("type") == kind]


# --- Finding all of it before anything is stored ---

_SEARCHED = 4 << 20  # of a saved output, for values to mask elsewhere
_REMINDER = re.compile(r"</?system-reminder>")
_PATH_IN_JSON = re.compile(rb'ilePath"\s*:\s*"([^"]+)"')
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
                    removed += _outputs(row, outputs, found)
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


def _outputs(row: dict, outputs: list[sources.SourceFile], found: Sensitive) -> list[str]:
    """What is masked in files that hold what a result does not show, because it is long or was not there yet."""
    removed: list[str] = []
    results = _blocks(row, "tool_result")
    for result in results:
        if not (how := found.shown_by(result)):
            continue
        said = json.dumps([result, row.get("toolUseResult") if len(results) == 1 else None])
        for output in outputs:
            if output.rel not in found.files and output.path.stem in said:
                found.files[output.rel] = how
                with sources.open_file(output) as saved:
                    masked_text(saved.read(_SEARCHED).decode("utf-8", "replace"), how, removed)
    return removed


def _concerns(line: bytes, found: Sensitive) -> bool:
    if b'"tool_use"' in line or b'"attachment"' in line or b"<bash-" in line:
        return True
    if any((path := _PATH_IN_JSON.match(line, at)) and is_sensitive_path(path[1].decode("utf-8", "replace"))
           for at in places(line, b'ilePath"')):
        return True  # Claude Code tells what a command changed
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
