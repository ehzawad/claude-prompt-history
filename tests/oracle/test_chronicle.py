"""Chronicle itself, run as a command over invented sessions, and its pages compared with what Claude Code wrote."""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import invented
from invented import Transcript, text
from oracle import Oracle
from unpack import Page

REPOSITORY = Path(__file__).parents[2]
SECRET_FILE = "ALPHA=one and two\nBETA=three and four"


class Person:
    """A home with one session in it."""

    def __init__(self, home: Path):
        self.home, self.project = home, home / ".claude/projects" / invented.PROJECT
        self.transcript = self.project / f"{invented.SESSION}.jsonl"

    def writes(self, write) -> None:
        shutil.rmtree(self.project, ignore_errors=True)
        rows = Transcript()
        write(rows)
        rows.write(self.transcript)

    def records(self) -> None:
        """Run Chronicle, with nothing of the person who runs the tests."""
        kept = {name: os.environ[name] for name in ("PATH", "TMPDIR") if name in os.environ}
        subprocess.run([sys.executable, "-m", "chronicle", "process", "--all", "--no-summaries"], cwd=REPOSITORY, check=True,
                       capture_output=True, env={**kept, "HOME": str(self.home), "BROWSER": "true",
                                                 "PYTHONPATH": str(REPOSITORY), "PYTHONDONTWRITEBYTECODE": "1"})

    def stored(self) -> Path:
        [out] = (self.home / ".chronicle/sessions").glob("*/*/")
        return out

    def damages(self, words: str, others: str) -> None:
        """Exchange words in the nodes of the page, which is otherwise as Chronicle made it."""
        def exchanged(segment: re.Match) -> str:
            nodes = gzip.decompress(base64.b64decode(segment[2])).decode()
            changed.append(words in nodes)
            return segment[1] + base64.b64encode(gzip.compress(nodes.replace(words, others).encode())).decode()

        page, changed = self.stored() / "detail.html", []
        whole = re.sub(r'(<script type="application/x-chronicle"[^>]*>)([^<]+)', exchanged, page.read_text())
        above, seal, rest = whole.rpartition("<!-- SHA-256 of all above: ")
        page.write_text(f"{above}{seal}{hashlib.sha256(above.encode()).hexdigest()}{rest[64:]}")
        assert any(changed)

    def report(self) -> dict:
        self.records()
        return Oracle([self.transcript] if self.transcript.exists() else [], self.stored()).report()


@pytest.fixture
def person(tmp_path) -> Person:
    return Person(tmp_path)


def test_a_session_with_everything_in_it(person):
    invented.write_session(person.project)
    assert person.report()["faults"] == []


@pytest.mark.parametrize("lost", ["everything", "the main transcript", "the agents"])
def test_a_session_of_which_only_the_record_is_left(lost, person):
    invented.write_session(person.project)
    person.records()
    beside = person.transcript.with_suffix("")
    if lost != "the agents":
        person.transcript.unlink()
    if lost != "the main transcript":
        shutil.rmtree(beside if lost == "everything" else beside / "subagents")
    assert person.report()["faults"] == []


def begun(rows: Transcript) -> tuple[str, dict, dict]:
    """A prompt and its reply, and another two. The place after the first two, and the rows of the others."""
    rows.typed("First question")
    rows.reply(text("First answer."))
    place = rows.last
    asked = rows.typed("Second question")
    [answered] = rows.reply(text("Second answer."))
    return place, asked, answered


def with_a_late_remark(rows):
    place, _, answered = begun(rows)
    rows.last = place
    rows.typed("Another question")
    rows.reply(text("Another answer."), restart=True)
    rows.row("system", parent=answered["uuid"], subtype="informational", content="A late remark", level="info")


def with_a_reply_made_again(rows):
    _, asked, _ = begun(rows)
    rows.last = asked["uuid"]
    rows.reply(text("Second answer, made again."), ask=False)


