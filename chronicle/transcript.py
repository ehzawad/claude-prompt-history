"""One transcript file as nodes: turns, steps and notices, in file order.

A node's "turn", "ref" and saved "file" hold the node they point to until
`model` has given every node its id.
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field

from . import speaker
from .bodies import blocks, body, clean, dig, dump, fields, plain, seconds, string, unwrapped
from .branches import Link, rewound
from .record import Event, File, Record

_SAVED = re.compile(r"saved to:? *\S*?tool-results/([^\s\]\"'<>]+)")
_SAID_SAVED = ("<persisted-output>", "Error: result (")
_NESTED = ("repl_", "toolu_cc_")  # calls that code in a REPL call made
_BY_CLIENT = "<synthetic>"  # the model of replies that Claude Code wrote itself
_CALLS = ("tool_use", "server_tool_use", "mcp_tool_use")


@dataclass
class Shared:
    """What the transcripts of one session have in common."""
    record: Record
    events: dict[int, list[Event]]
    undelivered: set[tuple[int, int]]  # queue rows whose text no turn has: (source, position)
    saved: dict[str, int]  # "tool-results/<name>" or "tasks/<id>.output" -> source
    uuids: set[str] = field(default_factory=set)  # rows and replies that already have a node
    messages: set[str] = field(default_factory=set)
    shapes: dict[str, dict] = field(default_factory=dict)
    outputs: dict[int, dict] = field(default_factory=dict)  # saved file -> its notice
    moved: dict[int, tuple[dict, dict]] = field(default_factory=dict)  # id() of a notice -> it and its new place
    rows: Counter = field(default_factory=Counter)  # what became of each row
    mains: list[Transcript] = field(default_factory=list)

    def file_id(self, source: int) -> str:
        """The same for every version of a file, also when the session moves to another project folder."""
        path = self.record.sources[source]["path"]
        return hashlib.sha256(path.partition(string(self.record.header.get("session")) or "/")[2].encode()).hexdigest()


@dataclass
class Call:
    block: dict
    step: dict
    uuid: object  # of the row that holds the call
    old: bool
    at: float | None
    given: object = None  # the result as the transcript has it
    details: dict = field(default_factory=dict)  # Claude Code's own structured result

    @property
    def answered(self) -> bool:
        return self.block["result"] is not None


class Transcript:
    """Reads one source; afterwards `nodes` and `calls` hold what was in it."""

    def __init__(self, shared: Shared, source: int, thread: str, set_aside: bool = False):
        self.shared, self.source, self.thread, self.set_aside = shared, source, thread, set_aside
        self.path = shared.record.sources[source]["path"]
        self.in_agent = thread != "main"
        self.nodes: list[dict] = []
        self.calls: dict[str, list[Call]] = defaultdict(list)
        self.strays: list[tuple[dict, Event, dict]] = []  # results whose call is not here
        self.times: list[float] = []  # when its own rows were written
        self.worked_ms = 0  # how long the turns took, as Claude Code measured them
        self.wakes: list[float] = []  # when a message woke this agent for another run
        self.model_calls: list[dict] = []  # requests of Claude Code's own, such as for a compaction
        self._turn: dict | None = None
        self._repl: Call | None = None
        self._shown: dict[int, list[dict]] = {}
        self._by_uuid: dict[str, list[dict]] = {}
        self._texts: dict[str, list[tuple[str, dict]]] = defaultdict(list)
        self._blobs: dict[int, list[dict]] = {}
        self._lengths: dict[str, int] = {}
        self._events = shared.events.get(source, [])
        self._survey()
        for event in self._events:
            self._read(event)
        shared.uuids |= self._own_uuids
        shared.messages |= {message for message, old in self._replies if not old}

    # --- Before reading: what belongs together ---

    def _survey(self) -> None:
        self._replies: dict[tuple[str, bool], list[Event]] = defaultdict(list)
        self._requests: dict[str, Event] = {}
        self._started: dict[str, float | None] = {}
        self._numbered: dict[int, Event] = {}
        self._repeats: dict[int, str] = {}  # position -> uuid written before
        self._gone: set[int] = set()
        self._own_uuids: set[str] = set()
        gone_source = self.shared.record.sources[self.source]["state"] == "gone"
        seen: set[tuple[str, bool]] = set()
        links, linked = [], []
        for position, event in enumerate(self._events):
            row = event.row
            if gone_source or not event.old:
                self._numbered[event.n] = event
            if not isinstance(row, dict):
                continue
            uuid = string(row.get("uuid"))
            if uuid and not event.old:
                parent = row.get("parentUuid") or row.get("logicalParentUuid")
                links.append(Link(uuid, string(parent), self._starts_turn(row)))
                linked.append(position)
            if uuid and (uuid, event.old) in seen:
                self._repeats[position] = uuid
                continue
            seen.add((uuid, event.old))
            if _is_reply(row):
                self._replies[row["message"]["id"], event.old].append(event)
            elif row.get("type") == "api-request":
                self._requests.setdefault(string(row.get("id")), event)
            elif row.get("type") == "call-started":
                self._started[string(row.get("toolUseId"))] = seconds(row.get("timestamp"))
        self._own_uuids = {link.uuid for link in links}
        self._gone = {linked[index] for index in rewound(links)}
        self._position = {id(event): position for position, event in enumerate(self._events)}
        self._answers = {string(reply[0].row.get("requestRef")): key for key, reply in self._replies.items()
                         if reply[0].row["message"].get("model") != _BY_CLIENT}
        self._answers.pop("", None)
        self._known_calls = {string(block.get("id")) for reply in self._replies.values() for event in reply
                             for block in event.row["message"]["content"] if isinstance(block, dict)} - {""}

    def _starts_turn(self, row: dict) -> bool:
        return not _is_reply(row) and not _results(row) and speaker.read(row, self.in_agent).what == "turn"

    def _branch(self, event: Event) -> str:
        row = event.row if isinstance(event.row, dict) else {}
        if event.old:
            return "old"
        if string(row.get("uuid")) in self.shared.uuids or _is_reply(row) \
                and row["message"]["id"] in self.shared.messages:
            return "inherited"
        if self.set_aside:
            return "old"
        return "rewound" if self._position[id(event)] in self._gone else "live"

    # --- Reading ---

    def _read(self, event: Event) -> None:
        row, position = event.row, self._position[id(event)]
        count = self.shared.rows
        if position in self._repeats:
            count["written again after a compaction"] += 1
            first = self._by_uuid.get(self._repeats[position], [])
            self._shown[event.n] = first
            return
        kind = row.get("type") if isinstance(row, dict) else None
        if isinstance(row, dict) and self._branch(event) != "inherited" and (at := seconds(row.get("timestamp"))):
            self.times.append(at)
        if _is_reply(row):
            key = row["message"]["id"], event.old
            count["reply"] += 1
            if self._replies[key]:
                self._step(key, None)
        elif kind == "api-request":
            self._request_row(event)
        elif kind == "api-request-shape":
            count["system prompt and tools"] += 1
            self._shape(row)
        elif kind == "api-request-blob":
            count["message of a request"] += 1
        elif kind == "queue-operation":
            self._queue(event, position)
        elif kind == "call-started" and string(row.get("toolUseId")) in self._known_calls:
            count["start of a call"] += 1
        elif results := _results(row):
            count["tool result"] += 1
            self._result_row(event, results)
        else:
            self._said(event)

    def _show(self, event: Event, *nodes: dict) -> None:
        """Remember which nodes a row became, for the requests that sent it."""
        if self._numbered.get(event.n) is event:
            self._shown.setdefault(event.n, []).extend(nodes)
        uuid = string(event.row.get("uuid")) if isinstance(event.row, dict) else ""
        if uuid:
            self._by_uuid.setdefault(uuid, []).extend(nodes)

    def _said(self, event: Event) -> None:
        row = event.row
        said = speaker.read(row, self.in_agent)
        attachment = dig(row, "attachment")
        if dig(attachment, "type") == "structured_output" and string(dig(attachment, "toolUseID")) in self._known_calls:
            said = speaker.Said("state", "structured output, repeats its call")
        if said.what == "state":
            self.shared.rows[f"state: {said.label}"] += 1
            if said.label == "system/turn_duration" and isinstance(row.get("durationMs"), int):
                self.worked_ms += row["durationMs"]
            return
        self.shared.rows[said.what] += 1
        parts = body(said.content)
        if said.label == "compact_boundary":
            facts = {key: value for key, value in fields(row.get("compactMetadata")).items()
                     if isinstance(value, (str, int, float))}
            parts += [{"text": dump(facts)}] if facts else []
        if dig(attachment, "type") == "model_call":
            self.model_calls.append(clean(attachment))
        node = self._node(said.what, event, {"origin" if said.what == "turn" else "kind": said.label}, parts)
        self._show(event, node)
        if said.what == "turn":
            self._turn = node
            if said.label == "coordinator" and row.get("type") == "user" and row.get("isMeta") \
                    and node["branch"] != "inherited" and (at := seconds(node["at"])):
                self.wakes.append(at)
        rendered = dig(row, "rendered")
        sent = [dig(item, "content") for item in rendered] if isinstance(rendered, list) else [said.content]
        for text in (block.get("text") for content in sent for block in blocks(content)):
            if text := unwrapped(string(text)).strip():
                self._texts[text[:8]].append((text, node))

    def _node(self, kind: str, event: Event, label: dict, parts: list[dict]) -> dict:
        node = {"t": kind, "id": self._name(event), "thread": self.thread, **label,
                "at": _time(event.row), "branch": self._branch(event), "src": [[self.path, event.n]], "body": parts}
        self.nodes.append(node)
        return node

    @staticmethod
    def _name(event: Event) -> str:
        uuid = string(event.row.get("uuid")) if isinstance(event.row, dict) else ""
        return uuid or event.h

    def _queue(self, event: Event, position: int) -> None:
        if (self.source, position) in self.shared.undelivered:
            self.shared.rows["notice"] += 1
            self._node("notice", event, {"kind": "queued, delivery unknown"}, body(event.row.get("content")))
        else:
            self.shared.rows["queue entry"] += 1

    # --- Requests ---

    def _shape(self, row: dict) -> None:
        name = string(row.get("shapeHash"))
        if name and name not in self.shared.shapes:
            shape = row.get("shape")
            self.shared.shapes[name] = {"t": "shape", "id": name, "system": clean(dig(shape, "system")),
                                        "tools": clean(dig(shape, "tools"))}

    def _request_row(self, event: Event) -> None:
        name = string(event.row.get("id"))
        if self._requests.get(name) is not event:
            self.shared.rows["request written again"] += 1
            return
        self.shared.rows["request"] += 1
        key = self._answers.get(name)
        if key is None:
            params = event.row.get("params")
            self.nodes.append({
                "t": "step", "id": name or event.h, "turn": self._turn, "thread": self.thread,
                "at": _time(event.row), "model": string(dig(params, "model")) or None,
                "effort": dig(params, "output_config", "effort"),
                "stop": None, "usage": None, "branch": self._branch_here(event), "src": [[self.path, event.n]],
                "request": self._request(event), "blocks": []})
        elif self._replies[key]:
            self._step(key, event)

    def _branch_here(self, event: Event) -> str:
        """The branch of a row that is linked to no other: that of the last row that is."""
        if event.old or self.set_aside:
            return "old"
        for position in range(self._position[id(event)] - 1, -1, -1):
            row = self._events[position].row
            if isinstance(row, dict) and row.get("uuid"):
                return "rewound" if position in self._gone else "live"
        return "live"

    def _request(self, event: Event | None) -> dict:
        if event is None:
            return {"status": "not recorded"}
        row, record = event.row, self.shared.record
        name, base, tail = string(row.get("id")), string(row.get("base")), row.get("tail")
        keep = row.get("keep") if isinstance(row.get("keep"), int) else 0
        status, why = record.proofs.get(name, ("unresolved", "the request was not checked"))
        self._lengths[name] = keep + (len(tail) if isinstance(tail, list) else 0)
        removed = 0 if not base else self._lengths[base] - keep if base in self._lengths else None
        return {"status": status, "shape": self.shared.shapes.get(string(row.get("shapeHash"))),
                "params": clean(row.get("params")), "added": self._added(name), "removed": removed, "reset": not base,
                **({"why": why} if why else {})}

    def _added(self, request: str) -> list[dict]:
        """The messages a request added, as references to the nodes that show them where there are any."""
        parts: list[dict] = []
        seen: set[int] = set()
        for place in self.shared.record.sent.get(request, ()):
            first = self._numbered.get(place[0]) if place else None
            if first and dig(first.row, "type") == "api-request-blob":
                if first.n not in self._blobs:
                    self._blobs[first.n] = self._blob(first.row.get("message"))
                found = self._blobs[first.n]
            else:
                found = [{"ref": node} for number in place or () for node in self._shown.get(number, ())]
            for part in found:
                if "ref" not in part or id(part["ref"]) not in seen:
                    seen.add(id(part.get("ref")))
                    parts.append(part)
        return parts

    def _blob(self, message: object) -> list[dict]:
        """A message that was sent in a form no transcript row has."""
        parts: list[dict] = []
        for block in blocks(dig(message, "content")):
            kind = block.get("type")
            call = next(iter(self.calls.get(string(block.get("tool_use_id") or block.get("id")), ())), None)
            if kind == "text":
                parts += self._known_text(string(block.get("text")))
            elif kind == "tool_result":
                same = call and call.answered and call.given == block.get("content")
                parts += [{"ref": call.block}] if same else body(block.get("content"))
            elif call and dig(message, "role") == "assistant":
                return [{"ref": call.step}]
            elif kind != "thinking" or block.get("thinking"):
                parts += body([block])
        rest = {key: value for key, value in fields(message).items() if key not in ("role", "content")}
        return parts + ([{"text": dump(rest)}] if rest else [])

    def _known_text(self, text: str) -> list[dict]:
        """References, if the text is exactly what some nodes show, one after the other."""
        found, rest = [], text.strip()
        while rest:
            options = [one for one in self._texts.get(rest[:8], ()) if rest.startswith(one[0])]
            if not options:
                return [{"text": text}]
            known, node = max(reversed(options), key=lambda one: len(one[0]))
            found.append({"ref": node})
            rest = rest[len(known):].lstrip()
        return found

    # --- Replies ---

    def _step(self, key: tuple[str, bool], request: Event | None) -> None:
        reply = self._replies[key]
        self._replies[key] = []
        first, last = reply[0].row, reply[-1].row
        if request is None:
            request = self._requests.get(string(first.get("requestRef")))
        message = last["message"]
        if message.get("model") == _BY_CLIENT:
            kind = "API error" if any(event.row.get("isApiErrorMessage") for event in reply) else "synthetic reply"
            for event in reply:
                self._show(event, self._node("notice", event, {"kind": kind}, body(event.row["message"]["content"])))
            return
        node = {
            "t": "step", "id": key[0], "turn": self._turn, "thread": self.thread,
            "at": (request and _time(request.row)) or _time(first), "model": string(message.get("model")) or None,
            "effort": first.get("effort"), "stop": message.get("stop_reason"), "usage": _usage(message.get("usage")),
            "branch": self._branch(reply[0]),
            "src": [[self.path, event.n] for event in ([request] if request else []) + reply],
            "request": self._request(request), "blocks": []}
        inside = self._repl
        for event in reply:
            wire = event.row.get("wireToolInputs")
            for block in event.row["message"]["content"]:
                made = self._block(block, wire, node, event)
                if made and made["t"] == "call" and inside and made["tool_use_id"].startswith(_NESTED):
                    inside.block.setdefault("calls", []).append(made)
                elif made:
                    node["blocks"].append(made)
        if not node["blocks"] and inside and any(call["tool_use_id"] in self._ids(reply)
                                                 for call in inside.block.get("calls", ())):
            inside.step["src"] += node["src"]
            node = inside.block
        else:
            self.nodes.append(node)
        for event in reply:
            self._show(event, node)

    @staticmethod
    def _ids(reply: Iterable[Event]) -> set[str]:
        return {string(dig(block, "id")) for event in reply for block in event.row["message"]["content"]}

    def _block(self, block: object, wire: object, step: dict, event: Event) -> dict | None:
        kind = dig(block, "type")
        if kind == "text" and isinstance(block.get("text"), str):
            return {"t": "text", "text": block["text"]} if block["text"] else None
        if kind in ("thinking", "redacted_thinking"):
            note = string(block.get("thinking"))
            return {"t": "note" if note else "reasoning", "text": note}
        if kind in _CALLS:
            return self._call(block, wire, step, event)
        call = next(iter(self.calls.get(string(dig(block, "tool_use_id")), ())), None)
        if call and not call.answered:
            self._answer(call, event, block)
            return None
        return {"t": "text", "text": dump(block)}

    def _call(self, block: dict, wire: object, step: dict, event: Event) -> dict:
        name, given = string(block.get("id")), clean(block.get("input"))
        written = clean(dig(wire, name))
        made = {"t": "call", "id": name or event.h, "tool_use_id": name, "tool": string(block.get("name")) or None,
                "input": given, "wire": None if written == given else written, "ms": None, "permission": None,
                "agent": None, "workflow": None, "result": None}
        call = Call(made, step, event.row.get("uuid"), event.old, seconds(event.row.get("timestamp")))
        self.calls[made["id"]].append(call)
        if made["tool"] == "REPL":
            self._repl = call
        return made

    # --- Results ---

    def _result_row(self, event: Event, results: list[dict]) -> None:
        for block in results:
            call = self.call_for(event, block)
            if call:
                self._answer(call, event, block)
                self._show(event, call.block)
                continue
            known = self.calls.get(string(block.get("tool_use_id")))
            node = self._node("notice", event, {"kind": "another result" if known else "result without its call"},
                              body(block.get("content")))
            node["id"] += string(block.get("tool_use_id")) if len(results) > 1 else ""
            self._show(event, node)
            if not known:
                self.strays.append((node, event, block))
        beside = [block for block in blocks(event.row["message"]["content"]) if block not in results]
        if beside:
            node = self._node("notice", event, {"kind": "beside a result"}, body(beside))
            self._show(event, node)

    def call_for(self, event: Event, block: dict) -> Call | None:
        """The open call a result belongs to: named by its row first, then by its id alone."""
        waiting = [call for call in self.calls.get(string(block.get("tool_use_id")), ()) if not call.answered]
        maker = event.row.get("sourceToolAssistantUUID")
        return max(waiting, key=lambda call: (call.uuid == maker, call.old == event.old), default=None)

    def _answer(self, call: Call, event: Event, block: dict) -> None:
        row = event.row
        call.details = fields(row.get("toolUseResult"))
        call.given = block.get("content")
        decision = clean(row.get("permissionDecision"))
        if row.get("toolDenialKind"):
            decision = {**fields(decision), "denial": row["toolDenialKind"]}
        call.block["permission"] = decision
        call.block["ms"] = self._duration(call, row)
        parts = body(call.given)
        call.block["result"] = {"src": [[self.path, event.n]], "error": bool(block.get("is_error")), "body": parts,
                                "saved": self._saved(event, call, parts)}

    def take(self, call: Call, event: Event, block: dict, notice: dict) -> None:
        """Move a stray result to its call, which another file of the session holds."""
        self._answer(call, event, block)
        self.nodes = [node for node in self.nodes if node is not notice]
        self.shared.moved[id(notice)] = notice, call.block

    def _duration(self, call: Call, row: dict) -> float | None:
        for name, unit in (("durationMs", 1), ("totalDurationMs", 1), ("durationSeconds", 1000)):
            if isinstance(value := call.details.get(name), (int, float)):
                return value * unit
        start, end = self._started.get(call.block["tool_use_id"]), seconds(row.get("timestamp"))
        return round((end - start) * 1000) if start and end else None

    def _saved(self, event: Event, call: Call, parts: list[dict]) -> dict | None:
        """Where the whole output is when the result shows only its start."""
        text, details = plain(call.given), call.details
        stated = string(details.get("persistedOutputPath"))
        match = _SAVED.search(stated and f"saved to {stated}" or text[:4000])
        task = details.get("backgroundTaskId") or (None if details.get("runId") else details.get("taskId"))
        source = self.shared.saved.get(f"tool-results/{match[1].rstrip('.')}") if match else None
        if source is None and task:
            source = self.shared.saved.get(f"tasks/{task}.output")
        if source is not None:
            return self._saved_file(source, event)
        if match and (stated or text.startswith(_SAID_SAVED)):
            kept = string(details.get("stdout"))
            if len(kept) > len(text):
                parts.append({"text": kept})
            return {"file": None, "bytes": details.get("persistedOutputSize"), "complete": False}
        return {"file": None, "bytes": None, "complete": False} if details.get("backgroundTaskId") else None

    def _saved_file(self, source: int, event: Event) -> dict:
        line, output = self.shared.record.sources[source], self.shared.events[source][-1]
        if isinstance(output.row, File):
            place: object = output.row.name
            self.shared.outputs[source] = {}
        else:
            if source not in self.shared.outputs:
                node = {"t": "notice", "id": self.shared.file_id(source), "thread": self.thread, "kind": "saved output",
                        "at": None, "branch": self._branch(event), "src": [[line["path"], output.n]],
                        "body": body(output.row)}
                self.shared.outputs[source] = node
                self.nodes.append(node)
            place = self.shared.outputs[source]
        cut = any(string(reason).startswith("only the first") for _, reason in line["bad_rows"])
        return {"file": place, "bytes": line["bytes"], "complete": not cut}


def _is_reply(row: object) -> bool:
    message = dig(row, "message")
    return dig(row, "type") == "assistant" and isinstance(dig(message, "content"), list) \
        and isinstance(message.get("id"), str) and message["id"] != ""


def _results(row: object) -> list[dict]:
    if dig(row, "type") != "user":
        return []
    return [block for block in blocks(dig(row, "message", "content")) if block.get("type") == "tool_result"]


def _time(row: object) -> str | None:
    at = dig(row, "timestamp")
    return at if seconds(at) is not None and isinstance(at, str) else None


def _usage(usage: object) -> dict | None:
    """The usage as recorded, without empty fields and without a list that only repeats it."""
    if not isinstance(usage, dict):
        return None
    single = isinstance(usage.get("iterations"), list) and len(usage["iterations"]) < 2
    return {key: value for key, value in clean(usage).items()
            if value is not None and not (key == "iterations" and single)}
