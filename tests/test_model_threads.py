"""Turns, steps, calls and branches of one transcript."""
import json

import pytest

from chronicle import facts
from chronicle.branches import Link, rewound, turns_above
from tests.support import sessions
from tests.support.models import calls, derive, named, of, said
from tests.support.sessions import call, image, text


@pytest.fixture
def home(tmp_path):
    return sessions.Home(tmp_path)


@pytest.fixture
def out(tmp_path):
    return tmp_path / "out"


# --- Who spoke ---

def origins(session, thread="main"):
    return [(turn["origin"], said(turn)) for turn in of(session, "turn", thread)]


def test_who_spoke_comes_from_the_fields_of_a_row(home, out):
    main = home.session().main
    main.prompt("Water the beans")
    main.prompt("<task-notification>pasted by the user</task-notification>")
    main.notification("b1")
    main.prompt("Hello from next door", origin="peer")
    main.prompt("Weed the path", origin="coordinator")
    main.prompt("Water again", origin="task-notification", turnOrigin="cron")
    main.prompt("Fired", origin="auto-continuation")
    main.linked("user", message={"role": "user", "content": "No fields at all"})
    main.prompt("Summary", isCompactSummary=True)
    assert [origin for origin, _ in origins(derive(home, out))] == [
        "typed", "typed", "notification", "peer", "coordinator", "notification", "other", "typed", "compaction"]


@pytest.mark.parametrize("fields, origin", [
    ({"origin": {"kind": "task-notification", "subkind": "scheduled-trigger"}}, "schedule"),
    ({"origin": {"kind": "task-notification", "subkind": "peer-send-message"}}, "peer"),
    ({"turnOrigin": "scheduled_task"}, "schedule"),
    ({"promptSource": "sdk", "turnOrigin": "sdk"}, "sdk"),
    ({"promptSource": "sdk"}, "sdk"),
    ({"promptSource": "sdk", "origin": {"kind": "human"}}, "typed"),
])
def test_prompts_that_were_not_typed_here(home, out, fields, origin):
    home.session().main.linked("user", message={"role": "user", "content": "Go"}, **fields)
    assert origins(derive(home, out)) == [(origin, "Go")]


def test_a_prompt_typed_while_claude_works_is_a_turn(home, out):
    main = home.session().main
    main.prompt("Plant peas")
    main.midturn("In short rows")
    main.reminder("<task-notification>", "queued_command", prompt="done", commandMode="task-notification")
    session = derive(home, out)
    assert origins(session) == [("typed", "Plant peas"), ("midturn", "In short rows"), ("notification", "done")]
    assert of(session, "notice") == []


def test_what_claude_was_sent_around_a_prompt_is_kept(home, out):
    main = home.session().main
    main.prompt("Plant peas")
    main.midturn("In short rows")
    main.notification("b1", midturn=True)
    main.linked("attachment", attachment={"type": "queued_command", "prompt": "Hurry", "origin": {"kind": "peer"}},
                rendered=[{"content": "A neighbour wrote: Hurry"}, {"content": "Answer the neighbour"}])
    typed, midturn, told, peer = of(derive(home, out), "turn")
    assert said(midturn) == "In short rows"
    assert said(midturn["sent"]) == (
        "<system-reminder>\nThe user sent a message while you were working:\nIn short rows\n</system-reminder>")
    assert (said(peer), said(peer["sent"])) == ("Hurry", "A neighbour wrote: Hurry\nAnswer the neighbour")
    assert "sent" not in typed and "sent" not in told  # nothing but the tags came with it


def test_a_queue_entry_without_a_turn_is_no_turn(home, out):
    main = home.session().main
    main.queued("Plant peas")
    main.prompt("Plant peas")
    main.queued("Water them")
    main.queued("Water them")
    session = derive(home, out)
    assert origins(session) == [("typed", "Plant peas")]
    lost = of(session, "notice")
    assert [(notice["kind"], said(notice)) for notice in lost] == [("queued, delivery unknown", "Water them")] * 2


def test_an_entry_queued_and_removed_counts_once(home, out):
    main = home.session().main
    main.queued("Water them")
    main.note("queue-operation", operation="dequeue", timestamp=main.session.now(), content="Water them")
    assert len(of(derive(home, out), "notice")) == 1


def test_images_alone_and_slash_commands_are_prompts(home, out):
    main = home.session().main
    main.command("/model", "small", "Model set")
    main.prompt([image()])
    main.queued("/model small")
    session = derive(home, out)
    command, picture = of(session, "turn")
    assert (command["origin"], picture["origin"]) == ("command", "typed")
    part, = picture["body"]
    assert (part["media"], part["file"][:6]) == ("image/png", "files/")
    assert [notice["kind"] for notice in of(session, "notice")] == ["local_command"]


def test_text_that_no_one_said_is_a_notice(home, out):
    main = home.session().main
    main.prompt("Skill text", isMeta=True, origin=None)
    main.linked("user", isMeta=True, invokedSkill="prune", message={"role": "user", "content": "How to prune"})
    main.linked("user", interruptedMessageId="m", message={"role": "user", "content": "[Request interrupted]"})
    main.linked("user", queueTranscriptOnly=True, origin={"kind": "task-notification"},
                message={"role": "user", "content": "Done"})
    main.reminder("Beds changed", "edited_text_file")
    main.linked("system", subtype="away_summary", content="You were away")
    main.linked("system", subtype="turn_duration", durationMs=5)
    main.linked("system", subtype="api_error", error={"message": "No connection"}, retryAttempt=1)
    main.note("brand-new-row", value="kept")
    session = derive(home, out)
    assert [notice["kind"] for notice in of(session, "notice")] == [
        "meta", "skill", "interrupted", "notification, not sent", "edited_text_file", "away_summary", "api_error",
        "brand-new-row"]
    assert "No connection" in said(of(session, "notice")[-2])
    assert "kept" in said(of(session, "notice")[-1])
    assert of(session, "turn") == []


