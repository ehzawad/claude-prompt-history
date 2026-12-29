"""The oracle's own reader for Claude Code session files.

It keeps one small `Row` per line and reads a line again when its content is
needed, so memory follows the number of rows and not the size of the files.
Nothing here is shared with Chronicle: that is what makes the oracle a check.
"""

from __future__ import annotations

import base64
import bisect
import copy
import functools
import hashlib
import itertools
import json
import re
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

from quiet import rule_of
from worked import Worked

SENSITIVE_FILE = re.compile(
    r"(?:^|[/\s'\"=])(?:\.env(?!\.example)(?:\.[\w-]+)*|[\w.-]*\.(?:pem|key)|id_(?:rsa|dsa|ecdsa|ed25519)\w*"
    r"|credentials[\w.-]*|secrets?\.\w+|[\w.-]*\.(?:p12|pfx)|\.(?:netrc|npmrc|pypirc|pgpass|htpasswd))"
    r"(?=$|[\s'\"|;&)])"
)
# How a result says that Claude Code put its text, or the file it fetched, beside the transcript. The same words
# anywhere else in a result are only a quotation.
SPILLED = re.compile(r"\A(?:<persisted-output>\n(?:<[\w-]+/>\n)?|Error: result \()"
                     r"[^\n]*saved to:? [^\n]*/tool-results/([^/\n]+)")
FETCHED = re.compile(r"^\[Binary content [^\]\n]*saved to [^\]\n]*/tool-results/([^/\]\n]+)\]\s*\Z", re.M)
# How a result says that a command goes on without it, and the task whose output file it writes to. What the command
# printed before that stands above it, and nothing but a line on the working directory below.
WENT_ON = re.compile(r"^Command [^\n]*/tasks/([\w-]+)\.output[^\n]*(?:\nSession cwd remains [^\n]*)?\s*\Z", re.M)
MONITOR = re.compile(r"\AMonitor started \(task ([\w-]+)")
# Fields of a message block that a reader has no use for.
REQUEST_SKIP = {"cache_control", "caller", "data", "id", "is_error", "media_type", "role", "signature", "tool_use_id",
                "type"}
INSIDE = ("repl_", "toolu_cc_")  # how the ids of calls begin that a program in a REPL call made
COMMAND_TAGS = ("<command-name>", "<command-message>", "<bash-input>")
INTERRUPTIONS = ("[Request interrupted by user]", "[Request interrupted by user for tool use]")  # all that older versions say
COMMAND_OUTPUT_TAGS = ("<local-command-stdout>", "<local-command-stderr>", "<bash-stdout>", "<bash-stderr>")


class Kept(NamedTuple):
    number: int
    row: object
    digest: str  # of the line as it was, without the masks


@dataclass(slots=True)
class Row:
    n: int
    at: int
    type: str
    # What the page must do with this row: turn, step, result, notice, queue, request, shape, blob or quiet.
    want: str = "quiet"
    reason: str = ""
    origins: frozenset = frozenset()
    may_be_notice: bool = False
    uuid: str | None = None
    parent: str | None = None
    logical: str | None = None
    message: str | None = None
    request: str | None = None
    ids: tuple = ()
    when: str | None = None
    text: str | None = None
    first: int = -1
    above: int | None = None  # the row that this one goes on from
    # The call in whose program this one was made.
    inside: str | None = None
    branch: str = "live"
    copied: bool = False  # by /branch, from another session
    digest: str = ""


@dataclass(slots=True)
class Request:
    id: str
    n: int
    shape: str
    tail: list
    removed: int | None
    reset: bool
    proven: bool
    first: bool
    answered: bool = False


KEPT = 64 << 20  # bytes: of a longer file that has no rows only the start is kept


@dataclass
class Source:
    name: str
    path: Path
    kind: str
    agent: str | None = None
    run: str | None = None
    limit: int | None = None
    rows: list[Row] = field(default_factory=list)
    requests: dict[str, Request] = field(default_factory=dict)
    shapes: dict[str, int] = field(default_factory=dict)
    outputs: set = field(default_factory=set)
    secrets: list = field(default_factory=list)
    worked: Worked = field(default_factory=Worked)
    # Rows that only the record has: the whole file has gone, or these are `old` rows of it.
    held: list[Kept] | None = None
    old: bool = False
    size: int | None = None
    sha256: str = ""

    def lines(self):
        """(number of the row, where it is, the line)"""
        if self.held is not None:
            for at, kept in enumerate(self.held):
                yield kept.number - 1, at, as_line(kept.row)
            return
        at = 0
        with open(self.path, "rb") as handle:
            for n, line in enumerate(handle):
                if self.limit is not None and at >= self.limit:
                    break
                yield n, at, line if self.limit is None else line[: self.limit - at]
                at += len(line)

    def raw(self, row: Row) -> bytes:
        with open(self.path, "rb") as handle:
            handle.seek(row.at)
            line = handle.readline()
        return line if self.limit is None else line[: self.limit - row.at]

    def whole(self) -> bytes:
        """A file that has no rows, up to the size that was captured, or as the record kept it."""
        return self.path.read_bytes()[: self.limit] if self.held is None else as_line(self.held[0].row)

    def kept(self) -> bytes:
        return self.whole()[:KEPT]

    @property
    def length(self) -> int:
        """Of a file that has no rows, when it was captured."""
        if self.held is not None:
            return self.limit or 0
        length = self.path.stat().st_size
        return length if self.limit is None else min(length, self.limit)

    @property
    def is_cut(self) -> bool:
        return self.kind == "side" and self.length > KEPT

    def read(self, row: Row):
        return parse(self.raw(row)) if self.held is None else self.held[row.at].row


def line_digest(line: bytes) -> str:
    return hashlib.sha256(line.rstrip(b"\r\n")).hexdigest()[:32]


def as_line(row) -> bytes:
    if isinstance(row, bytes):
        return row
    return (row if isinstance(row, str) else json.dumps(row, ensure_ascii=False)).encode("utf-8", "replace")


