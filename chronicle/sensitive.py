"""Find text that came from or went into files that hold secrets.

Their content is secret whatever it looks like, so it is collected from the
whole session first and then masked wherever the same text occurs.
"""
from __future__ import annotations

import json
import re
from collections.abc import Iterable

from . import rows, sources
from .judge import MIXED, PASSWORD, is_credential, is_secret, kind_of
from .named import QUOTED

_SENSITIVE_NAME = re.compile(
    r"(?i)\.env(?:rc|\.(?!(?:example|sample|template|dist|defaults?)$)[\w.-]+)?|.+\.env"
    r"|.+\.(?:pem|key|p12|pfx|jks|keystore|ppk|kdbx)"
    r"|id_(?:rsa|dsa|ecdsa|ed25519)(?:[_.-](?!pub$)[\w.-]+)?"
    r"|\.?credentials?(?:[_-][\w-]+)*(?:\.(?:json|ya?ml|toml|ini|csv|txt|xml|cfg|conf|enc))?"
    r"|\.?secrets?\.(?:json|ya?ml|toml|ini|txt)"
    r"|[._]netrc|\.npmrc|\.pypirc|\.pgpass|\.htpasswd|\.git-credentials|\.dockercfg|\.vault-token"
    r"|kubeconfig|service[_-]?account[\w.-]*\.json")
_SENSITIVE_PATH = re.compile(
    r"/\.ssh/(?!(?:config|known_hosts|authorized_keys)|.*\.pub$)[^/]+$|/\.docker/config\.json$|/\.kube/config$")

_WORD = re.compile(r"(?:[^\s\"'<>]|\"[^\"]*\"|'[^']*')+|<")
_READERS = frozenset("cat bat head tail less more tac nl strings xxd od hexdump base64 cut sort uniq".split())
_PATTERN_FIRST = frozenset("grep egrep fgrep rg ag sed awk gawk jq yq".split())
_QUIET = frozenset("cd set export source . true sleep".split())
_WRITES_TO = re.compile(r"(?:>>?|\btee(?:\s+-a)?)\s*[\"']?([^\s\"'<>|;&]+)")
_HEREDOC = re.compile(r"^([^\n]*<<-?\s*\\?[\"']?(\w+)[\"']?[^\n]*)\n(.*?)\n[ \t]*\2\b", re.S | re.M)
_SHELL = re.compile(r"\b(?:ba|da|k|z)?sh\b")
_LINE_NUMBER = re.compile(r"^\s*\d+[\t\u2192:]", re.M)
_NAME_VALUE = re.compile(r"^[ \t+\-]*(?:export\s+)?[\"']?([A-Za-z_][\w.-]*)[\"']?\s*[=:]\s*[\"']?([^\s\"',]+)", re.M)
_PATH_KEYS = ("file_path", "filePath", "notebook_path", "filename", "path")
_WRITTEN_KEYS = ("content", "old_string", "new_string", "new_source")
_NOT_CONTENT = frozenset((*_PATH_KEYS, "type", "tool_use_id", "role", "data", "base64", "media_type", "status"))
_ERROR = re.compile(r"No such file or directory|does not exist|[Pp]ermission denied|<tool_use_error>")
_SHORTEST = 6


def is_sensitive_path(path: str) -> bool:
    return bool(_SENSITIVE_NAME.fullmatch(path.rsplit("/", 1)[-1]) or _SENSITIVE_PATH.search("/" + path))


def sensitive_call(tool_input: object) -> str | None:
    """Whether a call shows a sensitive file: as its "whole" result, "mixed" with other output, or not."""
    if not isinstance(tool_input, dict):
        return None
    if _sensitive_target(tool_input):
        return "whole"
    command = tool_input.get("command")
    if not isinstance(command, str):
        return None
    # A heredoc is data, not commands, unless a shell reads it.
    command = _HEREDOC.sub(lambda match: match[0] if _SHELL.search(match[1]) else match[1], command)
    shown, other, piped = False, False, False
    for part, end in re.findall(r"([^|;&\n]+)([|;&\n]*)", command):
        words = [word.strip("\"'") for word in _WORD.findall(part)]
        only = _shows_only_sensitive(words)
        if only is not None:
            shown, other = True, other or not only
        elif words and words[0] not in _QUIET and not piped:
            other = True
        piped = end == "|" and (piped or only is not None)
    return ("mixed" if other else "whole") if shown else None


def _sensitive_target(tool_input: dict) -> bool:
    return any(isinstance(tool_input.get(key), str) and is_sensitive_path(tool_input[key]) for key in _PATH_KEYS)