def test_the_long_form_of_what_was_sent_shorter_is_kept(home, out):
    main = home.session().main
    main.prompt("Go")
    whole = "- dig: Dig a bed.\n- rake: Rake a bed, slowly and in rows"
    main.reminder("Skills:\n- dig: Dig a bed.\n- rake: Rake a bed…", "skill_listing", contentWithoutServedSkills=whole)
    main.reminder("Skills:\n- dig: Dig a bed.", "skill_listing", contentWithoutServedSkills="- dig: Dig a bed.")
    shorter, same = of(derive(home, out), "notice", kind="skill_listing")
    assert "slowly" not in said(shorter) and shorter["unsent"] == [{"text": "- rake: Rake a bed, slowly and in rows"}]
    assert "unsent" not in same


def test_the_tools_that_a_command_allowed_are_a_notice(home, out):
    main = home.session().main
    main.command("/water")
    main.linked("attachment", attachment={"type": "command_permissions", "allowedTools": ["Bash(hose *)"],
                                          "disallowedTools": ["Write"]})
    main.linked("attachment", attachment={"type": "command_permissions", "allowedTools": []})
    session = derive(home, out)
    notice, = of(session, "notice")
    assert notice["kind"] == "command_permissions"
    assert json.loads(said(notice)) == {"allowedTools": ["Bash(hose *)"], "disallowedTools": ["Write"]}


# --- Steps ---

def test_a_step_is_every_block_of_one_message(home, out):
    main = home.session().main
    main.prompt("Look")
    ls, = main.reply(main.thinking("First the beds."), main.thinking(), "Looking.", call("Bash", command="ls"),
                     usage={"input_tokens": 5, "output_tokens": 7, "cache_read_input_tokens": None}, effort="high")
    main.result(ls, "north")
    main.reply("One bed.")
    session = derive(home, out)
    first, second = of(session, "step")
    assert [block["t"] for block in first["blocks"]] == ["note", "reasoning", "text", "call"]
    assert (first["effort"], first["stop"], first["model"]) == ("high", "tool_use", sessions.MODEL)
    assert first["usage"] == {"input_tokens": 5, "output_tokens": 7}
    assert len(first["src"]) == 5  # the request and four rows
    assert first["turn"] == second["turn"] == of(session, "turn")[0]["id"]
    assert second["request"]["status"] == "verified"


def test_a_session_without_requests_groups_by_message(home, out):
    sessions.small(home, requests=False)
    session = derive(home, out)
    assert [step["request"] for step in of(session, "step")] == [{"status": "not recorded"}] * 2
    assert [len(step["blocks"]) for step in of(session, "step")] == [2, 1]


def test_a_request_without_an_answer_is_kept(home, out):
    main = home.session().main
    main.prompt("Plant")
    main.reply(answered=False, effort="low")
    main.reply("Planted.")
    lost, step = of(derive(home, out), "step")
    assert (lost["blocks"], lost["usage"], lost["stop"], lost["effort"]) == ([], None, None, "low")
    assert lost["request"]["status"] == "verified" and lost["model"] == sessions.MODEL
    assert step["request"]["removed"] == 0


def test_an_error_that_claude_code_wrote_itself_is_a_notice(home, out):
    main = home.session().main
    for error in (True, False):
        main.linked("assistant", isApiErrorMessage=error, message={
            "model": "<synthetic>", "id": main.session.uuid(), "role": "assistant", "content": [text("Overloaded")],
            "usage": {"input_tokens": 0, "output_tokens": 0}})
    session = derive(home, out)
    assert [notice["kind"] for notice in of(session, "notice")] == ["API error", "synthetic reply"]
    assert of(session, "step") == []


def test_unknown_blocks_are_shown_as_json(home, out):
    main = home.session().main
    main.prompt([{"type": "hologram", "size": 3}])
    main.reply({"type": "server_tool_use", "id": "srvtoolu_1", "name": "web_search", "input": {"query": "peas"}},
               {"type": "web_search_tool_result", "tool_use_id": "srvtoolu_1", "content": [text("Peas are green")]},
               {"type": "hologram", "size": 4})
    session = derive(home, out)
    assert json.loads(said(of(session, "turn")[0])) == {"type": "hologram", "size": 3}
    search, other = of(session, "step")[0]["blocks"]
    assert (search["tool"], said(search)) == ("web_search", "Peas are green")
    assert json.loads(other["text"]) == {"type": "hologram", "size": 4}


# --- Calls and results ---

def test_results_join_the_call_they_answer(home, out):
    main = home.session().main
    main.prompt("Look")
    north, south, east = main.reply(call("Bash", command="ls north", wire={"command": "ls  north"}),
                                    call("Bash", command="ls south"), call("Bash", command="ls east"))
    main.result(south, "peas", structured={"durationMs": 40})
    main.result(north, "Exit code 1", error=True, toolDenialKind="user",
                decision={"decision": "reject", "source": "user"})
    made = list(calls(derive(home, out)))
    assert [said(one) if one["result"] else None for one in made] == ["Exit code 1", "peas", None]
    assert [one["result"] and one["result"]["error"] for one in made] == [True, False, None]
    assert (made[0]["input"], made[0]["wire"]) == ({"command": "ls north"}, {"command": "ls  north"})
    assert made[1]["wire"] is None
    assert made[0]["permission"] == {"decision": "reject", "source": "user", "denial": "user"}
    assert [one["ms"] for one in made] == [None, 40, None]
    assert made[2]["permission"] is None


def test_the_same_call_id_in_two_replies_joins_by_the_row_that_made_it(home, out):
    main = home.session().main
    main.prompt("Look")
    first, = main.reply(sessions.Call("Bash", {"command": "ls a"}, id="toolu_same"))
    second, = main.reply(sessions.Call("Bash", {"command": "ls b"}, id="toolu_same"))
    main.result(second, "b")
    main.result(first, "a")
    assert [(one["input"]["command"], said(one)) for one in calls(derive(home, out))] == [("ls a", "a"), ("ls b", "b")]


