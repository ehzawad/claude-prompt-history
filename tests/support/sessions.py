"""Write invented Claude Code sessions to disk, in the shapes real ones have.

    home = Home(tmp_path)
    session = home.session()
    call = session.main.reply("Looking.", call("Bash", command="ls"))[0]
    session.main.result(call, "a.txt")

Every id and time follows from the session's seed, so a session is the same in
each run. Request rows carry correct hashes and digests unless `requests=False`.
`everything(home)` builds one session that holds each shape once.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import json
import struct
import uuid
import zlib
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

START = datetime(2031, 3, 14, 9, 0, tzinfo=UTC)
MODEL = "claude-test-1"
SYSTEM = ["You are a careful assistant.", "Work in the garden project. " * 20]
TOOLS = [
    {"name": "Bash", "description": "Run a shell command. " * 15,
     "input_schema": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}},
    {"name": "Read", "description": "Read a file.",
     "input_schema": {"type": "object", "properties": {"file_path": {"type": "string"}}}},
]


def canonical(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()


def sha(value: object) -> str:
    return hashlib.sha256(value if isinstance(value, bytes) else canonical(value)).hexdigest()


def png(shade: int = 0) -> bytes:
    """A real one-pixel PNG; another shade is another file."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes([0, shade]))) + chunk(b"tEXt", b"Comment\0" + b"x" * 200)
            + chunk(b"IEND", b""))


PDF = b"%PDF-1.4\n" + b"% invented document\n" * 12 + b"%%EOF\n"


def image(data: bytes | None = None, media: str = "image/png") -> dict:
    data = png() if data is None else data
    return {"type": "image", "source": {"type": "base64", "media_type": media, "data": base64.b64encode(data).decode()}}


def text(content: str) -> dict:
    return {"type": "text", "text": content}


@dataclass
class Call:
    """A tool call before and after it is written."""
    name: str
    input: dict
    wire: dict | None = None  # the input as the model wrote it, when it differs
    id: str = ""
    row_uuid: str = ""

    def block(self) -> dict:
        block = {"type": "tool_use", "id": self.id, "name": self.name, "input": self.input,
                 "caller": {"type": "direct"}}
        return {key: value for key, value in block.items() if key != "name" or value}


def call(name: str, wire: dict | None = None, **tool_input) -> Call:
    return Call(name, tool_input, wire)


@dataclass
class _Request:
    id: str
    hashes: list[str]
    head: tuple