def with_a_reply_made_again_after(what):
    """The user goes back to the first prompt from something that came after its reply."""
    def write(rows):
        asked = rows.typed("Which colour?")
        rows.reply(text("Red."), ask=False)
        if what == "command":
            rows.typed("<command-name>/cost</command-name>\n<command-message>cost</command-message>\n<command-args></command-args>")
        elif what == "midturn":
            rows.queued("human", "Or a pale one", humanTurn=True)
        elif what == "notification":
            rows.user("<task-notification><task-id>a0</task-id><status>completed</status></task-notification>",
                      origin={"kind": "task-notification"}, promptSource="system")
        else:
            rows.user("A colleague says hello", origin={"kind": "peer"}, promptSource="system")
        rows.last = asked["uuid"]
        call = rows.call("Bash", {"command": "ls paint"})
        rows.reply(call, stop="tool_use", ask=False)
        rows.result(call["id"], "green")
        rows.reply(text("Green."), ask=False)
        rows.typed("Good")
        rows.reply(text("Painted."), ask=False)
    write.__name__ = f"with_a_reply_made_again_after_a_{what}"
    return write


def with_a_reply_made_again_twice(rows):
    """The user goes back to the first prompt from the second one, and once more."""
    asked = rows.typed("Which colour?")
    rows.reply(text("Red."), ask=False)
    rows.typed("Which shape?")
    rows.reply(text("Round."), ask=False)
    rows.ask()  # which got no answer
    for colour in ("Green.", "Blue."):
        rows.last = asked["uuid"]
        call = rows.call("Bash", {"command": "ls paint"})
        rows.reply(call, stop="tool_use", ask=False)
        rows.result(call["id"], colour)
        rows.reply(text(colour), ask=False)


def with_work_done_again(rows):
    begun(rows)
    asked = rows.typed("List them")
    for command, words in (("ls", "Listed."), ("ls -l", "Listed better.")):
        call, rows.last = rows.call("Bash", {"command": command}), asked["uuid"]
        rows.reply(call, stop="tool_use", ask=False)
        rows.result(call["id"], "one two")
        rows.reply(text(words), ask=False)


def with_a_prompt_in_the_middle_of_a_reply(rows):
    begun(rows)
    said, _ = rows.reply(text("I look at it."), rows.call("Bash", {"command": "ls"}), ask=False)
    rows.last = said["uuid"]
    rows.typed("Stop, do this")
    rows.reply(text("Done."), ask=False)


def with_a_branch_left_and_taken_again(rows):
    place, _, answered = begun(rows)
    rows.last = place
    rows.typed("Another question")
    rows.reply(text("Another answer."), ask=False)
    rows.last = answered["uuid"]
    rows.typed("Back to the second question")
    rows.reply(text("Third answer."), ask=False)


def with_equal_replies(rows):
    for words in ("Do it", "Do it again", "Once more"):
        rows.typed(words)
        rows.reply(text("Done."))


def with_copies_of_another_session(rows):
    other = "0f7e2c1a-aaaa-4bbb-8ccc-123456789abc"
    rows.plain("derived-from", v=1, sessions=[{"type": "claude_code_session", "id": other, "via": "branch"},
                                              {"type": "claude_code_session", "id": other[::-1], "via": "subprocess"}])
    begun(rows)
    for row in rows.lines:
        if row.get("uuid"):
            row["forkedFrom"] = {"sessionId": other, "messageUuid": row["uuid"]}
    rows.typed("New question")
    rows.reply(text("New answer."))


def with_a_pull_request_from_before_a_branch(rows):
    def note(number):
        rows.plain("pr-link", prNumber=number, prUrl=f"https://example.invalid/pull/{number}", prRepository="invented/place",
                   timestamp=rows.now())
        rows.plain("cost-state", totalCostUSD=number / 8)

    begun(rows)
    note(1)
    rows.reply(text("Opened."), ask=False)
    note(2)
    for row in rows.lines:
        if row.get("uuid"):
            row["forkedFrom"] = {"sessionId": "0f7e2c1a-aaaa-4bbb-8ccc-123456789abc", "messageUuid": row["uuid"]}
    rows.typed("New question")
    rows.reply(text("New answer."))
    note(3)


