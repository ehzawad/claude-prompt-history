"""The oracle must accept a correct page and object to every way of making it wrong that is tried here."""

from __future__ import annotations

import base64
import gzip
import json
import re
import shutil
from collections import defaultdict
from pathlib import Path

import pytest

import invented
import oracle
import reference
from rawsession import Session, body_digest, sent_form
from textmatch import hidden, hidden_in, too_much
from unpack import SCRIPT, SCRIPT_END, Page

SEGMENTS = re.compile(r'<script type="application/x-chronicle"[^>]*>[^<]*</script>\n?')


def redact(text: str) -> str:
    return text.replace(invented.SECRET, "[redacted:key]").replace(invented.ENV_FILE, "[redacted:sensitive-file]")


@pytest.fixture(scope="module")
def correct(tmp_path_factory) -> tuple[Path, Path]:
    folder = tmp_path_factory.mktemp("correct")
    transcript = invented.write_session(folder / invented.PROJECT)
    (folder / "out").mkdir()
    reference.build(transcript, folder / "out", redact, invented.old_rows())
    return transcript, folder / "out"


def read_nodes(out: Path) -> list[dict]:
    return [node for _, node in Page(out / "detail.html").nodes()]


def write_nodes(out: Path, nodes: list[dict], separate: bool = True) -> None:
    threads = defaultdict(list)
    for node in nodes:
        threads[node.get("thread") if separate else ""].append(json.dumps(node).encode())
    blocks = "".join(f'<script type="application/x-chronicle" data-seg="{number}">'
                     f"{base64.b64encode(gzip.compress(chr(10).encode().join(lines))).decode()}</script>\n"
                     for number, lines in enumerate(threads.values()))
    page = out / "detail.html"
    page.write_text(SEGMENTS.sub("", page.read_text()) + blocks)


def check(transcript: Path, out: Path) -> dict:
    return oracle.Oracle([transcript], out).report()


# Finding things in the page


def turn(nodes: list[dict], words: str, thread: str = "main") -> dict:
    return next(n for n in nodes if n["t"] == "turn" and n["thread"] == thread and words in json.dumps(n["body"]))


def step(nodes: list[dict], words: str, thread: str = "main") -> dict:
    return next(n for n in nodes if n["t"] == "step" and n["thread"] == thread and words in json.dumps(n["blocks"]))


def notice(nodes: list[dict], words: str) -> dict:
    return next(n for n in nodes if n["t"] == "notice" and words in json.dumps(n["body"]))


def call(nodes: list[dict], words: str) -> dict:
    return next(b for n in nodes if n["t"] == "step" and n["branch"] == "live" for b in n["blocks"]
                if b["t"] == "call" and words in json.dumps(b["input"]))


def block(nodes: list[dict], words: str) -> dict:
    return next(b for b in step(nodes, words)["blocks"] if words in b.get("text", ""))


def swap(first: dict, second: dict, key: str) -> None:
    first[key], second[key] = second[key], first[key]


def static(out: Path, old: str, new: str) -> None:
    page = out / "detail.html"
    content = page.read_text()
    assert old in content
    page.write_text(content.replace(old, new))


FAULTS = {}


def fault(*codes: str):
    """Register a way to damage a correct page and the findings of which at least one must name it."""
    def register(damage):
        FAULTS[damage.__name__] = (damage, codes)
        return damage
    return register


@fault("prompt-missing")
def dropped_prompt(nodes, out):
    nodes.remove(turn(nodes, "Edit it and use"))


@fault("prompt-missing")
def dropped_midturn_prompt(nodes, out):
    nodes.remove(turn(nodes, "Also count them"))


@fault("prompt-missing")
def dropped_image_only_prompt(nodes, out):
    nodes.remove(next(n for n in nodes if n["t"] == "turn" and n["body"] and "file" in n["body"][0]))


@fault("prompt-missing")
def dropped_slash_command(nodes, out):
    nodes.remove(turn(nodes, "/version"))


@fault("prompt-missing")
def dropped_agent_task(nodes, out):
    nodes.remove(turn(nodes, "Look deeper", "a-a2222222222222222"))


@fault("prompt-missing")
def dropped_old_prompt(nodes, out):
    nodes.remove(turn(nodes, "An old prompt"))


@fault("prompt-missing")
def dropped_row_of_a_vanished_file(nodes, out):
    nodes.remove(turn(nodes, "whose file is gone", "a-a6666666666666666"))


@fault("notice-missing")
def dropped_unknown_attachment(nodes, out):
    nodes.remove(notice(nodes, "attachment type nobody"))


@fault("notice-missing")
def dropped_unknown_row_type(nodes, out):
    nodes.remove(notice(nodes, "row type nobody"))


@fault("notice-missing")
def dropped_unreadable_row(nodes, out):
    nodes.remove(notice(nodes, "cut o"))


@fault("queued-prompt-missing")
def dropped_undelivered_prompt(nodes, out):
    nodes.remove(notice(nodes, "Never delivered"))


@fault("turn-invented")
def undelivered_prompt_shown_as_turn(nodes, out):
    node = notice(nodes, "Never delivered")
    node.update(t="turn", origin="typed", branch="live")


@fault("queue-label")
def undelivered_prompt_not_labelled(nodes, out):
    notice(nodes, "Never delivered")["kind"] = "message"


@fault("reply-row-missing")
def dropped_step(nodes, out):
    nodes.remove(step(nodes, "All read."))


