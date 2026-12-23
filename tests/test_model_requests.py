"""What each step sent to the model: status, system prompt and tools, and the messages it added."""
import json

import pytest

from tests.support import sessions
from tests.support.models import calls, derive, named, of, said
from tests.support.sessions import call, image, png, text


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
