"""Turn transcript rows into stored rows.

Long strings are stored once and replaced by {"$v": id}, embedded images and
documents become files, opaque and identifying fields become
{"$omitted": reason, "bytes": n}, and secrets are masked.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import re
from collections.abc import Callable
from pathlib import Path

from . import paths, rows
from .redact import Redactor, secret_kind

LONG = 200
DEEPEST = 200  # levels; a row nested deeper is kept as text, so that every reader can walk rows

# Account and credential labels, by row type (and attachment type).
_LABELS = {
    "api-request-route": ("credential",),
    "api-request": ("account",),
    "session-owner": ("accountUuid", "organizationUuid"),
    "bridge-session": ("bridgeSessionId", "ownerAccountUuid", "ownerOrganizationUuid"),
    "credential_org": ("organizationUuid",),
}
_OPAQUE = {"thinking": ("signature", "thinking signature"), "redacted_thinking": ("data", "encrypted thinking")}
_ENCRYPTED = ("encrypted_content", "encryptedContent")

_MAGIC = (
    (b"\x89PNG\r\n\x1a\n", "png", "image/png"),
    (b"\xff\xd8\xff", "jpg", "image/jpeg"),
    (b"GIF87a", "gif", "image/gif"),
    (b"GIF89a", "gif", "image/gif"),
    (b"%PDF-", "pdf", "application/pdf"),
)

# A row that itself holds a "$v" key gets one more "$", which reading takes away.
_MARKER = re.compile(r"\$+(?:v|omitted)")


def file_type(data: bytes) -> tuple[str, str]:
    """(extension, media type) from the bytes, never from what the transcript claims."""
    for magic, extension, media in _MAGIC:
        if data.startswith(magic):
            return extension, media
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp", "image/webp"
    return "bin", "application/octet-stream"


def omitted(reason: str, value: object) -> dict:
    size = len(value.encode("utf-8", "replace")) if isinstance(value, str) else len(rows.encode(value))
    return {"$omitted": reason, "bytes": size}


class Packer:
    """`emit` stores one record line; a value is emitted before the row that refers to it."""

    def __init__(self, files: Path, redactor: Redactor, emit: Callable[[dict], None]):
        self.values: set[str] = set()
        self._files = files
        self._redactor = redactor
        self._emit = emit
        self._known: dict[str, dict | str] = {}
        self._embeds: dict[str, dict] = {}

    def row(self, row: dict | str) -> bytes:
        """The stored form of a row, as JSON."""
        if isinstance(row, str):
            return self.finish(self._string("", row))
        packed = self._dict(row, 1)
        _hide_labels(row, packed)
        return self.finish(packed)

    def finish(self, packed: object) -> bytes:
        """Mask what is left in short strings and encode."""
        data = rows.encode(packed)
        if self._redactor.suspicious(data.decode()):
            data = rows.encode(self._scrub("", packed))
        return data

    def text(self, text: str, name: str = "") -> dict | str:
        """Store text that is already masked. `name` is its sha256, if known."""
        if len(text) <= LONG:
            return text
        name = name or hashlib.sha256(text.encode()).hexdigest()
        if name not in self.values:
            self._emit({"k": "value", "id": name, "text": text})
            self.values.add(name)
        return {"$v": name}

    def file(self, data: bytes) -> dict:
        extension, media = file_type(data)
        name = hashlib.sha256(data).hexdigest()
        target = self._files / f"{name}.{extension}"
        if name not in self.values:
            if not target.is_file() or target.stat().st_size != len(data):
                paths.write_atomic(target, data)
            self.known_file({"k": "value", "id": name, "file": f"{self._files.name}/{target.name}",
                             "media": media, "bytes": len(data)})
        return {"$v": name}

    def known_file(self, value: dict) -> None:
        """Refer to a file that is already in place."""
        if value["id"] not in self.values:
            self._emit(value)
            self.values.add(value["id"])

    def _dict(self, source: dict, depth: int) -> dict:
        if depth > DEEPEST:
            raise RecursionError
        packed = {}
        for key, value in source.items():
            kind = type(value)
            if kind is str:
                if len(value) > LONG:
                    value = self._embedded(key, value, source) or self._string(key, value)
            elif kind is dict:
                value = self._dict(value, depth + 1)
            elif kind is list:
                value = self._list(value, depth + 1)
            packed[key] = value
        kind = source.get("type")
        if type(kind) is str and kind in _OPAQUE:
            name, reason = _OPAQUE[kind]
            if source.get(name):
                packed[name] = omitted(reason, source[name])
        for name in _ENCRYPTED:
            if name in source and source[name]:
                packed[name] = omitted("encrypted content", source[name])
        if len(source) <= 2 and any(map(_MARKER.fullmatch, source)):
            packed = {f"${key}" if _MARKER.fullmatch(key) else key: value for key, value in packed.items()}
        return packed

    def _list(self, source: list, depth: int) -> list:
        if depth > DEEPEST:
            raise RecursionError
        packed = []
        for value in source:
            kind = type(value)
            if kind is str:
                if len(value) > LONG:
                    value = self._string("", value)
            elif kind is dict:
                value = self._dict(value, depth + 1)
            elif kind is list:
                value = self._list(value, depth + 1)
            packed.append(value)
        return packed

    def _string(self, key: str, text: str) -> dict | str:
        if len(text) <= LONG:
            return text
        if key and secret_kind(key):
            return self.text(self._redactor.value(key, text))
        name = hashlib.sha256(text.encode()).hexdigest()
        known = self._known.get(name)
        if known is None:
            clean = self._redactor.text(text)
            known = self._known[name] = self.text(clean, name if clean is text else "")
        return known

    def _embedded(self, key: str, text: str, holder: dict) -> dict | None:
        """The file that a base64 string holds, if it is one."""
        if key != "base64" and not (key == "data" and ("media_type" in holder or "mimeType" in holder)):
            return None
        name = hashlib.sha256(text.encode()).hexdigest()
        known = self._embeds.get(name)
        if known is None:
            try:
                data = base64.b64decode("".join(text.split()), validate=True)
            except (binascii.Error, ValueError):
                return None
            known = self._embeds[name] = self.file(data)
        return known

    def _scrub(self, key: str, value: object) -> object:
        if isinstance(value, str):
            return self.text(self._redactor.value(key, value) if key else self._redactor.text(value))
        if isinstance(value, list):
            return [self._scrub("", item) for item in value]
        if not isinstance(value, dict):
            return value
        clean: dict = {}
        for name, item in value.items():
            item = self._scrub(name, item)
            name = self._redactor.text(name)
            while name in clean:
                name += "'"
            clean[name] = item
        return clean


def _hide_labels(row: dict, packed: dict) -> None:
    kind = row.get("type")
    if not isinstance(kind, str):
        return
    names = _LABELS.get(kind, ())
    if kind == "attachment" and isinstance(row.get("attachment"), dict):
        _hide_labels(row["attachment"], packed["attachment"])
    elif kind == "system" and isinstance(row.get("compactMetadata"), dict):
        row, packed, names = row["compactMetadata"], packed["compactMetadata"], ("preCompactOrganizations",)
    for name in names:
        if row.get(name):
            packed[name] = omitted("account label", row[name])
