"""What may stand without a node of its own, held still: an invented row of every type, with all fields its rule knows.

Whoever lets a rule cover one more field has to add it here, and to say with that that a reader can do without it.
"""

from __future__ import annotations

import quiet
from invented import text
from test_chronicle import person  # noqa: F401
from test_oracle import check, correct, with_rows  # noqa: F401

ID, OTHER = "11111111-2222-4333-8444-555555555555", "66666666-7777-4888-8999-000000000000"
SENTENCE = "Nobody would find this sentence again"
# These name a kind of row, a title, an address or another row, and are compared as such.
READ_BY_THE_CHECKER = {"operation", "leafUuid", "prUrl", "prRepository", "permissionMode", "agentName", "aiTitle",
                       "customTitle"}
ROWS = {
    "mode": {"mode": "normal"},
    "permission-mode": {"permissionMode": "default"},
    "atis-latch": {"atis": True},
    "attachment/auto_mode": {"autoModeConsentFlow": True, "finishExposedWork": False, "bashFirst": True,
                             "bashFirstSteer": "s1", "steerOnly": False, "bypass": False, "carried": True},
    "attachment/command_permissions": {"allowedTools": ["Read"], "disallowedTools": []},
    "agent-name": {"agentName": "Own title"},  # /rename writes this and the title
    "ai-title": {"aiTitle": "Later title"},
    "custom-title": {"customTitle": "Own title"},
    "api-request-route": {"provider": "invented", "credential": "key"},
    "artifact-autoreact-ledger": {"accountUuid": ID, "artifacts": [OTHER]},
    "attachment/credential_org": {"accountUuid": ID, "organizationUuid": OTHER},
    "bridge-session": {"bridgeSessionId": ID, "lastSequenceNum": 4, "ownerAccountUuid": ID, "ownerOrganizationUuid": OTHER},
    "session-owner": {"accountUuid": ID, "organizationUuid": OTHER, "via": "login"},
    "attachment/deferred_tools_record": {"entries": [{"name": "Later"}], "toolInputCopies": {}},
    "attachment/prompt_snapshot": {
        "systemPrompt": ["Short"], "tools": ["Read"], "leadingTools": 1, "cliPrefix": "p", "reminderFold": True,
        "cutAtBoundary": False, "echoWireToolInputs": True, "contextRendering": "v2", "systemTurns": 1,
        "toolChangeHeader": "h", "inlineTools": [], "keptReminders": []},
    "attachment/session_context": {"context": {"cwd": "/invented/place"}},
    "last-prompt": {"lastPrompt": "A question", "leafUuid": OTHER},
    "file-history-delta": {"messageId": ID, "snapshotMessageId": OTHER, "trackingPath": "a.txt", "backup": {"version": 1}},
    "file-history-snapshot": {"messageId": ID, "snapshot": {"trackedFileBackups": {}}, "isSnapshotUpdate": False},
    "data-flow-records": {"records": [], "snapshot": {}},
    "tools-used": {"tools": ["Read"]},
    "system/turn_duration": {"durationMs": 0, "messageCount": 3, "pendingBackgroundAgentCount": 0,
                             "pendingWorkflowCount": 0},
    "derived-from": {"sessions": [{"type": "claude_code_session", "id": OTHER, "via": "subprocess"}]},
    "pr-link": {"prNumber": 7, "prUrl": "https://example.invalid/me/it/pull/7", "prRepository": "me/it"},
    "attachment/thinking_drop": {
        "requestId": "req_1", "model": "model-one", "querySource": "main", "thinkingBlocksSent": 1,
        "thinkingTurnsSent": 1, "newlyDropped": 1, "blockHashes": ["ab"], "firstReportForThreadInProcess": True,
        "clientChange": False},
    "queue/dequeue": {"operation": "dequeue"},
    "queue/enqueue": {"operation": "enqueue"},
    "queue/remove": {"operation": "remove", "reason": "absorbed_mid_turn"},
    "queue/popAll": {"operation": "popAll"},
    "cost-state": {
        "totalCostUSD": 1.5, "totalAPIDuration": 1, "totalAPIDurationWithoutRetries": 1, "totalToolDuration": 1,
        "totalLinesAdded": 1, "totalLinesRemoved": 1, "totalDuration": 1, "startTime": 1, "modelUsage": {},
        "hasUnknownModelCost": False},
}
FILES = {
    "journal/launched": {"inputSha256": "ab"},
    "journal/started": {"key": "v2:k", "label": "a", "phase": "One"},
    "file/agent": {
        "agentType": "invented", "description": "Short", "toolUseId": "toolu_1", "spawnDepth": 1, "requestShape": "ab",
        "requestNonInteractive": True, "isBuiltIn": True, "model": "model-one", "pickedEffortModel": "model-one",
        "finished": True, "launchedWithDefaults": True, "launchedOnNamedModel": False, "parentAgentId": "a1",
        "isFork": False, "effort": "high", "worktreePath": "/w", "spawnedWithWorktree": True, "worktreeBranch": "b",
        "worktreeCleanlyRemoved": True, "modelNotNamed": True, "workflowPhase": "One", "inWorkflowRun": "wf_1"},
    "file/workflow": {
        "runId": "wf_1", "taskId": "w1", "timestamp": "2030-01-02T03:04:05.000Z", "startTime": 1, "durationMs": 1,
        "status": "completed", "workflowName": "flow", "summary": "Short", "script": "run()", "scriptPath": "/w/a.js",
        "phases": [], "defaultModel": "model-one", "agentCount": 1, "totalTokens": 1, "totalToolCalls": 1, "logs": [],
        "workflowProgress": [], "result": "r", "error": "e", "args": {}},
    "file/custom-title.json": {"customTitle": "Own title", "by": "user", "at": 1, "onServer": False},
    "file/precompact.json": {
        "summaryText": "s", "summaryMessages": [], "precomputedAtUuid": ID, "preserveUuids": [ID], "preCompactTokens": 1,
        "agentKey": "main", "model": "model-one", "cliVersion": "9.9.9", "createdAt": 1, "readyDurationMs": 1, "attempt": 1,
        "groupsPreserved": 1, "totalGroups": 1, "forkAssistantMessageCount": 0, "totalUsage": {},
        "leavesOutBlockedPrompts": False},
}