def test_time_of_a_call_from_its_start(home, out):
    main = home.session().main
    main.prompt("Look")
    ls, = main.reply(call("Bash", command="ls"))
    main.started(ls)
    main.result(ls, "north")
    session = derive(home, out)
    assert [one["ms"] for one in calls(session)] == [2000]
    assert session.rows["start of a call"] == 1


def test_what_claude_code_noted_beside_a_result(home, out):
    main = home.session().main
    main.prompt("Go")
    hunk = {"oldStart": 4, "oldLines": 2, "newStart": 4, "newLines": 2, "lines": [" bed", "-dry", "+wet"]}

    def result(made, **structured):
        main.result(made, "done", structured=structured)

    looked, raked, lost, plain, moved, stamped, copied = main.reply(
        call("Bash", command="grep -c wet bed"), call("Bash", command="./rake"), call("Bash", command="./dig"),
        call("Edit", file_path="/bed", old_string="dry\nold", new_string="wet\nnew"),
        call("Edit", file_path="/bed", old_string="dry", new_string="wet", replace_all=True),
        call("Write", file_path="/note", content="Plant beans\n"), call("Write", file_path="/copy", content="Plant beans\n"))
    result(looked, returnCodeInterpretation="No matches found", exitMeaning="no_match", stdout="", interrupted=False)
    result(raked, hiddenRunFailure="other", bashEditDiff={
        "files": [{"filePath": "/bed", "hunks": [hunk]}], "changedFiles": ["/bed", "/far"], "createdFiles": ["/far"], "moreFiles": 1})
    result(lost, bashEditDiff={"files": [], "moreFiles": 0, "unavailable": True})
    result(plain, filePath="/bed", structuredPatch=[hunk])
    result(moved, filePath="/bed", structuredPatch=[{**hunk, "lines": ["-a dry row", "+a wet row"]}])
    result(stamped, type="create", filePath="/note", content="kept: yes\nPlant beans\n", structuredPatch=[])
    result(copied, type="create", filePath="/copy", content="Plant beans\n", structuredPatch=[])
    results = [one["result"] for one in calls(derive(home, out))]
    assert [one.get("notes") for one in results] == [
        {"returnCodeInterpretation": "No matches found", "exitMeaning": "no_match"}, {"hiddenRunFailure": "other"},
        {"bashEditDiff": "unavailable"}, None, None, None, None]
    assert [one.get("changes") for one in results] == [
        None, [{"path": "/bed", "state": "changed", "text": "@@ -4,2 +4,2 @@\n bed\n-dry\n+wet"},
               {"path": "/far", "state": "created", "text": ""}],
        None, None, [{"path": "/bed", "state": "changed", "text": "@@ -4,2 +4,2 @@\n-a dry row\n+a wet row"}],
        [{"path": "/note", "state": "created", "text": "+kept: yes\n+Plant beans"}], None]


def test_a_result_without_a_call_and_a_second_result_are_notices(home, out):
    main = home.session().main
    main.prompt("Look")
    ls, = main.reply(call("Bash", command="ls"))
    main.result(ls, "north")
    main.result(ls, "again")
    main.result(sessions.Call("Bash", {}, id="toolu_unseen"), "from nowhere")
    session = derive(home, out)
    assert [(notice["kind"], said(notice)) for notice in of(session, "notice")] == [
        ("another result", "again"), ("result without its call", "from nowhere")]


def test_text_beside_a_result_is_not_lost(home, out):
    main = home.session().main
    main.prompt("Look")
    ls, = main.reply(call("Bash", command="ls"))
    row = main.result(ls, "north")
    main.linked("user", message={"role": "user", "content": [*row["message"]["content"], text("And hurry")]})
    session = derive(home, out)
    assert ("beside a result", "And hurry") in [(one["kind"], said(one)) for one in of(session, "notice")]


def test_a_call_may_have_no_name(home, out):
    main = home.session().main
    main.prompt("Look")
    ls, = main.reply(call("", command="ls"))
    main.result(ls, "north")
    made, = calls(derive(home, out))
    assert (made["tool"], said(made)) == (None, "north")


def test_calls_made_by_code_are_inside_the_repl_call(home, out):
    main = home.session().main
    main.prompt("Count")
    repl, = main.reply(call("REPL", code="for bed in beds: read(bed)"))
    inner, = main.reply(sessions.Call("Read", {"file_path": "north"}, id="repl_1"))
    main.result(inner, "one row")
    coded, = main.reply(sessions.Call("Read", {"file_path": "south"}, id="toolu_cc_2"))
    main.result(coded, "two rows")
    main.result(repl, "3 rows")
    session = derive(home, out)
    step, = of(session, "step")
    outer, = step["blocks"]
    assert (outer["tool"], said(outer)) == ("REPL", "3 rows")
    assert [(one["tool"], said(one)) for one in outer["calls"]] == [("Read", "one row"), ("Read", "two rows")]


@pytest.mark.parametrize("ended", ["by its result", "by the next prompt"])
def test_a_call_after_the_code_ended_is_a_step_of_its_own(home, out, ended):
    main = home.session().main
    main.prompt("Count")
    repl, = main.reply(call("REPL", code="read(bed)"))
    if ended == "by its result":
        main.result(repl, "1 row")
    else:
        main.prompt("Stop that")
    later, = main.reply(sessions.Call("Read", {"file_path": "south"}, id="repl_7"))
    main.result(later, "two rows")
    session = derive(home, out)
    first, second = of(session, "step")
    assert "calls" not in first["blocks"][0] and second["usage"]
    assert [(one["tool"], said(one)) for one in second["blocks"]] == [("Read", "two rows")]


def test_a_result_of_code_without_its_call_stays_a_notice(home, out):
    main = home.session().main
    main.prompt("Count")
    repl, = main.reply(call("REPL", code="read(bed)"))
    main.result(sessions.Call("Read", {}, id="repl_9"), "one row")
    main.result(repl, "1 row")
    session = derive(home, out)
    assert [said(notice) for notice in of(session, "notice")] == ["one row"]