def with_a_compaction_that_keeps_rows_from_before_a_branch(rows):
    with_a_pull_request_from_before_a_branch(rows)
    linked = [row for row in rows.lines if row["type"] in ("user", "assistant")]
    rows.row("system", subtype="compact_boundary", content="Conversation compacted", logicalParentUuid=rows.last, isMeta=False,
             level="info", compactMetadata={"trigger": "auto", "preTokens": 90000})
    rows.lines[-1]["parentUuid"] = None
    rows.user("All of it in short", isCompactSummary=True, isVisibleInTranscriptOnly=True)
    for row in linked[-4:]:
        rows.lines.append({**row, "parentUuid": rows.last})
        rows.last = row["uuid"]
    rows.typed("And then?")
    rows.reply(text("Then nothing."), ask=False)


def with_work_from_before_a_branch(rows):
    """What the agent and the workflow did is with the other session, and one more agent goes on in this one."""
    notice = "<task-notification><task-id>{}</task-id><status>completed</status><result>{}</result></task-notification>"
    told = {"origin": {"kind": "task-notification"}, "promptSource": "system"}
    calls = {name: rows.call("Agent", {"description": name, "prompt": f"Look {name}"}) for name in ("early", "late")}
    flow = rows.call("Workflow", {"name": "invented-flow"})
    rows.typed("Use them all")
    rows.reply(*calls.values(), flow, stop="tool_use")
    for number, call in enumerate(calls.values()):
        rows.result(call["id"], "Started", toolUseResult={"status": "async_launched", "agentId": f"a{number}"})
    rows.result(flow["id"], "Launched", toolUseResult={"status": "async_launched", "runId": "wf_1-a", "taskId": "w1",
                                                       "workflowName": "invented-flow"})
    rows.reply(text("They run."))
    rows.plain("queue-operation", operation="enqueue", timestamp=rows.now(), content="Never seen by anybody")
    rows.user(notice.format("a0", "Nothing here"), **told)
    rows.user(notice.format("w1", "One thing found"), **told)
    rows.reply(text("Two are done."))
    for row in rows.lines:
        if row.get("uuid"):
            row["forkedFrom"] = {"sessionId": "0f7e2c1a-aaaa-4bbb-8ccc-123456789abc", "messageUuid": row["uuid"]}
    rows.typed("New question")
    rows.user(notice.format("a1", "Seen late"), **told)
    rows.reply(text("New answer."))


def with_calls_inside_a_call(rows):
    rows.typed("Use the program")
    program = rows.call("REPL", {"code": "await sh('ls')"})
    rows.reply(program, stop="tool_use")
    for number, failed in enumerate((False, True)):
        call = {"type": "tool_use", "id": f"repl_{number}", "name": "Bash", "input": {"command": f"ls {number}"}}
        rows.row("assistant", message={"id": rows.mint("msg_"), "model": "model-one", "role": "assistant",
                                       "content": [call], "stop_reason": "tool_use",
                                       "usage": {"input_tokens": 0, "output_tokens": 0}})
        rows.row("user", message={"role": "user", "content": [{"type": "tool_result", "tool_use_id": call["id"],
                                                               "content": f"Output {number}", "is_error": failed}]})
    rows.result(program["id"], "All done")
    rows.reply(text("Did it."))