@fault("reply-row-missing")
def dropped_step_of_an_agent(nodes, out):
    nodes.remove(step(nodes, "Three deeper", "a-a2222222222222222"))


@fault("unanswered-request-missing")
def dropped_unanswered_request(nodes, out):
    nodes.remove(next(n for n in nodes if n["t"] == "step" and not n["blocks"]))


@fault("reply-text")
def dropped_reply_text(nodes, out):
    node = step(nodes, "I will look at both")
    node["blocks"].remove(block(nodes, "I will look at both"))


@fault("note-text")
def dropped_note(nodes, out):
    node = step(nodes, "Two calls will do")
    node["blocks"].remove(block(nodes, "Two calls will do"))


@fault("reply-text")
def note_and_reply_exchanged(nodes, out):
    swap(block(nodes, "Two calls will do"), block(nodes, "I will look at both"), "t")


@fault("call-missing")
def dropped_call(nodes, out):
    node = step(nodes, "picture.png")
    node["blocks"].remove(call(nodes, "picture.png"))


@fault("result-missing")
def dropped_result(nodes, out):
    call(nodes, "picture.png")["result"] = None


@fault("text-beside-result-missing")
def dropped_text_beside_a_result(nodes, out):
    call(nodes, "invented-skill")["result"]["body"].pop()


@fault("result-of-another-call")
def swapped_results(nodes, out):
    swap(call(nodes, "ls --key"), call(nodes, "picture.png"), "result")


@fault("result-text", "result-invented")
def swapped_result_bodies(nodes, out):
    swap(call(nodes, "ls --key")["result"], call(nodes, "picture.png")["result"], "body")


@fault("result-invented")
def result_for_a_call_without_one(nodes, out):
    call(nodes, "answer\": 0")["result"]["body"].append({"text": "Completed without problems"})


@fault("counted-twice")
def result_text_repeated(nodes, out):
    call(nodes, "ls --key")["result"]["body"] *= 2


@fault("wrong-error-flag")
def error_shown_as_success(nodes, out):
    call(nodes, "ls --key")["result"]["error"] = False


@fault("wrong-agent")
def swapped_agents(nodes, out):
    swap(call(nodes, "Count the files"), call(nodes, "Go on alone"), "agent")


@fault("wrong-agent")
def dropped_agent_link(nodes, out):
    call(nodes, "Look deeper")["agent"] = None


@fault("wrong-agent")
def invented_agent_link(nodes, out):
    call(nodes, "cat big")["agent"] = "a-a1111111111111111"


@fault("wrong-workflow")
def dropped_workflow_link(nodes, out):
    call(nodes, "invented-flow")["workflow"] = None


@fault("wrong-workflow")
def agent_listed_under_another_workflow(nodes, out):
    static(out, "id='w-wf_12345678-abc'", "id='w-wf_99999999-fff' data-run='wf_12345678-abc'")


@fault("counted-twice")
def duplicated_step(nodes, out):
    node = step(nodes, "All read.")
    nodes.append({**node, "id": node["id"][:-1]})


@fault("counted-twice")
def duplicated_prompt(nodes, out):
    node = turn(nodes, "Run the workflow")
    nodes.insert(nodes.index(node), {**node, "id": node["id"][:-1]})


@fault("counted-twice")
def delivered_prompt_also_shown_as_queued(nodes, out):
    node, source = notice(nodes, "Never delivered"), turn(nodes, "Also count them")
    path, row = source["src"][0]
    nodes.append({**node, "id": "n-second", "src": [[path, row - 2]], "body": source["body"], "at": None})


@fault("counted-twice")
def duplicated_call(nodes, out):
    node = step(nodes, "cat big")
    node["blocks"].append({**call(nodes, "cat big"), "id": "c-again"})


@fault("prompts-merged")
def merged_prompts(nodes, out):
    first, second = turn(nodes, "Edit it and use"), turn(nodes, "Use two agents")
    nodes.remove(second)
    first["src"] += second["src"]
    first["body"] += second["body"]


@fault("reply-text")
def cut_reply(nodes, out):
    block(nodes, "The answer that stayed.")["text"] = "The answer that"


@fault("reply-text")
def cut_reply_with_ellipsis(nodes, out):
    block(nodes, "The answer that stayed.")["text"] = "The answer that..."


@fault("prompt-text")
def cut_prompt(nodes, out):
    turn(nodes, "A summary of all")["body"][0]["text"] = "A summary of"


@fault("result-text")
def cut_result(nodes, out):
    call(nodes, "ls --key")["result"]["body"][0]["text"] = "Exit code 1"


@fault("notice-text")
def cut_notice(nodes, out):
    part = notice(nodes, "The folder is")["body"][0]
    part["text"] = part["text"].replace("/invented/place", "/invented")


@fault("call-input")
def cut_input(nodes, out):
    call(nodes, "Look deeper")["input"]["prompt"] = "Look"


@fault("call-input")
def dropped_input_field(nodes, out):
    del call(nodes, "ls --key")["input"]["description"]


@fault("call-wire-input")
def dropped_wire_input(nodes, out):
    call(nodes, "old_string")["wire"] = None


@fault("prompt-text")
def text_silently_removed_around_a_marker(nodes, out):
    turn(nodes, "the key is")["body"][0]["text"] = "Please list the key is [redacted:key]"


@fault("wrong-origin")
def compaction_summary_shown_as_typed(nodes, out):
    turn(nodes, "A summary of all")["origin"] = "typed"


@fault("wrong-origin")
def notification_shown_as_typed(nodes, out):
    turn(nodes, "Done alone")["origin"] = "typed"


@fault("wrong-origin")
def midturn_prompt_shown_as_typed(nodes, out):
    turn(nodes, "Also count them")["origin"] = "typed"


@fault("wrong-origin")
def agent_task_shown_as_typed(nodes, out):
    turn(nodes, "Look deeper", "a-a2222222222222222")["origin"] = "typed"


@fault("shown-as-notice")
def prompt_shown_as_notice(nodes, out):
    turn(nodes, "Run the workflow").update(t="notice", kind="user")


@fault("image-missing")
def dropped_image(nodes, out):
    call(nodes, "picture.png")["result"]["body"].pop()


@fault("image-missing")
def swapped_images(nodes, out):
    picture = next(n for n in nodes if n["t"] == "turn" and n["body"] and "file" in n["body"][0])
    other = call(nodes, "picture.png")["result"]["body"]
    picture["body"][0], other[1] = other[1], picture["body"][0]


@fault("file-missing")
def deleted_image_file(nodes, out):
    next((out / "files").glob("*.png")).unlink()


@fault("file-changed")
def altered_image_file(nodes, out):
    path = next((out / "files").glob("*.png"))
    path.write_bytes(path.read_bytes()[:-1] + b"?")


@fault("file-type")
def wrong_image_type(nodes, out):
    call(nodes, "picture.png")["result"]["body"][1]["media"] = "image/jpeg"


@fault("wrong-thread")
def agent_step_in_the_main_thread(nodes, out):
    step(nodes, "Seven files", "a-a1111111111111111")["thread"] = "main"


@fault("wrong-thread")
def two_agents_exchanged(nodes, out):
    names = {"a-a1111111111111111": "a-a2222222222222222", "a-a2222222222222222": "a-a1111111111111111"}
    for node in nodes:
        node["thread"] = names.get(node.get("thread"), node.get("thread"))


@fault("wrong-turn")
def step_under_another_prompt(nodes, out):
    step(nodes, "All read.")["turn"] = turn(nodes, "Please list")["id"]


@fault("wrong-branch")
def rewound_prompt_shown_as_live(nodes, out):
    turn(nodes, "taken back later")["branch"] = "live"


@fault("wrong-branch", "wrong-total")
def rewound_step_counted_as_live(nodes, out):
    step(nodes, "An answer nobody kept")["branch"] = "live"


@fault("wrong-branch")
def inherited_prefix_shown_as_live(nodes, out):
    turn(nodes, "Use two agents", "a-a3333333333333333")["branch"] = "live"


@fault("turn-invented", "wrong-branch", "prompt-text", "unrelated-row")
def old_prompt_shown_as_live(nodes, out):
    turn(nodes, "An old prompt")["branch"] = "live"


@fault("wrong-usage")
def changed_usage(nodes, out):
    step(nodes, "All read.")["usage"]["output_tokens"] += 1


@fault("wrong-usage")
def invented_usage(nodes, out):
    step(nodes, "All read.")["usage"]["reasoning_tokens"] = 12


@fault("wrong-usage")
def dropped_usage(nodes, out):
    step(nodes, "All read.")["usage"] = None


@fault("static-total-missing")
def wrong_total_in_the_facts(nodes, out):
    static(out, "<b>683</b>", "<b>684</b>")


@fault("notice-invented")
def invented_notice_text(nodes, out):
    notice(nodes, "The folder is")["body"].append({"text": "Everything went well"})


@fault("block-invented")
def invented_reply(nodes, out):
    step(nodes, "All read.")["blocks"].append({"t": "text", "text": "Nothing was wrong."})


@fault("turn-invented")
def invented_turn(nodes, out):
    node = turn(nodes, "Run the workflow")
    nodes.append({**node, "id": "t-00000000", "src": [[node["src"][0][0], 1]], "body": [{"text": "Never said"}]})


@fault("source-row-missing")
def source_row_out_of_range(nodes, out):
    turn(nodes, "Run the workflow")["src"][0][1] = 99999


@fault("source-row-missing")
def node_without_a_source(nodes, out):
    notice(nodes, "The folder is")["src"] = []


@fault("request-invented")
def unrecorded_request_shown_as_verified(nodes, out):
    step(nodes, "API Error")["request"] = {"status": "verified", "added": []}


@fault("request-status")
def open_request_without_a_reason(nodes, out):
    step(nodes, "All read.")["request"]["status"] = "unresolved"


@fault("request-text")
def verified_request_without_its_text(nodes, out):
    step(nodes, "I will look at both")["request"]["added"] = []


def once_more(nodes: list[dict]) -> list[dict]:
    """What the request that sent the whole conversation again says it added."""
    return step(nodes, "All of it once more.")["request"]["added"]


def place(nodes: list[dict], node: dict) -> int:
    return once_more(nodes).index({"ref": node["id"]})


@fault("request-text")
def reply_missing_from_a_request(nodes, out):
    del once_more(nodes)[place(nodes, step(nodes, "I will look at both"))]


@fault("request-text")
def result_missing_from_a_request(nodes, out):
    del once_more(nodes)[place(nodes, call(nodes, "picture.png"))]


@fault("request-text")
def prompt_missing_from_a_request(nodes, out):
    del once_more(nodes)[place(nodes, turn(nodes, "Edit it and use"))]


@fault("request-text")
def own_reply_missing_from_the_next_request(nodes, out):
    node = step(nodes, "I will look at both")
    step(nodes, "There are two files.")["request"]["added"].remove({"ref": node["id"]})


@fault("request-text", "request-text-invented")
def request_refers_to_another_step(nodes, out):
    once_more(nodes)[place(nodes, step(nodes, "All read."))]["ref"] = step(nodes, "One page.")["id"]


@fault("request-text", "request-text-invented")
def request_refers_to_another_result(nodes, out):
    once_more(nodes)[place(nodes, call(nodes, "ls --key"))]["ref"] = call(nodes, "cat big")["id"]


@fault("request-text", "request-text-invented")
def request_refers_to_the_call_instead_of_the_reply(nodes, out):
    once_more(nodes)[place(nodes, step(nodes, "cat big"))]["ref"] = call(nodes, "cat big")["id"]


@fault("request-text", "request-text-invented")
def request_refers_to_the_same_words_in_another_thread(nodes, out):
    added = step(nodes, "Count the files")["request"]["added"]
    assert added[-1] == {"ref": turn(nodes, "Use two agents")["id"]}
    added[-1]["ref"] = turn(nodes, "Use two agents", "a-a3333333333333333")["id"]


@fault("request-text")
def result_sent_in_other_words_shown_as_a_reference(nodes, out):
    added = once_more(nodes)
    added[added.index({"text": "The paper is one page, as it was sent."})] = {"ref": call(nodes, "invalid/paper")["id"]}


@fault("request-order")
def request_in_another_order(nodes, out):
    added = once_more(nodes)
    added.append(added.pop(place(nodes, step(nodes, "All read."))))


@fault("request-text-invented")
def request_lists_a_message_twice(nodes, out):
    at = place(nodes, step(nodes, "All read."))
    once_more(nodes).insert(at, {"ref": step(nodes, "All read.")["id"]})


@fault("request-text-invented")
def request_lists_a_rewound_prompt(nodes, out):
    at = place(nodes, turn(nodes, "This prompt replaced it"))
    once_more(nodes).insert(at, {"ref": turn(nodes, "taken back later")["id"]})


@fault("request-names-older-copy")
def request_names_an_earlier_reminder_with_the_same_words(nodes, out):
    first, second = (n["id"] for n in nodes if n["t"] == "notice" and "comes twice" in str(n["body"]))
    added = step(nodes, "One page.")["request"]["added"]
    added[added.index({"ref": second})] = {"ref": first}


@fault("request-text-invented")
def request_lists_a_result_as_text_and_in_its_call(nodes, out):
    added = once_more(nodes)
    added.insert(place(nodes, call(nodes, "invented-skill")), {"text": "Loaded"})


@fault("request-text-invented")
def request_with_an_invented_text(nodes, out):
    once_more(nodes).append({"text": "Nobody sent this"})


@fault("broken-reference")
def request_refers_to_nothing(nodes, out):
    once_more(nodes)[0]["ref"] = "t-nowhere"


@fault("request-text")
def one_of_several_joined_reminders_missing(nodes, out):
    once_more(nodes).remove({"ref": notice(nodes, "A second reminder")["id"]})


@fault("request-text")
def new_tool_not_shown(nodes, out):
    added = once_more(nodes)
    added.remove(next(item for item in added if "A tool that came later" in item.get("text", "")))


@fault("request-text")
def new_effort_not_shown(nodes, out):
    added = once_more(nodes)
    added.remove(next(item for item in added if "output_config" in item.get("text", "")))


@fault("request-text")
def words_around_a_midturn_prompt_not_shown(nodes, out):
    del turn(nodes, "Also count them")["sent"]


@fault("sent-text", "request-text")
def words_around_a_midturn_prompt_cut(nodes, out):
    part = turn(nodes, "Also count them")["sent"][0]
    part["text"] = part["text"][:-30]


@fault("sent-invented")
def words_around_a_midturn_prompt_invented(nodes, out):
    turn(nodes, "Also count them")["sent"].append({"text": "Nobody sent this"})


@fault("text-nowhere")
def workflow_log_not_shown(nodes, out):
    node = notice(nodes, "took a while")
    node["body"][0]["text"] = node["body"][0]["text"].replace("The first part took a while", "")


@fault("text-nowhere")
def workflow_run_file_not_shown(nodes, out):
    nodes.remove(notice(nodes, "found one invented thing"))


@fault("saved-output")
def quoted_message_taken_for_a_saved_output(nodes, out):
    call(nodes, "cat notes")["result"]["saved"] = {**call(nodes, "cat big")["result"]["saved"]}


@fault("saved-output")
def fetched_file_not_linked(nodes, out):
    call(nodes, "invalid/paper")["result"]["saved"] = None


@fault("wrong-branch")
def notice_on_another_branch(nodes, out):
    notice(nodes, "The folder is")["branch"] = "rewound"


@fault("source-row-missing")
def source_without_its_project(nodes, out):
    node = turn(nodes, "Run the workflow")
    node["src"][0][0] = node["src"][0][0].split("/", 1)[1]


@fault("wrong-system-or-tools")
def wrong_tool_set(nodes, out):
    next(n for n in nodes if n["t"] == "shape")["tools"].pop()


@fault("wrong-request-params")
def wrong_request_params(nodes, out):
    step(nodes, "All read.")["request"]["params"]["max_tokens"] = 5


