"""One transcript file as nodes: turns, steps and notices, in file order.

A node's "turn", "ref" and saved "file" hold the node they point to until
`model` has given every node its id.
"""
from __future__ import annotations

import hashlib
import math
import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field

from . import noted, speaker
from .bodies import blocks, body, clean, dig, dump, fields, plain, seconds, string, unwrapped
from .branches import Link, rewound, turns_above
from .record import Event, File, Proof, Record, is_cut
from .texts import Search, Texts

# Claude Code says in the first line of a result that it saved the output, and WebFetch in the last one that it saved
# what is no text. The same words anywhere else are only a quotation.
_SAVED = re.compile(r"(?:<persisted-output>\n(?:<[\w-]+/>\n)?|Error: result \()[^\n]*saved to:? [^\n]*/tool-results/([^/\s]+)")
_FETCHED = re.compile(r"^\[Binary content [^]\n]*saved to [^]\n]*/tool-results/([^/\s]+)\]\s*\Z", re.M)
# What the end of a result says about a command that goes on. In agents of a workflow nothing else does.
_IN_BACKGROUND = re.compile(r"^Command [^\n]{0,200}?\bbackground(?:ed)?\b[^\n]{0,30}?\bID: (\w+)", re.M)
_MONITOR = re.compile(r"^Monitor started \(task (\w+)", re.M)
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
        self.wakes: dict[str, float] = {}  # when a message, by its id, woke this agent for another run
        self.model_calls: list[dict] = []  # requests of Claude Code's own, such as for a compaction
        self._turns: dict[int, dict] = {}  # position of a row -> the turn it became
        self._midturn = -1  # position of what was typed last while Claude worked, unless the user went back from it
        self._repl: dict[bool, Call] = {}  # the last such call, by whether it is old
        self._shown: dict[int, list[dict]] = {}  # position of a row -> what it became
        self._by_uuid: dict[str, list[dict]] = {}
        self._texts = Texts()
        self._asked: list[tuple[Event, str, Proof, list[dict]]] = []  # requests, their branches, proofs and what they added
        self._lengths: dict[str, int] = {}
        self._events = shared.events.get(source, [])
        self._survey()
        for event in self._events:
            self._read(event)
        # Rows that belong to a request may stand behind it.
        for event, branch, proof, added in self._asked:
            added += self._added(event, branch, proof)
        shared.uuids |= self._own_uuids
        shared.messages |= {message for message, old, _ in self._replies if not old}

    # --- Before reading: what belongs together ---

    def _survey(self) -> None:
        self._replies: dict[tuple[str, bool, bool], list[Event]] = defaultdict(list)  # by _reply_of
        self._requests: dict[str, Event] = {}
        self._started: dict[str, float | None] = {}
        self._places: dict[str, list[int]] = defaultdict(list)  # hash of a row -> its positions
        self._repeats: dict[int, str] = {}  # position -> uuid written before
        self._gone: set[int] = set()
        self._own_uuids: set[str] = set()
        self._results: set[str] = set()  # calls whose result is in the file as it is now
        self._copied = copied_rows(self._events, self.shared.record, self.in_agent)
        seen: dict[tuple[str, bool], list[tuple]] = defaultdict(list)
        links, linked, replies, leaf = [], [], [], None
        every: dict[int, Link] = {}  # by position, those too that are no longer in the file
        for position, event in enumerate(self._events):
            row = event.row
            self._places[event.h].append(position)
            if not isinstance(row, dict):
                continue
            uuid = string(row.get("uuid"))
            if not event.old:
                self._results.update(string(block.get("tool_use_id")) for block in _results(row))
            if uuid:
                parent, is_turn = row.get("parentUuid") or row.get("logicalParentUuid"), self._is_turn(row)
                is_prompt = is_turn and row.get("type") != "attachment"
                every[position] = Link(uuid, string(parent), is_prompt, _message_id(row), is_turn, event.old)
                if not event.old:
                    links.append(every[position])
                    linked.append(position)
            elif row.get("type") == "last-prompt" and not event.old and row.get("leafUuid"):
                leaf = len(links), string(row["leafUuid"])
            said = _says(row)
            if uuid and said in seen[uuid, event.old]:
                self._repeats[position] = uuid
                continue
            seen[uuid, event.old].append(said)
            if _is_reply(row):
                replies.append(event)
            elif row.get("type") == "api-request":
                name = string(row.get("id"))
                if name not in self._requests or self._requests[name].old and not event.old:
                    self._requests[name] = event
            elif row.get("type") == "call-started":
                self._started[string(row.get("toolUseId"))] = seconds(row.get("timestamp"))
        self._own_uuids = {link.uuid for link in links}
        self._gone = {linked[index] for index in rewound(links, leaf)}
        self._turn_above = turns_above(every)
        self._position = {id(event): position for position, event in enumerate(self._events)}
        for event in replies:
            self._replies[self._reply_of(event)].append(event)
        # Of a reply on two branches the request led to the part that came first.
        self._answers: dict[str, tuple[str, bool, bool]] = {}
        for key, (first, *_) in self._replies.items():
            name = string(first.row.get("requestRef"))
            if name and _message_id(first.row) and (name not in self._answers or self._answers[name][1] and not key[1]):
                self._answers[name] = key
        self._answered = {name: self._position[id(self._replies[key][0])] for name, key in self._answers.items()}
        self._compactions = [position for position, event in enumerate(self._events)
                             if dig(event.row, "subtype") == "compact_boundary"]
        self._known_calls = {string(block.get("id")) for reply in self._replies.values() for event in reply
                             for block in event.row["message"]["content"] if isinstance(block, dict)} - {""}

    def _reply_of(self, event: Event) -> tuple[str, bool, bool]:
        """What the rows of one step have in common. Its rows on an abandoned branch are a step of their own."""
        return event.row["message"]["id"], event.old, self._position[id(event)] in self._gone

    def _is_turn(self, row: dict) -> bool:
        return not _is_reply(row) and not _results(row) and speaker.read(row, self.in_agent).what == "turn"

    def _branch(self, event: Event) -> str:
        row = event.row if isinstance(event.row, dict) else {}
        if self._position[id(event)] in self._copied:
            return "inherited"
        if event.old:
            return "old"
        if self._is_elsewhere(row):
            return "inherited"
        if self.set_aside:
            return "old"
        return "rewound" if self._position[id(event)] in self._gone else "live"

    def _is_elsewhere(self, row: dict) -> bool:
        """Whether another transcript has the row too, perhaps in another version."""
        return string(row.get("uuid")) in self.shared.uuids or _is_reply(row) and row["message"]["id"] in self.shared.messages

    # --- Reading ---

    def _read(self, event: Event) -> None:
        row, position = event.row, self._position[id(event)]
        count = self.shared.rows
        if position in self._repeats:
            count["written again after a compaction"] += 1
            first = self._by_uuid.get(self._repeats[position], [])
            self._shown[position] = first
            return
        kind = row.get("type") if isinstance(row, dict) else None
        if isinstance(row, dict) and self._branch(event) != "inherited" and not self._is_elsewhere(row) \
                and (at := seconds(row.get("timestamp"))):
            self.times.append(at)
        if _is_reply(row):
            key = self._reply_of(event)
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
        self._shown.setdefault(self._position[id(event)], []).extend(nodes)
        uuid = string(event.row.get("uuid")) if isinstance(event.row, dict) else ""
        if uuid:
            self._by_uuid.setdefault(uuid, []).extend(nodes)

    def _said(self, event: Event) -> None:
        row = event.row
        said = speaker.read(row, self.in_agent)
        if said.label == "pr-link" and self._branch(event) == "inherited":
            said = speaker.as_it_is(row)  # the facts name only the pull requests of this session
        attachment, counts = dig(row, "attachment"), self._branch(event) not in ("old", "inherited")
        if dig(attachment, "type") == "structured_output" and string(dig(attachment, "toolUseID")) in self._known_calls:
            said = speaker.Said("state", "structured output, repeats its call")
        if said.what == "state":
            self.shared.rows[f"state: {said.label}"] += 1
            if said.label == "system/turn_duration" and isinstance(row.get("durationMs"), int) and counts:
                self.worked_ms += row["durationMs"]
            return
        self.shared.rows[said.what] += 1
        parts = body(said.content)
        if said.label == "compact_boundary" and row.get("content"):
            facts = {key: value for key, value in fields(row.get("compactMetadata")).items()
                     if isinstance(value, (str, int, float))}
            parts += [{"text": dump(facts)}] if facts else []
        if dig(attachment, "type") == "model_call" and counts:
            self.model_calls.append(clean(attachment))
        node = self._node(said.what, event, {"origin" if said.what == "turn" else "kind": said.label}, parts)
        rendered = dig(row, "rendered")
        sent = [block for item in rendered for block in blocks(dig(item, "content"))] \
            if isinstance(rendered, list) else blocks(said.content)
        if said.what == "turn" and rendered and unwrapped(plain(sent)).strip() != plain(said.content).strip():
            node["sent"] = body(sent)
        if unsent := _unsent(attachment, plain(sent)):
            node["unsent"] = body(unsent)
        self._show(event, node)
        if said.what == "turn":
            position = self._position[id(event)]
            self._turns[position] = node
            if row.get("type") == "attachment" and not event.old and position not in self._gone:
                self._midturn = position
            if said.label == "coordinator" and row.get("type") == "user" and row.get("isMeta") \
                    and node["branch"] != "inherited" and not self._is_elsewhere(row) and (at := seconds(node["at"])):
                self.wakes[node["id"]] = at
        for block in sent:
            self._texts.add(string(block.get("text")), self._position[id(event)], node)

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
            params, branch = event.row.get("params"), self._branch_here(event)
            self.nodes.append({
                "t": "step", "id": name or event.h, "turn": self._turn_of(event), "thread": self.thread,
                "at": _time(event.row), "model": string(dig(params, "model")) or None,
                "effort": dig(params, "output_config", "effort"),
                "stop": None, "usage": None, "branch": branch, "src": [[self.path, event.n]],
                "request": self._request(event, branch), "blocks": []})
        elif self._replies[key]:
            self._step(key, event)

    def _branch_here(self, event: Event) -> str:
        """The branch of a row that is linked to no other: that of the last row before it that is."""
        branch = self._branch(event)
        return "rewound" if branch == "live" and self._linked(event) in self._gone else branch

    def _linked(self, event: Event) -> int | None:
        """The position of the row, or of the last one before it that is linked to others."""
        return next((position for position in range(self._position[id(event)], -1, -1)
                     if position in self._turn_above and (event.old or not self._events[position].old)), None)

    def _request(self, event: Event | None, branch: str) -> dict:
        if event is None:
            return {"status": "not recorded"}
        row = event.row
        name, base, tail = string(row.get("id")), string(row.get("base")), row.get("tail")
        keep = row.get("keep") if isinstance(row.get("keep"), int) else 0
        proof = self.shared.record.proofs.get((self.source, event.h)) \
            or Proof(name, "unresolved", "the request was not checked", [])
        self._lengths[name] = keep + (len(tail) if isinstance(tail, list) else 0)
        removed = 0 if not base else self._lengths[base] - keep if base in self._lengths else None
        added: list[dict] = []
        self._asked.append((event, branch, proof, added))
        return {"status": proof.result, "shape": self.shared.shapes.get(string(row.get("shapeHash"))),
                "params": clean(row.get("params")), "added": added, "removed": removed, "reset": not base,
                **({"why": proof.why} if proof.why else {})}

    def _added(self, request: Event, branch: str, proof: Proof) -> list[dict]:
        """The messages a request added, as references to the nodes that show them where there are any."""
        name, asked = string(request.row.get("id")), self._position[id(request)]
        # A restart writes some of its rows only after the request.
        texts = Search(self._texts, max(asked, self._answered.get(name, asked)), branch)
        # The messages a compaction kept follow its summary, but their rows stand before it.
        compacted = max((position for position in self._compactions if position < asked), default=-1)
        messages: list[list[dict]] = []  # the last one first
        for hashes in reversed(proof.sent):
            places = [place for h in hashes or () if (place := self._place(h, asked)) is not None]
            first = self._events[places[0]].row if places else None
            if dig(first, "type") == "api-request-blob":
                messages.append(self._blob(first.get("message"), texts))
                continue
            nodes = {id(node): node for place in places for node in self._shown.get(place, ())}
            messages.append([{"ref": node} for node in nodes.values()])
            if _is_reply(first) and places[0] > compacted:
                texts.before = places[0]
        return [part for message in reversed(messages) for part in message]

    def _place(self, h: str, asked: int) -> int | None:
        """Where the row with this hash stands that the request at `asked` sent: of equal ones the last before it."""
        is_old = self._events[asked].old
        return max(self._places.get(h, ()), default=None, key=lambda place: (
            self._events[place].old == is_old, place < asked, place if place < asked else -place))

    def _blob(self, message: object, texts: Search) -> list[dict]:
        """A message that was sent in a form no transcript row has."""
        found: list[list[dict]] = []  # the parts of each block, the last block first
        for block in reversed(blocks(dig(message, "content"))):
            kind = block.get("type")
            if kind == "text":
                found.append(texts.find(string(block.get("text"))))
            elif kind == "tool_result":
                found.append(self._sent_result(block))
            elif dig(message, "role") == "assistant" and (
                    calls := self.calls.get(string(block.get("id") or block.get("tool_use_id")))):
                return [{"ref": calls[0].step}]
            elif kind != "thinking" or block.get("thinking"):
                found.append(body([block]))
        rest = {key: value for key, value in fields(message).items() if key not in ("role", "content")}
        return [part for parts in reversed(found) for part in parts] + ([{"text": dump(rest)}] if rest else [])

    def _sent_result(self, block: dict) -> list[dict]:
        """A result as a reference to its call, or as what was sent when the transcript has it in another form."""
        name, content = string(block.get("tool_use_id")), block.get("content")
        calls = self.calls.get(name, ())
        for call in calls:
            if call.answered and call.given == content:
                return [{"ref": call.block}]
        about = {"answers": calls[0].block if calls else name, "error": bool(block.get("is_error"))}
        return [{**part, **about} for part in body(content) or [{"text": ""}]]

    # --- Replies ---

    def _step(self, key: tuple[str, bool, bool], request: Event | None) -> None:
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
        branch, repl = self._branch(reply[0]), self._repl.get(reply[0].old)
        turn = self._turn_of(reply[0])
        node = {
            "t": "step", "id": key[0], "turn": turn, "thread": self.thread,
            "at": (request and _time(request.row)) or _time(first), "model": string(message.get("model")) or None,
            "effort": first.get("effort"), "stop": message.get("stop_reason"), "usage": _usage(message.get("usage")),
            "branch": branch, "src": [[self.path, event.n] for event in ([request] if request else []) + reply],
            "request": self._request(request, branch), "blocks": []}
        inside = repl if repl and not repl.answered and repl.step["turn"] is turn else None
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

    def _turn_of(self, event: Event) -> dict | None:
        """The nearest turn on the way up from a step. What was typed while Claude worked was sent wherever its row hangs."""
        above = self._linked(event)
        is_live = not event.old and above not in self._gone
        # A turn may be written again, or only after the request. What follows from a lost row may stand behind a dead branch.
        while above is not None and (above not in self._turns or is_live and above in self._gone):
            above = self._turn_above[above]
        if is_live:
            above = max(-1 if above is None else above, self._midturn)
        return self._turns.get(above)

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
        call = next(reversed(self.calls.get(string(dig(block, "tool_use_id")), ())), None)  # of the reply that it stands in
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
            self._repl[event.old] = call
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
        """The open call a result belongs to: named by its row first, then by its id alone.

        One that is no longer in the file does not stand in for the one that took its place.
        """
        name = string(block.get("tool_use_id"))
        replaced = event.old and name in self._results
        waiting = [call for call in self.calls.get(name, ()) if not call.answered and (call.old or not replaced)]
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
        beside = {"notes": noted.remarks(call.details), "changes": noted.changes(call.block["input"], call.details)}
        call.block["result"] = {"src": [[self.path, event.n]], "error": bool(block.get("is_error")), "body": parts,
                                "saved": self._saved(event, call, parts), **{name: said for name, said in beside.items() if said}}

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
        name = string(details.get("persistedOutputPath")).rpartition("/")[2]
        # Beside the output of a shell command Claude Code always notes that file.
        if not name and "stdout" not in details and (
                said := _SAVED.match(text) or call.block["tool"] == "WebFetch" and _FETCHED.search(text)):
            name = said[1].rstrip(".")
        command, watches = dig(call.block["input"], "command"), call.block["tool"] == "Monitor"
        task = details.get("taskId" if watches else "backgroundTaskId")
        if not details and command:
            told = [*_IN_BACKGROUND.findall(text[-2000:])[-1:], *_MONITOR.findall(text[-2000:])[-1:]]
            task = next(iter(told), None)
        source = self.shared.saved.get(f"tool-results/{name}")
        if source is None and task:
            source = self.shared.saved.get(f"tasks/{task}.output")
        if source is not None:
            return self._saved_file(source, event)
        if name:
            kept = string(details.get("stdout"))
            if len(kept) > len(text):
                parts.append({"text": kept})
            return {"file": None, "bytes": details.get("persistedOutputSize"), "complete": False}
        # A monitor of a socket runs no command, so it may never have had such a file.
        return {"file": None, "bytes": None, "complete": False} if task and (command or not watches) else None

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
            if place["branch"] == "old" and not event.old and any(node is place for node in self.nodes):
                self.nodes = [*(node for node in self.nodes if node is not place), place]  # beside the result that is there now
                place["branch"] = self._branch(event)
        return {"file": place, "bytes": line["bytes"], "complete": not is_cut(line)}