def with_every_speaker(rows):
    rows.typed("Start")
    rows.reply(text("Started."))
    for kind in ("auto-continuation", "coordinator", "scheduled", "cron", "peer"):
        rows.user(f"Words of {kind}", origin={"kind": kind})
        rows.reply(text(f"Heard {kind}."))
    rows.user("From a program\nin two lines", promptSource="sdk")
    rows.reply(text("Heard."), text("Twice."))
    rows.user("Words that Claude Code added " * 20, isMeta=True)
    rows.reply(text("Done.\n\n  indented\tand   spaced\r\nend"))
    rows.user("[Request interrupted by user]")
    rows.typed("A long prompt with a space at its end " * 20)
    rows.reply(text("Done."))


def with_a_file_of_secrets_beside_other_files(rows):
    rows.typed("Read both")
    secret, notes = rows.call("Read", {"file_path": "/w/.env"}), rows.call("Bash", {"command": "cat notes"})
    rows.reply(secret, notes, stop="tool_use")
    rows.result(secret["id"], SECRET_FILE)
    rows.result(notes["id"], "Notes for everybody to read")
    rows.reply(text("Both read."))


def with_a_short_document(rows):
    data = base64.b64encode(b"%PDF-1.4\nshort").decode()
    rows.typed([text("Read this"), {"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                                                   "data": data}}])
    rows.reply(text("Read."))


def with_a_search_for_a_word_that_is_no_file(rows):
    rows.typed("Where is it used?")
    search = rows.call("Bash", {"command": "for name in Credential Token; do grep -n $name count.py | cut -c1-80; done"})
    rows.reply(search, stop="tool_use")
    rows.result(search["id"], "12:    seen: Counter[str] = Counter()\n13:    seen.update(words)")
    rows.reply(text("In two lines."))


def test_a_saved_output_that_was_sent_beside_a_file_of_secrets(person):
    def write(rows):
        rows.typed("Read both")
        secret, notes = rows.call("Read", {"file_path": "/w/.env"}), rows.call("Bash", {"command": "cat notes"})
        rows.reply(secret, notes, stop="tool_use")
        rows.result(secret["id"], SECRET_FILE)
        rows.result(notes["id"], "<persisted-output>\nOutput too large. Full output saved to: /w/tool-results/notes.txt\n\n"
                                 "Preview\n</persisted-output>")
        rows.reply(text("Both read."))
        rows.write_all()
        folder = person.transcript.with_suffix("") / "tool-results"
        folder.mkdir(parents=True)
        (folder / "notes.txt").write_text("Notes for everybody to read\n" * 40)

    person.writes(write)
    assert person.report()["faults"] == []


SESSIONS = (with_a_late_remark, with_a_reply_made_again, with_work_done_again, with_a_prompt_in_the_middle_of_a_reply,
            with_a_branch_left_and_taken_again, with_equal_replies, with_copies_of_another_session,
            with_a_pull_request_from_before_a_branch, with_a_compaction_that_keeps_rows_from_before_a_branch,
            with_work_from_before_a_branch, with_a_reply_made_again_twice,
            *map(with_a_reply_made_again_after, ("command", "midturn", "notification", "message")),
            with_calls_inside_a_call, with_every_speaker, with_a_file_of_secrets_beside_other_files,
            with_a_search_for_a_word_that_is_no_file, with_a_short_document)


@pytest.mark.parametrize("write", SESSIONS, ids=lambda write: write.__name__)
def test_a_session(write, person):
    person.writes(write)
    report = person.report()
    assert report["faults"] == [], json.dumps(report["faults"], indent=1)


def test_a_reply_that_stands_alone_names_what_it_answers(person):
    person.writes(with_a_reply_made_again_twice)
    person.records()
    page = person.stored() / "detail.html"
    changed, count = re.subn(r'(<p class="back">.*?>)Which colour\?', r"\1Which shape?", page.read_text(), count=1)
    page.write_text(changed)
    assert count and "static-link" in Oracle([person.transcript], person.stored()).report()["faults_by_code"]


def test_files_too_long_to_be_kept_whole(person):
    def write(rows):
        rows.typed("Count far")
        far = rows.call("Bash", {"command": "seq 9999999"})
        rows.reply(far, stop="tool_use")
        rows.result(far["id"], f"<persisted-output>\nOutput too large (68MB). Full output saved to: {beside}/tool-results/far.txt\n\n"
                               "Preview (first 2KB):\n1\n</persisted-output>")
        rows.reply(text("Counted."))

    beside = person.transcript.with_suffix("")
    person.writes(write)
    for name in ("tool-results/far.txt", "notes/nobody-names-it.txt"):
        (beside / name).parent.mkdir(parents=True)
        (beside / name).write_bytes(b"one and one\n" * 5_700_000)
    assert person.report()["faults"] == []
    page = person.stored() / "detail.html"
    page.write_bytes(page.read_bytes().replace(b"2 files of which only the start was kept", b""))
    assert "wrong-fact" in Oracle([person.transcript], person.stored()).report()["faults_by_code"]


@pytest.mark.parametrize("write", [with_a_pull_request_from_before_a_branch, with_work_from_before_a_branch,
                                   with_a_compaction_that_keeps_rows_from_before_a_branch], ids=lambda write: write.__name__)
def test_a_branch_that_was_written_anew(write, person):
    """Its facts stay what they were. A copied row says of itself that it is copied, but not in which state it was read."""
    person.writes(write)
    for number in range(2):
        person.records()
        lines = [json.loads(line) for line in person.transcript.read_text().splitlines()]
        person.transcript.write_text("".join(json.dumps({**row, "touched": number}) + "\n" for row in lines))
    faults = person.report()["faults_by_code"]
    assert not {code for code in faults if code.startswith(("static-", "wrong-")) and code not in ("wrong-order", "wrong-workflow-fact")}


def test_a_transcript_that_was_written_anew(person):
    person.writes(begun)
    person.records()
    person.writes(with_equal_replies)
    assert person.report()["faults"] == []


@pytest.mark.parametrize("before", ["The old tulip", "The old key sk-ant-api03-" + "aB3" * 31 + "AA"], ids=["plain", "masked"])
def test_a_result_that_was_written_anew(before, person):
    def write(rows):
        rows.typed("List the flowers")
        listing = rows.call("Bash", {"command": "ls"})
        rows.reply(listing, stop="tool_use")
        rows.result(listing["id"], before)
        rows.reply(text("Listed."))

    person.writes(write)
    person.records()
    person.transcript.write_bytes(person.transcript.read_bytes().replace(before.encode(), b"The new lily"))
    assert person.report()["faults"] == []
    person.damages("The new lily", "The old tulip")
    assert "result-text" in Oracle([person.transcript], person.stored()).report()["faults_by_code"]


def test_two_copies_of_a_session(person):
    """In the second copy every row stands one place earlier, so a place says nothing without its file."""
    def write(rows):
        rows.row("user", message={"role": "user", "content": "A question nobody sent"}, origin={"kind": "human"})
        rows.typed("Where are the beans?")
        rows.reply(text("Left."))

    person.writes(write)
    person.records()
    copy = person.project.with_name("other") / person.transcript.name
    copy.parent.mkdir()
    copy.write_bytes(person.transcript.read_bytes().split(b"\n", 1)[1])
    person.records()
    assert Oracle([person.transcript, copy], person.stored()).report()["faults"] == []
    unsent, sent, *_ = [node["id"] for _, node in Page(person.stored() / "detail.html").nodes()
                        if node["t"] == "turn" and node["branch"] == "live"]
    person.damages(f'{{"ref":"{sent}"}}', f'{{"ref":"{unsent}"}}')
    assert "request-text" in Oracle([person.transcript, copy], person.stored()).report()["faults_by_code"]


def test_a_transcript_that_went_on(person):
    invented.write_session(person.project)
    lines = person.transcript.read_bytes().splitlines(keepends=True)
    person.transcript.write_bytes(b"".join(lines[:60]))
    person.records()
    person.transcript.write_bytes(b"".join(lines))
    assert person.report()["faults"] == []
