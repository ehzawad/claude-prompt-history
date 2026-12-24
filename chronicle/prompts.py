"""Prove what was sent to the model.

Claude Code logs each request as hashes of its messages plus a digest of the
whole body. This rebuilds the body from the transcript and compares digests.
One Prover follows one transcript file from its first row to its last.

Hashing every body in full would be quadratic, so the hash state after each
message is kept and the next request, which nearly always continues the last
one, starts from there.
"""
from __future__ import annotations

import hashlib
import json
from collections import OrderedDict
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

from .wording import many

_CACHE_BYTES = 32 << 20


def canonical(value: object) -> bytes:
    # A lone surrogate becomes "\udxxx", which is what JSON.stringify writes.
    return _encode(value).encode("utf-8", "backslashreplace")


_encode = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode


class Unresolved(Exception):
    """Part of the request is not in the transcript."""


@dataclass
class _Unit:
    """Consecutive rows that may have been sent as one message."""
    message_id: str | None  # None for user rows
    offsets: list[int] = field(default_factory=list)
    uuids: set = field(default_factory=set)
    hashed: int = 0


@dataclass
class _Chain:
    """A growing prompt: its message hashes and the body's hash state before each message."""
    head: bytes
    hashes: list[str]
    states: list


class _Cache:
    """The most recently used values, up to a total size."""

    def __init__(self):
        self.items: OrderedDict = OrderedDict()
        self.size = 0

    def put(self, key, value, size: int) -> None:
        if key not in self.items:
            self.items[key] = value, size
            self.size += size
            while self.size > _CACHE_BYTES and len(self.items) > 1:
                self.size -= self.items.popitem(last=False)[1][1]

    def get(self, key):
        found = self.items.get(key)
        if found:
            self.items.move_to_end(key)
            return found[0]
        return None


