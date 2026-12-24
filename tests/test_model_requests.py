"""What each step sent to the model: status, system prompt and tools, and the messages it added."""
import json

import pytest

from tests.support import sessions
from tests.support.models import calls, derive, named, of, said
from tests.support.sessions import call, image, png, sha, text


@pytest.fixture
def home(tmp_path):
    return sessions.Home(tmp_path)


@pytest.fixture
def out(tmp_path):
    return tmp_path / "out"


def added(session, step):
    """What the request of a step added: the ids it refers to, or text."""
    return [part.get("ref") or part.get("text") or part.get("file") for part in step["request"]["added"]]


def test_a_request_lists_what_it_added_by_reference(home, out):
    main = home.session().main
    main.prompt("Look at both beds")
    main.reminder("Beds changed")
    north, south = main.reply(call("Bash", command="ls north"), call("Bash", command="ls south"))
    main.result(north, "peas")
    main.result(south, "beans")
    main.reply("Peas and beans.")
    session = derive(home, out)
    turn, = of(session, "turn")
    notice, = of(session, "notice")
    first, second = of(session, "step")
    assert added(session, first) == [turn["id"], notice["id"]]
    assert added(session, second) == [first["id"], *(one["id"] for one in calls(session))]
    assert [(one["request"]["removed"], one["request"]["reset"]) for one in (first, second)] == [(0, True), (0, False)]


def test_each_copy_of_a_session_knows_what_its_requests_added(home, out):
    """Another project may have a copy of the transcript in which every row has another place."""
    made = home.session()
    made.main.prompt("Never sent", sent=False)
    made.main.prompt("Where are the beans?")
    made.main.reply("Left.")
    copy = home.projects / "-work-shed" / made.main.path.name
    copy.parent.mkdir()
    copy.write_bytes(made.main.path.read_bytes().split(b"\n", 1)[1])
    orphan = made.main.path.with_name(f"{made.id}.orphaned-1")
    orphan.write_bytes(b'{"type":"mode","mode":"default"}\n' * 3 + copy.read_bytes())
    session = derive(home, out)
    steps = of(session, "step")
    assert len(steps) == 3 and session.proofs == {"verified": 1}  # it is one request, however many files have it
    for step in steps:
        sent, = added(session, step)
        assert step["request"]["status"] == "verified" and said(named(session, sent)) == "Where are the beans?"


@pytest.mark.parametrize("again", [False, True])
def test_a_request_that_left_its_transcript_still_shows_what_it_added(home, out, again):
    main = home.session().main
    main.prompt("Where are the beans?")
    main.context.append({"role": "system", "content": [text("Only the request says this")]})
    main.reply("Left.")
    derive(home, out)
    main.path.write_bytes(b"")
    main.prompt("New work")
    session = derive(home, out)
    if again:
        main.session.write("tool-results/x.txt", "what is left")
        main.path.unlink()
        session = derive(home, out)
    step, = of(session, "step")
    question = of(session, "turn")[0]
    assert (step["branch"], step["request"]["status"]) == ("old", "verified")
    assert said(question) == "Where are the beans?" and added(session, step) == [question["id"], "Only the request says this"]


def test_a_step_names_its_system_prompt_and_tools(home, out):
    sessions.small(home)
    session = derive(home, out)
    shape, = session.shapes
    assert {step["request"]["shape"] for step in of(session, "step")} == {shape["id"]}
    assert shape["id"].startswith("p-")
    assert [block["text"] for block in shape["system"]] == sessions.SYSTEM
    assert [tool["name"] for tool in shape["tools"]] == ["Bash", "Read"]
    assert of(session, "step")[0]["request"]["params"]["max_tokens"] == 32000


def test_a_message_in_a_form_no_row_has_is_matched_by_its_text(home, out):
    main = home.session().main
    main.reminder("The date is known")
    main.reminder("The beds are wet")
    main.context[:] = [{"role": "system", "content": [
        text("The date is known\n\nThe beds are wet"), text("Only the request says this")]}]
    main.reply("Fine.")
    session = derive(home, out)
    step, = of(session, "step")
    first, second = of(session, "notice")
    assert added(session, step) == [first["id"], second["id"], "Only the request says this"]


# --- The same text more than once ---

def of_each(session):
    """The ids of the turns, notices and steps of the main thread."""
    return [[node["id"] for node in of(session, what)] for what in ("turn", "notice", "step")]