@fault("wrong-request-change")
def restart_not_shown(nodes, out):
    step(nodes, "Going on.")["request"]["reset"] = False


@fault("over-redaction")
def whole_reply_hidden(nodes, out):
    block(nodes, "I will look at both")["text"] = "[redacted:key]"


@fault("over-redaction")
def lines_hidden_together(nodes, out):
    turn(nodes, "/look")["body"][0]["text"] = "<command-name>/lo[redacted:key]again</command-args>"


@fault("static-prompt-missing")
def prompt_missing_from_the_static_part(nodes, out):
    static(out, "Run the workflow", "")


@fault("static-reply-missing")
def reply_missing_from_the_static_part(nodes, out):
    static(out, "Both agents are done.", "")


@fault("static-agent-missing")
def agent_missing_from_the_static_part(nodes, out):
    static(out, "<li id='a-a2222222222222222'>agent</li>", "")


@fault("wrong-time")
def wrong_time(nodes, out):
    turn(nodes, "Run the workflow")["at"] = "2030-01-02T04:04:05.000Z"


@fault("wrong-model")
def wrong_model(nodes, out):
    step(nodes, "All read.")["model"] = "model-two"


@fault("wrong-stop-reason")
def wrong_stop_reason(nodes, out):
    step(nodes, "All read.")["stop"] = "max_tokens"


@fault("wrong-duration")
def wrong_duration(nodes, out):
    call(nodes, "ls --key")["ms"] = 99


@fault("wrong-permission")
def wrong_permission(nodes, out):
    call(nodes, "ls --key")["permission"] = "reject"


@fault("wrong-tool")
def wrong_tool_name(nodes, out):
    call(nodes, "ls --key")["tool"] = "Read"


@fault("block-order")
def blocks_out_of_order(nodes, out):
    step(nodes, "I will look at both")["blocks"].reverse()


@fault("wrong-order")
def steps_out_of_order(nodes, out):
    first, second = step(nodes, "All read."), step(nodes, "The answer that stayed.")
    a, b = nodes.index(first), nodes.index(second)
    nodes[a], nodes[b] = second, first


@fault("saved-output")
def saved_output_not_linked(nodes, out):
    call(nodes, "cat big")["result"]["saved"] = None


@fault("saved-output")
def swept_output_shown_as_complete(nodes, out):
    result = call(nodes, "cat swept")["result"]
    result["saved"] = {**call(nodes, "cat big")["result"]["saved"]}
    call(nodes, "cat big")["result"]["saved"] = None


@fault("id-used-twice")
def two_nodes_with_one_id(nodes, out):
    turn(nodes, "Run the workflow")["id"] = turn(nodes, "Edit it and use")["id"]


@fault("unstable-id")
def id_not_from_the_source(nodes, out):
    turn(nodes, "Run the workflow")["id"] = "t-17"


@fault("node-type-unknown")
def unknown_node_type(nodes, out):
    nodes.append({"t": "summary", "id": "x-1", "thread": "main"})


@pytest.fixture
def copied(correct, tmp_path) -> tuple[Path, Path]:
    transcript, out = correct
    shutil.copytree(out, tmp_path / "out")
    return transcript, tmp_path / "out"


def test_correct_page_is_accepted(correct):
    report = check(*correct)
    assert report["faults"] == []
    page = report["page"]
    assert {key: value for key, value in page.items() if key.startswith(("origin", "turn", "step"))} == {
        "origin:typed": 11, "origin:midturn": 1, "origin:command": 2, "origin:notification": 3, "origin:peer": 1,
        "origin:coordinator": 6, "origin:compaction": 1, "turn:live": 21, "turn:rewound": 1, "turn:inherited": 1,
        "turn:old": 2, "step:live": 24, "step:rewound": 1, "step:inherited": 1, "step:old": 1}
    assert (page["call"], page["result"], page["result:error"], page["image"]) == (16, 16, 1, 2)
    assert (page["call:agent"], page["call:workflow"], page["note"], page["saved output"]) == (3, 1, 1, 2)
    assert report["usage"]["output_tokens"] == 22 * 31 + 1
    assert (report["exceptions"]["saved_output_already_deleted"], page["request:verified"]) == (1, 24)
    assert report["redaction"]["sensitive-file"]["times"] == 1


@pytest.mark.parametrize("name", FAULTS)
def test_fault_is_caught(name, copied):
    damage, codes = FAULTS[name]
    transcript, out = copied
    nodes = read_nodes(out)
    before = json.dumps(nodes)
    damage(nodes, out)
    if json.dumps(nodes) != before:
        write_nodes(out, nodes)
    assert set(codes) <= set(check(transcript, out)["faults_by_code"]) if len(codes) == 1 \
        else set(codes) & set(check(transcript, out)["faults_by_code"])


def test_there_are_enough_faults():
    assert len(FAULTS) >= 25


def test_rewriting_the_nodes_alone_changes_nothing(copied):
    transcript, out = copied
    write_nodes(out, read_nodes(out))
    assert check(transcript, out)["faults"] == []


def test_fields_outside_the_specification_are_reported(copied):
    transcript, out = copied
    nodes = read_nodes(out)
    turn(nodes, "Run the workflow")["heading"] = "Something new"
    write_nodes(out, nodes)
    report = check(transcript, out)
    assert report["gaps"]["field_not_in_the_specification:turn.heading"] == 1
    assert "Something new" not in json.dumps(report)


