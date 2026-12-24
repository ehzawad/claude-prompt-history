"""The rows and files that may stand without a node, each with the rule that allows it and the fields it was judged by.

A type that is missing here needs a notice. A field that is missing here is reported, because nobody has said yet that
a reader can do without it. No rule excuses a sentence: `silent.py` looks for every one of them on the page.
"""

from __future__ import annotations

import re

RULES = {
    "setting": "how Claude Code was set up, not something said or done; the facts list the permission modes",
    "title": "a name of the session; the page has the last one as its title and the others in its facts",
    "account": "which account, provider or credential was used, which Chronicle leaves out",
    "sent": "a copy of what a request sent, which the page shows with that request",
    "copy": "the start of a prompt that has its own row",
    "backup": "names of the copies Claude Code keeps to undo edits",
    "ledger": "ids and names of the replies, tools and services that handled data; a call it names by id is on the "
              "page, and a tool it only names may never have been called",
    "counter": "times, tokens and cost, which the page adds up in its facts",
    "link": "the address of a pull request, or the session this one came from; the page lists both, and a pull request from "
            "before a branch has a notice",
    "dropped": "how many thinking blocks the API left out, by hash",
    "journal": "an agent of a workflow was started; its own thread shows it",
    "queue": "the queue moved, without a text",
    "beside": "a file about an agent, a workflow or the title, whose fields the page's index repeats",
}
# Fields that any row may have and that say where and when it was written.
ENVELOPE = set("type subtype uuid parentUuid logicalParentUuid timestamp sessionId session_id isSidechain agentId slug "
               "version cwd gitBranch userType entrypoint dataFlowOn toolLimits isMeta v".split())
SILENT = {
    "mode": ("setting", "mode"),
    "permission-mode": ("setting", "permissionMode"),
    "atis-latch": ("setting", "atis"),
    "attachment/auto_mode": ("setting", "autoModeConsentFlow finishExposedWork bashFirst bashFirstSteer steerOnly "
                                        "bypass carried"),
    "attachment/command_permissions": ("setting", "allowedTools disallowedTools"),
    "agent-name": ("title", "agentName"),
    "ai-title": ("title", "aiTitle"),
    "custom-title": ("title", "customTitle"),
    "api-request-route": ("account", "provider credential"),
    "artifact-autoreact-ledger": ("account", "accountUuid artifacts"),
    "attachment/credential_org": ("account", "accountUuid organizationUuid"),
    "bridge-session": ("account", "bridgeSessionId lastSequenceNum ownerAccountUuid ownerOrganizationUuid"),
    "session-owner": ("account", "accountUuid organizationUuid via"),
    "attachment/deferred_tools_record": ("sent", "entries toolInputCopies"),
    "attachment/prompt_snapshot": ("sent", "systemPrompt tools leadingTools cliPrefix reminderFold cutAtBoundary "
                                           "echoWireToolInputs contextRendering systemTurns toolChangeHeader "
                                           "inlineTools keptReminders"),
    "attachment/session_context": ("sent", "context"),
    "last-prompt": ("copy", "lastPrompt leafUuid"),
    "file-history-delta": ("backup", "messageId snapshotMessageId trackingPath backup"),
    "file-history-snapshot": ("backup", "messageId snapshot isSnapshotUpdate"),
    "data-flow-records": ("ledger", "records snapshot"),
    "tools-used": ("ledger", "tools"),
    "cost-state": ("counter", "totalCostUSD totalAPIDuration totalAPIDurationWithoutRetries totalToolDuration "
                              "totalLinesAdded totalLinesRemoved totalDuration startTime modelUsage "
                              "hasUnknownModelCost"),
    "system/turn_duration": ("counter", "durationMs messageCount pendingBackgroundAgentCount pendingWorkflowCount"),
    "derived-from": ("link", "sessions"),
    "pr-link": ("link", "prNumber prUrl prRepository"),
    "attachment/thinking_drop": ("dropped", "requestId model querySource thinkingBlocksSent thinkingTurnsSent "
                                            "newlyDropped blockHashes firstReportForThreadInProcess clientChange"),
    "journal/launched": ("journal", "inputSha256"),
    "journal/started": ("journal", "key label phase"),
    "queue/dequeue": ("queue", "operation"),
    "queue/enqueue": ("queue", "operation"),
    "queue/remove": ("queue", "operation reason"),
    "queue/popAll": ("queue", "operation"),
    "file/agent": ("beside", "agentType description toolUseId spawnDepth requestShape requestNonInteractive isBuiltIn "
                             "model pickedEffortModel finished launchedWithDefaults launchedOnNamedModel "
                             "parentAgentId isFork effort worktreePath spawnedWithWorktree worktreeBranch "
                             "worktreeCleanlyRemoved modelNotNamed workflowPhase inWorkflowRun"),
    "file/workflow": ("beside", "runId taskId timestamp startTime durationMs status workflowName summary script "
                                "scriptPath phases defaultModel agentCount totalTokens totalToolCalls logs "
                                "workflowProgress result error args"),
    "file/custom-title.json": ("beside", "customTitle by at onServer"),
    "file/precompact.json": ("beside", "summaryText summaryMessages precomputedAtUuid preserveUuids preCompactTokens "
                                       "agentKey model cliVersion createdAt readyDurationMs attempt groupsPreserved "
                                       "totalGroups forkAssistantMessageCount totalUsage leavesOutBlockedPrompts"),
}


def rule_of(kind: str) -> str | None:
    """Name under which a silent row is counted, or None when its type needs a notice."""
    return f"{SILENT[kind][0]}:{kind}" if kind in SILENT else None


def not_judged(kind: str, row: dict) -> list[str]:
    """Names of the fields nobody has judged. A name that is no plain word could be text of the session."""
    known = ENVELOPE | set(SILENT[kind][1].split()) | {"attachment"}
    fields = {**row, **(row["attachment"] if isinstance(row.get("attachment"), dict) else {})}
    return [name if re.fullmatch(r"[A-Za-z_]{1,40}", name) else "(not a word)" for name in fields if name not in known]
