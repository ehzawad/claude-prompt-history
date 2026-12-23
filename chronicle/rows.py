"""Read JSON lines that may be damaged: no input makes this raise."""
from __future__ import annotations

import json
from collections.abc import Iterator
from typing import BinaryIO


def lines(handle: BinaryIO, limit: int, digest=None) -> Iterator[tuple[int, int, bytes]]:
    """Each line in the first `limit` bytes as (start, end, line without its newline).

    `digest`, a hashlib object, is updated with every byte read.
    """
    start = 0
    for line in handle:
        line = line[: limit - start]
        if not line:
            return
        if digest:
            digest.update(line)
        end = start + len(line)
        yield start, end, line.removesuffix(b"\n")
        start = end


def parse(line: bytes) -> tuple[dict | str, str | None]:
    """A line as an object, or as its text when it is none, and what is wrong with it."""
    reason = None
    try:
        text = line.decode("utf-8")
    except UnicodeDecodeError:
        text, reason = line.decode("utf-8", "replace"), "invalid UTF-8"
    body = text.removeprefix("\ufeff")
    if body is not text:
        reason = reason or "a byte order mark is left out"
    try:
        value = _decode(body)
    except RecursionError:
        return text, "nested too deeply"
    except ValueError:
        return text, "not valid JSON" if text.strip() else "empty line"
    return (value, reason) if isinstance(value, dict) else (text, "not an object")


def encode(value: object) -> bytes:
    """Compact JSON. Raises ValueError for what UTF-8 JSON cannot hold."""
    return _encode(value).encode("utf-8")


def without_surrogates(value: object) -> object:
    """Replace halves of surrogate pairs, which UTF-8 cannot hold, by U+FFFD."""
    text = _encode(value)
    return json.loads(text.encode("utf-16", "surrogatepass").decode("utf-16", "replace"))


def _refuse(name: str):
    raise ValueError(f"{name} is not JSON")


_decode = json.JSONDecoder(parse_constant=_refuse).decode
_encode = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode
