"""A plain, slow builder of a correct output directory, used to try the oracle on invented sessions.

It follows the node format of the specification literally and is not Chronicle: no speed, no styling, no script.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import html
import json
from collections import defaultdict
from pathlib import Path

from rawsession import Session, Source
from stated import COUNTERS, Stated

EXTENSIONS = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "application/pdf": "pdf"}
SEGMENT = 2_000_000


class Builder(Stated):
    def __init__(self, transcript: Path, out: Path, redact=str, old: dict[str, dict[int, dict]] | None = None,
                 extra_files: list[Path] = ()):
        self.session, self.out, self.redact = Session([transcript], extra_files=extra_files), out, redact
        self.old = old or {}
        for name, rows in self.old.items():
            self.session.add_old(name, rows)
        (out / "files").mkdir(parents=True, exist_ok=True)
        self.nodes: list[dict] = []
        self.shape_ids: dict[str, str] = {}
        self.node_of: dict[tuple[str, int], str] = {}
        # What the nodes made so far hold, for messages that are written out again.
        self.holds: dict[str, str] = {}
        self.said: dict[str, list[tuple[str, str]]] = defaultdict(list)
        self.alike: dict[tuple, list[str]] = {}
        self.twins: dict[str, list[str]] = {}
        self.totals = dict.fromkeys(COUNTERS, 0)
        self.static: list[str] = []

    def clean(self, value):
        if isinstance(value, str):
            return self.redact(value)
        if isinstance(value, dict):
            return {key: self.clean(item) for key, item in value.items()}
        return [self.clean(item) for item in value] if isinstance(value, list) else value

    @staticmethod
    def sha(data: bytes) -> str:
        return hashlib.sha256(data).hexdigest()

    def store(self, data: bytes, extension: str) -> str:
        name = f"files/{hashlib.sha256(data).hexdigest()}.{extension}"
        (self.out / name).write_bytes(data)
        return name

    def body(self, content) -> list[dict]:
        if isinstance(content, str):
            return [{"text": self.redact(content)}] if content else []
        parts = []
        for block in content or []:
            if block["type"] == "text":
                parts.append({"text": self.redact(block["text"])})
            elif block.get("source", {}).get("type") == "base64":
                media, data = block["source"]["media_type"], base64.b64decode(block["source"]["data"])
                parts.append({"file": self.store(data, EXTENSIONS.get(media, "bin")), "media": media,
                              "bytes": len(data)})
            else:
                parts.append({"text": json.dumps(self.clean(block), ensure_ascii=False)})
        return parts

    # Nodes of one file

    def thread(self, source: Source) -> str:
        return "model-calls" if source.kind == "calls" else f"a-{source.agent}" if source.agent else "main"

    @staticmethod
    def branch(source: Source, position: int) -> str:
        return {"forked here": "inherited"}.get(source.rows[position].branch, source.rows[position].branch)

    def src(self, source: Source, positions) -> list[list]:
        name = source.name.removesuffix("#old")
        return [[name, source.rows[p].n + (source.old is None)] for p in positions] if source.rows else [[name, 1]]

    def transcript(self, source: Source) -> None:
        rows = [self.session.row(source, p) for p in range(len(source.rows))]
        first = {p: row.first for p, row in enumerate(source.rows)}
        results = {block["tool_use_id"]: (p, block) for p, row in enumerate(rows) if first[p] == p
                   for block in self.blocks(row) if block["type"] == "tool_result"}
        steps: dict[str, list[int]] = defaultdict(list)
        for p, row in enumerate(rows):
            if first[p] == p and isinstance(row, dict) and row.get("type") == "assistant":
                steps[row["message"]["id"]].append(p)
        turn = None
        for p, row in enumerate(rows):
            if first[p] != p:
                continue
            if isinstance(row, dict) and row.get("type") == "assistant":
                if steps[row["message"]["id"]][0] == p:
                    self.step(source, rows, steps[row["message"]["id"]], results, turn)
                continue
            origin = self.origin(row, source) if isinstance(row, dict) else None
            if origin:
                turn = self.turn(source, p, row, origin)
            elif text := self.notice_body(source, p, row):
                self.notice(source, p, row, text)

    @staticmethod
    def blocks(row) -> list[dict]:
        if not isinstance(row, dict) or row.get("type") not in ("user", "assistant"):
            return []
        content = row["message"]["content"]
        return content if isinstance(content, list) else []

    def origin(self, row: dict, source: Source) -> str | None:
        """The builder's own reading of who spoke, or None when the row is no turn."""
        kind = row.get("type")
        if kind == "attachment" and row["attachment"].get("type") == "queued_command":
            attachment = row["attachment"]
            speaker = attachment.get("origin", {}).get("kind")
            return {"human": "midturn", "task-notification": "notification"}.get(speaker, speaker)
        if kind == "system" and str(row.get("content")).startswith("<command-name>"):
            return "command"
        if kind != "user" or any(b["type"] == "tool_result" for b in self.blocks(row)):
            return None
        if row.get("isCompactSummary"):
            return "compaction"
        speaker = row.get("origin", {}).get("kind")
        if speaker:
            return {"human": "typed", "task-notification": "notification"}.get(speaker, speaker)
        content = row["message"]["content"]
        text = content if isinstance(content, str) else ""
        if text.startswith(("<command-name>", "<bash-input>")):
            return "command"
        if row.get("promptSource") == "sdk":
            return "sdk"
        if row.get("isMeta") or text.startswith(("<local-command", "<bash-")) or row.get("rowSource") == "harness":
            return None
        return "coordinator" if source.agent else "typed"

    def turn(self, source: Source, p: int, row: dict, origin: str) -> str:
        name = f"t-{source.rows[p].uuid[:8]}"
        if self.branch(source, p) in ("inherited", "old"):
            name = f"{name}-{self.thread(source)}-{p}"
        content = row["attachment"]["prompt"] if row["type"] == "attachment" else \
            row["content"] if row["type"] == "system" else row["message"]["content"]
        sent = [part for item in row.get("rendered") or [] for part in self.body(item["content"])]
        self.node_of[source.name, p] = name
        self.remember(source, row, name)
        self.nodes.append({"t": "turn", "id": name, "thread": self.thread(source), "origin": origin,
                           "at": row.get("timestamp"), "branch": self.branch(source, p), "src": self.src(source, [p]),
                           "body": self.body(content), **({"sent": sent} if sent else {})})
        if not source.agent and self.branch(source, p) == "live":
            self.static += [f"<div id='{name}'>", *(html.escape(part.get("text", "")) for part in
                                                    self.nodes[-1]["body"]), "</div>"]
        return name

    def remember(self, source: Source, row, name: str) -> None:
        """The texts of a row as they were sent: a system message carries a reminder without its tags."""
        if not isinstance(row, dict) or not (row.get("rendered") or row.get("type") in ("user", "system")):
            return
        own = row["message"]["content"] if row["type"] == "user" else row.get("content") or []
        for content in [item["content"] for item in row.get("rendered") or []] or [own]:
            texts = [content] if isinstance(content, str) else [b["text"] for b in content if b["type"] == "text"]
            if row.get("rendered"):
                texts = [text.split(">\n", 1)[-1].removesuffix("\n</system-reminder>") for text in texts]
            self.said[source.name] += [(text, name) for text in texts]
            same = self.alike.setdefault((source.name, *texts), [])
            same.append(name)
            self.twins[name] = same

    def notice_body(self, source: Source, p: int, row) -> list[dict]:
        if not isinstance(row, dict):
            return [{"text": self.redact(row)}] if row.strip() else []
        kind = row.get("type")
        if kind == "user":
            if any(b["type"] == "tool_result" for b in self.blocks(row)):
                return []
            return self.body(row["message"]["content"])
        if kind == "attachment":
            if row.get("rendered"):
                return [part for item in row["rendered"] for part in self.body(item["content"])]
            known = ("credential_org", "structured_output", "thinking_drop", "deferred_tools_record", "auto_mode",
                     "prompt_snapshot", "session_context", "command_permissions", "model_call")
            return [] if row["attachment"]["type"] in known else [
                {"text": json.dumps(self.clean(row["attachment"]), ensure_ascii=False)}]
        if kind == "system":
            return self.body(row.get("content"))
        if kind == "api-request" and not source.requests[row["id"]].answered:
            return []
        if kind == "invented-kind":
            return [{"text": json.dumps(self.clean({k: v for k, v in row.items() if k not in ("type", "sessionId")}),
                                        ensure_ascii=False)}]
        return []

    def notice(self, source: Source, p: int, row, body: list[dict], kind: str = "") -> None:
        name = f"n-{hashlib.sha256(f'{source.name}:{p}'.encode()).hexdigest()[:10]}"
        self.node_of[source.name, p] = name
        self.remember(source, row, name)
        label = kind or (str(row.get("type")) if isinstance(row, dict) else "unreadable row")
        held = row.get("attachment", {}) if isinstance(row, dict) else {}
        longer = [line for line in held.get("contentWithoutServedSkills", "").splitlines()
                  if line not in held["content"].splitlines()]
        self.nodes.append({"t": "notice", "id": name, "thread": self.thread(source), "kind": label,
                           "at": row.get("timestamp") if isinstance(row, dict) else None,
                           "branch": self.branch(source, p) if source.rows else "live",
                           "src": self.src(source, [p]), "body": body,
                           **({"unsent": [{"text": self.redact("\n".join(longer))}]} if longer else {})})

    def queue(self, source: Source) -> None:
        """Entries whose text never became a turn."""
        waiting = defaultdict(list)
        for p, row in enumerate(source.rows):
            if row.want == "queue":
                waiting[row.type, row.text].append(p)
        done = set()
        for (kind, text), places in sorted(waiting.items()):
            if text not in done and self.session.delivered[text] < len(places):
                done.add(text)
                for p in places[self.session.delivered[text]:]:
                    row = self.session.row(source, p)
                    self.notice(source, p, row, self.body(row["content"]), "queued, delivery unknown")

    def step(self, source: Source, rows: list, places: list[int], results: dict, turn: str | None) -> None:
        row, last = rows[places[0]], rows[places[-1]]
        message = last["message"]
        branch = self.branch(source, places[0])
        name = f"s-{message['id'][-8:]}"
        own = "" if branch in ("live", "rewound") else f"-{self.thread(source)}-{branch}"
        blocks = []
        for p in places:
            wire = rows[p].get("wireToolInputs") or {}
            for block in rows[p]["message"]["content"]:
                if block["type"] == "thinking":
                    blocks.append({"t": "note" if block["thinking"] else "reasoning",
                                   "text": self.redact(block["thinking"])})
                elif block["type"] == "tool_use":
                    blocks.append(self.call(source, block, wire.get(block["id"]), results.get(block["id"]), rows, own))
                elif block["text"]:
                    blocks.append({"t": "text", "text": self.redact(block["text"])})
        for p in places:
            self.node_of[source.name, p] = name + own
        shown = [block for p in places for block in rows[p]["message"]["content"]]
        typed = {key: given for p in places for key, given in (rows[p].get("wireToolInputs") or {}).items()}
        for given in (shown, [{**b, "input": typed[b["id"]]} if b.get("id") in typed else b for b in shown]):
            self.holds[json.dumps(given)] = name + own
        usage = {key: message["usage"].get(key, 0) for key in COUNTERS}
        asked = [source.requests[wanted].n] if (wanted := row.get("requestRef")) in source.requests else []
        if branch == "live":
            self.totals = {key: self.totals[key] + usage[key] for key in COUNTERS}
        self.nodes.append({
            "t": "step", "id": name + own, "turn": turn, "thread": self.thread(source), "at": row.get("timestamp"),
            "model": message["model"], "effort": row.get("effort"), "stop": message.get("stop_reason"),
            "usage": usage, "branch": branch, "src": self.src(source, [*asked, *places]),
            "request": self.request(source, row.get("requestRef")), "blocks": blocks})
        if not source.agent and branch == "live" and message.get("stop_reason") == "end_turn":
            self.static += [f"<p>{html.escape(b['text'])}</p>" for b in blocks if b["t"] == "text"]

    def request(self, source: Source, wanted: str | None) -> dict:
        request = source.requests.get(wanted)
        if request is None:
            return {"status": "not recorded"}
        row = self.session.row(source, source.rows[request.n].first)
        added = []
        for origin in request.tail:
            if origin and origin[0] == "rows":
                names = [self.node_of.get((source.name, source.rows[n].first)) for n in origin[1]]
                added += [{"ref": name} for name in dict.fromkeys(names) if name]
            elif origin:
                added += self.sent(source, self.session.row(self.session.sources[origin[1]], origin[2])["message"])
        self.name_latest(added)
        return {"status": "verified" if request.proven else "unresolved", "shape": self.shape(source, request.shape),
                "params": self.clean(row["params"]), "added": added, "removed": request.removed,
                "reset": request.reset, **({} if request.proven else {"why": "the digest differs"})}

    def name_latest(self, added: list[dict]) -> None:
        """Of rows with the same words the last ones are what a request sent."""
        places: dict[tuple, list[int]] = defaultdict(list)
        for at, item in enumerate(added):
            if same := self.twins.get(item.get("ref")):
                places[tuple(same)].append(at)
        for same, found in places.items():
            for at, name in zip(found, same[-len(found):]):
                added[at] = {"ref": name}

    def sent(self, source: Source, message: dict) -> list[dict]:
        """A message that was written out: the nodes that hold it, and as itself what no node holds."""
        content = message["content"]
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content
        if (name := self.holds.get(json.dumps(blocks))) and message["role"] == "assistant":
            return [{"ref": name}]
        parts = []
        for block in blocks:
            if block["type"] == "text":
                parts += self.sent_text(source, block["text"])
            elif name := self.holds.get(json.dumps(block)):
                parts.append({"ref": name})
            elif block["type"] == "tool_result":
                parts += [{**part, "answers": f"c-{block['tool_use_id'][-8:]}", "error": bool(block.get("is_error"))}
                          for part in self.body(block["content"])]
            elif block.get("thinking") != "":
                parts += self.body([block])
        # A call holds its result and the text beside it, a turn all its texts, so each is named once.
        parts = [part for place, part in enumerate(parts) if part not in parts[:place]
                 or not part.get("ref", "").startswith(("c-", "t-"))]
        beside = {key: value for key, value in message.items() if key not in ("role", "content")}
        return parts + ([{"text": json.dumps(beside)}] if beside else [])

    def sent_text(self, source: Source, text: str) -> list[dict]:
        names, rest = [], text
        while rest and (found := next((pair for pair in reversed(self.said[source.name])
                                       if rest.startswith(pair[0])), None)):
            names.append(found[1])
            rest = rest[len(found[0]):].lstrip()
        return [{"text": self.redact(text)}] if rest else [{"ref": name} for name in names]

    def shape(self, source: Source, wanted: str) -> str:
        if wanted not in self.shape_ids:
            shape = self.session.row(source, source.shapes[wanted])["shape"]
            self.shape_ids[wanted] = f"p-{wanted[:10]}"
            self.nodes.append({"t": "shape", "id": self.shape_ids[wanted], "system": self.clean(shape["system"]),
                               "tools": self.clean(shape["tools"])})
        return self.shape_ids[wanted]

    def call(self, source: Source, block: dict, wire, result, rows: list, own: str) -> dict:
        name = f"c-{block['id'][-8:]}{own}"
        shown = {"t": "call", "id": name, "tool_use_id": block["id"], "tool": block.get("name"),
                 "input": self.clean(block["input"]), "wire": None, "ms": None, "permission": None, "agent": None,
                 "workflow": None, "result": None}
        if wire is not None and wire != block["input"]:
            shown["wire"] = self.clean(wire)
        child = self.session.launched.get((source.name, block["id"]))
        if child:
            shown["agent"] = f"a-{child}"
        if result is None:
            return shown
        p, answer = result
        row = rows[p]
        self.node_of[source.name, p] = self.holds[json.dumps(answer)] = name
        self.said[source.name] += [(b["text"], name) for b in self.blocks(row) if b["type"] == "text"]
        details = row.get("toolUseResult") if isinstance(row.get("toolUseResult"), dict) else {}
        if details.get("runId"):
            shown["workflow"] = f"w-{details['runId']}"
        shown["ms"] = details.get("durationMs", details.get("totalDurationMs"))
        shown["permission"] = {**(row.get("permissionDecision") or {}),
                               **({"denial": row["toolDenialKind"]} if "toolDenialKind" in row else {})} or None
        body = self.body(answer.get("content"))
        body += [{"text": self.redact(b["text"])} for b in self.blocks(row) if b["type"] == "text"]
        shown["result"] = {"src": self.src(source, [p])[0], "error": bool(answer.get("is_error")),
                           "body": body,
                           "saved": self.saved(json.dumps(answer.get("content")), details.get("backgroundTaskId")),
                           **self.beside(block, details)}
        return shown

    def beside(self, block: dict, details: dict) -> dict:
        """What the call itself does not say: lines it changed, and what Claude Code noted about its end."""
        def change(path: str, state: str, hunks: list[dict]) -> dict:
            lines = [line for hunk in hunks for line in (
                "@@ -{oldStart},{oldLines} +{newStart},{newLines} @@".format(**hunk), *hunk["lines"])]
            return {"path": path, "state": state, "text": self.redact("\n".join(lines))}

        given, patch, seen = block["input"], details.get("structuredPatch"), details.get("bashEditDiff") or {}
        changes = [change(item["filePath"], "changed", item["hunks"]) for item in seen.get("files", [])]
        changes += [change(path, "deleted", []) for path in seen.get("deletedFiles", [])]
        if patch and any(line[1:] not in (given["old_string"], given["new_string"])
                         for hunk in patch for line in hunk["lines"] if line[0] != " "):
            changes.append(change(details["filePath"], "changed", patch))
        if details.get("content", given.get("content")) != given.get("content") and block["name"] == "Write":
            changes.append({"path": details["filePath"], "state": "created", "text": "\n".join(
                f"+{line}" for line in self.redact(details["content"]).splitlines())})
        notes = {key: details[key] for key in ("returnCodeInterpretation",) if key in details}
        notes |= {"bashEditDiff": "unavailable"} if seen.get("unavailable") else {}
        return {**({"changes": changes} if changes else {}), **({"notes": notes} if notes else {})}

    def saved(self, text: str, background: str | None) -> dict | None:
        spilled = text.startswith(('"<persisted-output>', '"Error: result (')) or "Binary content" in text
        spilled |= text.startswith('"Monitor started')
        if "Command " in text and "/tasks/" in text:
            background = text.split("/tasks/")[1].split(".output")[0]
            spilled = "Output is being written to" in text and text.startswith('"Command') and "." in text
        for source in self.session.sources.values():
            if spilled and "/tool-results/" in source.name and source.path.name in text \
                    or source.name.endswith(f"/tasks/{background}.output"):
                data = source.path.read_bytes()
                if source.path.suffix in (".txt", ".md", ".json", ".output"):
                    data = self.redact(data.decode()).encode()
                name = self.store(data, source.path.suffix[1:])
                return {"file": name, "bytes": len(data), "complete": True}
        return {"file": None, "bytes": None, "complete": False} if spilled else None

    def unanswered(self, source: Source) -> None:
        for request in source.requests.values():
            if not request.answered and source.rows[request.n].first == request.n:
                self.nodes.append({
                    "t": "step", "id": f"s-{request.id[-8:]}-unanswered", "turn": None, "thread": self.thread(source),
                    "at": source.rows[request.n].when, "model": None, "effort": None, "stop": None, "usage": None,
                    "branch": source.rows[request.n].branch, "src": self.src(source, [request.n]),
                    "request": self.request(source, request.id), "blocks": []})

    # Files

    def build(self) -> None:
        for source in sorted(self.session.transcripts, key=lambda s: (s.agent or "", s.name)):
            self.transcript(source)
            self.queue(source)
            self.unanswered(source)
        for source in self.session.sources.values():
            if source.kind == "calls":
                for p in range(len(source.rows)):
                    row = self.session.row(source, p)
                    self.notice(source, p, row, self.body(row["message"]["content"]) if row["type"] == "user" else
                                [{"text": json.dumps(self.clean(row["attachment"]))}])
            elif "/workflows/scripts/" in source.name:
                self.notice(source, 0, None, self.body(source.path.read_text()), "workflow script")
                self.nodes[-1]["thread"] = "files"
        self.write_record()
        self.write_page()

    def write_record(self) -> None:
        with gzip.open(self.out / "record.jsonl.gz", "wt", encoding="utf-8") as handle:
            def put(item: dict) -> None:
                handle.write(json.dumps(item, ensure_ascii=False).encode("utf-8", "replace").decode() + "\n")

            def held(value):
                if isinstance(value, str) and len(value) > 200:
                    key = hashlib.sha256(value.encode("utf-8", "replace")).hexdigest()
                    put({"k": "value", "id": key, "text": value})
                    return {"$v": key}
                if isinstance(value, dict):
                    return {k: held(v) for k, v in value.items()}
                return [held(v) for v in value] if isinstance(value, list) else value

            put({"k": "header", "schema": 1, "session": "s", "project": "p", "capture": 1, "open": False,
                 "at": "2030-01-03T08:00:30Z", "redaction": 1})
            present = [source for source in self.session.sources.values() if source.old is None]
            names = [source.name for source in present] + [n for n in self.old if n not in self.session.sources]
            self.states = {"present": len(present), **({"gone": gone} if (gone := len(names) - len(present)) else {})}
            for number, name in enumerate(names):
                source = self.session.sources.get(name)
                data = source.path.read_bytes()[: source.size] if source else b""
                put({"k": "source", "i": number, "path": name, "kind": source.kind if source else "main",
                     "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), "rows": 0, "bad_rows": [],
                     "state": "present" if source else "gone"})
                for row in source.rows if source else []:
                    put({"k": "event", "s": number, "n": row.n + 1, "h": row.digest, "row": {}})
                for n, row in self.old.get(name, {}).items():
                    put({"k": "event", "s": number, "n": n, "h": "0" * 32, "row": held(row), "old": True})
            put({"k": "end", "events": 0, "values": 0, "redactions": {"key": 3}})

    def write_page(self) -> None:
        threads: dict[str, list[dict]] = defaultdict(list)
        for node in self.nodes:
            threads[node.get("thread", "")].append(node)
        with open(self.out / "detail.html", "w", encoding="utf-8", errors="replace") as page:
            digest = hashlib.sha256((self.out / "record.jsonl.gz").read_bytes()).hexdigest()
            index = self.index()
            page.write(f"<!doctype html><meta name=record content={digest}>{self.head_part()}")
            page.write(index_block(index))
            page.write("\n".join(self.static).encode("utf-8", "replace").decode() + self.agent_list(index["about"]))
            number = 0
            for nodes in threads.values():
                lines, size = [], 0
                for position, node in enumerate(nodes):
                    lines.append(json.dumps(node, ensure_ascii=False).encode("utf-8", "replace"))
                    size += len(lines[-1])
                    if size > SEGMENT or position == len(nodes) - 1:
                        block = base64.b64encode(gzip.compress(b"\n".join(lines), 1)).decode()
                        page.write(f'<script type="application/x-chronicle" data-seg="{number}">{block}</script>\n')
                        lines, size, number = [], 0, number + 1

    def agent_list(self, about: dict[str, dict]) -> str:
        runs = defaultdict(list)
        for agent, source in self.session.agents.items():
            state = html.escape(about[f"a-{agent}"]["runs"][-1]["outcome"])
            runs[source.run].append(f"<li id='a-{agent}'>{state}</li>")
        return "".join(f"<ul id='w-{run}'>completed{''.join(items)}</ul>" if run else "".join(items)
                       for run, items in runs.items())


def index_block(index: dict) -> str:
    packed = base64.b64encode(gzip.compress(json.dumps(index).encode(), 1)).decode()
    return f'<script type="application/gzip" id="index">{packed}</script>\n'


def build(transcript: Path, out: Path, redact=str, old: dict | None = None, extra_files: list[Path] = ()) -> Builder:
    builder = Builder(transcript, out, redact, old, extra_files)
    builder.build()
    return builder
