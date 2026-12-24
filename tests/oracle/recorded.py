"""What the record holds: every row of the present files again, and rows that only the record still has."""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path

from rawsession import Kept
from unmasked import forms_in

MAGIC = {b"\x89PNG\r\n\x1a\n": "image/png", b"\xff\xd8\xff": "image/jpeg", b"GIF8": "image/gif",
         b"%PDF": "application/pdf"}
# What tells the lines of a kind apart. Of the others there is one, except of events, which their numbers tell apart.
ONE_BY = {"source": ("i",), "value": ("id",), "proof": ("s", "request", "h")}
# Fields the record leaves out, each with the reason it gives.
LEFT_OUT = {"signature": "thinking signature", **dict.fromkeys((
    "account", "accountUuid", "bridgeSessionId", "credential", "organizationUuid", "ownerAccountUuid",
    "ownerOrganizationUuid", "preCompactOrganizations"), "account label")}


def wanted_by(value) -> set[str]:
    """The ids of the long texts that rows only name."""
    if isinstance(value, dict):
        return {value["$v"]} if isinstance(value.get("$v"), str) else set().union(*map(wanted_by, value.values()))
    return set().union(*map(wanted_by, value)) if isinstance(value, list) else set()


def media_of(start: bytes) -> str | None:
    """What a file is by how it begins."""
    if start[:4] == b"RIFF" and start[8:12] == b"WEBP":
        return "image/webp"
    return next((media for magic, media in MAGIC.items() if start.startswith(magic)), None)


def fill(value, values: dict[str, str | bytes]):
    """The same rows with their long texts, and a file as the base64 text it was written in."""
    if isinstance(value, dict) and value.keys() == {"$v"}:
        found = values.get(value["$v"], value)
        return base64.b64encode(found).decode() if isinstance(found, bytes) else found
    if isinstance(value, dict):
        return {key: fill(item, values) for key, item in value.items()}
    return [fill(item, values) for item in value] if isinstance(value, list) else value


def whole(row, values: dict[str, str | bytes]):
    """A row as it was. The one row of a file that is no text is its bytes."""
    found = values.get(row["$v"]) if isinstance(row, dict) and row.keys() == {"$v"} else None
    return fill(row, values) if found is None else found


class Record:
    """Read once, line by line. `raw` gives the row of a present file by the hash of its line, to compare it with."""

    def __init__(self, path: Path, present: set[str]):
        self.path, self.present = path, present
        self.header: dict = {}
        self.sources: dict[int, dict] = {}
        self.digests: dict[int, list[str]] = {}
        # Rows that are no longer in their file, and the rows of files that are not there.
        self.old: dict[int, list[Kept]] = defaultdict(list)
        self.kept: dict[int, list[Kept]] = defaultdict(list)
        # What was proved of each request, by the name of its file and the digest of its row.
        self.proofs: dict[tuple[str, str], dict] = {}
        # What stands apart from its rows: texts, those of them with a mask or a broken character, and files.
        self.texts: set[str] = set()
        self.masked: dict[str, str] = {}
        self.files: set[str] = set()
        self.damaged: list[tuple[str, str]] = []
        self.end: dict = {}
        once: set[tuple] = set()
        self.counted: Counter = Counter()
        self.unmasked: Counter = Counter()
        for item in self.lines(lambda line: self.unmasked.update(forms_in(line))):
            kind = item.get("k")
            name = (kind, *map(item.get, ONE_BY.get(kind, ())))
            if kind != "event" and name in once:
                self.damaged.append((" ".join(map(str, name)), "twice"))
            once.add(name)
            if kind == "header":
                self.header = item
            elif kind == "source":
                self.sources[item["i"]] = item
            elif kind == "event" and item.get("old") and not item.get("gone"):
                self.old[item["s"]].append(Kept(item["n"], item.get("row"), item.get("h")))
            elif kind == "event" and self.sources[item["s"]]["path"] not in present:
                self.kept[item["s"]].append(Kept(item["n"], item.get("row"), item.get("h")))
            elif kind == "event":
                self.digests.setdefault(item["s"], []).append(item.get("h"))
            elif kind == "value":
                self.keep(item)
            elif kind == "proof":
                self.proofs[self.sources[item["s"]]["path"], item.get("h")] = item
            elif kind == "end":
                self.end = item
            self.counted[kind] += 1
        values = self.values(wanted_by([row for held in (self.old, self.kept) for rows in held.values()
                                        for _, row, _ in rows]))
        for held in (self.old, self.kept):
            for source, rows in held.items():
                held[source] = [kept._replace(row=whole(kept.row, values)) for kept in rows]

    def lines(self, look=None):
        """Every line as an object. `look` gets it as it stands there."""
        with gzip.open(self.path, "rb") as handle:
            for line in handle:
                if look:
                    look(line)
                yield json.loads(line)

    def keep(self, item: dict) -> None:
        text, name = item.get("text"), str(item.get("id"))
        file = self.path.parent / str(item.get("file"))
        data = text.encode() if isinstance(text, str) else file.read_bytes() if file.is_file() else None
        if data is None or hashlib.sha256(data).hexdigest() != name:
            self.damaged.append((name, "missing" if data is None else "changed"))
        elif text is None:
            self.files.add(name)
            if item.get("bytes") != len(data) or media_of(data[:12]) not in (None, item.get("media")):
                self.damaged.append((name, "another size or type than it says"))
        else:
            self.texts.add(name)
            if "[redacted:" in text or "\ufffd" in text:
                self.masked[name] = text

    def values(self, wanted: set[str]) -> dict[str, str | bytes]:
        """Long texts by their hash, and the files the record put beside itself as bytes."""
        found = {}
        for item in self.lines() if wanted else ():
            if item.get("k") == "value" and item.get("id") in wanted:
                file = self.path.parent / item.get("file", "")
                found[item["id"]] = item["text"] if "text" in item else file.read_bytes() if file.is_file() else b""
        return found
