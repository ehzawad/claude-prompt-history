"""Who said what: one transcript row as a turn, a notice or bookkeeping.

The answer comes from the row's fields. Only a slash command, the output of a local
command and the interruptions of older versions are told by their text, because no field
marks them.
"""
from __future__ import annotations

import re
from typing import NamedTuple

from .bodies import blocks, dig, plain, string

_COMMAND = ("<command-name>", "<command-message>", "<bash-input>")
_COMMAND_OUTPUT = ("<local-command-stdout>", "<local-command-stderr>", "<bash-stdout>", "<bash-stderr>")
_INTERRUPTED = ("[Request interrupted by user]", "[Request interrupted by user for tool use]")
_SCHEDULED = re.compile(r"schedul|cron|wakeup")
_TYPED_SHELL = re.compile(r"<bash-input>(.*?)</bash-input>", re.S)
_COMMAND_NAME = re.compile(r"<command-name>\s*(.*?)\s*</command-name>", re.S)
_COMMAND_ARGS = re.compile(r"<command-args>(.*?)</command-args>", re.S)

# Rows that hold Claude Code's own state and nothing that was said, done or sent.
STATE = frozenset((
    "agent-name", "ai-title", "api-request-route", "artifact-autoreact-ledger", "atis-latch", "bridge-session",
    "cost-state", "custom-title", "data-flow-records", "derived-from", "file-history-delta", "file-history-snapshot",
    "last-prompt", "mode", "permission-mode", "pr-link", "session-owner", "tools-used",
))
STATE_ATTACHMENTS = frozenset((
    "auto_mode", "credential_org", "deferred_tools_record", "prompt_snapshot",
    "session_context", "thinking_drop",
))
_ENVELOPE = frozenset((
    "type", "uuid", "parentUuid", "timestamp", "sessionId", "version", "cwd", "gitBranch", "userType",
))


class Said(NamedTuple):
    what: str  # "turn", "notice" or "state"
    label: str  # a turn's origin, a notice's kind or the type of the state
    content: object = None


def read(row: dict | str, in_agent: bool) -> Said:
    """What a row is, for every row that is no reply, tool result, request or queue entry."""
    if isinstance(row, str):
        return Said("notice", "unreadable row", row) if row.strip() else Said("state", "blank line")
    kind = row.get("type")
    if kind == "user" and isinstance(dig(row, "message", "content"), (str, list)):
        return _user(row, row["message"]["content"], in_agent)
    if kind == "attachment" and isinstance(row.get("attachment"), dict):
        return _attachment(row, row["attachment"])
    if kind == "system":
        content = row.get("content")
        if string(content).lstrip().startswith(_COMMAND):
            return Said("turn", "command", content)
        label = str(row.get("subtype") or "system")
        if not content and label == "turn_duration":
            return Said("state", f"system/{label}")
        return Said("notice", label, content or as_it_is(row).content)
    if isinstance(kind, str) and kind in STATE:
        return Said("state", kind)
    return as_it_is(row)


def as_it_is(row: dict) -> Said:
    """A row with all of its own fields."""
    kind = row.get("type")
    rest = {name: value for name, value in row.items() if name not in _ENVELOPE}
    return Said("notice", kind if isinstance(kind, str) else "unknown row", [rest])


def as_typed(content: object) -> str | None:
    """A slash command or a shell command as the user typed it."""
    name = _COMMAND_NAME.search(text := plain(content))
    if not name:
        return f"! {shell[1]}" if (shell := _TYPED_SHELL.search(text)) else None
    given = _COMMAND_ARGS.search(text)
    return f"{name[1]} {given[1] if given else ''}".strip()


def _user(row: dict, content: str | list, in_agent: bool) -> Said:
    if row.get("isCompactSummary"):
        return Said("turn", "compaction", content)
    text = plain(content).lstrip()
    origin = _origin(row.get("origin"), row.get("turnOrigin"))
    if row.get("queueTranscriptOnly"):
        return Said("notice", f"{origin or 'message'}, not sent", content)
    if origin == "typed" and text.startswith(_COMMAND):
        return Said("turn", "command", content)
    if origin:
        return Said("turn", origin, content)
    if row.get("isMeta"):
        return Said("notice", "skill" if row.get("invokedSkill") or row.get("sourceToolUseID") else "meta", content)
    if text.startswith(_COMMAND):
        return Said("turn", "command", content)
    if text.startswith(_COMMAND_OUTPUT):
        return Said("notice", "command output", content)
    if row.get("interruptedMessageId") or text.rstrip() in _INTERRUPTED:
        return Said("notice", "interrupted", content)
    if row.get("rowSource") == "harness":
        return Said("notice", "harness", content)
    if in_agent:
        return Said("turn", "coordinator", content)
    return Said("turn", "sdk" if "sdk" in (row.get("promptSource"), row.get("turnOrigin")) else "typed", content)


def _attachment(row: dict, attachment: dict) -> Said:
    kind = str(attachment.get("type"))
    if kind == "queued_command":
        prompt = attachment.get("prompt")
        origin = _origin(attachment.get("origin"), None)
        if origin is None and attachment.get("commandMode") == "task-notification":
            origin = "notification"
        if origin in (None, "typed"):
            origin = "command" if plain(prompt).lstrip().startswith(_COMMAND) else "midturn"
        return Said("turn", origin, prompt)
    if isinstance(row.get("rendered"), list) and row["rendered"]:
        return Said("notice", kind, [block for item in row["rendered"] for block in blocks(dig(item, "content"))])
    if kind == "command_permissions":
        attachment = {name: rules for name, rules in attachment.items() if name != "type" and rules}
    if kind in STATE_ATTACHMENTS or not attachment:
        return Said("state", f"attachment/{kind}")
    return Said("notice", kind, [attachment])


def _origin(origin: object, turn_origin: object) -> str | None:
    """Who started a turn, or None when the row does not say."""
    kind = dig(origin, "kind")
    if kind == "human":
        return "typed"
    if kind == "task-notification":
        special = {"scheduled-trigger": "schedule", "peer-send-message": "peer"}
        return special.get(string(dig(origin, "subkind")), "notification")
    if _SCHEDULED.search(string(turn_origin)):
        return "schedule"
    if kind == "peer" and dig(origin, "senderTaskId"):
        return "agent"  # which a message of another session never has
    if kind in ("peer", "coordinator"):
        return kind
    return "other" if kind else None