# --- Outputs saved in files ---

def test_a_saved_output_is_kept_whole(home, out):
    main = home.session().main
    main.prompt("Read the log")
    kept, lost = main.reply(call("Bash", command="cat log"), call("Bash", command="cat old"))
    main.persisted(kept, "drip\n" * 9000)
    main.persisted(lost, "drop\n" * 3000, keep=False)
    session = derive(home, out)
    whole, gone = (one["result"]["saved"] for one in calls(session))
    assert said(named(session, whole["file"])) == "drip\n" * 9000
    assert (whole["bytes"], whole["complete"]) == (45000, True)
    assert gone == {"file": None, "bytes": 15000, "complete": False}
    assert list(calls(session))[1]["result"]["body"][-1]["text"] == "drop\n" * 3000  # what the transcript still had


def test_output_of_a_background_command(home, out):
    session = home.session()
    session.main.prompt("Water")
    water, lost = session.main.reply(call("Bash", command="water"), call("Bash", command="spray"))
    for made, task in ((water, "b1"), (lost, "b2")):
        session.main.result(made, "Running", structured={"backgroundTaskId": task})
    session.task_output("b1", "dripping\n")
    session.task_output("b3", "nobody asked\n")
    session = derive(home, out)
    saved = [one["result"]["saved"] for one in calls(session)]
    assert said(named(session, saved[0]["file"])) == "dripping\n"
    assert saved[1] == {"file": None, "bytes": None, "complete": False}
    assert [(notice["kind"], said(notice)) for notice in of(session, "notice", "files")] == [
        ("background output", "nobody asked\n")]


def test_output_of_a_monitor(home, out):
    session = home.session()
    session.main.prompt("Watch")
    kept, lost, socket, refused, task = session.main.reply(
        call("Monitor", command="tail -f log"), call("Monitor", command="tail -f old"),
        call("Monitor", ws={"url": "wss://example.invalid"}), call("Monitor", command="tail"), call("TaskUpdate", taskId="1"))
    for made, name in ((kept, "b1"), (lost, "b2"), (socket, "b3")):
        session.main.result(made, f"Monitor started (task {name}, timeout 60000ms).",
                            structured={"taskId": name, "timeoutMs": 60000, "persistent": False})
    session.main.result(refused, "No", error=True, structured={})
    session.main.result(task, "Updated", structured={"success": True, "taskId": "1"})
    session.task_output("b1", "a drop\n")
    session = derive(home, out)
    kept, *others = (one["result"]["saved"] for one in calls(session))
    assert said(named(session, kept["file"])) == "a drop\n"
    # A socket has no command whose output a file could hold.
    assert others == [{"file": None, "bytes": None, "complete": False}, None, None, None]
    assert facts.compute(session)["missing"]["saved outputs that are gone"] == 1


def test_an_output_that_was_replaced_keeps_its_old_text(home, out):
    session = home.session()
    session.main.prompt("Water")
    water, = session.main.reply(call("Bash", command="water"))
    session.main.result(water, "Running", structured={"backgroundTaskId": "b1"})
    names = set()
    for output in ("dripping", "pouring"):
        session.task_output("b1", output)
        model = derive(home, out)
        names |= {one["result"]["saved"]["file"] for one in calls(model)}
    assert len(names) == 1
    made, = calls(model)
    assert said(named(model, made["result"]["saved"]["file"])) == "pouring"
    assert [(said(one), one["branch"]) for one in of(model, "notice", "files")] == [("dripping", "old")]


def test_a_path_that_output_merely_mentions_is_no_saved_output(home, out):
    main = home.session().main
    main.prompt("Search")
    water, grep, read, cat, fetch, found, line, wide = main.reply(
        call("Bash", command="water"), call("Bash", command="grep -r saved"), call("Read", file_path="/notes"),
        call("Bash", command="cat notes"), call("WebFetch", url="https://example.test"), call("Grep", pattern="saved"),
        call("Read", file_path="/notes", limit=1), call("WebFetch", url="https://example.test/wide"))
    main.persisted(water, "a drop\n" * 9000)
    said = main.rows[-1]["message"]["content"][0]["content"]
    place = main.rows[-1]["toolUseResult"]["persistedOutputPath"]
    main.result(grep, f"notes: {said}", structured={})
    main.result(read, f"1\tFull output saved to: {place}\n2\t[Binary content (application/pdf, 1KB) also saved to {place}]\n3\t", structured={})
    main.result(cat, said, structured={"stdout": said, "stderr": ""})
    main.result(fetch, f"A page about [Binary content (application/pdf) saved to {place}] and more", structured={})
    fetched = f"[Binary content (application/pdf, 1KB) also saved to {place}]"
    main.result(found, f"3:{fetched}", structured={})
    main.result(line, f"1\t{fetched}", structured={})
    main.result(wide, f"The page ends with {fetched}", structured={})
    kept, *others = (one["result"]["saved"] for one in calls(derive(home, out)))
    assert (kept["file"][:2], kept["complete"], others) == ("n-", True, [None] * 7)


def test_a_line_that_only_webfetch_writes_is_a_quotation_everywhere_else(home, out):
    main = home.session().main
    main.prompt("Look")
    place = main.session.write("tool-results/other.txt", "of another call")
    for tool in ("Bash", "Grep", "mcp__shed__look"):
        main.result(*main.reply(call(tool)), f"[Binary content (application/pdf, 1KB) also saved to {place}]",
                    structured={})
    assert [one["result"]["saved"] for one in calls(derive(home, out))] == [None] * 3