def _shows_only_sensitive(words: list[str]) -> bool | None:
    """None when a command prints no sensitive file, else whether it prints nothing but such files."""
    for at, word in enumerate(words):
        name = word.rsplit("/", 1)[-1]
        if name in _READERS or name in _PATTERN_FIRST:
            files = [w for w in words[at + 1:] if not w.startswith("-") and not w.isdigit() and w != "<"]
            files = files[1:] if name in _PATTERN_FIRST else files
            sensitive = [is_sensitive_path(file) for file in files]
            return all(sensitive) if any(sensitive) else None
    return None


def written_texts(tool_input: object) -> list[str]:
    """What a call writes to a sensitive file."""
    if not isinstance(tool_input, dict):
        return []
    if _sensitive_target(tool_input):
        edits = tool_input.get("edits")
        parts = [tool_input, *(edits if isinstance(edits, list) else ())]
        return [part[key] for part in parts if isinstance(part, dict)
                for key in _WRITTEN_KEYS if isinstance(part.get(key), str)]
    command = tool_input.get("command")
    if not isinstance(command, str) or not _writes_sensitive(command):
        return []
    texts = [match[3] for match in _HEREDOC.finditer(command) if _writes_sensitive(match[1])]
    for line in _HEREDOC.sub("", command).splitlines():
        if _writes_sensitive(line):
            quoted = [match[2] or match[4] or "" for match in QUOTED.finditer(line)]
            texts += [text for text in quoted if "=" in text and "$" not in text and "%s" not in text]
    return texts


def _writes_sensitive(command: str) -> bool:
    return any(map(is_sensitive_path, _WRITES_TO.findall(command)))


def pieces(text: str, how: str = "whole") -> set[str]:
    """The parts of a sensitive file's text to mask wherever they occur."""
    plain = _LINE_NUMBER.sub("", text)
    found = {text.strip(), plain.strip()} if how == "whole" else set()
    found |= {value for name, value in _NAME_VALUE.findall(plain) if _is_unmistakable(name, value)}
    found |= {json.dumps(part, ensure_ascii=False)[1:-1] for part in found}
    return {part for part in found if len("".join(part.split())) >= _SHORTEST}


def _is_unmistakable(name: str, value: str) -> bool:
    """Whether a value is safe to mask on sight, without its name beside it."""
    if len(value) < 8 or value.isalpha() or value.startswith("---"):
        return False
    return is_credential(value) or kind_of(name) == PASSWORD and is_secret(name, value, MIXED)


def collect(files: Iterable[sources.SourceFile]) -> set[str]:
    """Every piece of text to mask, from all calls that read or wrote a sensitive file."""
    found: set[str] = set()
    saved = {file.path.name: file for file in files if file.kind == "tool-result"}
    for file in files:
        if file.kind in ("main", "agent", "workflow-agent", "orphaned", "superseded"):
            try:
                _collect_rows(file, saved, found)
            except OSError:
                continue
    return found


def _collect_rows(file: sources.SourceFile, saved: dict[str, sources.SourceFile], found: set[str]) -> None:
    waiting: dict[bytes, str] = {}
    with sources.open_file(file) as handle:
        for _, _, line in rows.lines(handle, file.size):
            if b'"type":"assistant"' in line:
                for call_id, tool_input in _calls(rows.parse(line)[0]):
                    for text in written_texts(tool_input):
                        found |= pieces(text)
                    how = sensitive_call(tool_input)
                    if how and call_id:
                        waiting[call_id.encode()] = how
            elif waiting:
                for call_id in [call_id for call_id in waiting if call_id in line and b'"tool_result"' in line]:
                    how = waiting.pop(call_id)
                    for text in _shown(rows.parse(line)[0], saved):
                        found |= pieces(text, how)


def _calls(row: object) -> list[tuple[str, object]]:
    message = row.get("message") if isinstance(row, dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    blocks = [block for block in content if isinstance(block, dict)] if isinstance(content, list) else []
    return [(str(block.get("id") or ""), block.get("input")) for block in blocks if block.get("type") == "tool_use"]


def _shown(row: object, saved: dict[str, sources.SourceFile]) -> list[str]:
    """The strings of a tool result that can hold file content, and the output saved for it."""
    if not isinstance(row, dict):
        return []
    texts: list[str] = []
    _strings(row.get("message"), texts)
    _strings(row.get("toolUseResult"), texts)
    for name, file in saved.items():
        if any(name in text for text in texts):
            with sources.open_file(file) as handle:
                texts.append(handle.read(4 << 20).decode("utf-8", "replace"))
    return [text for text in texts if not _ERROR.search(text[:300])]


def _strings(value: object, texts: list[str], key: str = "") -> None:
    if isinstance(value, str):
        if key not in _NOT_CONTENT:
            texts.append(value)
    elif isinstance(value, dict):
        for name, item in value.items():
            _strings(item, texts, name)
    elif isinstance(value, list):
        for item in value:
            _strings(item, texts, key)
