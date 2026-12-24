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

from . import named, paths, rows
from .headers import SESSION
from .judge import COOKIE, PASSWORD, kind_of
from .redact import Redactor, secrets_in

LONG = 200
DEEPEST = 200  # levels; a row nested deeper is kept as text, so that every reader can walk rows

# Account and credential labels, by row type (and attachment type).
_LABELS = {
    "api-request-route": ("credential",),
    "api-request": ("account",),
    "session-owner": ("accountUuid", "organizationUuid"),
    "bridge-session": ("bridgeSessionId", "ownerAccountUuid", "ownerOrganizationUuid"),
    "credential_org": ("accountUuid", "organizationUuid"),
}
# Fields that nobody can read, by the type of the object that holds them.
_OPAQUE = {
    "signature": ("thinking", "thinking signature"), "data": ("redacted_thinking", "encrypted thinking"),
    "encrypted_content": ("", "encrypted content"), "encryptedContent": ("", "encrypted content"),
}
# Fields that tell what another field of the same object is: {"name": "API_KEY", "value": "..."}.
_NAMING = re.compile(
    r"(?i)\w*(?:key|name)|k|variable|header|field|label|option|param(?:eter)?|element|selector|placeholder|target")
_NAMED = re.compile(r"\w*(?:[Vv]alues?|VALUE)|[Dd]efault|val|v")
_NAMED_TEXT = frozenset(("text", "data", "input"))  # the same, but an object under them is another thing
# Fields by which Claude Code's rows refer to each other.
_IDS = frozenset(
    "id uuid parentUuid logicalParentUuid leafUuid sessionId promptId messageId requestId agentId tool_use_id toolUseId"
    " toolUseID parentToolUseID sourceToolUseID sourceToolAssistantUUID hash shapeHash requestDigest base type"
    " role".split())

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


class _Omitted(dict):
    """What is stored in place of a field that is left out. The packer takes it as it is."""

    def __init__(self, reason: str, value: object):
        size = len(value.encode("utf-8", "replace")) if isinstance(value, str) else len(rows.encode(value))
        super().__init__({"$omitted": reason, "bytes": size})


class Packer:
    """`emit` stores one record line; a value is emitted before the row that refers to it."""

    def __init__(self, files: Path, redactor: Redactor, emit: Callable[[dict], None]):
        self.values: set[str] = set()
        self.counted: set[str] = set()  # stored strings whose masks the redactor has counted before
        self._files = files
        self._redactor = redactor
        self._emit = emit
        self._known: dict[str, dict | str] = {}
        self._embeds: dict[str, dict] = {}

    def row(self, row: dict | str) -> bytes:
        """The stored form of a row, as JSON."""
        if isinstance(row, str):
            return self.finish(self._string("", row))
        return self.finish(self._dict(_without_labels(row), 1, ""))

    def finish(self, packed: object) -> bytes:
        """Mask what is left in short strings and encode."""
        data = rows.encode(packed)
        if self._redactor.suspicious(data.decode()):
            data = rows.encode(self._scrub(packed, "", secrets_in(data.decode())))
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
            if not target.is_file() or target.read_bytes() != data:
                paths.write_atomic(target, data)
            self.known_file({"k": "value", "id": name, "file": f"{self._files.name}/{target.name}",
                             "media": media, "bytes": len(data)})
        return {"$v": name}

    def known_file(self, value: dict) -> None:
        """Refer to a file that is already in place."""
        if value["id"] not in self.values:
            self._emit(value)
            self.values.add(value["id"])

    def _dict(self, source: dict, depth: int, outer: str) -> dict:
        """`outer` is the name of the secret that the object is or belongs to, if any."""
        if depth > DEEPEST:
            raise RecursionError
        packed = {}
        for key, value in source.items():
            kind = type(value)
            if key in _OPAQUE and value and _OPAQUE[key][0] in ("", source.get("type")):
                value = _Omitted(_OPAQUE[key][1], value)
            elif kind is str:
                if file := self._embedded(key, value, source):
                    value = file
                elif len(value) > LONG:
                    value = self._string(_name(key, source, outer), value)
            elif kind is dict:
                value = self._dict(value, depth + 1, _inherited(key, source, outer))
            elif kind is list:
                value = self._list(value, depth + 1, _inherited(key, source, outer))
            packed[key] = value
        if len(source) <= 2 and any(map(_MARKER.fullmatch, source)):
            packed = {f"${key}" if _MARKER.fullmatch(key) else key: value for key, value in packed.items()}
        return packed

    def _list(self, source: list, depth: int, outer: str) -> list:
        if depth > DEEPEST:
            raise RecursionError
        packed = []
        for at, value in enumerate(source):
            kind = type(value)
            if kind is str:
                if len(value) > LONG:
                    value = self._string(at and _option(source[at - 1]) or outer, value)
            elif kind is dict:
                value = self._dict(value, depth + 1, outer)
            elif kind is list:
                value = self._list(value, depth + 1, outer)
            packed.append(value)
        return packed

    def _string(self, key: str, text: str) -> dict | str:
        if len(text) <= LONG:
            return text
        if key and kind_of(key):
            return self.text(self._redactor.text(text, key))
        name = hashlib.sha256(text.encode()).hexdigest()
        known = self._known.get(name)
        if known is None:
            counts = self._redactor.counts.copy()
            clean = self._redactor.text(text)
            known = self._known[name] = self.text(clean, name if clean is text else "")
            if clean is not text and rows.encode(known).decode() in self.counted:
                self._redactor.counts = counts
        return known

    def _embedded(self, key: str, text: str, holder: dict) -> dict | None:
        """The file that a base64 string holds, if it is one."""
        is_file = key == "data" and text and holder.get("type") in ("base64", "image", "audio")
        if not is_file and (len(text) <= LONG or key != "base64" and not (
                key == "data" and ("media_type" in holder or "mimeType" in holder))):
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

    def _scrub(self, value: object, outer: str, secrets: dict[str, str]) -> object:
        if isinstance(value, str):
            return self._scrubbed(value, outer, secrets)
        if isinstance(value, list):
            return [self._scrub(item, outer, secrets) for item in value]
        if not isinstance(value, dict) or value.keys() == {"$v"}:
            return value
        clean: dict = {}
        for key, item in value.items():
            if key in _IDS and isinstance(item, str):
                item = self.text(self._redactor.text(item, is_id=True))
            elif isinstance(item, str):
                item = self._scrubbed(item, _name(key, value, outer), secrets)
            else:
                item = self._scrub(item, _inherited(key, value, outer), secrets)
            key = self._redactor.text(key)
            while key in clean:
                key += "'"
            clean[key] = item
        return clean

    def _scrubbed(self, text: str, name: str, secrets: dict[str, str]) -> dict | str:
        clean = self._redactor.text(text, name)
        return self.text(self._redactor.item(text, secrets) if clean is text else clean)