@pytest.mark.parametrize("tool, said", [
    ("Bash", "<persisted-output>\nOutput too large (9KB). Full output saved to: {}\n\nPreview (first 2KB):\ndrop\n</persisted-output>"),
    ("mcp__shed__look", "Error: result (90,000 characters across 9 lines) exceeds maximum allowed tokens. Output has been saved to {}."
                        "\nFormat: text"),
    ("WebFetch", "Two pots.\n\n[Binary content (application/pdf, 1KB) also saved to {}]\n"),
])
def test_a_result_that_says_where_the_rest_was_saved_leads_to_it(home, out, tool, said):
    session = home.session()
    session.main.prompt("Look")
    made, lost = session.main.reply(call(tool), call(tool))
    place = session.write("tool-results/mcp-shed-1.txt", "twelve pots")
    session.main.result(made, said.format(place), structured={})
    session.main.result(lost, said.format(place.with_name("mcp-shed-2.txt")), structured={})
    model = derive(home, out)
    kept, gone = (one["result"]["saved"] for one in calls(model))
    assert (named(model, kept["file"])["body"], gone["file"], gone["complete"]) == ([{"text": "twelve pots"}], None, False)


# --- Branches ---

def test_a_rewound_branch_is_kept_and_labelled(home, out):
    main = home.session().main
    main.prompt("Plan")
    main.reply("Planned.")
    dead = main.prompt("Paint it red")
    main.reply("Red.")
    main.rewind(dead)
    main.prompt("Paint it green")
    main.reply("Green.")
    session = derive(home, out)
    assert [(said(one), one["branch"]) for one in (*of(session, "turn"), *of(session, "step"))] == [
        ("Plan", "live"), ("Paint it red", "rewound"), ("Paint it green", "live"),
        ("Planned.", "live"), ("Red.", "rewound"), ("Green.", "live")]


def branches(session):
    return {said(one): one["branch"] for one in session.nodes if one["t"] != "shape"}


@pytest.mark.parametrize("kind", ["a remark", "a notification that Claude Code noted no answer to"])
def test_a_late_row_of_an_earlier_branch_takes_nothing_along(home, out, kind):
    main = home.session().main
    main.prompt("Plan")
    main.reply("Planned.")
    dead = main.prompt("Paint it red")
    main.reply("Red.")
    red = main.parent
    main.rewind(dead)
    main.prompt("Paint it green")
    main.reply("Green.")
    green = main.parent
    if kind == "a remark":
        main.linked("system", subtype="informational", content="Late words", parent=red)
    else:
        main.linked("user", parent=red, message={"role": "user", "content": "Late words"}, origin={"kind": "task-notification"})
        main.note("last-prompt", lastPrompt="Paint it green", leafUuid=green)
    found = branches(derive(home, out))
    assert found == {"Plan": "live", "Planned.": "live", "Paint it red": "rewound", "Red.": "rewound",
                     "Paint it green": "live", "Green.": "live", "Late words": "rewound"}


@pytest.mark.parametrize("noted", [True, False])
def test_a_branch_that_was_left_for_an_earlier_one_is_rewound(home, out, noted):
    main = home.session().main
    main.prompt("One")
    main.reply("First.")
    first = main.parent, main.context[:]
    main.prompt("Two")
    main.reply("Second.")
    second = main.parent, main.context[:]
    main.parent, main.context = first
    main.prompt("Aside")
    main.reply("Beside it.")
    main.parent, main.context = second
    main.prompt("Back")
    main.reply("Here again.")
    if noted:
        main.note("last-prompt", lastPrompt="Back", leafUuid=main.parent)
    session = derive(home, out)
    assert branches(session) == {"One": "live", "First.": "live", "Two": "live", "Second.": "live", "Aside": "rewound",
                                 "Beside it.": "rewound", "Back": "live", "Here again.": "live"}
    assert facts.compute(session)["prompts"] == 3


def test_what_was_typed_while_claude_worked_was_sent_wherever_its_row_hangs(home, out):
    main = home.session().main
    main.prompt("Look")
    first, second = main.reply(call("Bash", command="a"), call("Bash", command="b"))
    main.result(first, "a")
    beside = main.parent
    main.result(second, "b")
    last = main.parent
    main.linked("attachment", parent=beside, attachment={"type": "queued_command", "prompt": "And c", "commandMode": "prompt"})
    main.parent = last
    main.reply("Done.")
    session = derive(home, out)
    assert branches(session)["And c"] == "live" and answers(session)["Done."] == ("And c", "live")


def test_a_reply_that_was_made_again_counts_once(home, out):
    main = home.session().main
    question = main.prompt("Plan")
    context = main.context[:]
    main.result(main.reply(call("Bash", command="first"))[0], "tulips")
    main.parent, main.context = question["uuid"], context
    main.reply("Second plan.")
    session = derive(home, out)
    first, second = of(session, "step")
    assert (first["branch"], first["blocks"][0]["input"]["command"], second["branch"]) == ("rewound", "first", "live")
    assert facts.compute(session)["steps"] == 1


def test_an_error_before_the_reply_is_no_reply_that_was_made_again(home, out):
    main = home.session().main
    question = main.prompt("Plan")
    main.linked("assistant", isApiErrorMessage=True, message={
        "model": "<synthetic>", "id": "e1", "role": "assistant", "content": [text("Overloaded")]})
    main.parent = question["uuid"]
    main.reply("Planned.")
    assert branches(derive(home, out)) == {"Plan": "live", "Overloaded": "live", "Planned.": "live"}


def test_parts_of_a_reply_on_two_branches_are_told_apart(home, out):
    """The user may go back to a prompt, and Claude Code may write a part of a kept reply again behind the new one."""
    main = home.session().main
    main.prompt("Plan")
    dead = main.prompt("Paint")
    main.reply("Red.", "Blue.")
    first, second = main.rows[-2:]
    main.rewind(dead)
    main.prompt("Paint again")
    main.linked("assistant", **{key: second[key] for key in ("message", "requestId", "requestRef")})
    session = derive(home, out)
    assert [(said(step), step["branch"]) for step in of(session, "step")] == [("Red.\nBlue.", "rewound"), ("Blue.", "live")]
    assert first["message"]["id"] == second["message"]["id"] and facts.compute(session)["steps"] == 1