def copied_from(row: object, record: Record, of_agent: bool = False) -> str:
    """The other session that a row was copied from, or "". /branch names it, and the rows of agents name the one they belong to."""
    other = string(dig(row, "forkedFrom", "sessionId")) or string(of_agent and dig(row, "sessionId"))
    return other if other != record.header.get("session") else ""


def copied_rows(events: list[Event], record: Record, of_agent: bool = False) -> set[int]:
    """The positions of the rows that come from the session that /branch made this one from.

    /branch marks those with a uuid, which they keep when compaction writes them again. A row without one belongs to them
    as long as no row of this session stands before it. Old rows are of earlier states of the file. Where the numbers begin
    again, so does another state.
    """
    linked = {position: uuid for position, event in enumerate(events) if (uuid := string(dig(event.row, "uuid")))}
    marked = {position for position, event in enumerate(events) if copied_from(event.row, record, of_agent)}
    names = {linked.get(position) for position in marked}
    copied = marked | {position for position, uuid in linked.items() if uuid in names}
    if min(linked, default=None) not in copied:
        return copied
    first = min((events[position].n for position in linked.keys() - copied), default=math.inf)  # row of this session in any state
    begun = {True: math.inf, False: math.inf}  # and in the state that a row is of, by whether it is old
    for position, event in enumerate(events):
        if event.n > begun[event.old]:
            continue
        is_own = position in linked and position not in copied
        begun[event.old] = event.n if is_own else math.inf
        if not is_own and (event.n < first or not event.old or begun[False] == math.inf):
            copied.add(position)
    return copied


def _says(row: dict) -> tuple:
    """What a row and a copy of it have in common. Another version of it, from before it was rewritten, differs."""
    return dig(row, "message", "content"), row.get("attachment"), row.get("content"), row.get("toolUseResult")


def _message_id(row: dict) -> str:
    """Of a reply of the model, else ""."""
    return row["message"]["id"] if _is_reply(row) and row["message"].get("model") != _BY_CLIENT else ""


def _is_reply(row: object) -> bool:
    message = dig(row, "message")
    return dig(row, "type") == "assistant" and isinstance(dig(message, "content"), list) \
        and isinstance(message.get("id"), str) and message["id"] != ""


def _results(row: object) -> list[dict]:
    if dig(row, "type") != "user":
        return []
    return [block for block in blocks(dig(row, "message", "content")) if block.get("type") == "tool_result"]


def _unsent(attachment: object, sent: str) -> str:
    """Descriptions of skills that were sent in a shorter form, as Claude Code kept them."""
    known = set(sent.split("\n"))
    return "\n".join(line for line in string(dig(attachment, "contentWithoutServedSkills")).split("\n") if line not in known)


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
