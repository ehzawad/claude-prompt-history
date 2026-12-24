"""Writes a small invented Claude Code session that holds every situation the oracle must judge.

Requests are written the way Claude Code records them, with digests computed here in the plainest way, so they also
test the oracle's own rebuild. No text, path or id comes from a real session.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from rawsession import Kept, line_digest

PROJECT, SESSION = "project", "00000000-1111-4222-8333-444444444444"
SECRET = "zz-9f8e7d6c5b4a39281706"
ENV_FILE = "ALPHA=one and two\nBETA=three and four\nGAMMA=five and six"
START = datetime(2030, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
SHAPE = {"system": [{"type": "text", "text": "You are an invented assistant."}],
         "tools": [{"name": "Bash", "description": "Run a command", "input_schema": {"type": "object"}},
                   {"name": "Read", "description": "Read a file", "input_schema": {"type": "object"}}]}


def png(seed: int) -> bytes:
    return b"\x89PNG\r\n\x1a\n" + hashlib.sha256(str(seed).encode()).digest() * 12


def image(seed: int) -> dict:
    return {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                        "data": base64.b64encode(png(seed)).decode()}}


def text(value: str) -> dict:
    return {"type": "text", "text": value}


def compact(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(value) -> str:
    return hashlib.sha256(compact(value).encode()).hexdigest()


class Transcript:
    """One transcript file being written, with the conversation as it is sent to the model."""

    minted = 0
    seconds = 0

    def __init__(self, agent: str | None = None):
        self.agent, self.lines, self.last = agent, [], None
        self.sent: list[str] = []
        self.request: str | None = None
        self.waiting: list[dict] = []
        self.written: set[str] = set()
        self.shaped = self.altered = False

    @classmethod
    def mint(cls, prefix: str) -> str:
        cls.minted += 1
        return prefix + hashlib.sha256(f"{prefix}{cls.minted}".encode()).hexdigest()[:24]

    @classmethod
    def now(cls) -> str:
        cls.seconds += 1
        return (START + timedelta(seconds=cls.seconds)).isoformat(timespec="milliseconds").replace("+00:00", "Z")

    def plain(self, kind: str, **fields) -> dict:
        row = {"type": kind, "sessionId": SESSION, **fields}
        self.lines.append(row)
        return row

    def row(self, kind: str, parent: str | None = None, **fields) -> dict:
        Transcript.minted += 1
        name = str(uuid.UUID(hashlib.md5(str(Transcript.minted).encode()).hexdigest()))
        row = {"parentUuid": parent or self.last, "type": kind, "uuid": name, "timestamp": self.now(),
               "sessionId": SESSION, "isSidechain": bool(self.agent), "version": "9.9.9", "cwd": "/invented/place",
               "gitBranch": "main", **fields}
        if self.agent:
            row["agentId"] = self.agent
        self.lines.append(row)
        self.last = name
        return row

    def user(self, content, **fields) -> dict:
        row = self.row("user", message={"role": "user", "content": content}, **fields)
        self.waiting += content if isinstance(content, list) else [text(content)]
        return row

    def typed(self, content, **fields) -> dict:
        return self.user(content, origin={"kind": "human"}, promptSource="typed", **fields)

    def result(self, call: str, content, beside: list[dict] = (), error: bool | None = None, sent=None,
               **fields) -> dict:
        """A result row. `sent` is what the model got when that is not what the row holds."""
        block = {"type": "tool_result", "tool_use_id": call, "content": content}
        if error is not None:
            block["is_error"] = error
        row = self.user([block, *beside], permissionDecision={"decision": "accept", "source": "config"}, **fields)
        if sent is not None:
            self.waiting[-1 - len(beside)] = {**block, "content": sent}
            self.altered = True
        return row

    def attach(self, kind: str, rendered: str | None = None, **fields) -> dict:
        extra = {"rendered": [{"content": rendered}], "renderedRole": "system"} if rendered else {}
        if rendered:
            self.blob({"role": "system", "content": bare(rendered)})
        return self.row("attachment", attachment={"type": kind, **fields}, **extra)

    def announce(self, *reminders: str, tool: dict, effort: str) -> None:
        """Several reminders, a new tool and another effort, sent as one system message."""
        for words in reminders:
            self.row("attachment", attachment={"type": "invented_reminder"}, rendered=[{"content": reminder(words)}])
        joined = "\n\n".join(reminders)
        self.blob({"role": "system", "content": [text(joined), {"type": "tool_addition", "tool": tool}],
                   "output_config": {"effort": effort}})

    def blob(self, message: dict) -> None:
        self.flush()
        key = digest(message)
        self.write_blob(key, message)
        self.sent.append(key)
        self.messages[key] = message

    def write_blob(self, key: str, message: dict) -> None:
        if key not in self.written:
            self.written.add(key)
            self.plain("api-request-blob", hash=key, message=message)

    def write_all(self) -> None:
        """Before a restart Claude Code writes the messages out once more, whatever rows hold them."""
        self.flush()
        for key in self.sent:
            self.write_blob(key, self.messages[key])

    messages: dict[str, dict] = {}

    def flush(self) -> None:
        if self.waiting:
            message = {"role": "user", "content": self.waiting}
            if self.altered:
                self.write_blob(digest(message), message)
            self.waiting, self.altered = [], False
            self.sent.append(digest(message))
            self.messages[digest(message)] = message

    def ask(self, restart: bool = False) -> str:
        """Record the request that the next reply answers."""
        self.flush()
        if not self.shaped:
            self.plain("api-request-shape", shapeHash=digest(SHAPE), shape=SHAPE, timestamp=self.now())
            self.shaped = True
        base = None if restart else self.request
        kept = self.kept if base else 0
        params = {"model": "model-one", "max_tokens": 1000, "output_config": {"effort": "high"}}
        messages = [copy.deepcopy(self.messages[key]) for key in self.sent]
        marks = [{"path": ["system", 0], "value": {"type": "ephemeral"}},
                 {"path": ["messages", len(messages) - 1, "content", 0], "value": {"type": "ephemeral"}}]
        body = copy.deepcopy({**SHAPE, **params, "messages": messages})
        body["system"][0]["cache_control"] = {"type": "ephemeral"}
        last = body["messages"][-1]
        last["content"] = [text(last["content"])] if isinstance(last["content"], str) else last["content"]
        last["content"][0]["cache_control"] = {"type": "ephemeral"}
        name = self.mint("areq_")
        row = self.plain("api-request", id=name, timestamp=self.now(), shapeHash=digest(SHAPE), params=params,
                         keep=kept, tail=self.sent[kept:], cacheControl=marks, requestDigest=digest(body))
        if base:
            row["base"] = base
        self.request, self.kept = name, len(self.sent)
        return name

    kept = 0

    def reply(self, *blocks: dict, stop: str = "end_turn", wire: dict | None = None, ask: bool = True,
              restart: bool = False, usage: int = 10) -> list[dict]:
        reference = self.ask(restart) if ask else None
        name = self.mint("msg_")
        rows = []
        for number, block in enumerate(blocks):
            message = {"id": name, "model": "model-one", "role": "assistant", "content": [block], "stop_reason": stop,
                       "usage": {"input_tokens": usage, "output_tokens": usage * 3 + 1,
                                 "cache_creation_input_tokens": usage * 5 + 2, "cache_read_input_tokens": usage * 7}}
            row = self.row("assistant", message=message, apiBlockIndex=number, effort="high",
                           sourceToolAssistantUUID=None)
            if reference:
                row["requestRef"] = reference
            if block["type"] == "tool_use":
                row["wireToolInputs"] = {block["id"]: (wire or {}).get(block["id"], block["input"])}
            rows.append(row)
        if ask:
            wired = [{**b, "input": (wire or {}).get(b["id"], b["input"])} if b["type"] == "tool_use" else b
                     for b in blocks]
            message = {"role": "assistant", "content": wired}
            self.sent.append(digest(message))
            self.messages[digest(message)] = message
        return rows

    def call(self, tool: str | None, given: dict) -> dict:
        return {"type": "tool_use", "id": self.mint("toolu_"), "name": tool, "input": given}

    def queued(self, kind: str, content, commandMode: str = "prompt", queue: bool = True, **fields) -> dict:
        words = content if isinstance(content, str) else content[0]["text"]
        if queue:
            self.plain("queue-operation", operation="enqueue", timestamp=self.now(), content=words)
            self.plain("queue-operation", operation="remove", timestamp=self.now(), content=words,
                       reason="absorbed_mid_turn")
        tag = "<system-reminder>" if kind == "human" else '<system-reminder id="ab12">'
        return self.attach("queued_command", f"{tag}\nWhile you worked:\n{words}\n\nGo on.\n</system-reminder>",
                           prompt=content, origin={"kind": kind}, commandMode=commandMode, **fields)

    def write(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = [line if isinstance(line, bytes) else json.dumps(line, ensure_ascii=False).encode()
                 for line in self.lines]
        path.write_bytes(b"\n".join(lines) + b"\n")


def reminder(words: str) -> str:
    return f"<system-reminder>\n{words}\n</system-reminder>"


def bare(rendered: str) -> str:
    return rendered.split(">\n", 1)[1].removesuffix("\n</system-reminder>")


def write_session(project: Path) -> Path:
    """The session folder under `project`; returns the main transcript."""
    Transcript.minted = Transcript.seconds = 0
    folder = project / SESSION
    main = Transcript()
    main.plain("mode", mode="normal")
    main.plain("permission-mode", permissionMode="plan")
    main.plain("ai-title", aiTitle="Invented title")
    main.plain("custom-title", customTitle="The title that was replaced")
    main.plain("cost-state", totalCostUSD=0.5)
    main.typed(f"Please list the files, the key is {SECRET}")
    main.attach("environment", reminder("The folder is /invented/place"), snapshot={"platform": "none"})
    listing = main.call("Bash", {"command": f"ls --key={SECRET}", "description": "List"})
    reading = main.call("Read", {"file_path": "/invented/place/picture.png"})
    main.reply({"type": "thinking", "thinking": "", "signature": "sig"},
               {"type": "thinking", "thinking": "Two calls will do.", "signature": "sig"},
               text("I will look at both."), listing, reading, stop="tool_use")
    split = main.last
    main.plain("call-started", toolUseId=listing["id"], name="Bash", input=listing["input"], timestamp=main.now())
    main.result(reading["id"], [text("A picture"), image(1)], parent=split)
    main.result(listing["id"], "Exit code 1\nno such folder", error=True, parent=split,
                toolUseResult={"stdout": "", "stderr": "no such folder", "durationMs": 1234})
    main.queued("human", "Also count them, please", humanTurn=True)
    main.reply(text("There are two files."))
    main.row("system", subtype="turn_duration", durationMs=9000)
    main.typed([image(2)])
    main.reply(text("That is an invented picture."))

    branch_point = main.last
    main.typed("This prompt is taken back later")
    main.reply(text("An answer nobody kept."))
    kept_sent = main.sent[:-2]
    main.sent, main.request = kept_sent, None
    main.typed("This prompt replaced it", parent=branch_point)
    main.reply(text("The answer that stayed."))

    main.user("<command-name>/look</command-name>\n<command-args>twice &amp; again</command-args>", rowSource="local")
    main.user("<local-command-stdout>looked</local-command-stdout>", rowSource="local")
    main.row("system", subtype="local_command",
             content="<command-name>/version</command-name>\n<command-args></command-args>")
    main.row("system", subtype="local_command", content="<local-command-stdout>nine</local-command-stdout>")

    editing = main.call("Edit", {"file_path": "/invented/a", "old_string": "a", "new_string": "b"})
    skill = main.call("Skill", {"skill": "invented-skill"})
    main.typed("Edit it and use the skill")
    main.reply(editing, skill, stop="tool_use",
               wire={editing["id"]: {"file_path": "a", "old_string": "a", "new_string": "b"}})
    main.result(editing["id"], "Edited")
    main.result(skill["id"], "Loaded", beside=[text("A note beside the result")])
    main.user([text("The body of the invented skill")], isMeta=True, sourceToolUseID=skill["id"])
    main.attach("invented_attachment", None, note="An attachment type nobody has seen")
    main.plain("invented-kind", note="A row type nobody has seen")

    secret_read = main.call("Read", {"file_path": "/invented/.env"})
    big = main.call("Bash", {"command": "cat big"})
    swept = main.call("Bash", {"command": "cat swept"})
    main.reply(secret_read, stop="tool_use")
    main.result(secret_read["id"], ENV_FILE)
    main.reply(big, swept, stop="tool_use")
    saved = ("<persisted-output>\nOutput too large. Full output saved to: /invented/tool-results/{}\n\n"
             "Preview\n</persisted-output>")
    main.result(big["id"], saved.format("big1.txt"))
    main.result(swept["id"], saved.format("gone1.txt"))
    main.attach("invented_reminder", reminder("A reminder that comes twice"))
    main.reply(text("All read."))
    (folder / "tool-results").mkdir(parents=True)
    (folder / "tool-results/big1.txt").write_text(f"A long output with {SECRET}\n" * 40)

    quoting = main.call("Bash", {"command": "cat notes"})
    paper = main.call("WebFetch", {"url": "https://example.invalid/paper"})
    main.announce("A first reminder in one message", "A second reminder in one message", effort="low",
                  tool={"name": "Invented", "description": "A tool that came later", "input_schema": {}})
    main.reply(quoting, paper, stop="tool_use")
    main.result(quoting["id"], "Notes\n" + saved.format("gone2.txt"))
    main.result(paper["id"], [text("The paper is one page."), text(
        "[Binary content (application/pdf, 1KB) also saved to /invented/tool-results/paper1.pdf]")],
        sent="The paper is one page, as it was sent.")
    (folder / "tool-results/paper1.pdf").write_bytes(b"%PDF-1.4 \xff\xfe invented")
    main.attach("invented_reminder", reminder("A reminder that comes twice"))
    main.reply(text("One page."))
    main.typed("Say it all once more")
    main.write_all()
    main.reply(text("All of it once more."), restart=True)

    direct, nested, fork = "a1111111111111111", "a2222222222222222", "a3333333333333333"
    launch = main.call("Agent", {"description": "Count", "prompt": "Count the files"})
    split_off = main.call("Agent", {"description": "Fork", "prompt": "Go on alone"})
    main.typed("Use two agents")
    main.reply(launch, split_off, stop="tool_use")
    fork_at = len(main.lines)
    main.result(launch["id"], "Started", toolUseResult={"status": "async_launched", "agentId": direct})
    main.result(split_off["id"], "Started too", toolUseResult={"status": "async_launched", "agentId": fork})
    child = Transcript(direct)
    child.user("Count the files")
    deeper = child.call("Agent", {"description": "Deeper", "prompt": "Look deeper"})
    child.reply(deeper, stop="tool_use")
    child.result(deeper["id"], "Three deeper", toolUseResult={
        "status": "completed", "agentId": nested, "totalDurationMs": 800, "content": [text("Three deeper")]})
    child.queued("coordinator", "Please hurry", isMeta=True)
    child.reply(text("Seven files"))
    grandchild = Transcript(nested)
    grandchild.user("Look deeper")
    grandchild.reply(text("Three deeper"))
    grandchild.write(folder / f"subagents/agent-{nested}.jsonl")
    forked = Transcript(fork)
    start = next(n for n, line in enumerate(main.lines) if line.get("uuid") and "Use two agents" in json.dumps(line))
    copies = [{**line, "agentId": fork, "isSidechain": True} for line in main.lines[start:fork_at] if line.get("uuid")]
    launching = copies.pop()
    forked.lines = [line for line in copies if line["type"] != "assistant"]
    forked.last = forked.lines[-1]["uuid"]
    forked.row("assistant", **{key: launching[key] for key in ("message", "requestRef", "effort", "wireToolInputs")})
    forked.result(split_off["id"], "You are the fork")
    forked.reply(text("Done alone"))
    forked.write(folder / f"subagents/agent-{fork}.jsonl")
    notice = ("<task-notification><task-id>{}</task-id><status>completed</status><result>{}</result>"
              "</task-notification>")
    main.queued("task-notification", notice.format(direct, "Seven files"), "task-notification")
    main.reply(text("The agent counted seven."))
    main.user(notice.format(fork, "Done alone"), origin={"kind": "task-notification"}, promptSource="system")
    main.reply(text("Both agents are done."))
    main.user(notice.format("b9", "A shell ended"), origin={"kind": "task-notification"}, queueTranscriptOnly=True)
    main.plain("queue-operation", operation="enqueue", timestamp=main.now(), content="Never delivered to anyone")

    write_meta(folder / "subagents", direct, toolUseId=launch["id"], description="Count")
    write_meta(folder / "subagents", nested, toolUseId=deeper["id"], parentAgentId=direct, description="Deeper")
    write_meta(folder / "subagents", fork, toolUseId=split_off["id"], isFork=True, description="Fork")

    again = main.call("SendMessage", {"to": direct, "message": "Count them again"})
    main.typed("Let the first agent count again")
    main.reply(again, stop="tool_use")
    child.user("Count them again", origin={"kind": "coordinator"}, isMeta=True)
    main.result(again["id"], "It counts again", toolUseResult={"success": True, "resumedAgentId": direct})
    child.reply(text("Eight files now"))
    child.write(folder / f"subagents/agent-{direct}.jsonl")
    main.user(notice.format(direct, "Eight files now"), origin={"kind": "task-notification"}, promptSource="system")
    main.reply(text("It counted eight."))
    write_and_ship(main)
    ship_the_rest(main)

    run, others = "wf_12345678-abc", ("a4444444444444444", "a5555555555555555")
    flow = main.call("Workflow", {"name": "invented-flow"})
    main.typed("Run the workflow")
    main.reply(flow, stop="tool_use")
    main.result(flow["id"], "Launched", toolUseResult={
        "status": "async_launched", "runId": run, "taskId": "w77", "workflowName": "invented-flow",
        "summary": "Two parts", "scriptPath": "/invented/script.js"})
    main.reply(text("It runs."))
    journal = Transcript()
    journal.lines.append({"type": "launched", "inputSha256": "0" * 64})
    for number, agent in enumerate(others):
        worker = Transcript(agent)
        worker.user(f"Part {number} of the work")
        answer = worker.call("StructuredOutput", {"answer": number, "why": f"Because <part {number}> says so"})
        worker.reply(answer, stop="tool_use")
        worker.attach("structured_output", None, data=answer["input"], toolUseID=answer["id"])
        worker.result(answer["id"], "Structured output provided")
        worker.write(folder / f"subagents/workflows/{run}/agent-{agent}.jsonl")
        write_meta(folder / f"subagents/workflows/{run}", agent, description=f"part-{number}", workflowPhase="Work")
        journal.lines.append({"type": "started", "key": f"k{number}", "agentId": agent})
        returned = {"answer": number, "why": f"Because <\\part {number}> says so"}
        journal.lines.append({"type": "result", "key": f"k{number}", "agentId": agent, "result": returned})
    journal.write(folder / f"subagents/workflows/{run}/journal.jsonl")
    script = "return await agent('Part of the work')"
    (folder / "workflows/scripts").mkdir(parents=True)
    (folder / f"workflows/scripts/invented-flow-{run}.js").write_text(script)
    (folder / f"workflows/{run}.json").write_text(json.dumps({
        "runId": run, "taskId": "w77", "status": "completed", "workflowName": "invented-flow", "summary": "Two parts",
        "startTime": round(START.timestamp() * 1000) + 5, "timestamp": main.now(), "durationMs": 4321,
        "script": script, "scriptPath": "/invented/script.js", "args": {"parts": 2}, "phases": [{"title": "Work"}],
        "totalTokens": 77, "totalToolCalls": 2, "agentCount": 2, "defaultModel": "model-one", "error": "",
        "result": {"found": "The workflow found one invented thing"}, "logs": ["The first part took a while"],
        "workflowProgress": [{"agentId": others[0], "promptPreview": "Part 0 of the wo\u2026",
                              "startedAt": round(START.timestamp() * 1000) + 9}]}))

    kept = [line for line in main.lines if line.get("uuid")][-1]
    boundary = main.row("system", subtype="compact_boundary", content="Conversation compacted")
    boundary.update(parentUuid=None, logicalParentUuid=kept["uuid"])
    main.sent = []
    main.user("A summary of all that was said", isCompactSummary=True, isVisibleInTranscriptOnly=True)
    main.flush()
    main.sent.append(digest({"role": "assistant", "content": kept["message"]["content"]}))
    main.lines.append({**kept, "parentUuid": main.last})
    main.last = kept["uuid"]
    main.typed("Go on after the summary")
    main.ask(restart=True)
    main.reply(text("Going on."), ask=False)
    for line in main.lines[-1:]:
        line["requestRef"] = main.request
    main.sent.append(digest({"role": "assistant", "content": [text("Going on.")]}))
    main.messages[main.sent[-1]] = {"role": "assistant", "content": [text("Going on.")]}
    main.user("A colleague says hello", origin={"kind": "peer"}, isMeta=True)
    main.ask()
    failed = main.reply(text("API Error: overloaded"), stop="stop_sequence", ask=False, usage=0)[0]
    failed["message"].update(model="<synthetic>", usage=dict.fromkeys(failed["message"]["usage"], 0))
    main.plain("custom-title", customTitle="The title that stayed")
    main.plain("pr-link", prNumber=5, prUrl="https://example.invalid/pull/5", prRepository="invented/place")
    main.plain("cost-state", totalCostUSD=1234.5)
    summary = Transcript("model-calls")
    summary.row("attachment", attachment={
        "type": "model_call", "source": "compact", "sent": {"model": "model-one", "max_tokens": 900},
        "came": {"usage": {"input_tokens": 1, "output_tokens": 3001, "cache_creation_input_tokens": 0,
                           "cache_read_input_tokens": 4001, "output_tokens_details": {"thinking_tokens": 12}}}})
    summary.write(folder / "subagents/model-calls/calls.jsonl.record")
    main.lines += [b"null", b"[1, 2]", b'{"type":"user","message":{"role":"user","content":"cut o\xff']
    transcript = project / f"{SESSION}.jsonl"
    main.write(transcript)
    return transcript


def hunk(*lines: str) -> dict:
    old, new = (sum(line[0] != sign for line in lines) for sign in "+-")
    return {"oldStart": 1, "oldLines": old, "newStart": 1, "newLines": new, "lines": list(lines)}


def write_and_ship(main: Transcript) -> None:
    """Calls the facts of a page add up: files, a commit, a push, and an output that is gone."""
    creating = main.call("Write", {"file_path": "/invented/new", "content": "one\ntwo\nthree"})
    editing = main.call("Edit", {"file_path": "/invented/new", "old_string": "two", "new_string": "2"})
    shell = main.call("Bash", {"command": "sed -i s/a/b/ other && rm old"})
    main.typed("Write it, try it and send it")
    main.reply(creating, editing, shell, stop="tool_use")
    main.result(creating["id"], "File created successfully at: /invented/new",
                toolUseResult={"type": "create", "filePath": "/invented/new", "structuredPatch": []})
    main.result(editing["id"], "The file has been updated", toolUseResult={
        "filePath": "/invented/new", "structuredPatch": [hunk(" one", "-two", "+2", " three")]})
    main.result(shell["id"], "", toolUseResult={"stdout": "", "stderr": "", "bashEditDiff": {
        "files": [{"filePath": "/invented/other", "hunks": [hunk("-a", "+b")]}],
        "changedFiles": ["/invented/other"], "deletedFiles": ["/invented/old"]}})
    trying = main.call("Bash", {"command": "pytest -q"})
    noting = main.call("Bash", {"command": 'git add . && git commit -m "Say two as a number"'})
    sending = main.call("Bash", {"command": "git push origin main"})
    denied = main.call("Bash", {"command": "rm -r everything"})
    lost = main.call("Bash", {"command": "sleep 9", "run_in_background": True})
    watched = main.call("Monitor", {"command": "tail -f log"})
    quiet = main.call("Bash", {"command": 'git commit -q -m "Count in twos" && git push -q'})
    looking = main.call("Bash", {"command": "cat notes"})
    main.reply(trying, noting, sending, denied, lost, watched, quiet, looking, stop="tool_use")
    main.result(trying["id"], "....\n4 passed in 0.1s")
    main.result(noting["id"], "[main abc1234] Say two as a number\n 1 file changed",
                toolUseResult={"gitOperation": {"commit": {"sha": "abc123", "kind": "committed"}}})
    main.result(sending["id"], "To example.invalid\n   1..2  main -> main")
    main.result(denied["id"], "The user said no", error=True, toolDenialKind="user-rejected")
    main.lines[-1]["permissionDecision"] = {"decision": "reject", "source": "user"}
    main.result(lost["id"], "Command running in background with ID: b55. Output is being written to: "
                            "/tmp/x/tasks/b55.output. Wait.", toolUseResult={"backgroundTaskId": "b55"})
    main.result(watched["id"], "Monitor started (task b56, timeout 300000ms). Wait for its events.")
    main.result(quiet["id"], "")
    main.result(looking["id"], "[main fedcba9] What the notes say about git\n   1..2  notes -> notes")
    main.reply(text("All of it is done."))


def ship_the_rest(main: Transcript) -> None:
    """What the same facts take a closer look for: a commit that git tells of twice, one that only Claude Code noted, a
    fetch and a push that was refused, pull requests, and what Claude Code noted about a call or changed in a file."""
    main.typed("Now the rest of it")
    main.attach("skill_listing", reminder("- drawing: Draws with ...\n- sorting: Sorts"),
                content="- drawing: Draws with ...\n- sorting: Sorts",
                contentWithoutServedSkills="- drawing: Draws with a pencil, a brush or the A&B tool\n- sorting: Sorts\n"
                                           f"- the drawing key: {SECRET}")
    commands = {
        "again": 'git commit -m "Count in fives" && git commit --amend --no-edit; git cherry-pick topic',
        "sending": "git push", "forcing": "git push --force 2>&1 | tail -1", "refused": "git push origin main",
        "tagging": "git push --tags", "fetching": "git pull", "cutting": "git fetch | tail -1", "releasing": "./release",
        "merging": "gh pr merge 5 --squash", "opening": "gh pr create --fill", "telling": "gh pr comment 7",
        "making": "gh repo create invented/other --source . --push",
        "none": "grep -c nothing notes", "hidden": "./convert", "hidden too": "./convert --all"}
    calls = {name: main.call("Bash", {"command": command}) for name, command in commands.items()}
    noting = main.call("Write", {"file_path": "/invented/memory.md", "content": "Count aloud\n"})
    part = main.call("Edit", {"file_path": "/invented/new", "old_string": "thr", "new_string": "Thr"})
    aside = main.call("Edit", {"file_path": "/invented/.claude/worktrees/side/new", "old_string": "one",
                               "new_string": "One"})
    main.reply(*calls.values(), noting, part, aside, stop="tool_use")
    unknown = {"bashEditDiff": {"files": [], "unavailable": True}}
    for name, printed, details in (
            ("again", "[main def5678] Count in fives\n 1 file changed\n[main def5678] Count in fives\n"
                      " Date: today\n[main 9abcdef] Count in sixes", {}),
            ("sending", "To example.invalid\n * [new branch]      topic -> topic", {}),
            ("forcing", " + 1234567...89abcde topic -> topic (forced update)", {}),
            ("refused", "To example.invalid\n ! [rejected]        main -> main (fetch first)", {}),
            ("tagging", "To example.invalid\n * [new tag]         v1 -> v1", {}),
            ("fetching", "From example.invalid\n   1..2  main       -> origin/main\nUpdating 1..2", {}),
            ("cutting", "   3..4  main       -> origin/main", {}),
            ("releasing", "Released", {"gitOperation": {"commit": {"sha": "0f1e2d", "kind": "amended"},
                                                        "push": {"branch": "release"}}}),
            ("merging", "Merged", {"gitOperation": {"pr": {"number": 5, "action": "merged"}}}),
            ("opening", "Opened", {"gitOperation": {"pr": {"number": 6, "action": "created"}}}),
            ("telling", "Told", {"gitOperation": {"pr": {"number": 7, "url": "https://example.invalid/pull/7",
                                                         "action": "commented"}}}),
            ("making", "Created\n * [new branch]      HEAD -> trunk", {}),
            ("none", "0", {"returnCodeInterpretation": "No matches found"}), ("hidden", "", unknown),
            ("hidden too", "", unknown)):
        main.result(calls[name]["id"], printed, toolUseResult={"stdout": printed, "stderr": "", **details})
    main.result(noting["id"], "File created successfully at: /invented/memory.md", toolUseResult={
        "type": "create", "filePath": "/invented/memory.md", "content": "---\nkind: note\n---\nCount aloud\n",
        "structuredPatch": []})
    main.result(part["id"], "The file has been updated", toolUseResult={
        "filePath": "/invented/new", "structuredPatch": [hunk(" one", " 2", "-three", "+Three")]})
    main.result(aside["id"], "The file has been updated", toolUseResult={
        "filePath": "/invented/.claude/worktrees/side/new", "structuredPatch": [hunk("-one", "+One")]})
    main.reply(text("The rest is done."))


def write_meta(folder: Path, agent: str, **fields) -> None:
    (folder / f"agent-{agent}.meta.json").write_text(json.dumps({
        "agentType": "invented", "spawnDepth": 1, "model": "model-one", **fields}))


def as_kept(*rows: dict) -> list[Kept]:
    return [Kept(number, row, line_digest(json.dumps(row).encode())) for number, row in enumerate(rows, 1)]


def old_rows() -> dict[str, list[Kept]]:
    """Rows that an earlier capture saw in the main transcript and that are no longer there."""
    prompt = {"type": "user", "uuid": "eeeeeeee-0000-4000-8000-000000000001", "timestamp": "2030-01-02T03:00:00.000Z",
              "origin": {"kind": "human"}, "message": {"role": "user", "content": "An old prompt. " * 20}}
    reply = {"type": "assistant", "uuid": "eeeeeeee-0000-4000-8000-000000000002", "effort": "high",
             "parentUuid": prompt["uuid"], "timestamp": "2030-01-02T03:00:01.000Z",
             "message": {"id": "msg_old0old0old0", "model": "model-one", "role": "assistant", "stop_reason": "end_turn",
                         "content": [text("An old answer")],
                         "usage": dict.fromkeys(("input_tokens", "output_tokens", "cache_creation_input_tokens",
                                                 "cache_read_input_tokens"), 5000)}}
    return {f"{PROJECT}/{SESSION}.jsonl": as_kept(prompt, reply)}


def gone_files() -> dict[str, list[Kept]]:
    """The rows of an agent whose files an earlier capture saw."""
    task = {"type": "user", "uuid": "eeeeeeee-0000-4000-8000-000000000003", "timestamp": "2030-01-02T03:00:02.000Z",
            "message": {"role": "user", "content": "The task of an agent whose file is gone"}}
    name = f"{PROJECT}/{SESSION}/subagents/agent-a6666666666666666"
    return {f"{name}.jsonl": as_kept(task),
            f"{name}.meta.json": as_kept({"agentType": "invented", "description": "Lost", "spawnDepth": 1})}