def test_parallel_results_are_no_branches(home, out):
    main = home.session().main
    main.prompt("Look")
    a, b, c = main.reply(call("Bash", command="a"), call("Bash", command="b"), call("Bash", command="c"))
    for made in (c, a, b):
        main.result(made, made.input["command"])
    main.reply("Done.")
    session = derive(home, out)
    assert {node["branch"] for node in session.nodes} == {"live"}


def test_file_order_wins_over_parents_and_times(home, out):
    main = home.session().main
    first = main.prompt("One")
    main.linked("user", parent="nobody", at=sessions.START, message={"role": "user", "content": "Two"})
    main.linked("user", parent=first["uuid"], message={"role": "user", "content": "Three"})
    assert [said(turn) for turn in of(derive(home, out), "turn")] == ["One", "Two", "Three"]


@pytest.mark.parametrize("links, expected", [
    ([], set()),
    ([Link("a", "a", True)], set()),
    ([Link("a", "b", True), Link("b", "a", True)], set()),
    ([Link("a", None, True), Link("b", "a", True), Link("c", "b", False), Link("d", "a", True)], {1, 2}),
    ([Link("a", None, True), Link("b", "a", False), Link("c", "a", False)], set()),
    ([Link("a", None, True), Link("b", None, True)], {0}),
    ([Link("a", None, True), Link("b", "gone", True), Link("c", "a", True)], set()),
    ([Link("a", None, True), Link("a", None, True), Link("b", "a", False)], set()),
    ([Link("a", None, True), Link("b", "torn", True)], set()),
    ([Link("a", None, True), Link("b", "a", True), Link("c", "a", True), Link("d", "torn", False)], {1}),
    ([Link("a", None, True), Link("b", "a", True), Link("c", "a", True), Link("d", "b", False)], {1, 3}),
    ([Link("a", None, True), Link("b", "a", False, "m"), Link("c", "a", False, "n")], {1}),
    ([Link("a", None, True), Link("b", "a", False, "m"), Link("c", "a", False, "m")], set()),
    ([Link("a", None, True), Link("b", "a", False, "m"), Link("c", "b", False), Link("d", "a", False, "n"),
      Link("e", "c", False)], {1, 2, 4}),
    # The user took the first branch up again, so the second one was left.
    ([Link("a", None, True), Link("b", "a", True), Link("c", "a", True), Link("d", "b", True)], {2}),
    ([Link("a", None, True), Link("b", "a", False), Link("c", "b", True), Link("d", "a", False, "m")], {2}),
    # Nobody knows where a branch began that names a lost row, and it says nothing about the others.
    ([Link("a", None, True), Link("b", "gone", True), Link("c", "b", False, "m"), Link("d", "a", True)], set()),
    ([Link("a", None, True), Link("b", "a", False, "m"), Link("c", "a", False), Link("d", "gone", False)], set()),
])
def test_rewound_links(links, expected):
    assert rewound(links) == expected


@pytest.mark.parametrize("noted, expected", [
    (None, {2}), ((4, "c"), {1, 3}), ((4, "d"), {2}), ((4, "nobody"), {2}), ((3, "c"), {2}), ((4, "a"), {2}), ((0, "a"), {2}),
])
def test_the_leaf_that_claude_code_noted_says_which_branch_is_live(noted, expected):
    links = [Link("a", None, True), Link("b", "a", True), Link("c", "a", True), Link("d", "b", True)]
    assert rewound(links, noted) == expected


def test_what_follows_the_leaf_that_was_noted_too_early_is_live():
    links = [Link("a", None, True), Link("b", "a", False, "m"), Link("c", "b", False), Link("d", "c", False, "n"), Link("e", "a", True)]
    assert rewound(links, (5, "b")) == rewound(links, (5, "d")) == {4}


def row(uuid: str, parent: str | None, turn: bool = False, old: bool = False) -> Link:
    return Link(uuid, parent, turn, "", turn, old)


@pytest.mark.parametrize("links, expected", [
    ([], []),
    ([row("a", "a", True), row("b", "a"), row("c", "b", True), row("d", "c"), row("e", "a")], [None, 0, 0, 2, 0]),
    # A row that names none that is there goes on from the one before it.
    ([row("a", None, True), row("b", "a", True), row("c", None), row("d", "gone"), row("e", "a")], [None, 0, 1, 1, 0]),
    # A parent is the copy just before its child.
    ([row("a", None, True), row("b", "a"), row("c", None, True), row("b", "c"), row("d", "b")], [None, 0, 0, 2, 2]),
    # What is in the file goes on from nothing that is no longer there.
    ([row("a", None, True), row("b", "a", True, old=True), row("c", "b", old=True), row("d", "b"), row("e", "a", old=True)],
     [None, 0, 1, 0, 0]),
])
def test_the_turn_that_a_row_goes_back_to(links, expected):
    assert list(turns_above(dict(enumerate(links))).values()) == expected


def answers(session) -> dict[str, tuple[str, str]]:
    """The prompt that each reply belongs to, and the branch of the reply."""
    return {said(step): (said(named(session, step["turn"])), step["branch"]) for step in of(session, "step") if said(step)}


@pytest.mark.parametrize("requests", [True, False])
def test_a_reply_that_was_made_again_twice_belongs_to_the_prompt_it_was_made_from(home, out, requests):
    main = home.session(requests=requests).main
    colour = main.prompt("Which colour?")
    context = main.context[:]
    main.reply("Red.")
    shape = main.prompt("Which shape?")
    longer = main.context[:]
    main.reply("Round.")
    main.prompt("Which size?")
    main.reply("Small.")
    main.parent, main.context = shape["uuid"], longer
    main.reply("Square.")
    for said_again in ("Green.", "Blue."):
        main.parent, main.context = colour["uuid"], context[:]
        main.result(main.reply(call("Bash", command="ls paint"))[0], "paint")
        main.reply(said_again)
    assert answers(derive(home, out)) == {
        "Red.": ("Which colour?", "rewound"), "Round.": ("Which shape?", "rewound"), "Small.": ("Which size?", "rewound"),
        "Square.": ("Which shape?", "rewound"), "Green.": ("Which colour?", "rewound"), "Blue.": ("Which colour?", "live")}