def text_key(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def canonical(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def output_key(value) -> str:
    """Key of something an agent returned. The journal writes "<\\" where the agent wrote "<" before a tag name."""
    return text_key(canonical(value).replace("<\\\\", "<"))


def sent_form(value) -> bytes:
    """A message or body field as Claude Code hashes it."""
    return canonical(value).encode("utf-8", "surrogatepass")


def parse(line: bytes):
    """The JSON object on a line, or the line as text when it is not one."""
    text = line.decode("utf-8", "replace").rstrip("\r\n")
    try:
        value = json.loads(text)
    except ValueError:
        return text
    return value if isinstance(value, dict) else text


def leaves(value, skip=()) -> list[str]:
    """Every string in a JSON value, in document order."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [leaf for key, item in value.items() if key not in skip for leaf in leaves(item, skip)]
    if isinstance(value, list):
        return [leaf for item in value for leaf in leaves(item, skip)]
    return []


def as_blocks(content) -> list:
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return [block for block in content if isinstance(block, dict)] if isinstance(content, list) else []


def body_parts(content) -> list[tuple]:
    """What a page body must show for message content: text, file or loose parts, in order."""
    parts = []
    for block in as_blocks(content):
        source = block.get("source")
        if block.get("type") == "text" and isinstance(block.get("text"), str):
            if block["text"]:
                parts.append(("text", block["text"]))
        elif isinstance(source, dict) and source.get("type") == "base64":
            data = base64.b64decode(source.get("data") or "")
            parts.append(("file", hashlib.sha256(data).hexdigest(), source.get("media_type"), len(data),
                          text_key(source["data"])))
        else:
            parts.append(("loose", block))
    return parts


def prompt_of(row: dict):
    """The content a turn shows: a user message, a queued prompt or a command written as a system row."""
    if row.get("type") == "attachment":
        return row["attachment"].get("prompt")
    if row.get("type") == "system":
        return row.get("content")
    message = row.get("message")
    return message.get("content") if isinstance(message, dict) else None


def plain(content) -> str:
    texts = [block.get("text") for block in as_blocks(content) if block.get("type") == "text"]
    return "\n".join(text for text in texts if isinstance(text, str))


def result_blocks(row: dict) -> dict[str, dict]:
    message = row.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    return {b.get("tool_use_id"): b for b in as_blocks(content) if b.get("type") == "tool_result"}


def written_beside(text: str, details: dict, tool: str) -> tuple[str | None, str | None]:
    """(file in tool-results, background task) that the result of a tool says its output went to."""
    spilled = SPILLED.match(text) or tool == "WebFetch" and FETCHED.search(text)
    kept = spilled[1].rstrip(".") if spilled else Path(details.get("persistedOutputPath") or "").name
    went_on = WENT_ON.search(text) or MONITOR.match(text)
    return kept or None, details.get("backgroundTaskId") or (went_on[1] if went_on else None)


def speaker(row: dict, in_agent: bool) -> tuple[frozenset, bool, str]:
    """(origins a turn may have, whether a notice is also right, reason to count) from fields, not wording.

    The tags of a slash command are the one exception: no field tells a command from its output.
    """
    attachment = row.get("attachment") if isinstance(row.get("attachment"), dict) else {}
    kind = ((attachment or row).get("origin") or {}).get("kind")
    text = plain(prompt_of(row)).lstrip()
    if row.get("isCompactSummary"):
        return frozenset({"compaction"}), False, ""
    if kind == "human" or (attachment and kind is None and attachment.get("commandMode") != "task-notification"):
        if text.startswith(COMMAND_TAGS):
            return frozenset({"command"}), False, ""
        return frozenset({"midturn"} if attachment else {"typed"}), False, ""
    if kind == "task-notification" or attachment.get("commandMode") == "task-notification":
        return frozenset({"notification"}), bool(row.get("queueTranscriptOnly")), ""
    if kind == "peer" and (attachment or row)["origin"].get("senderTaskId"):
        return frozenset({"agent"}), False, ""
    if kind in ("peer", "coordinator"):
        return frozenset({kind}), False, ""
    if kind:
        return frozenset({"schedule", "other"}), False, f"origin_kind_not_in_spec:{kind}"
    if row.get("isMeta"):
        return frozenset({"other"}), True, ""
    if text.startswith(COMMAND_TAGS):
        return frozenset({"command"}), False, ""
    if text.startswith(COMMAND_OUTPUT_TAGS):
        return frozenset({"command", "other"}), True, ""
    if row.get("interruptedMessageId") or row.get("rowSource") == "harness" or text.strip() in INTERRUPTIONS:
        return frozenset({"other"}), True, ""
    if in_agent:
        return frozenset({"coordinator", "other"}), False, ""
    if row.get("promptSource") == "sdk":
        return frozenset({"sdk", "other"}), False, ""
    return frozenset({"typed", "other"}), False, "speaker_not_recorded"


def classify(row, note: Row, source: Source) -> None:
    if not isinstance(row, dict):
        blank = not row.strip()
        note.want, note.reason, note.type = ("quiet", "blank_line", "blank") if blank else ("notice", "", "unparsed")
        return
    kind = row.get("type")
    note.uuid, note.parent = row.get("uuid"), row.get("parentUuid")
    note.copied = bool(row.get("forkedFrom"))
    note.branch = "inherited" if note.copied else "live"
    note.logical, note.when = row.get("logicalParentUuid"), row.get("timestamp")
    message = row.get("message") if isinstance(row.get("message"), dict) else {}
    content = message.get("content")

    def turn() -> None:
        note.want, note.text = "turn", text_key(plain(prompt_of(row)))
        note.origins, note.may_be_notice, note.reason = speaker(row, source.kind == "agent")

    if source.kind == "journal":
        note.type = f"journal/{kind}"
        note.want, note.reason = ("quiet", rule_of(note.type)) if rule_of(note.type) else ("notice", "")
        if kind == "result" and row.get("result") is not None:
            note.want, note.ids, note.text = "journal", (row.get("agentId"),), output_key(row["result"])
    elif kind == "user":
        results = result_blocks(row)
        if results:
            note.want, note.ids = "result", tuple(results)
        elif isinstance(content, (str, list)):
            turn()
        else:
            note.want = "notice"
    elif kind == "assistant" and message.get("id") and isinstance(content, list):
        note.want, note.message = "step", message["id"]
        note.may_be_notice = message.get("model") == "<synthetic>"
        note.ids = tuple(b["id"] for b in as_blocks(content) if b.get("type") == "tool_use" and b.get("id"))
        note.request = row.get("requestRef")
    elif kind == "attachment" and isinstance(row.get("attachment"), dict):
        attachment = row["attachment"]
        name = str(attachment.get("type"))
        note.type = f"attachment/{name}"
        if name == "queued_command":
            turn()
        elif name == "structured_output":
            note.want, note.ids = "answer", (attachment.get("toolUseID"),)
            note.text = output_key(attachment.get("data"))
        elif row.get("rendered") or not rule_of(note.type):
            note.want = "notice" if leaves(row.get("rendered") or attachment, skip=("type",)) else "quiet"
            note.reason = "" if note.want == "notice" else f"attachment_without_text:{name}"
        else:
            note.reason = rule_of(note.type)
    elif kind == "system":
        note.type = f"system/{row.get('subtype')}"
        if isinstance(row.get("content"), str) and row["content"].lstrip().startswith(COMMAND_TAGS):
            turn()
        elif row.get("content") or not rule_of(note.type):
            note.want = "notice"
        else:
            note.reason = rule_of(note.type)
    elif kind == "queue-operation":
        note.type = f"queue/{row.get('operation')}"
        note.want, note.reason = ("quiet", rule_of(note.type)) if rule_of(note.type) else ("notice", "")
        if isinstance(row.get("content"), str):
            note.want, note.text = "queue", text_key(row["content"])
    elif kind in ("api-request", "api-request-shape", "api-request-blob"):
        note.want = {"api-request": "request", "api-request-shape": "shape", "api-request-blob": "blob"}[kind]
        note.text = row.get("id") or row.get("shapeHash") or row.get("hash")
    elif kind == "call-started":
        note.want, note.ids = "started", (row.get("toolUseId"),)
    elif rule_of(note.type):
        note.reason = rule_of(note.type)
        note.text = row.get("leafUuid") if kind == "last-prompt" else None
    else:
        note.want = "notice"


def collect(row: dict, source: Source, position: int) -> None:
    """Facts that other files and the page's own sums are checked against."""
    content = (row.get("message") or {}).get("content") if isinstance(row.get("message"), dict) else None
    # Other rows only repeat messages, some of them as they were sent.
    worked = source.worked if row.get("type") in ("user", "assistant") else Worked()
    for block in as_blocks(content):
        kind = block.get("type")
        if kind == "text" and row.get("type") == "assistant":
            source.outputs.add(output_key(block.get("text")))
            worked.said(position, "last text", str(block.get("text")))
        elif kind == "text":
            worked.prompted = position
        elif kind == "tool_use":
            given = block.get("input")
            worked.called(block)
            source.outputs.add(output_key(given))
            if isinstance(given, dict) and isinstance(given.get("message"), str):
                source.outputs.add(output_key(given["message"]))
                if block.get("name") == "SubagentHandback":
                    worked.said(position, "handback", given["message"])
            if any(SENSITIVE_FILE.search(leaf) for leaf in leaves(given) if len(leaf) < 4000):
                source.secrets += leaves(given)
                source.outputs.add(f"sensitive:{block.get('id')}")
        elif kind == "tool_result":
            text = plain(block.get("content"))
            worked.answered(position, block, row, text)
            if f"sensitive:{block.get('tool_use_id')}" in source.outputs:
                source.secrets += [text, *leaves(row.get("toolUseResult"))]


class Prompts:
    """Rebuilds every recorded request of one file and compares it with its digest."""

    def __init__(self, source: Source, elsewhere: list[Source], known: dict[str, tuple[bytes, list]] | None = None):
        self.source, self.elsewhere = source, elsewhere
        # Each message by its digest: how it was sent, and all places where it stands.
        self.known = known or {}
        self.requests: dict[str, Request] = {}
        self.shapes: dict[str, dict] = {}
        self.lists: dict[str, list[str]] = {}
        self.pending: list[tuple[int, list]] = []
        self.reply: tuple[str | None, list, list, list] = (None, [], [], [])

    def learn(self, role: str, content, rows: tuple[int, ...]) -> None:
        data = sent_form({"role": role, "content": content})
        self.put(hashlib.sha256(data).hexdigest(), data, ("rows", self.source.name, rows))

    def put(self, key: str, data: bytes, where) -> None:
        places = self.known.setdefault(key, (data, []))[1]
        if where not in places[-1:]:
            places.append(where)

    def feed(self, n: int, row: dict) -> None:
        kind, message = row.get("type"), row.get("message")
        if kind == "api-request-blob" and isinstance(message, dict):
            data = sent_form(message)
            if hashlib.sha256(data).hexdigest() != row.get("hash"):
                data = sent_form({**message, "content": as_blocks(message.get("content"))})
            self.known[row.get("hash")] = (data, [("blob", self.source.name, n)])
        elif kind == "api-request-shape":
            self.shapes[row["shapeHash"]] = row["shape"]
            self.source.shapes.setdefault(row["shapeHash"], n)
        elif kind == "user" and isinstance(message, dict):
            content = message.get("content")
            self.pending.append((n, as_blocks(content)))
            self.learn("user", content, (n,))
            self.learn("user", as_blocks(content), (n,))
        elif kind == "assistant" and isinstance(message, dict):
            if message.get("id") != self.reply[0]:
                self.reply, self.pending = (message.get("id"), [], [], []), []
            _, rows, shown, wire = self.reply
            typed = row.get("wireToolInputs") or {}
            rows.append(n)
            for block in as_blocks(message.get("content")):
                shown.append(block)
                wire.append({**block, "input": typed[block["id"]]} if block.get("id") in typed else block)
            self.learn("assistant", shown, tuple(rows))
            self.learn("assistant", wire, tuple(rows))
        elif kind == "api-request":
            self.request(n, row)

    def find(self, key: str) -> bool:
        while key not in self.known and self.elsewhere:
            source = self.elsewhere.pop(0)
            for n, _, line in source.lines():
                if b'"api-request-blob"' in line:
                    row = parse(line)
                    if isinstance(row, dict) and row.get("type") == "api-request-blob":
                        self.put(row["hash"], sent_form(row["message"]), ("blob", source.name, n))
        return key in self.known

    def places_of(self, n: int, keys: list[str]) -> list:
        """Where the messages of the request in row `n` stand. Of equal ones each is the last that stands before the next message."""
        found, end = [], n
        for key in reversed(keys):
            places = self.known[key][1] if key in self.known else [None]
            here = [place for place in places if place and place[:2] == ("rows", self.source.name) and place[2][0] < end]
            found.append((here or places)[-1])
            end = here[-1][2][0] if here else end
        return found[::-1]

    def request(self, n: int, row: dict) -> None:
        if len(self.pending) > 1:
            self.learn("user", [b for _, blocks in self.pending for b in blocks],
                       tuple(m for m, _ in self.pending))
        base = self.lists.get(row.get("base"), []) if row.get("base") else []
        reset = not row.get("base")
        keep, tail = row.get("keep") or 0, row.get("tail") or []
        keys = base[:keep] + tail
        lost_base = not reset and row["base"] not in self.lists
        proven = False
        if not lost_base:
            self.lists[row["id"]] = keys
            if all([self.find(key) for key in keys]) and row.get("shapeHash") in self.shapes:
                body = {**self.shapes[row["shapeHash"]], **(row.get("params") or {})}
                messages = [self.known[key][0] for key in keys]
                proven = body_digest(body, messages, row.get("cacheControl") or []) == row.get("requestDigest")
        self.requests[row["id"]] = Request(
            row["id"], n, row.get("shapeHash"),
            self.places_of(n, tail),
            None if lost_base else len(base) - min(keep, len(base)), reset, proven, first=not self.requests)


def body_digest(body: dict, messages: list[bytes], marks: list[dict]) -> str:
    """sha256 of the request body as compact sorted JSON, with the cache marks put back."""
    body = copy.deepcopy(body) if any(mark["path"][0] != "messages" for mark in marks) else body
    for mark in marks:
        path = mark["path"]
        if path[0] == "messages":
            message = {"messages": {path[1]: json.loads(messages[path[1]])}}
            put_mark(message, path, mark["value"])
            messages[path[1]] = sent_form(message["messages"][path[1]])
        else:
            put_mark(body, path, mark["value"])
    digest = hashlib.sha256()
    for position, key in enumerate(sorted([*body, "messages"])):
        digest.update((("," if position else "{") + json.dumps(key) + ":").encode())
        if key != "messages":
            digest.update(sent_form(body[key]))
            continue
        for number, message in enumerate(messages):
            digest.update(b"," if number else b"[")
            digest.update(message)
        digest.update(b"]" if messages else b"[]")
    digest.update(b"}")
    return digest.hexdigest()


def put_mark(value, path: list, mark) -> None:
    for step in path:
        if isinstance(value[step], str):
            value[step] = as_blocks(value[step])
        value = value[step]
    value["cache_control"] = mark


def load(source: Source, elsewhere: list[Source] = ()) -> Source:
    """Fill in one file: a `Row` for each line and a `Request` for each recorded request."""
    prompts = Prompts(source, list(elsewhere))
    whole = hashlib.sha256()
    size, program = 0, None
    for position, (n, at, line) in enumerate(source.lines()):
        whole.update(line)
        size += len(line)
        row = parse(line)
        note = Row(n, at, str(row.get("type")) if isinstance(row, dict) else "unparsed")
        note.digest = line_digest(line) if source.held is None else source.held[at].digest
        classify(row, note, source)
        if isinstance(row, dict):
            collect(row, source, position)
            if note.want == "step" and note.ids and all(call.startswith(INSIDE) for call in note.ids):
                note.inside, note.may_be_notice = program, program is None
            elif note.want == "step":
                program = next((b["id"] for b in as_blocks(row["message"]["content"]) if b.get("name") == "REPL"), program)
            elif program in note.ids:
                program = None
            if source.kind != "journal":
                prompts.feed(position, row)
        source.rows.append(note)
    source.size, source.sha256, source.requests = size, whole.hexdigest(), prompts.requests
    finish(source)
    return source


def finish(source: Source) -> None:
    seen: dict[str, int] = {}
    for position, row in enumerate(source.rows):
        row.first = seen.setdefault(row.uuid, position) if row.uuid else position
        if row.want == "step" and row.request in source.requests:
            source.requests[row.request].answered = True
    mark_rewound(source.rows)


def mark_rewound(rows: list[Row]) -> None:
    """Label rows the user went back from.

    Off the path to the end there are also results of parallel calls, which are live. A side path was rewound
    only when it, or the later live row that replaced it, starts with a prompt, or when it holds a reply that
    the live path does not have. A row that names one that is not there goes on from the row before it, and is live
    with all that follows from it. So is what was typed while Claude worked: it was sent, wherever its row hangs.
    """
    copies: dict[str, list[int]] = defaultdict(list)
    for position, row in enumerate(rows):
        if row.uuid:
            copies[row.uuid].append(position)

    linked = [position for position, row in enumerate(rows) if row.uuid]

    def named(position: int) -> int | None:
        places = copies.get(rows[position].parent or rows[position].logical or "", [])
        earlier = bisect.bisect_left(places, position)
        return places[earlier - 1] if earlier else None

    adrift = {position for position in linked[1:] if (rows[position].parent or rows[position].logical) and named(position) is None}

    def above(position: int) -> int | None:
        return linked[bisect.bisect_left(linked, position) - 1] if position in adrift else named(position)

    for position, row in enumerate(rows):
        earlier = bisect.bisect_left(linked, position)
        row.above = named(position) if named(position) is not None else linked[earlier - 1] if earlier else None

    if not linked:
        return
    path, position = set(), tip_of(rows, linked, above)
    while position is not None:
        path.add(position)
        position = above(position)
    on_path = {rows[position].uuid for position in path}
    live_children: dict[int | None, list[int]] = defaultdict(list)
    for position in path:
        live_children[above(position)].append(position)
    kept = {rows[position].message for position in path}
    with_reply: set[int | None] = set()
    for position in reversed(linked):
        if position in with_reply or is_reply(rows[position]) and rows[position].message not in kept:
            with_reply |= {position, named(position)}
    gone: set[int] = set()
    loose: set[int] = set()  # what follows from a row that is adrift and not on the path
    for position in linked:
        if rows[position].uuid in on_path:
            continue
        parent = above(position)
        if position in adrift or parent in loose:
            loose.add(position)
        elif parent in gone or is_prompt(rows[position]) or parent is not None and position in with_reply or \
                any(is_prompt(rows[child]) for child in live_children[parent] if child > position):
            gone.add(position)
    # A request hangs on nothing, so it goes with the row before it.
    for position in [*gone, *(position for position, row in enumerate(rows) if row.want == "request" and row.above in gone)]:
        if rows[position].branch == "live":
            rows[position].branch = "rewound"


def is_prompt(row: Row) -> bool:
    return row.type == "user" and row.want == "turn" and not row.may_be_notice


def is_reply(row: Row) -> bool:
    return row.message is not None and not row.may_be_notice


def tip_of(rows: list[Row], linked: list[int], above) -> int:
    """Where the conversation stands: the last row that follows from the last prompt or reply.

    A row that Claude Code writes late may point to an earlier place, but only a prompt or a reply leaves a branch.
    A last-prompt row that was written after them names the row at which the conversation goes on.
    """
    places = {rows[position].uuid: position for position in linked}
    start = next((position if row.uuid else places[row.text] for position, row in reversed(list(enumerate(rows)))
                  if is_prompt(row) or is_reply(row) or row.type == "last-prompt" and row.text in places), linked[-1])
    after = below(start, linked, above)
    last = next((position for position in reversed(after) if is_prompt(rows[position]) or is_reply(rows[position])), start)
    return below(last, after, above)[-1]


def below(top: int, linked: list[int], above) -> list[int]:
    """`top` and all that follows from it, in the order of the file."""
    found = {top}
    for position in linked:
        if above(position) in found:
            found.add(position)
    return sorted(found)


def known_by_name(name: str, path: Path) -> Source:
    """A file of a session. `name` is its path from the folder of all projects on."""
    agent = re.fullmatch(r"agent-(.+)\.jsonl", path.name)
    run = re.search(r"/workflows/(wf_[^/]+?)(?:\.json)?(?:/|$)", name)
    source = Source(name, path, "side", run=run[1] if run else None)
    if ".orphaned-" in path.name or ".superseded-" in path.name:
        source.kind = "extra"
    elif name.count("/") == 1 and path.suffix == ".jsonl":
        source.kind = "main"
    elif agent and "/subagents/" in name:
        source.kind, source.agent = "agent", agent[1]
    elif path.name == "journal.jsonl" and source.run:
        source.kind = "journal"
    elif path.name == "calls.jsonl.record":
        source.kind = "calls"
    return source


def inventory(transcripts: list[Path]) -> list[Source]:
    """Every regular file that belongs to the session, named from its project directory."""
    found = []
    for transcript in transcripts:
        project, session = transcript.parent, transcript.name.removesuffix(".jsonl")
        paths = [path for path in (transcript, *sorted(project.glob(f"{session}.*"))) if path.is_file()]
        paths += sorted(path for path in (project / session).rglob("*") if path.is_file())
        for path in dict.fromkeys(paths):
            if path.is_symlink() or path.name == ".DS_Store":
                continue
            found.append(known_by_name(f"{project.name}/{path.relative_to(project)}", path))
    return found


def files_of(transcripts: list[Path], extra_files: list[Path]) -> list[Source]:
    return inventory(transcripts) + [Source("tmp/" + "/".join(p.parts[-4:]), p, "side") for p in extra_files
                                     if p.is_file() and not p.is_symlink()]


class Session:
    """All sources of one session, with the links between them that the files prove.

    `kept` are the rows of files that only the record still has, and `proofs` what it says of the requests in them, by
    the name of the file and the digest of the request's row.
    """

    def __init__(self, files: list[Source], limits: dict[str, int] | None = None, jobs: int = 1,
                 kept: dict[str, list[Kept]] | None = None, proofs: dict[tuple[str, str], dict] | None = None):
        self.proofs = proofs or {}
        for name, rows in (kept or {}).items():
            files = [*files, known_by_name(name, Path(name))]
            files[-1].held = rows
        self.meta: dict[str, dict] = {}
        for source in files:
            if source.path.name.startswith("agent-") and source.path.name.endswith(".meta.json"):
                meta = parse(source.whole())
                if isinstance(meta, dict):
                    self.meta[source.path.name[len("agent-"):-len(".meta.json")]] = meta
        for source in files:
            source.limit = (limits or {}).get(source.name)
        readable = [source for source in files if source.kind != "side"]
        by_agent = {source.agent: source for source in readable if source.agent}
        mains = [source for source in readable if source.kind == "main"]

        def parents(source: Source) -> list[Source]:
            if source.kind != "agent":
                return []
            named = by_agent.get(self.meta.get(source.agent, {}).get("parentAgentId"))
            return [named] if named and named is not source else mains

        work = [(source, parents(source)) for source in readable]
        if jobs > 1 and len(work) > 1:
            work.sort(key=lambda item: -item[0].path.stat().st_size if item[0].held is None else 0)
            with ProcessPoolExecutor(jobs) as pool:
                loaded = list(pool.map(load, *zip(*work)))
        else:
            loaded = [load(*item) for item in work]
        done = {source.name: source for source in loaded}
        for source in loaded:
            self.trust(source)
        self.sources = {source.name: done.get(source.name, source) for source in files}
        self.agents = {source.agent: source for source in self.sources.values() if source.agent}
        self.transcripts = [s for s in self.sources.values() if s.kind in ("main", "agent", "extra")]
        # The transcripts of the session itself, the one that it goes on in last.
        self.mains = sorted((s for s in self.transcripts if s.kind == "main"), key=lambda s: s.name, reverse=True)
        self.mains.sort(key=lambda s: max((row.when for row in s.rows if isinstance(row.when, str)), default=""))
        self.folders = [source.name.removesuffix(".jsonl") for source in self.mains]
        self.parents = {s.name: [done[p.name] for p in parents(s)] for s in readable}
        self.mark_inherited()
        self.launched = {(parent.name, meta["toolUseId"]): agent for agent, meta in self.meta.items()
                         if meta.get("toolUseId") and agent in self.agents
                         for parent in self.parents[self.agents[agent].name]}
        self.runs = {s.run for s in self.sources.values() if s.run}
        self.delivered = Counter(row.text for s in self.transcripts for position, row in enumerate(s.rows)
                                 if row.want == "turn" and row.first == position and (row.branch != "inherited" or row.copied))
        self.secrets = {text for s in self.sources.values() for text in s.secrets}

    def mark_inherited(self) -> None:
        """A fork starts with a copy of its parent's rows, then writes the reply that launched it once more.

        A session that moved to another project has its transcript in both, and goes on in the one written to last.
        """
        @functools.cache
        def held(names: tuple[str, ...]) -> tuple[set, set]:
            rows = [row for name in names for row in self.sources[name].rows]
            return {row.uuid for row in rows if row.uuid}, {row.message for row in rows if row.message}

        for source in self.mains:
            self.mark_copied(source)
        mains = tuple(source.name for source in self.mains)
        for source in self.sources.values():
            above = tuple(parent.name for parent in self.parents.get(source.name, []))
            if source.kind == "main":
                above = mains[mains.index(source.name) + 1:]
            uuids, messages = held(mains if source.kind == "extra" else above)
            for row in source.rows:
                if row.uuid in uuids:
                    row.branch = "inherited"
                elif row.message in messages:
                    row.branch = "forked here"
                elif source.kind == "extra":
                    row.branch = "aside"

    @staticmethod
    def mark_copied(source: Source) -> None:
        """What stands between the rows that /branch copied, or right behind them, came with them."""
        linked = [row for row in source.rows if row.uuid]
        for row in itertools.takewhile(lambda row: row.copied or not row.uuid, source.rows if linked and linked[0].copied else ()):
            row.branch, row.copied = "inherited", True
            if row.type == "pr-link":
                row.want = "notice"  # the facts list only those of this session

    @functools.lru_cache(maxsize=128)
    def _row(self, name: str, position: int):
        source = self.sources[name]
        return source.read(source.rows[position])

    def row(self, source: Source, position: int):
        return self._row(source.name, position)

    def homes(self) -> list[str]:
        """How Claude Code calls the projects of the folders in which its transcripts begin: the session stays in the first of them, also
        when it has moved."""
        begun = (next((row["cwd"] for row in (self.row(main, p) for p in range(len(main.rows))) if row.get("cwd")), "") for main in self.mains)
        return [re.sub("[^a-zA-Z0-9]", "-", folder) for folder in begun if folder]

    def trust(self, source: Source) -> None:
        """A hash cannot be made again from rows with masks in them, so there the record says what it proved."""
        for request in source.requests.values() if source.held is not None else ():
            self.trust_request(request, source)

    def trust_request(self, request: Request, source: Source, old: Source | None = None) -> None:
        proof = self.proof_of(request, source)
        request.proven = proof.get("result") == "verified"
        request.tail = [origin or self.origin_of(source, digests) or old and self.origin_of(old, digests)
                        for origin, digests in itertools.zip_longest(request.tail, proof.get("sent", []))]

    def proof_of(self, request: Request, source: Source) -> dict:
        return self.proofs.get((source.name.removesuffix("#old"), source.rows[request.n].digest), {})

    def sent_rows(self, source: Source, request: Request) -> list[list[str]]:
        """The digests of the rows of each message that a request added."""
        return [[] if origin is None else
                [self.sources[origin[1]].rows[place].digest for place in
                 (origin[2] if origin[0] == "rows" else (origin[2],))] for origin in request.tail]

    @staticmethod
    def origin_of(source: Source, digests: list[str] | None) -> tuple | None:
        """The rows of a message that was sent, by the digests of their lines."""
        places = [p for p, row in enumerate(source.rows) if row.digest in (digests or ())]
        if places and source.rows[places[0]].want == "blob":
            return ("blob", source.name, places[0])
        return ("rows", source.name, tuple(places)) if places else None

    def add_old(self, name: str, rows: list[Kept]) -> None:
        """Rows only the record still has, kept apart from the current rows of the same file."""
        source = known_by_name(name, Path(name))
        source.name, source.held, source.old = f"{name}#old", sorted(rows, key=lambda kept: kept.number), True
        if source.kind != "side":
            self.trust(load(source))
        self.mark_copied(source)
        for note in source.rows:
            note.branch = "inherited" if note.copied else "old"
        self.sources[source.name] = source
        self.transcripts += [source] if source.kind in ("main", "agent", "extra") else []
        if name in self.sources and source.kind != "side":
            self.ask_again(self.sources[name], source)

    def ask_again(self, source: Source, old: Source) -> None:
        """What was sent may be a row that has been written anew since, so that only the record has it as it was."""
        open_ones = [request for request in source.requests.values() if not request.proven]
        if not open_ones:
            return
        known: dict = {}
        for each in (old, source):
            prompts = Prompts(each, self.parents.get(source.name, [])[:], known)
            for position, (_, _, line) in enumerate(each.lines()):
                if isinstance(row := parse(line), dict):
                    prompts.feed(position, row)
            known = prompts.known
        masked = {kept.digest for kept in old.held if "[redacted:" in str(kept.row)}
        for request in open_ones:
            again = prompts.requests[request.id]
            request.proven, request.tail = again.proven, again.tail
            if not again.proven and masked & {digest for part in self.proof_of(request, source).get("sent") or [] for digest in part}:
                self.trust_request(request, source, old)
