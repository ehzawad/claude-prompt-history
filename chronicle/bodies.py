"""Transcript values as plain data and as body parts.

A body is a list of parts: {"text"}, {"file", "media", "bytes"} or {"ref": node id}. In what a
request added, a part of a result that was sent in another form than the transcript has it
also says "answers", the id of the call, and "error".
Nothing here raises, whatever a damaged row holds.
"""
from __future__ import annotations

import json
import re
from datetime import UTC, datetime

from .record import File, Omitted

REMINDER_START, REMINDER_END = "<system-reminder>", "</system-reminder>"
_REMINDER = re.compile(rf"\A\s*{REMINDER_START}\n?(.*?)\n?{REMINDER_END}\s*\Z", re.S)

_UNSAFE = re.compile(r"[^A-Za-z0-9_-]")
_LATEST = 253_402_300_800_000  # the year 10000 in epoch milliseconds


def dig(value: object, *path: str) -> object:
    """value[path[0]][path[1]]..., or None as soon as something on the way is no object."""
    for name in path:
        if not isinstance(value, dict):
            return None
        value = value.get(name)
    return value


def string(value: object) -> str:
    return value if isinstance(value, str) else ""


def plain_id(value: object) -> str:
    """An id from a row or a file name, without what no id holds: it is shown, linked and cited as it is."""
    return _UNSAFE.sub("", string(value))


def fields(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def blocks(content: object) -> list[dict]:
    """Message content as a list of blocks. What a tool of the server answers may be a single one."""
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    if isinstance(content, dict):
        return [content]
    if not isinstance(content, list):
        return []
    return [{"type": "text", "text": block} if isinstance(block, str) else block
            for block in content if isinstance(block, (str, dict))]


def plain(content: object) -> str:
    """Only the text of message content."""
    return "\n".join(string(block.get("text")) for block in blocks(content) if block.get("type") == "text")


def clean(value: object) -> object:
    """The same value as JSON can hold it: files by name, omitted fields by reason."""
    if isinstance(value, dict):
        return {key: clean(item) for key, item in value.items()}
    if isinstance(value, list):
        return [clean(item) for item in value]
    if isinstance(value, File):
        return {"file": value.name, "media": value.media, "bytes": value.bytes}
    if isinstance(value, Omitted):
        return {"omitted": value.reason, "bytes": value.bytes}
    return value


def dump(value: object) -> str:
    return json.dumps(clean(value), ensure_ascii=False)


def body(content: object) -> list[dict]:
    """Message content as parts, in order; blocks that hold more than a text or a file stay JSON."""
    parts = []
    for block in blocks(content):
        file = dig(block, "source", "data")
        if isinstance(block.get("text"), str) and (block.get("type") == "text" or block.keys() == {"type", "text"}):
            if block["text"]:
                parts.append({"text": block["text"]})
        elif isinstance(file, File):
            parts.append(clean(file))
        else:
            parts.append({"text": dump(block)})
    return parts


def unwrapped(text: str) -> str:
    """Injected text without its reminder tags: a system message carries it that way."""
    match = _REMINDER.match(text)
    return match[1] if match else text


def seconds(at: object) -> float | None:
    """A transcript time, ISO text or epoch milliseconds, in seconds."""
    if isinstance(at, (int, float)) and not isinstance(at, bool):
        return at / 1000 if 0 < at < _LATEST else None
    try:
        return datetime.fromisoformat(string(at)).timestamp()
    except (ValueError, OverflowError):
        return None


def iso(at: float | None) -> str | None:
    """Seconds as transcripts write a time."""
    if at is None:
        return None
    return datetime.fromtimestamp(at, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