def _name(key: str, holder: dict, outer: str) -> str:
    """What the text under a key of `holder` is. A value is named by a field beside it, {"name": "API_KEY", "value": "..."},
    or by the object that holds it, {"password": {"value": "..."}}."""
    is_cookie = kind_of(outer) == COOKIE or not holder.keys().isdisjoint(("httpOnly", "sameSite"))
    if is_cookie and SESSION.search(key):
        return "token"  # {"cookies": {"sid": "..."}}
    if not _NAMED.fullmatch(key) and not (key in _NAMED_TEXT and isinstance(holder[key], str)):
        return key
    names = [name for field, name in holder.items() if isinstance(name, str) and field != key
             and (_NAMING.fullmatch(field) or field == "id" and kind_of(name) or field == "type" and kind_of(name) == PASSWORD)]
    if is_cookie and names:
        return "token" if any(map(SESSION.search, names)) else "cookie"
    is_other = any(not any(map(str.isspace, name)) for name in names)  # {"name": "port", "value": "..."}, but not "of the shop"
    return next(filter(None, map(named.name_in, names)), key if is_other else outer or key)


def _inherited(key: str, holder: dict, outer: str) -> str:
    """The name of a secret that an object or a list under a key passes on to what it holds."""
    name = _name(key, holder, outer)
    return name if kind_of(name) else outer


def _option(before: object) -> str:
    """The name of an item in the list of a command's arguments: that of the option before it."""
    return before if isinstance(before, str) and before.startswith("--") and kind_of(before) else ""


def _without_labels(row: dict) -> dict:
    kind = row.get("type")
    names = _LABELS.get(kind, ()) if isinstance(kind, str) else ()
    clean = {name: _Omitted("account label", row[name]) for name in names if row.get(name)}
    if kind == "attachment" and isinstance(row.get("attachment"), dict):
        clean["attachment"] = _without_labels(row["attachment"])
    elif kind == "system" and isinstance(row.get("compactMetadata"), dict):
        inner, name = row["compactMetadata"], "preCompactOrganizations"
        if inner.get(name):
            clean["compactMetadata"] = {**inner, name: _Omitted("account label", inner[name])}
    return {**row, **clean} if clean else row