def test_a_reply_that_was_taken_back_answers_what_was_typed_during_parallel_calls(home, out):
    main = home.session(requests=False).main
    look = main.prompt("Look")
    context = main.context[:]
    main.reply("Looking.", beds := call("Bash", command="ls beds"), paint := call("Bash", command="ls paint"))
    main.result(beds, "peas")
    main.midturn("And the shed")
    main.result(paint, "green")
    main.reply("All of it, with the shed.", again := call("Bash", command="ls shed"))
    main.result(again, "rake")
    main.reply("A rake.")
    for said_again in ("Only beds.", "Only paint."):
        main.parent, main.context = look["uuid"], context[:]
        main.reply(said_again)
    main.parent = look["parentUuid"]
    main.prompt("Paint")
    main.reply("Painted.")
    assert answers(derive(home, out)) == {
        "Looking.": ("Look", "rewound"), "All of it, with the shed.": ("And the shed", "rewound"), "A rake.": ("And the shed", "rewound"),
        "Only beds.": ("Look", "rewound"), "Only paint.": ("Look", "rewound"), "Painted.": ("Paint", "live")}


def test_a_reply_after_going_back_does_not_answer_what_was_taken_back(home, out):
    main = home.session(requests=False).main
    look = main.prompt("Look")
    main.reply("Looking.", beds := call("Bash", command="ls beds"))
    result, context = main.result(beds, "peas"), main.context[:]
    main.midturn("And the shed")
    main.reply("Peas and a rake.")
    main.parent, main.context = result["uuid"], context
    main.reply("Only peas.")
    main.parent = look["parentUuid"]
    main.prompt("Paint")
    main.reply("Painted.")
    assert answers(derive(home, out)) == {
        "Looking.": ("Look", "rewound"), "Peas and a rake.": ("And the shed", "rewound"), "Only peas.": ("Look", "rewound"),
        "Painted.": ("Paint", "live")}


def test_a_reply_that_left_the_transcript_belongs_to_the_prompt_it_was_made_from(home, out):
    main = home.session(requests=False).main
    colour = main.prompt("Which colour?")
    main.reply("Red.")
    main.prompt("Which shape?")
    main.reply("Round.")
    main.parent = colour["uuid"]
    main.reply("Green.")
    kept = main.path.read_bytes()
    main.parent = colour["uuid"]
    main.reply("Blue.")
    derive(home, out)
    last = main.path.read_bytes().removeprefix(kept)
    main.path.write_bytes(kept.splitlines(keepends=True)[0] + last)
    assert answers(derive(home, out)) == {"Red.": ("Which colour?", "old"), "Round.": ("Which shape?", "old"),
                                          "Green.": ("Which colour?", "old"), "Blue.": ("Which colour?", "live")}


def test_a_reply_beside_what_follows_a_lost_row_belongs_to_the_prompt_it_was_made_from(home, out):
    main = home.session(requests=False).main
    colour = main.prompt("Which colour?")
    main.linked("user", parent="nobody", message={"role": "user", "content": "Which shape?"})
    main.reply("Round.")
    main.parent = colour["uuid"]
    main.reply("Red.")
    assert answers(derive(home, out)) == {"Round.": ("Which shape?", "live"), "Red.": ("Which colour?", "live")}


def test_a_reply_that_follows_from_a_lost_row_belongs_to_no_prompt_that_was_taken_back(home, out):
    main = home.session(requests=False).main
    main.prompt("Which colour?")
    main.reply("Red.")
    red = main.parent
    main.prompt("Which shape?")
    main.reply("Round.")
    main.parent = "nobody"
    main.reply("Adrift.")
    main.parent = red
    main.prompt("Which size?")
    main.reply("Small.")
    assert answers(derive(home, out)) == {"Red.": ("Which colour?", "live"), "Round.": ("Which shape?", "rewound"),
                                          "Adrift.": ("Which colour?", "live"), "Small.": ("Which size?", "live")}


def test_rows_written_again_after_a_compaction_appear_once(home, out):
    main = home.session().main
    main.prompt("Plant")
    main.reply("Planted.")
    main.prompt("Water")
    main.reply("Watered.")
    main.compact("Summary", preserve=3)
    main.reply("Going on.")
    session = derive(home, out)
    assert [said(step) for step in of(session, "step")] == ["Planted.", "Watered.", "Going on."]
    assert [turn["origin"] for turn in of(session, "turn")] == ["typed", "typed", "compaction"]
    assert {node["branch"] for node in session.nodes} == {"live"}
    assert session.rows["written again after a compaction"] == 3
    boundary, = of(session, "notice")
    assert '"preTokens": 90000' in said(boundary)


def test_rows_that_left_the_transcript_are_old(home, out):
    main = home.session().main
    main.prompt("Plant")
    main.reply("Planted.")
    before = derive(home, out)
    lines = main.path.read_bytes().splitlines(keepends=True)
    main.path.write_bytes(lines[0])
    main.prompt("Water")
    main.reply("Watered.")
    session = derive(home, out)
    assert {(said(one), one["branch"]) for one in (*of(session, "turn"), *of(session, "step"))} == {
        ("Plant", "live"), ("Planted.", "old"), ("Water", "live"), ("Watered.", "live")}
    planted, = of(session, "step", branch="old")
    assert planted["id"] == of(before, "step")[0]["id"]