def test_a_repeated_reminder_is_the_one_written_for_the_request(home, out):
    main = home.session().main
    for prompt in ("Plant", "Water", "Weed"):
        main.prompt(prompt)
        main.reminder("Keep it short")
        main.reply(f"{prompt}: done.")
    session = derive(home, out)
    turns, notices, steps = of_each(session)
    assert [added(session, step) for step in of(session, "step")] == [
        [turns[0], notices[0]], [steps[0], turns[1], notices[1]], [steps[1], turns[2], notices[2]]]


def test_a_text_sent_twice_in_one_message_is_listed_twice(home, out):
    main = home.session().main
    main.prompt("Look")
    north, south = main.reply(call("Bash", command="ls north"), call("Bash", command="ls south"))
    main.result(north, "peas")
    main.reminder("Keep it short")
    main.result(south, "beans")
    main.reminder("Keep it short")
    results = [message["content"][0] for message in main.context[2::2]]
    main.context[2:] = [{"role": "user", "content": [*results, text("Keep it short"), text("Keep it short")]}]
    main.reply("Peas and beans.")
    session = derive(home, out)
    assert added(session, of(session, "step")[1]) == [
        of(session, "step")[0]["id"], *(one["id"] for one in calls(session)), *of_each(session)[1]]


def test_a_text_that_one_row_holds_but_two_messages_send(home, out):
    main = home.session().main
    main.prompt("Look")
    main.reminder("Keep it short")
    main.context.append({"role": "system", "content": [text("Keep it short")]})
    main.reply("Peas.")
    session = derive(home, out)
    (turn,), (notice,), _ = of_each(session)
    assert added(session, of(session, "step")[0]) == [turn, notice, notice]


def test_a_restart_sends_rows_that_are_written_only_after_the_request(home, out):
    main = home.session().main
    main.prompt("Plant")
    main.reminder("Keep it short")
    main.reply("Planted.")
    main.prompt("Water")
    late = main.reminder("Keep it short")
    main.last = None
    main.reply("Watered.")
    lines = main.path.read_bytes().splitlines(keepends=True)
    moved = lines.pop(next(place for place, line in enumerate(lines) if f'"uuid":"{late["uuid"]}"'.encode() in line))
    asked = max(place for place, line in enumerate(lines) if b'"type":"api-request",' in line)
    main.path.write_bytes(b"".join((*lines[:asked + 1], moved, *lines[asked + 1:])))
    main.prompt("Weed")
    main.reminder("Keep it short")
    main.reply("Weeded.")
    session = derive(home, out)
    turns, notices, steps = of_each(session)
    assert added(session, of(session, "step")[1]) == [turns[0], notices[0], steps[0], turns[1], notices[1]]
    assert named(session, notices[1])["src"][0][1] > of(session, "step")[1]["src"][0][1]


def test_a_text_from_an_abandoned_branch_is_not_what_was_sent(home, out):
    main = home.session().main
    main.prompt("Plant")
    main.reply("Planted.")
    main.prompt("Water")
    main.reminder("Keep it short")
    dead_end = main.prompt("Paint")
    main.reminder("Keep it short")
    main.reply("Painted.")
    main.rewind(dead_end)
    main.prompt("Weed")
    main.last = None
    main.reply("Weeded.")
    session = derive(home, out)
    kept, abandoned = of(session, "notice")
    turns, _, steps = of_each(session)
    assert abandoned["branch"] == "rewound"
    assert added(session, of(session, "step")[1]) == [steps[0], turns[1], kept["id"], turns[2], abandoned["id"]]
    assert added(session, of(session, "step")[2]) == [turns[0], steps[0], turns[1], kept["id"], turns[3]]


def test_a_text_stands_before_the_reply_that_followed_it(home, out):
    main = home.session().main
    main.prompt("Plant")
    main.reminder("Keep it short")
    main.reply("Planted.")
    main.prompt("Water")
    main.reminder("Keep it short")
    main.context.pop()  # this time it was written, but not sent
    main.last = None
    main.reply("Watered.")
    session = derive(home, out)
    turns, notices, steps = of_each(session)
    assert added(session, of(session, "step")[1]) == [turns[0], notices[0], steps[0], turns[1]]


def test_a_compaction_writes_its_reminders_behind_the_messages_it_kept(home, out):
    main = home.session().main
    main.prompt("Plant")
    main.reminder("Keep it short")
    main.reply("Planted.")
    kept = main.context[-1]
    main.compact("The story so far")
    main.reminder("Keep it short")
    main.context.append(kept)
    main.prompt("Water")
    main.reply("Watered.")
    session = derive(home, out)
    turns, _, steps = of_each(session)
    _, again = of(session, "notice", kind="edited_text_file")
    assert added(session, of(session, "step")[1]) == [turns[1], again["id"], steps[0], turns[2]]