class Prover:
    """`read_row(offset)` returns the parsed row that starts at that byte of the file."""

    def __init__(self, read_row: Callable[[int], dict]):
        self._read_row = read_row
        self._rows = _Cache()
        self._messages = _Cache()
        self._recipes: dict[str, tuple[str, list[int]]] = {}
        # Every place a message was written: the same words may be said twice.
        self._places: dict[str, list[list[int]]] = {}
        self._units: list[_Unit] = []
        self._shapes: dict[str, dict] = {}
        self._requests: dict[str, tuple[_Chain, int]] = {}
        self._tails: dict[tuple, bytes] = {}

    def row(self, row: dict, offset: int, size: int) -> tuple[str, str, str] | None:
        """Take the next row; for a request, return (request id, result, why)."""
        kind = row.get("type")
        if kind in ("user", "assistant"):
            self._collect(kind, row, offset)
            self._rows.put(offset, row, size)
        elif kind == "api-request-blob":
            self._recipes.setdefault(str(row.get("hash")), ("blob", [offset]))
            self._rows.put(offset, row, size)
        elif kind == "api-request-shape":
            self._shapes[str(row.get("shapeHash"))] = row.get("shape")
        elif kind == "api-request":
            try:
                same = self._digest(row) == row["requestDigest"]
                result = ("verified", "") if same else ("mismatch", "the rebuilt prompt has another digest")
            except Unresolved as error:
                result = "unresolved", str(error)
            except (LookupError, TypeError, ValueError, AttributeError, RecursionError, OSError):
                result = "unresolved", "the request row has an unknown form"
            return str(row.get("id")), *result
        return None

    def sent(self, request: dict) -> list[list[int] | None]:
        """For each message this request added, the offsets of the rows it was made of, or None.

        Only the unmasked transcript can tell, so it is asked right after `row(request)`.
        """
        self._hash_new_units()
        tail, before = request.get("tail"), float("inf")
        found: list[list[int] | None] = []
        # From the last message to the first: of rows with the same words, those written last were sent.
        for digest in reversed(tail) if isinstance(tail, list) else ():
            places = self._places.get(digest, ()) if isinstance(digest, str) else ()
            place = max([place for place in places if place[0] < before] or places, default=None)
            if place:
                before = min(before, place[0])
            elif isinstance(digest, str) and digest in self._recipes:
                place = self._recipes[digest][1]
            found.append(place)
        return found[::-1]

    # --- Messages ---

    def _collect(self, kind: str, row: dict, offset: int) -> None:
        if kind == "user":
            if not self._units or self._units[-1].message_id is not None:
                self._units.append(_Unit(None))
            self._units[-1].offsets.append(offset)
            return
        message = row.get("message")
        message_id = str(message.get("id")) if isinstance(message, dict) else ""
        # After a compaction the kept rows are written again under the same ids.
        unit = next((u for u in reversed(self._units) if u.message_id == message_id), None)
        uuid = str(row.get("uuid"))
        if unit is None or uuid in unit.uuids:
            unit = _Unit(message_id)
            self._units.append(unit)
        unit.offsets.append(offset)
        unit.uuids.add(uuid)

    def _hash_new_units(self) -> None:
        for unit in self._units:
            if unit.hashed < len(unit.offsets):
                unit.hashed = len(unit.offsets)
                for recipe in _recipes(unit):
                    message = self._build(*recipe)
                    if message is not None:
                        self._keep(hashlib.sha256(message).hexdigest(), message, recipe)
        del self._units[:-2]

    def _build(self, form: str, offsets: list[int]) -> bytes | None:
        try:
            rows = []
            for offset in offsets:
                row = self._rows.get(offset)
                rows.append(self._read_row(offset) if row is None else row)
            message = _FORMS[form](rows)
            return None if message is None else canonical(message)
        except (LookupError, TypeError, AttributeError, RecursionError, OSError):
            return None

    def _keep(self, digest: str, message: bytes, recipe: tuple[str, list[int]]) -> None:
        self._recipes.setdefault(digest, recipe)
        places = self._places.setdefault(digest, [])
        if recipe[1] not in places:
            places.append(recipe[1])
        self._messages.put(digest, message, len(message))

    def _message(self, digest: str) -> bytes:
        """The canonical JSON whose sha256 is `digest`."""
        message = self._messages.get(digest)
        if message is None:
            form, offsets = self._recipes[digest]
            message = self._build(form, offsets)
            if form == "blob" and (message is None or hashlib.sha256(message).hexdigest() != digest):
                # Some rows hold plain text where the hash is of a one-block list.
                message = self._build("listed blob", offsets)
            if message is None or hashlib.sha256(message).hexdigest() != digest:
                raise Unresolved("a recorded message does not match its hash")
            self._messages.put(digest, message, len(message))
        return message

    # --- Bodies ---

    def _digest(self, request: dict) -> str:
        shape = self._shapes.get(request["shapeHash"])
        if not isinstance(shape, dict):
            raise Unresolved("the system prompt and tools are not in the transcript")
        body = {**request["params"], **shape}
        chain = self._chain(request, _head(body))
        count = len(chain.hashes)
        self._requests[str(request["id"])] = chain, count
        unknown = [digest for digest in chain.hashes if digest not in self._recipes]
        if unknown:
            self._hash_new_units()
            unknown = [digest for digest in unknown if digest not in self._recipes]
        if unknown:
            raise Unresolved(f"{len(unknown)} of {many(count, 'message')} {'is' if len(unknown) == 1 else 'are'} not in the transcript")

        marks: dict[int, list] = {}
        other = []
        for mark in request["cacheControl"]:
            path = mark["path"]
            if path[0] == "messages":
                marks.setdefault(path[1], []).append((path[2:], mark["value"]))
            else:
                other.append(mark)
        first = min(marks, default=count)
        self._advance(chain, first)
        state = chain.states[first].copy()
        for index in range(first, count):
            message = self._message(chain.hashes[index])
            if index in marks:
                message = canonical(_marked(json.loads(message), marks[index]))
            state.update(b"," + message if index else message)
        state.update(self._tail(request["shapeHash"], body, other))
        return state.hexdigest()

    def _chain(self, request: dict, head: bytes) -> _Chain:
        """The chain holding exactly this request's messages."""
        tail = request["tail"]
        base = request.get("base")
        if base is None:
            chain = _Chain(head, [], [hashlib.sha256(head)])
        elif base not in self._requests:
            raise Unresolved("the request it continues is not in the transcript")
        else:
            chain, length = self._requests[base]
            keep = request["keep"]
            if not 0 <= keep <= length:
                raise Unresolved("the request it continues is shorter than expected")
            if chain.head != head:
                chain = _Chain(head, chain.hashes[:keep], [hashlib.sha256(head)])
            elif len(chain.hashes) != keep:
                chain = _Chain(head, chain.hashes[:keep], chain.states[:keep + 1])
        chain.hashes.extend(tail)
        return chain

    def _advance(self, chain: _Chain, count: int) -> None:
        while len(chain.states) <= count:
            index = len(chain.states) - 1
            state = chain.states[index].copy()
            message = self._message(chain.hashes[index])
            state.update(b"," + message if index else message)
            chain.states.append(state)

    def _tail(self, shape: str, body: dict, marks: list) -> bytes:
        after = {key: body[key] for key in sorted(body) if key > "messages"}
        key = shape, canonical(marks), canonical({k: v for k, v in after.items() if k not in ("system", "tools")})
        if key not in self._tails:
            for mark in marks:
                name, *path = mark["path"]
                after[name] = _marked(json.loads(canonical(after[name])), [(path, mark["value"])])
            fields = b"".join(b"," + canonical(name) + b":" + canonical(value) for name, value in after.items())
            self._tails[key] = b"]" + fields + b"}"
        return self._tails[key]