@pytest.mark.parametrize("times", [1, 2])
def test_a_result_that_was_rewritten_is_the_one_that_is_there_now(home, out, times):
    main = home.session().main
    main.prompt("List the beds")
    made, = main.reply(call("Bash", command="ls"))
    main.result(made, "tulip 0")
    main.reply("Tulips.")
    derive(home, out)
    for time in range(times):
        main.path.write_bytes(main.path.read_bytes().replace(b"tulip %d" % time, b"tulip %d" % (time + 1)))
        session = derive(home, out)
    shown, = calls(session)
    assert said(shown) == f"tulip {times}"
    earlier = of(session, "notice", kind="another result")
    assert [(said(one), one["branch"]) for one in earlier] == [(f"tulip {time}", "old") for time in range(times)]


def test_every_version_of_a_reply_that_was_rewritten_is_shown(home, out):
    main = home.session().main
    main.prompt("List the beds")
    main.result(main.reply(text("version 0"), call("Bash", command="ls 0"))[0], "tulips")
    derive(home, out)
    for time in range(2):
        written = main.path.read_bytes()
        for word in (b"version %d", b"ls %d"):
            written = written.replace(word % time, word % (time + 1))
        main.path.write_bytes(written)
        session = derive(home, out)
    live, = of(session, "step", branch="live")
    old, = of(session, "step", branch="old")
    assert [block["text"] for block in live["blocks"] if block["t"] == "text"] == ["version 2"]
    assert [block["text"] for block in old["blocks"] if block["t"] == "text"] == ["version 0", "version 1"]
    assert [one["input"]["command"] for one in (*old["blocks"], *live["blocks"]) if one["t"] == "call"] == ["ls 0", "ls 1", "ls 2"]
    assert said(next(block for block in live["blocks"] if block["t"] == "call")) == "tulips"


def test_a_vanished_transcript_counts_as_it_did(home, out):
    """Claude Code deletes old files one by one."""
    session = home.session()
    main = session.main
    main.prompt("Plant")
    dead_end = main.prompt("Paint it red")
    main.reply("Red.")
    main.rewind(dead_end)
    main.prompt("Weed")
    agent = session.agent(main.reply(call("Agent", prompt="Weed.", description="Weed"))[0])
    agent.reply("Weeded.")
    main.prompt("Never mind")
    derive(home, out)
    main.path.write_bytes(b"".join(main.path.read_bytes().splitlines(keepends=True)[:-1]))
    before = derive(home, out)
    assert {node["branch"] for node in before.nodes} == {"live", "rewound", "old"}
    for path in (agent.path, main.path):
        kept = path.read_bytes()
        path.unlink()
        after = derive(home, out)
        assert [source["state"] for source in after.sources].count("gone") == 1 and list(after.nodes) == list(before.nodes)
        path.write_bytes(kept)


def test_the_same_reply_old_and_live_is_two_steps(home, out):
    main = home.session().main
    main.prompt("Plant")
    main.reply("Planted.", usage={"input_tokens": 1, "output_tokens": 1})
    derive(home, out)
    changed = main.path.read_bytes().replace(b'"output_tokens":1', b'"output_tokens":9')
    main.path.write_bytes(changed)
    session = derive(home, out)
    assert sorted((step["branch"], step["usage"]["output_tokens"]) for step in of(session, "step")) == [
        ("live", 9), ("old", 1)]


def test_a_transcript_set_aside_adds_only_what_it_has_alone(home, out):
    main = home.session().main
    main.prompt("Plant")
    main.reply("Planted.")
    aside = main.path.with_name(main.path.name + ".superseded-1")
    lost = {"type": "user", "uuid": "u-1", "message": {"role": "user", "content": "Lost"}}
    aside.write_bytes(main.path.read_bytes() + json.dumps(lost).encode() + b"\n")
    session = derive(home, out)
    assert [(said(turn), turn["branch"]) for turn in of(session, "turn")] == [
        ("Plant", "live"), ("Plant", "inherited"), ("Lost", "old")]
    assert [step["branch"] for step in of(session, "step")] == ["live", "inherited"]


def test_one_session_under_two_projects_counts_once(home, out):
    main = home.session().main
    main.prompt("Plant")
    main.reply("Planted.")
    main.queued("Water them")
    twin = home.projects / "-work-orchard" / main.path.name
    twin.parent.mkdir()
    twin.write_bytes(main.path.read_bytes())
    session = derive(home, out)
    assert sorted(step["branch"] for step in of(session, "step")) == ["inherited", "live"]
    assert [notice["kind"] for notice in of(session, "notice")] == ["queued, delivery unknown"]


# --- Ids ---

def test_ids_name_what_they_stand_for(home, out):
    made = sessions.small(home)
    session = derive(home, out)
    row, reply = made.main.rows[0], next(row for row in made.main.rows if row["type"] == "assistant")
    turn, = of(session, "turn")
    step = of(session, "step")[0]
    assert turn["id"] == "t-" + row["uuid"][:8]
    assert step["id"] == "s-" + reply["message"]["id"][-8:]
    one, = calls(session)
    assert one["id"] == "c-" + one["tool_use_id"][-8:]


def test_ids_stay_when_the_session_grows(home, out):
    made = sessions.everything(home)
    before = derive(home, out)
    made.main.prompt("One more")
    made.main.reply("Done.")
    after = derive(home, out)
    first = {node["id"]: (node["t"], node["src"]) for node in before.nodes}
    assert first == {node["id"]: (node["t"], node["src"]) for node in after.nodes if node["id"] in first}
    assert {one["id"] for one in calls(before)} <= {one["id"] for one in calls(after)}
    assert [agent.id for agent in before.agents] == [agent.id for agent in after.agents]


def test_only_the_newer_of_two_equal_ids_gets_longer(home, out):
    main = home.session().main
    for tail in ("aaaa", "bbbb"):
        main.linked("user", message={"role": "user", "content": tail})
        main.rows[-1]["uuid"] = f"12345678-{tail}-4000-8000-000000000000"
    main.path.write_bytes(b"".join(json.dumps({**row, "parentUuid": None}).encode() + b"\n" for row in main.rows))
    assert [turn["id"] for turn in of(derive(home, out), "turn")] == ["t-12345678", "t-12345678-bbb"]