def test_a_request_whose_rows_were_written_late(home, out):
    """Claude Code may write a request down before the answer and the results it sends with it."""
    main = home.session().main
    main.prompt("Look")
    main.reminder("Keep it short")
    looked, = main.reply(call("Bash", command="ls"))
    late = [main.rows[-1], main.result(looked, "peas"), main.reminder("Keep it short")]
    for message in main.context[-3:-1]:
        main.note("api-request-blob", hash=sha(message), message=message)
    main.reply("Peas.")
    asked = next(row for row in reversed(main.rows) if row["type"] == "api-request")
    rows = [row for row in main.rows if row not in late]
    place = rows.index(asked) + 1
    main.path.write_text("".join(json.dumps(row) + "\n" for row in (*rows[:place], *late, *rows[place:])))
    session = derive(home, out)
    _, notices, steps = of_each(session)
    assert added(session, of(session, "step")[1]) == [steps[0], next(calls(session))["id"], notices[1]]


def test_two_texts_of_one_row_are_one_reference(home, out):
    main = home.session().main
    main.prompt("Look")
    main.linked("attachment", attachment={"type": "queued_command", "prompt": "Hurry", "origin": {"kind": "peer"}},
                rendered=[{"content": "<system-reminder>\nA neighbour wrote: Hurry\n</system-reminder>"},
                          {"content": "<system-reminder>\nAnswer the neighbour\n</system-reminder>"}])
    main.context.append({"role": "system", "content": [text("A neighbour wrote: Hurry\n\nAnswer the neighbour")]})
    main.reply("Fine.")
    session = derive(home, out)
    assert added(session, of(session, "step")[0]) == of_each(session)[0]


def tagged(content):
    return f"<system-reminder>\n{content}\n</system-reminder>\n"


def test_a_message_sent_in_two_blocks_is_one_reference(home, out):
    main = home.session().main
    main.prompt("Look")
    looked, = main.reply(call("Bash", command="ls"))
    main.result(looked, "peas")
    sent = [text(tagged("A neighbour can write to you")), text("The neighbour wrote: Hurry")]
    main.linked("attachment", attachment={"type": "queued_command", "prompt": "Hurry", "origin": {"kind": "peer"}},
                rendered=[{"content": sent}])
    main.context[-1]["content"] += sent
    main.reply("Fine.")
    session = derive(home, out)
    turns, _, steps = of_each(session)
    assert added(session, of(session, "step")[1]) == [steps[0], next(calls(session))["id"], turns[1]]


REMINDERS = ("Beds changed", "Dry", "One text\n</system-reminder>\nwith tags in it")


@pytest.mark.parametrize("sent, expected", [
    (tagged(REMINDERS[0]) + tagged(REMINDERS[1]), [0, 1]),
    (f"{REMINDERS[0]}\n\n{tagged(REMINDERS[1])}{REMINDERS[0]}", [0, 1, 0]),
    (tagged(REMINDERS[2]) + tagged(REMINDERS[0]), [2, 0]),
    (tagged("Beds changed today"), None),
    (tagged("Beds changed") + "and more", None),
    ("<system-reminder>\nBeds changed", None),
])
def test_reminders_are_found_inside_their_tags(home, out, sent, expected):
    main = home.session().main
    for words in REMINDERS:
        main.reminder(words)
    main.context[:] = [{"role": "user", "content": [text(sent)]}]
    main.reply("Fine.")
    session = derive(home, out)
    _, notices, _ = of_each(session)
    assert added(session, of(session, "step")[0]) == ([sent] if expected is None else [notices[one] for one in expected])


def test_a_prompt_repeated_after_a_compaction_is_the_new_one(home, out):
    main = home.session().main
    main.prompt("Go on")
    main.reply("One.")
    main.compact("The story so far")
    main.context[:] = [{"role": "user", "content": [text("The story so far, and what was open")]}]
    main.prompt("Go on")
    main.reply("Two.")
    session = derive(home, out)
    assert added(session, of(session, "step")[1]) == [
        "The story so far, and what was open", of(session, "turn", origin="typed")[1]["id"]]


# --- Messages that are not rows ---