class Transcript:
    """One JSON-lines file, with the prompt that the next request will send."""

    def __init__(self, session: "Session", path: Path, agent_id: str | None = None):
        self.session, self.path, self.agent_id = session, path, agent_id
        self.rows: list[dict | bytes] = []
        self.parent: str | None = None
        self.prompt_id = session.uuid()
        self.context: list[dict] = []  # the messages of the next request
        self.last: _Request | None = None
        self._logged: set[str] = set()
        self._shapes: set[str] = set()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()

    # --- Rows ---

    def raw(self, line: bytes, newline: bool = True) -> None:
        self.rows.append(line)
        with open(self.path, "ab") as out:
            out.write(line + (b"\n" if newline else b""))

    def row(self, row: dict) -> dict:
        self.raw(json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode())
        self.rows[-1] = row
        return row

    def linked(self, kind: str, *, parent: str | None = "", at: datetime | None = None, **fields) -> dict:
        """A row in the parentUuid chain."""
        row = {
            "parentUuid": self.parent if parent == "" else parent, "isSidechain": self.agent_id is not None,
            **({"agentId": self.agent_id} if self.agent_id else {}), "type": kind, **fields,
            "uuid": self.session.uuid(), "timestamp": self.session.now(at), "userType": "external",
            "entrypoint": "cli", "cwd": "/work/garden", "sessionId": self.session.id,
            "version": self.session.version, "gitBranch": "main",
        }
        self.parent = row["uuid"]
        return self.row(row)

    def note(self, kind: str, **fields) -> dict:
        """A bookkeeping row outside the chain."""
        return self.row({"type": kind, **fields, "sessionId": self.session.id})

    # --- What the user and the harness say ---

    def prompt(self, content: str | list, *, origin: str = "human", source: str = "typed", sent: bool = True,
               **fields) -> dict:
        self.prompt_id = self.session.uuid()
        row = self.linked("user", promptId=self.prompt_id, message={"role": "user", "content": content},
                          permissionMode="default", origin={"kind": origin}, promptSource=source, **fields)
        if sent:
            self.context.append(copy.deepcopy(row["message"]))
        return row

    def command(self, name: str, args: str = "", output: str = "") -> dict:
        body = (f"<command-name>{name}</command-name>\n<command-message>{name[1:]}</command-message>\n"
                f"<command-args>{args}</command-args>")
        row = self.prompt(body)
        if output:
            self.linked("system", subtype="local_command", level="info", isMeta=False,
                        content=f"<local-command-stdout>{output}</local-command-stdout>")
        return row

    def reminder(self, content: str, kind: str = "edited_text_file", **attachment) -> dict:
        """Text the harness adds for the model: an attachment row, sent as a system message."""
        row = self.linked("attachment", attachment={"type": kind, **attachment},
                          rendered=[{"content": f"<system-reminder>\n{content}\n</system-reminder>"}],
                          renderedRole="system")
        self.context.append({"role": "system", "content": [text(content)]})
        return row

    def midturn(self, content: str) -> dict:
        """A prompt typed while the agent works: queued, then absorbed as an attachment."""
        source, delivery = self.session.uuid(), self.session.uuid()
        self.note("queue-operation", operation="enqueue", timestamp=self.session.now(), content=content)
        self.note("queue-operation", operation="remove", timestamp=self.session.now(), content=content,
                  reason="absorbed_mid_turn", commandUuid=source, deliveryId=delivery)
        return self.reminder(f"The user sent a message while you were working:\n{content}", "queued_command",
                             prompt=content, source_uuid=source, delivery_id=delivery, commandMode="prompt",
                             origin={"kind": "human"}, humanTurn=True)

    def queued(self, content: str) -> None:
        """An entry that only the queue knows: whether the model saw it is not recorded."""
        self.note("queue-operation", operation="enqueue", timestamp=self.session.now(), content=content)

    def notification(self, task_id: str, status: str = "completed", result: str | None = None,
                     tool_use_id: str | None = None, midturn: bool = False) -> dict:
        parts = [f"<task-id>{task_id}</task-id>", f"<status>{status}</status>",
                 f"<summary>Task {task_id} {status}</summary>"]
        if tool_use_id:
            parts.insert(1, f"<tool-use-id>{tool_use_id}</tool-use-id>")
        if result is not None:
            parts.append(f"<result>{result}</result>")
        body = "<task-notification>\n" + "\n".join(parts) + "\n</task-notification>"
        if midturn:
            return self.reminder(body, "queued_command", prompt=body, commandMode="task-notification",
                                 origin={"kind": "task-notification"})
        return self.prompt(body, origin="task-notification", source="system")

    # --- What the model says ---

    def reply(self, *blocks: str | dict | Call, usage: dict | None = None, stop: str | None = None,
              answered: bool = True, effort: str = "medium") -> list[Call]:
        """Send the current prompt and write the answer: strings are text, calls get ids."""
        request = self._request(effort) if self.session.requests else None
        if not answered:
            return []
        message_id = "msg_" + self.session.name(20)
        calls = [block for block in blocks if isinstance(block, Call)]
        stop = stop or ("tool_use" if calls else "end_turn")
        usage = usage or {"input_tokens": 12, "output_tokens": 34, "cache_read_input_tokens": 560,
                          "cache_creation_input_tokens": 78}
        sent = []
        for index, block in enumerate(blocks):
            extra = {}
            if isinstance(block, Call):
                block.id = block.id or "toolu_" + self.session.name(20)
                content = block.block()
                extra["wireToolInputs"] = {block.id: block.input if block.wire is None else block.wire}
                sent.append({**content, "input": extra["wireToolInputs"][block.id]})
            else:
                content = text(block) if isinstance(block, str) else block
                sent.append(content)
            row = self.linked(
                "assistant", message={
                    "model": MODEL, "id": message_id, "type": "message", "role": "assistant", "content": [content],
                    "stop_reason": stop, "stop_sequence": None, "usage": usage},
                **extra, apiBlockIndex=index, requestId="req_" + message_id[4:], effort=effort,
                **({"requestRef": request} if request else {}))
            if isinstance(block, Call):
                block.row_uuid = row["uuid"]
        self.context.append(copy.deepcopy({"role": "assistant", "content": sent}))
        return calls

    def thinking(self, note: str = "") -> dict:
        return {"type": "thinking", "thinking": note, "signature": "Sig" + self.session.name(300)}

    def result(self, made: Call, content: str | list, *, error: bool = False, structured: object = None,
               decision: dict | None = None, **fields) -> dict:
        block = {"tool_use_id": made.id, "type": "tool_result", "content": content, "is_error": error}
        if structured is None and not (self.agent_id and self.session.is_workflow(self.path)):
            structured = {"stdout": content if isinstance(content, str) else "", "stderr": "", "interrupted": False}
        row = self.linked(
            "user", parent=made.row_uuid, promptId=self.prompt_id, message={"role": "user", "content": [block]},
            **({"toolUseResult": structured} if structured is not None else {}),
            sourceToolAssistantUUID=made.row_uuid,
            permissionDecision=decision or {"decision": "accept", "source": "config", "reasonType": "mode"}, **fields)
        # Results of parallel calls travel as one message.
        last = self.context[-1] if self.context else {}
        if last.get("role") == "user" and isinstance(last["content"], list) \
                and last["content"][0].get("type") == "tool_result":
            last["content"].append(copy.deepcopy(block))
        else:
            self.context.append({"role": "user", "content": [copy.deepcopy(block)]})
        return row

    def started(self, made: Call) -> dict:
        """The row that says when a call began to run."""
        return self.note("call-started", toolUseId=made.id, timestamp=self.session.now())

    def structured(self, made: Call) -> dict:
        """The answer of an agent with a schema, written a second time as an attachment."""
        return self.linked("attachment", attachment={"type": "structured_output", "toolUseID": made.id,
                                                     "data": made.input})

    def persisted(self, made: Call, output: str, file_name: str = "", keep: bool = True) -> dict:
        """A result too large to show: a preview, and the whole output in tool-results/."""
        path = self.session.dir / "tool-results" / (file_name or self.session.name(9) + ".txt")
        if keep:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(output)
        shown = (f"<persisted-output>\nOutput too large ({len(output)} bytes). Full output saved to: {path}\n\n"
                 f"Preview (first 2KB):\n{output[:2000]}\n...\n</persisted-output>")
        return self.result(made, shown, structured={
            "stdout": output[:30000], "stderr": "", "interrupted": False, "persistedOutputPath": str(path),
            "persistedOutputSize": len(output)})

    # --- History ---

    def compact(self, summary: str, preserve: int = 0) -> None:
        """Compaction: a new root, a summary, and the last `preserve` rows written again with their old uuids."""
        kept = [row for row in self.rows if isinstance(row, dict) and row.get("type") in ("user", "assistant")]
        kept = kept[-preserve:] if preserve else []
        self.linked("system", parent=None, subtype="compact_boundary", content="Conversation compacted",
                    logicalParentUuid=self.parent, level="info", isMeta=False,
                    compactMetadata={"trigger": "auto", "preTokens": 90000,
                                     "preCompactOrganizations": [self.session.uuid()],
                                     "preservedMessages": {"uuids": [row["uuid"] for row in kept]}})
        self.context, self.last = [], None
        row = self.prompt(summary, origin="human", source="system", isCompactSummary=True,
                          isVisibleInTranscriptOnly=True)
        for old in kept:
            self.row({**old, "parentUuid": self.parent})
            self.parent = old["uuid"]
        groups: dict[str, dict] = {}
        for old in kept:
            message = old["message"]
            key = message.get("id") or old["uuid"]
            if key not in groups:
                groups[key] = {"role": message["role"], "content": []}
                self.context.append(groups[key])
            blocks = message["content"]
            groups[key]["content"] += copy.deepcopy([text(blocks)] if isinstance(blocks, str) else blocks)
        assert row["isCompactSummary"]

    def rewind(self, to: dict) -> None:
        """Go back to an earlier prompt row; the rows after it stay in the file on a dead branch."""
        self.parent = to["parentUuid"]
        index = next(i for i, message in enumerate(self.context) if message == to["message"])
        del self.context[index:]

    # --- Requests ---

    def _request(self, effort: str) -> str:
        shape = {"system": [text(part) for part in SYSTEM], "tools": TOOLS}
        shape_hash = sha(shape)
        params = {"model": MODEL, "betas": ["invented-2031-01-01"], "max_tokens": 32000,
                  "thinking": {"type": "adaptive"}, "output_config": {"effort": effort}}
        stamp = {"version": self.session.version, **({"agentId": self.agent_id} if self.agent_id else {})}
        if shape_hash not in self._shapes:
            self._shapes.add(shape_hash)
            self.note("api-request-shape", shapeHash=shape_hash, timestamp=self.session.now(), shape=shape, **stamp)
        hashes = [sha(message) for message in self.context]
        for digest, message in zip(hashes, self.context):
            # Messages that no transcript row holds are logged on their own.
            if digest not in self._logged and (message["role"] == "system" or not self._has(message)):
                self.note("api-request-blob", hash=digest, message=message)
            self._logged.add(digest)
        keep = 0
        if self.last:
            while keep < min(len(hashes), len(self.last.hashes)) and hashes[keep] == self.last.hashes[keep]:
                keep += 1
        marks = [{"path": ["system", len(SYSTEM) - 1], "value": {"type": "ephemeral", "ttl": "1h"}}]
        messages = copy.deepcopy(self.context)
        if messages:
            if isinstance(messages[-1]["content"], str):
                messages[-1]["content"] = [text(messages[-1]["content"])]
            block = len(messages[-1]["content"]) - 1
            marks.append({"path": ["messages", len(messages) - 1, "content", block], "value": {"type": "ephemeral"}})
            messages[-1]["content"][block]["cache_control"] = {"type": "ephemeral"}
        body = {**params, **copy.deepcopy(shape), "messages": messages}
        body["system"][-1]["cache_control"] = {"type": "ephemeral", "ttl": "1h"}
        request = _Request(self.session.uuid(), hashes, ())
        self.note("api-request", id=request.id, timestamp=self.session.now(), querySource="repl_main_thread",
                  shapeHash=shape_hash, params=params, **({"base": self.last.id} if self.last else {}), keep=keep,
                  tail=hashes[keep:], cacheControl=marks, requestDigest=sha(body), account=sha(b"account"), **stamp)
        self.last = request
        return request.id

    def _has(self, message: dict) -> bool:
        """Whether rows of this file add up to the message."""
        wanted = canonical([text(message["content"])] if isinstance(message["content"], str) else message["content"])
        groups: list[tuple[str | None, list]] = []
        for row in self.rows:
            if not isinstance(row, dict) or row.get("type") not in ("user", "assistant"):
                continue
            inner = row["message"]
            blocks = copy.deepcopy([text(inner["content"])] if isinstance(inner["content"], str) else inner["content"])
            for block in blocks:
                if block.get("id") in (row.get("wireToolInputs") or {}):
                    block["input"] = row["wireToolInputs"][block["id"]]
            if canonical(blocks) == wanted:
                return True
            key = inner.get("id")
            if groups and groups[-1][0] == key:
                groups[-1][1].extend(blocks)
            else:
                groups.append((key, blocks))
        return any(canonical(blocks) == wanted for _, blocks in groups)