def _head(body: dict) -> bytes:
    fields = (canonical(key) + b":" + canonical(body[key]) + b"," for key in sorted(body) if key < "messages")
    return b"{" + b"".join(fields) + b'"messages":['


def _marked(target, marks: list):
    """Set cache_control at each path inside a message, a system prompt or a tool list."""
    for path, value in marks:
        place = target
        for step in path:
            if isinstance(place, dict) and isinstance(place[step], str):
                place[step] = _listed(place[step])
            place = place[step]
        place["cache_control"] = value
    return target


def _recipes(unit: _Unit) -> Iterator[tuple[str, list[int]]]:
    if unit.message_id is not None:
        yield "wire", unit.offsets[:]
        yield "blocks", unit.offsets[:]
        return
    if len(unit.offsets) > 1:
        yield "joined", unit.offsets[:]
    for offset in unit.offsets:
        yield "plain", [offset]
        yield "listed", [offset]


def _listed(content):
    return [{"type": "text", "text": content}] if isinstance(content, str) else content


def _blocks(rows: list[dict]) -> list:
    return [block for row in rows for block in _listed(row["message"]["content"])]


def _plain(rows: list[dict]) -> dict:
    return {"role": rows[0]["message"]["role"], "content": rows[0]["message"]["content"]}


def _listed_row(rows: list[dict]) -> dict | None:
    message = _plain(rows)
    return {**message, "content": _listed(message["content"])} if isinstance(message["content"], str) else None


def _as_written(rows: list[dict]) -> dict | None:
    """The assistant message with tool inputs as the model wrote them, if that differs."""
    blocks, changed = [], False
    for row in rows:
        wire = row.get("wireToolInputs") or {}
        for block in row["message"]["content"]:
            if block.get("id") in wire:
                block = {**block, "input": wire[block["id"]]}
                changed = True
            blocks.append(block)
    return {"role": "assistant", "content": blocks} if changed else None


_FORMS = {
    "blob": lambda rows: rows[0]["message"],
    "listed blob": lambda rows: {**rows[0]["message"], "content": _listed(rows[0]["message"]["content"])},
    "plain": _plain,
    "listed": _listed_row,
    "joined": lambda rows: {"role": "user", "content": _blocks(rows)},
    "blocks": lambda rows: {"role": "assistant", "content": _blocks(rows)},
    "wire": _as_written,
}