def test_results_sent_together_with_text(home, out):
    main = home.session().main
    main.prompt("Look")
    ls, shot = main.reply(call("Bash", command="ls"), call("Read", file_path="plan.png"))
    main.result(ls, "peas")
    main.result(shot, [image()])
    main.context[-1]["content"][0]["content"] = "peas, but shortened"
    main.context[-1]["content"].append(text("Hurry"))
    main.reply("Peas.")
    session = derive(home, out)
    step = of(session, "step")[1]
    assert added(session, step) == [
        of(session, "step")[0]["id"], "peas, but shortened", list(calls(session))[1]["id"], "Hurry"]


def test_a_result_sent_in_another_form_names_its_call(home, out):
    main = home.session().main
    main.prompt("Look")
    page, shot, emptied = main.reply(call("Browse", url="garden"), call("Read", file_path="plan.png"), call("Bash", command="ls"))
    main.result(page, [text("A page"), text("A hint")])
    main.result(shot, [image(), text("wilted")], error=True)
    main.result(emptied, "peas")
    first, second, third = main.context[-1]["content"]
    del first["content"][1]
    second["content"][1]["text"] = "fresh"
    third["content"] = []
    main.context[-1]["content"].append({"type": "tool_result", "tool_use_id": "toolu_elsewhere", "content": "From afar"})
    main.reply("Seen.")
    session = derive(home, out)
    page, shot, emptied = (one["id"] for one in calls(session))
    step, seen, picture, fresh, nothing, afar = of(session, "step")[1]["request"]["added"]
    assert "ref" in step
    assert seen == {"text": "A page", "answers": page, "error": False}
    assert (picture["media"], picture["answers"], picture["error"]) == ("image/png", shot, True)
    assert fresh == {"text": "fresh", "answers": shot, "error": True}
    assert nothing == {"text": "", "answers": emptied, "error": False}
    assert afar == {"text": "From afar", "answers": "toolu_elsewhere", "error": False}


def test_an_image_that_only_a_request_has_is_a_file(home, out):
    main = home.session().main
    main.prompt("Look")
    main.context.append({"role": "user", "content": [image(png(3)), {"type": "tool_addition", "name": "Dig"}]})
    main.reply("Seen.")
    session = derive(home, out)
    _, picture, tool = of(session, "step")[0]["request"]["added"]
    assert picture["media"] == "image/png"
    assert json.loads(tool["text"]) == {"type": "tool_addition", "name": "Dig"}


def test_a_shorter_request_says_how_much_it_removed(home, out):
    main = home.session().main
    main.prompt("One")
    main.reply("Two.")
    red = main.prompt("Three")
    main.reply("Four.")
    main.rewind(red)
    main.prompt("Five")
    main.reply("Six.")
    session = derive(home, out)
    last = of(session, "step")[-1]["request"]
    assert (last["removed"], last["reset"]) == (1, False)
    assert [said(named(session, part["ref"])) for part in last["added"]] == ["Five"]


def test_a_compaction_starts_the_prompt_again(home, out):
    main = home.session().main
    main.prompt("One")
    main.reply("Two.")
    main.compact("The story so far", preserve=2)
    main.reply("Three.")
    session = derive(home, out)
    request = of(session, "step")[-1]["request"]
    assert request["reset"] is True
    assert [said(named(session, part["ref"])) for part in request["added"]] == ["The story so far", "One", "Two."]


def test_a_prompt_that_does_not_add_up_says_why(home, out):
    main = home.session().main
    main.prompt("Plant")
    main.reply("Planted.")
    data = main.path.read_bytes()
    main.path.write_bytes(data.replace(b'"max_tokens":32000', b'"max_tokens":32001'))
    main.prompt("Water")
    main.context[0]["content"] = "never written"
    main.last = None
    main.reply("Watered.")
    lines = main.path.read_bytes().splitlines(keepends=True)
    main.path.write_bytes(b"".join(line for line in lines if b"never written" not in line))
    session = derive(home, out)
    first, second = (step["request"] for step in of(session, "step"))
    assert first["status"] == "mismatch" and first["why"]
    assert second["status"] == "unresolved" and "not in the transcript" in second["why"]


def test_a_request_whose_base_is_missing(home, out):
    main = home.session().main
    main.prompt("Plant")
    main.reply("Planted.")
    main.prompt("Water")
    main.reply("Watered.")
    lines = main.path.read_bytes().splitlines(keepends=True)
    first = next(index for index, line in enumerate(lines) if b'"type":"api-request",' in line)
    main.path.write_bytes(b"".join(lines[:first] + lines[first + 1:]))
    before, after = of(derive(home, out), "step")
    assert before["request"] == {"status": "not recorded"}
    assert (after["request"]["status"], after["request"]["removed"]) == ("unresolved", None)