@dataclass
class Workflow:
    run_id: str
    task_id: str
    agents: list[Transcript] = field(default_factory=list)


class Session:
    def __init__(self, home: "Home", project: str = "-work-garden", seed: int = 1, requests: bool = True,
                 version: str = "2.1.357"):
        self.home, self.project, self.seed, self.requests, self.version = home, project, seed, requests, version
        self._count = 0
        self.clock = START + timedelta(days=seed)
        self.id = self.uuid()
        self.dir = home.projects / project / self.id
        self.main = Transcript(self, self.dir.with_suffix(".jsonl"))

    # --- Ids and time ---

    def _digest(self) -> bytes:
        self._count += 1
        return hashlib.sha256(f"{self.seed}:{self._count}".encode()).digest()

    def uuid(self) -> str:
        return str(uuid.UUID(bytes=self._digest()[:16], version=4))

    def name(self, length: int) -> str:
        """Letters and digits that look like an id."""
        letters = ""
        while len(letters) < length:
            letters += base64.b64encode(self._digest()).decode().translate({ord(c): None for c in "+/="})
        return letters[:length]

    def now(self, at: datetime | None = None) -> str:
        self.clock += timedelta(seconds=2)
        return (at or self.clock).strftime("%Y-%m-%dT%H:%M:%S.000Z")

    # --- Files beside the transcript ---

    def write(self, name: str, content: bytes | str | dict) -> Path:
        path = self.dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, dict):
            content = json.dumps(content)
        path.write_bytes(content.encode() if isinstance(content, str) else content)
        return path

    def task_output(self, name: str, content: str) -> Path:
        """Output of a background command, which Claude Code keeps outside its own directory."""
        path = self.home.tasks / self.project / self.id / "tasks" / f"{name}.output"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        return path

    def bookkeeping(self) -> None:
        note = self.main.note
        note("mode", mode="default")
        note("permission-mode", permissionMode="default")
        note("session-owner", accountUuid=self.uuid(), organizationUuid=self.uuid(), via="login")
        note("bridge-session", bridgeSessionId="session_" + self.name(20), lastSequenceNum=0,
             ownerAccountUuid=self.uuid(), ownerOrganizationUuid=self.uuid())
        note("api-request-route", provider="anthropic", credential="login-label")
        self.main.linked("attachment", attachment={"type": "credential_org", "organizationUuid": self.uuid()})
        note("file-history-snapshot", messageId=self.uuid(), snapshot={"trackedFileBackups": {}}, isSnapshotUpdate=False)
        note("ai-title", aiTitle="Plant the garden")
        note("last-prompt", lastPrompt="Plant", leafUuid=self.main.parent)
        note("cost-state", totalCostUSD=0.25, totalDuration=60000,
             modelUsage={MODEL: {"inputTokens": 12, "outputTokens": 34, "costUSD": 0.25}})

    def title(self, title: str) -> None:
        self.main.note("custom-title", customTitle=title)
        self.write("custom-title.json", {"customTitle": title, "by": "user", "at": self.now()})

    # --- Agents ---

    def agent(self, made: Call, parent: Transcript | None = None, background: bool = True, fork: bool = False,
              finished: bool = True) -> Transcript:
        """The transcript of an agent started by `made`; the launch result goes into the parent."""
        parent = parent or self.main
        agent_id = "a" + self._digest().hex()[:16]
        prompt = made.input.get("prompt", "Look around.")
        child = Transcript(self, self.dir / "subagents" / f"agent-{agent_id}.jsonl", agent_id)
        if fork:
            self._copy_history(parent, child)
        child.prompt(prompt, origin="coordinator", source="system")
        meta = {"agentType": made.input.get("subagent_type", "general-purpose"),
                "description": made.input.get("description", "Look around"), "toolUseId": made.id,
                "spawnDepth": 2 if parent.agent_id else 1}
        if parent.agent_id:
            meta["parentAgentId"] = parent.agent_id
        if fork:
            meta["isFork"] = True
        if finished:
            meta["finished"] = True
        child.path.with_name(f"agent-{agent_id}.meta.json").write_text(json.dumps(meta))
        if background:
            parent.result(made, [text(f"Async agent launched successfully.\nagentId: {agent_id}")], structured={
                "status": "async_launched", "agentId": agent_id, "isAsync": True, "prompt": prompt,
                "description": meta["description"]})
        return child

    @staticmethod
    def _copy_history(parent: Transcript, child: Transcript) -> None:
        start = max((i for i, row in enumerate(parent.rows)
                     if isinstance(row, dict) and row.get("subtype") == "compact_boundary"), default=0)
        for row in parent.rows[start:]:
            if isinstance(row, dict) and "uuid" in row:
                child.row({**row, "agentId": child.agent_id, "isSidechain": True})
        child.parent, child.context = parent.parent, copy.deepcopy(parent.context)

    def hand_back(self, made: Call, child: Transcript, report: str, parent: Transcript | None = None, background: bool = False) -> None:
        """The report of an agent that has the tool SubagentHandback: a message brings it, result and notification only say so."""
        parent = parent or self.main
        handed, = child.reply(call("SubagentHandback", message=report))
        child.result(handed, "Report delivered")
        note = (f'This agent\'s report was delivered to you as a message from "{child.agent_id}" (its SubagentHandback call). '
                "Read it there; it is not repeated here.")
        if not background:
            parent.result(made, [text(note)], structured={
                "status": "completed", "agentId": child.agent_id, "handback": "send", "content": [text(note)],
                "handbackReport": {"text": report, "toolUseId": handed.id}})
        body = "[Subagent hand-back]\n" + "\n".join(f"  {line}" for line in report.split("\n"))
        parent.reminder(f'<agent-message from="{child.agent_id}">\n{body}\n</agent-message>', "queued_command",
                        prompt=f'<agent-message from="{child.agent_id}">\n{body}\n</agent-message>', commandMode="prompt", origin={
                            "kind": "peer", "from": child.agent_id, "senderTaskId": child.agent_id, "handback": True, "body": body})
        if background:
            parent.notification(child.agent_id, result=note, tool_use_id=made.id, midturn=True)

    def finish_agent(self, made: Call, child: Transcript, result: str) -> None:
        """The result of an agent that ran in the foreground."""
        self.main.result(made, [text(result)], structured={
            "status": "completed", "agentId": child.agent_id, "content": [text(result)], "totalDurationMs": 4000,
            "totalTokens": 90, "totalToolUseCount": 1})

    def resume(self, child: Transcript, message: str) -> Call:
        """A second run of the same agent, started with SendMessage."""
        made = self.main.reply(call("SendMessage", to=child.agent_id, message=message))[0]
        child.prompt(message, origin="coordinator", source="system", isMeta=True)
        self.main.result(made, "Agent resumed.", structured={
            "success": True, "resumedAgentId": child.agent_id, "revivedAgentId": child.agent_id})
        return made

    # --- Workflows ---

    def is_workflow(self, path: Path) -> bool:
        return "workflows" in path.parts

    def workflow(self, name: str, labels: list[str], status: str | None = "completed") -> Workflow:
        """A run with one agent per label. `status` None is a run that crashed: no run file, agents unfinished."""
        code = f"export const meta = {{name: '{name}'}}\nreturn await agent('go')\n"
        made = self.main.reply(call("Workflow", script=code))[0]
        run_id = f"wf_{self._digest().hex()[:8]}-{self._digest().hex()[:3]}"
        run = Workflow(run_id, "w" + self.name(8).lower())
        directory = self.dir / "subagents" / "workflows" / run_id
        script = self.write(f"workflows/scripts/{name}-{run_id}.js", code)
        self.main.result(made, f"Workflow launched. Task ID: {run.task_id}\nRun ID: {run_id}", structured={
            "status": "async_launched", "runId": run_id, "taskId": run.task_id, "scriptPath": str(script),
            "transcriptDir": str(directory), "workflowName": name, "taskType": "local_workflow"})
        journal = Transcript(self, directory / "journal.jsonl")
        journal.row({"type": "launched", "inputSha256": sha(name)})
        progress = [{"type": "workflow_phase", "index": 0, "title": "Work"}]
        for index, label in enumerate(labels):
            agent_id = "a" + self._digest().hex()[:16]
            child = Transcript(self, directory / f"agent-{agent_id}.jsonl", agent_id)
            child.path.with_name(f"agent-{agent_id}.meta.json").write_text(json.dumps(
                {"agentType": "workflow-subagent", "description": label, "workflowPhase": "Work", "spawnDepth": 1}))
            key = "v2:" + self._digest().hex()
            journal.row({"type": "started", "key": key, "agentId": agent_id, "label": label, "phase": "Work"})
            child.prompt(f"Do {label}.", origin="coordinator", source="system")
            looked = child.reply(call("Bash", command=f"echo {label}"))[0]
            child.result(looked, f"{label}\n")
            done = status == "completed" or index == 0
            if done:
                answer = {"answer": f"{label} is done"}
                final = child.reply(call("StructuredOutput", **answer))[0]
                child.result(final, "Structured output provided successfully")
                journal.row({"type": "result", "key": key, "agentId": agent_id, "result": answer,
                             "toolsUsed": ["Bash"], "sessionId": self.id})
            progress.append({"type": "workflow_agent", "index": index, "label": label, "phaseIndex": 0,
                             "phaseTitle": "Work", "agentId": agent_id, "model": MODEL,
                             "state": "done" if done else "running", "startedAt": 1930000000000 + index})
            run.agents.append(child)
        if status:
            self.write(f"workflows/{run_id}.json", {
                "runId": run_id, "taskId": run.task_id, "timestamp": self.now(), "workflowName": name,
                "script": code, "scriptPath": str(script), "status": status, "startTime": 1930000000000, "durationMs": 9000, "agentCount": len(labels),
                "phases": [{"title": "Work"}], "workflowProgress": progress, "logs": [],
                "result": {"ok": True} if status == "completed" else None,
                **({"error": "Workflow stopped by the user"} if status == "killed" else {})})
        if status == "killed":
            stop = self.main.reply(call("TaskStop", task_id=run.task_id))[0]
            self.main.result(stop, f"Stopped {run.task_id}")
        elif status:
            self.main.notification(run.task_id, result='{"ok":true}', tool_use_id=made.id)
        return run

    def model_calls(self) -> None:
        """The log of compaction requests, whose name does not end in .jsonl."""
        log = Transcript(self, self.dir / "subagents" / "model-calls" / "calls.jsonl.record", "model-calls")
        log.linked("user", message={"role": "user", "content": "Summarize the conversation."}, isMeta=True)
        log.linked("attachment", attachment={"type": "model_call", "source": "compact", "sent": {
            "model": MODEL, "from": {"runs": [{"first": self.uuid(), "last": self.uuid(), "count": 3}]}}})