def as_row(kind: str, fields: dict) -> dict:
    group, _, name = kind.partition("/")
    if group == "attachment":
        return {"type": group, "attachment": {"type": name, **fields}}
    return {"type": {"queue": "queue-operation"}.get(group, group), **({"subtype": name} if group == "system" else {}),
            **fields}


def test_the_table_is_held_still():
    assert {kind: {*fields.split()} for kind, (_, fields) in quiet.SILENT.items()} == {
        kind: {*fields} for kind, fields in (ROWS | FILES).items()}
    assert {rule for rule, _ in quiet.SILENT.values()} == quiet.RULES.keys()


def test_no_field_of_these_rows_is_unknown(person):  # noqa: F811
    def write(rows):
        rows.typed("A question")
        rows.reply(text("An answer."))
        rows.lines += [as_row(kind, fields) for kind, fields in ROWS.items()]

    person.writes(write)
    assert person.report()["faults"] == []


def test_a_sentence_in_any_field_is_not_excused(correct, tmp_path):  # noqa: F811
    """Each type holds sentences that stand nowhere else."""
    texts = {kind: fields | {name: f"{SENTENCE} for {kind} {name}" for name, value in fields.items()
                             if isinstance(value, (str, bool)) and name not in READ_BY_THE_CHECKER}
             for kind, fields in ROWS.items()}
    changed = {kind for kind, fields in texts.items() if fields != ROWS[kind]}
    faults = check(*with_rows(correct, tmp_path, *(as_row(kind, fields) for kind, fields in texts.items())))["faults"]
    assert len(changed) == 15 and changed <= {fault["type"] for fault in faults if fault["code"] == "text-nowhere"}