def test_threads_mixed_in_one_segment(copied):
    transcript, out = copied
    write_nodes(out, read_nodes(out), separate=False)
    assert check(transcript, out)["faults_by_code"] == {"segment-mixes-threads": 1}


def test_damaged_segment(copied):
    transcript, out = copied
    content = (out / "detail.html").read_bytes()
    start = SCRIPT.search(content, content.index(b"x-chronicle") - 40).end()
    end = SCRIPT_END.search(content, start).start()
    (out / "detail.html").write_bytes(content[:start] + content[start:end // 2] + content[end:])
    assert "page-unreadable" in check(transcript, out)["faults_by_code"]


def edit_record(out: Path, change) -> None:
    path = out / "record.jsonl.gz"
    lines = gzip.decompress(path.read_bytes()).decode().splitlines()
    path.write_bytes(gzip.compress("\n".join(change(lines)).encode()))


def test_record_that_lost_a_row_or_its_end(copied):
    transcript, out = copied
    edit_record(out, lambda lines: [line for n, line in enumerate(lines) if n != 40][:-1])
    codes = check(transcript, out)["faults_by_code"]
    assert {"record-unreadable", "page-of-another-record"} <= codes.keys()


def test_record_without_one_event(copied):
    transcript, out = copied
    dropped = []

    def drop(lines: list[str]) -> list[str]:
        dropped.append(next(line for line in lines if '"k": "event"' in line and '"n": 9,' in line))
        return [line for line in lines if line is not dropped[0]]

    edit_record(out, drop)
    assert check(transcript, out)["faults_by_code"]["record-row-missing"] == 1


def test_file_the_record_never_listed(correct, tmp_path):
    transcript, out = correct
    shutil.copytree(transcript.parent, tmp_path / invented.PROJECT)
    late = tmp_path / invented.PROJECT / invented.SESSION / "subagents/agent-a7777777777777777.jsonl"
    late.write_text(json.dumps({"type": "user", "uuid": "1", "message": {"role": "user", "content": "Unseen"}}) + "\n")
    codes = check(tmp_path / invented.PROJECT / transcript.name, out)["faults_by_code"]
    assert {"source-not-captured", "prompt-missing"} <= codes.keys()


def test_rows_written_after_the_capture_are_not_expected(correct, tmp_path):
    transcript, out = correct
    shutil.copytree(transcript.parent, tmp_path / invented.PROJECT)
    with open(tmp_path / invented.PROJECT / transcript.name, "a") as handle:
        handle.write(json.dumps({"type": "user", "uuid": "1", "message": {"role": "user", "content": "Later"}}) + "\n")
    assert check(tmp_path / invented.PROJECT / transcript.name, out)["faults"] == []


def test_verified_needs_a_matching_digest(correct, tmp_path):
    """The page repeats what a wrong source would claim; only the oracle's own rebuild can object."""
    transcript, _ = correct
    shutil.copytree(transcript.parent, tmp_path / invented.PROJECT)
    changed = tmp_path / invented.PROJECT / transcript.name
    changed.write_bytes(changed.read_bytes().replace(b'"max_tokens": 1000', b'"max_tokens": 1001', 1))
    (tmp_path / "out").mkdir()
    reference.build(changed, tmp_path / "out", redact)
    nodes = read_nodes(tmp_path / "out")
    open_requests = [n for n in nodes if n["t"] == "step" and n["request"]["status"] == "unresolved"]
    assert len(open_requests) == 1
    open_requests[0]["request"]["status"] = "verified"
    write_nodes(tmp_path / "out", nodes)
    assert check(changed, tmp_path / "out")["faults_by_code"] == {"request-status": 1}


def test_capture_that_ended_inside_a_row(correct, tmp_path):
    """The page shows the captured part of the row, also after the rest of the row was written."""
    transcript, _ = correct
    shutil.copytree(transcript.parent, tmp_path / invented.PROJECT)
    growing = tmp_path / invented.PROJECT / transcript.name
    whole = json.dumps({"type": "mode", "mode": "a mode", "sessionId": invented.SESSION}).encode() + b"\n"
    before = growing.read_bytes()
    growing.write_bytes(before + whole[:30])
    (tmp_path / "out").mkdir()
    reference.build(growing, tmp_path / "out", redact, invented.old_rows())
    assert check(growing, tmp_path / "out")["faults"] == []
    growing.write_bytes(before + whole)
    assert check(growing, tmp_path / "out")["faults"] == []


TASK = f"tmp/{invented.PROJECT}/{invented.SESSION}/tasks/b77.output"


def with_background_task(correct, tmp_path, printed: str, before: str = "", after: str = "") -> tuple[Path, Path]:
    """The session with a call whose result only says in words that its output goes to a file."""
    transcript, _ = correct
    shutil.copytree(transcript.parent, tmp_path / invented.PROJECT)
    changed = tmp_path / invented.PROJECT / transcript.name
    said = b"Command running in background with ID: b77. Output is being written to: /tmp/x/tasks/b77.output. Wait."
    said = json.dumps(before + said.decode() + after).encode()
    changed.write_bytes(changed.read_bytes().replace(b'"content": "Launched"', b'"content": ' + said, 1))
    task = tmp_path / TASK
    task.parent.mkdir(parents=True)
    task.write_text(printed)
    (tmp_path / "out").mkdir()
    return changed, task


def test_background_output_named_only_in_the_text(correct, tmp_path):
    changed, task = with_background_task(correct, tmp_path, "")
    reference.build(changed, tmp_path / "out", redact, extra_files=[task])
    assert oracle.Oracle([changed], tmp_path / "out", extra_files=[task]).report()["faults"] == []
    nodes = read_nodes(tmp_path / "out")
    call(nodes, "invented-flow")["result"]["saved"] = None
    nodes.append({"t": "notice", "id": "n-task", "thread": "files", "kind": "output", "at": None, "branch": "live",
                  "src": [[TASK, 1]], "body": []})
    write_nodes(tmp_path / "out", nodes)
    codes = oracle.Oracle([changed], tmp_path / "out", extra_files=[task]).report()["faults_by_code"]
    assert codes == {"saved-output": 1}


def test_background_output_named_below_what_was_printed_so_far(correct, tmp_path):
    changed, task = with_background_task(correct, tmp_path, "All of it", "The first lines\n",
                                         "\nSession cwd remains /tmp/x; directory changes do not apply.")
    reference.build(changed, tmp_path / "out", redact, extra_files=[task])
    assert oracle.Oracle([changed], tmp_path / "out", extra_files=[task]).report()["faults"] == []


@pytest.mark.parametrize("before, after", [("It once said: ", ""), ("", "\nAnd then it went on with something else")])
def test_quoted_background_message_is_no_link(correct, tmp_path, before, after):
    changed, task = with_background_task(correct, tmp_path, "All of it", before, after)
    reference.build(changed, tmp_path / "out", redact, extra_files=[task])
    codes = oracle.Oracle([changed], tmp_path / "out", extra_files=[task]).report()["faults_by_code"]
    assert codes == {"saved-output": 1, "saved-file-missing": 1}


def test_prompt_from_a_program(correct, tmp_path):
    """The specification has no word for it yet, so it is counted. To call it typed is a fault."""
    transcript, _ = correct
    shutil.copytree(transcript.parent, tmp_path / invented.PROJECT)
    changed = tmp_path / invented.PROJECT / transcript.name
    old = b'"origin": {"kind": "human"}, "promptSource": "typed"'
    assert old in changed.read_bytes()
    changed.write_bytes(changed.read_bytes().replace(old, b'"promptSource": "sdk"', 1))
    (tmp_path / "out").mkdir()
    reference.build(changed, tmp_path / "out", redact)
    report = check(changed, tmp_path / "out")
    assert (report["faults"], report["gaps"]) == ([], {"origin_not_in_the_specification:sdk": 1})
    nodes = read_nodes(tmp_path / "out")
    next(node for node in nodes if node.get("origin") == "sdk")["origin"] = "typed"
    write_nodes(tmp_path / "out", nodes)
    assert check(changed, tmp_path / "out")["faults_by_code"] == {"wrong-origin": 1}


def test_background_output_that_only_the_record_still_has(correct, tmp_path):
    changed, task = with_background_task(correct, tmp_path, "")
    task.unlink()
    reference.build(changed, tmp_path / "out", redact, {TASK: {1: "Printed before it was swept"}})
    codes = check(changed, tmp_path / "out")["faults_by_code"]
    assert codes == {"saved-output": 1, "saved-file-missing": 1}
    nodes = read_nodes(tmp_path / "out")
    nodes.append({"t": "notice", "id": "n-task", "thread": "files", "kind": "output", "at": None, "branch": "old",
                  "src": [[TASK, 1]], "body": [{"text": "Printed before it was swept"}]})
    call(nodes, "invented-flow")["result"]["saved"] = {"file": "n-task", "bytes": 27, "complete": True}
    write_nodes(tmp_path / "out", nodes)
    assert check(changed, tmp_path / "out")["faults"] == []


def test_row_type_without_a_notice_may_not_hide_a_sentence(correct, tmp_path):
    transcript, _ = correct
    shutil.copytree(transcript.parent, tmp_path / invented.PROJECT)
    changed = tmp_path / invented.PROJECT / transcript.name
    with open(changed, "a") as handle:
        for words in ("Go on after the sum\u2026", "Go on after the summary", "short label",
                      "Words that stand nowhere else"):
            handle.write("\n" + json.dumps({"type": "last-prompt", "lastPrompt": words}))
    (tmp_path / "out").mkdir()
    reference.build(changed, tmp_path / "out", redact)
    faults = check(changed, tmp_path / "out")["faults"]
    assert [(found["code"], found["type"], found["characters"]) for found in faults] == [
        ("text-nowhere", "last-prompt", 29)]


def test_background_output(correct, tmp_path):
    """Output of a background command is a source outside the session folder, and must be reachable from its call."""
    transcript, _ = correct
    shutil.copytree(transcript.parent, tmp_path / invented.PROJECT)
    changed = tmp_path / invented.PROJECT / transcript.name
    changed.write_bytes(changed.read_bytes().replace(b'"content": "Edited"}]}', b'"content": "Edited"}]}, '
                                                     b'"toolUseResult": {"backgroundTaskId": "b77"}', 1))
    task = tmp_path / invented.PROJECT / invented.SESSION / "tasks/b77.output"
    task.parent.mkdir(parents=True)
    task.write_text("Printed in the background")
    (tmp_path / "out").mkdir()
    built = reference.build(changed, tmp_path / "out", redact, extra_files=[task])
    assert oracle.Oracle([changed], tmp_path / "out", extra_files=[task]).report()["faults"] == []
    assert check(changed, tmp_path / "out")["gaps"]["saved_output_only_the_capture_saw"] == 1
    nodes = read_nodes(tmp_path / "out")
    call(nodes, "old_string")["result"]["saved"] = None
    write_nodes(tmp_path / "out", nodes)
    codes = oracle.Oracle([changed], tmp_path / "out", extra_files=[task]).report()["faults_by_code"]
    assert codes == {"saved-output": 1, "saved-file-missing": 1}
    assert built.session.sources[TASK].kind == "side"


def test_command_may_be_shown_as_it_was_typed(copied):
    transcript, out = copied
    nodes = read_nodes(out)
    turn(nodes, "/look")["body"] = [{"text": "/look twice &amp; again"}]
    write_nodes(out, nodes)
    static(out, "/look&lt;/command-name&gt;\n&lt;command-args&gt;", "/look ")
    report = check(transcript, out)
    assert (report["faults"], report["exceptions"]["command_shown_as_typed"]) == ([], 1)


def test_reply_that_launched_a_fork_counts_once_under_either_label(copied):
    transcript, out = copied
    nodes = read_nodes(out)
    node = next(n for n in nodes if n["t"] == "step" and n["branch"] == "inherited")
    node.update(branch="live", id=node["id"].split("-a-")[0] + "x")
    write_nodes(out, nodes)
    assert check(transcript, out)["faults"] == []


def test_journal_result_that_differs_from_the_agent_needs_a_notice(correct, tmp_path):
    transcript, _ = correct
    shutil.copytree(transcript.parent, tmp_path / invented.PROJECT)
    journal = next((tmp_path / invented.PROJECT).rglob("journal.jsonl"))
    journal.write_text(journal.read_text().replace("says so", "says no", 1))
    (tmp_path / "out").mkdir()
    changed = tmp_path / invented.PROJECT / transcript.name
    reference.build(changed, tmp_path / "out", redact)
    assert check(changed, tmp_path / "out")["faults_by_code"] == {"journal-result-missing": 1}


def test_reports_hold_no_session_text(copied, tmp_path, capsys):
    transcript, out = copied
    nodes = read_nodes(out)
    for name in ("dropped_prompt", "cut_reply", "swapped_result_bodies", "invented_notice_text", "cut_input"):
        FAULTS[name][0](nodes, out)
    write_nodes(out, nodes)
    assert oracle.main([str(transcript), str(out), "--json", str(tmp_path / "report.json"), "--jobs", "1"]) == 1
    written = capsys.readouterr().out + (tmp_path / "report.json").read_text()
    assert written.count("prompt-missing") >= 2
    for words in ("Edit it", "answer that", "such folder", "Everything went", "deeper", "Invented title", "zz-"):
        assert words not in written


def test_accepted_page_exits_with_zero(correct, capsys):
    transcript, out = correct
    assert oracle.main([str(transcript), str(out), "--jobs", "2"]) == 0
    assert capsys.readouterr().out.startswith("PASS")


def test_parallel_results_are_not_a_rewind(correct):
    session = Session([correct[0]])
    rows = session.sources[f"{invented.PROJECT}/{correct[0].name}"].rows
    assert sum(row.branch == "rewound" for row in rows if row.want == "result") == 0
    assert sum(row.branch == "rewound" for row in rows if row.want == "turn") == 1


@pytest.mark.parametrize("shown, source, expected", [
    ("same", "same", []),
    ("same", "other", None),
    ("a [redacted:key] c", "a bb c", [("key", "bb")]),
    ("a [redacted:key] c", "a bb d", None),
    ("a [redacted:key]", "a bb c", [("key", "bb c")]),
    ("[redacted:key] and [redacted:url]", "x and y and z", [("key", "x"), ("url", "y and z")]),
    ("[redacted:key]", "[redacted:key]", []),
    ("ab[redacted:key]ba", "aba", None),
    ("cut", "cut short", None),
    ("lone \ufffd", "lone \ud800", []),
])
def test_text_comparison(shown, source, expected):
    assert hidden(shown, source) == expected


def test_value_comparison():
    assert hidden_in({"password": "[redacted:name]"}, {"password": 1234}) == [("name", "1234", True)]
    assert hidden_in({"a": [1, True]}, {"a": [1, 1]}) is None
    assert hidden_in({"a": 1}, {"a": 1, "b": 2}) is None
    assert hidden_in(["x"], ["x", "y"]) is None


def test_long_hidden_text_is_suspicious_unless_it_is_a_key_or_a_secret_file():
    key = "-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----"
    assert not too_much(key, True, "")
    assert not too_much(invented.ENV_FILE, True, "before\n" + invented.ENV_FILE)
    assert too_much("one line\nand another", False, "")
    assert too_much("a whole reply of words", True, "")
    assert not too_much("one-token", True, "")


def test_digest_with_cache_marks():
    body = {"system": "Rules", "model": "m"}
    messages = [{"role": "user", "content": "Hello"}]
    marks = [{"path": ["system", 0], "value": {"type": "e"}}, {"path": ["messages", 0, "content", 0], "value": 1}]
    whole = {"model": "m", "system": [{"type": "text", "text": "Rules", "cache_control": {"type": "e"}}],
             "messages": [{"role": "user", "content": [{"type": "text", "text": "Hello", "cache_control": 1}]}]}
    assert body_digest(body, [sent_form(message) for message in messages], marks) == invented.digest(whole)