class Home:
    """An invented Claude Code directory: pass `root` and `tasks` to sources.discover."""

    def __init__(self, base: Path):
        self.root = base / "claude"
        self.tasks = base / "claude-tasks"
        self.projects = self.root / "projects"
        self.projects.mkdir(parents=True, exist_ok=True)
        self._seed = 0

    def session(self, **options) -> Session:
        self._seed += 1
        return Session(self, **{"seed": self._seed, **options})


def small(home: Home, **options) -> Session:
    """One prompt, one tool call, one answer."""
    session = home.session(**options)
    session.main.prompt("Which seeds do we have?")
    made = session.main.reply("Let me look.", call("Bash", command="ls seeds"))[0]
    session.main.result(made, "beans.txt\npeas.txt\n")
    session.main.reply("Beans and peas.")
    return session


def everything(home: Home, **options) -> Session:
    """One session with every shape that FINDINGS describes."""
    session = home.session(**options)
    main = session.main
    session.bookkeeping()

    main.command("/model", "claude-test-1", "Model set")
    main.prompt("Plant beans along the fence. " + "Keep the rows straight. " * 12)
    beans, peas = main.reply(main.thinking("Checking the beds first."), "I will check both beds.",
                             call("Bash", command="cat beds/north", wire={"command": "cat  beds/north"}),
                             call("Read", file_path="/work/garden/beds/south"))
    main.midturn("Use the short rows please")
    main.result(peas, "     1\tempty bed\n", structured={
        "type": "text", "file": {"filePath": "/work/garden/beds/south", "content": "empty bed", "numLines": 1,
                                 "startLine": 1, "totalLines": 1}})
    main.result(beans, "three rows\n" * 40)
    main.reply(answered=False)
    main.queued("And water them")

    big, lost, broken, denied = main.reply(
        call("Bash", command="cat log"), call("Bash", command="cat old-log"), call("Bash", command="false"),
        call("Bash", command="rm -r beds"))
    main.persisted(big, "drip\n" * 9000)
    main.persisted(lost, "drop\n" * 9000, keep=False)
    main.result(broken, "Exit code 1", error=True)
    main.result(denied, "The user doesn't want to proceed with this tool use.", error=True,
                decision={"decision": "reject", "source": "user", "reasonType": "rule"}, toolDenialKind="user")

    shot = main.reply(main.thinking(), call("Read", file_path="/work/garden/plan.png"))[0]
    main.result(shot, [image()], structured={"type": "image", "file": {
        "base64": base64.b64encode(png()).decode(), "type": "image/png", "originalSize": len(png())}})
    main.prompt([image(png(9))])
    main.prompt([{"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                                 "data": base64.b64encode(PDF).decode()}}, text("See the plan")])

    scout, helper = main.reply(
        call("Agent", prompt="Count the pots.", description="Count pots", subagent_type="Explore"),
        call("Agent", prompt="Weed the beds.", description="Weed beds"))
    counting = session.agent(scout, background=False)
    pots = counting.reply(call("Bash", command="ls pots | wc -l"))[0]
    counting.result(pots, "12\n")
    counting.reply("There are 12 pots.")
    session.finish_agent(scout, counting, "There are 12 pots.")
    weeding = session.agent(helper)
    deeper = weeding.reply(call("Agent", prompt="Check the shed.", description="Check shed"))[0]
    shed = session.agent(deeper, parent=weeding)
    shed.reply("The shed is locked.")
    weeding.notification(shed.agent_id, result="The shed is locked.", tool_use_id=deeper.id, midturn=True)
    weeding.reply("Beds are weeded.")
    main.notification(weeding.agent_id, result="Beds are weeded.", tool_use_id=helper.id, midturn=True)
    main.reply("The agents are done.")
    session.resume(weeding, "Weed the path too.")
    report = weeding.reply(call("SubagentHandback", message="Path weeded."))[0]
    weeding.result(report, "Report delivered")
    main.notification(weeding.agent_id, result="Path weeded.")
    main.reply("All weeded.")

    session.workflow("harvest", ["beans", "peas"])
    session.workflow("prune", ["apple", "pear"], status="killed")
    session.workflow("sow", ["carrot", "leek"], status=None)

    background = main.reply(call("Bash", command="water --slowly", run_in_background=True))[0]
    main.result(background, "Command running in background with ID: b1", structured={
        "stdout": "", "stderr": "", "interrupted": False, "backgroundTaskId": "b1"})
    session.task_output("b1", "dripping\n" * 5)
    main.reply("Watering.")

    dead_end = main.prompt("Paint the fence red")
    main.reply("Painting it red.")
    main.rewind(dead_end)
    main.prompt("Paint the fence green")
    main.reply("Painting it green.")

    main.compact("Summary: beans planted, fence green.", preserve=3)
    twin = main.reply(call("Agent", prompt="Compare greens.", description="Compare", subagent_type="fork"))[0]
    forked = session.agent(twin, fork=True)
    forked.reply("Moss green is best.")
    main.notification(forked.agent_id, result="Moss green is best.", tool_use_id=twin.id)
    main.reply("Moss green it is.")

    main.linked("assistant", message={
        "model": "<synthetic>", "id": session.uuid(), "type": "message", "role": "assistant",
        "content": [text("API Error: overloaded")], "stop_reason": "stop_sequence",
        "usage": {"input_tokens": 0, "output_tokens": 0}}, isApiErrorMessage=True)
    session.model_calls()
    session.write("precompact.json", {"summaryText": "Summary: beans planted.", "preCompactTokens": 90000})
    session.title("Garden work")
    session.write("notes/unknown.bin", b"\0\1\2" * 100)
    return session


def branched(parent: Session, project: str = "-work-garden", requests: bool = False) -> Session:
    """What /branch makes of a session: another one that begins with a copy of its rows."""
    branch = parent.home.session(project=project, requests=requests)
    for row in map(json.loads, parent.main.path.read_text().splitlines()):
        copied = {"forkedFrom": {"sessionId": parent.id, "messageUuid": row["uuid"]}} if "uuid" in row else {}
        branch.main.row({**row, "sessionId": branch.id, **copied})
    branch.main.parent = parent.main.parent
    return branch


def damaged_rows() -> list[bytes]:
    """Lines no healthy transcript has, each of which must still become one event."""
    return [
        b"", b"   ", b"null", b"[1, 2]", b'"text"', b"17", b"{", b'{"type":"user","message":{"role":"us',
        b'{"type":"user","message":"not an object"}', b'{"type":"user","message":{"role":"user","content":null}}',
        b'{"type":["user"],"uuid":5,"timestamp":12}', b'{"type":"assistant","message":{"content":[null,7,"x"]}}',
        b'{"type":"api-request"}', b'{"type":"api-request","id":[],"params":3,"tail":"x","shapeHash":{}}',
        b'{"type":"api-request-blob"}', b'{"type":"api-request-shape","shapeHash":"x","shape":[]}',
        b'{"type":"attachment","attachment":"text"}', b'{"type":"system","compactMetadata":[]}',
        b'{"type":"user","message":{"role":"user","content":"caf\xe9"}}', b"\xff\xfe\0\0",
        b'{"type":"user","message":{"role":"user","content":"half \\ud83c of a pair"}}',
        b'{"type":"x","n":1e999}', b'{"type":"x","n":NaN}', b'{"type":"x","n":' + b"9" * 5000 + b"}",
        b'{"type":"x","deep":' + b"[" * 6000 + b"]" * 6000 + b"}", b"\0" * 64,
        b'{"type":"x","$v":"' + b"a" * 64 + b'"}', b'{"input":{"$v":"' + b"a" * 64 + b'"}}',
        b'{"input":{"$omitted":"x","bytes":1},"more":{"$$v":"y"}}', b"\xef\xbb\xbf" + b'{"type":"x"}', b'{"a":1}\r',
    ]
