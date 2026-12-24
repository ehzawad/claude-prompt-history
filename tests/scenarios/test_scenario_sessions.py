"""What Claude Code does with a session over its life, and what `chronicle process` makes of it."""
import json
import re
import shutil
import time

from tests.scenarios.checks import facts, is_whole, listed, nodes, row, said
from tests.support.sessions import call


def test_captured_while_active_then_finished(person):
    session = person.works("Plant beans along the fence", hours=0)
    made = session.main.reply("Watering first.", call("Bash", command="water --slowly", run_in_background=True))[0]
    session.main.result(made, "Command running in background with ID: b1", structured={
        "stdout": "", "stderr": "", "interrupted": False, "backgroundTaskId": "b1"})
    output = session.task_output("b1", "drip one\n")
    line = json.dumps({
        "type": "user", "uuid": session.uuid(), "parentUuid": session.main.parent, "timestamp": session.now(), "sessionId": session.id,
        "origin": {"kind": "human"}, "promptSource": "typed", "message": {"role": "user", "content": "Is it done?"}}).encode()
    session.main.raw(line[:200], newline=False)  # Claude Code is just writing this row

    active = person("process")
    assert active.code == 0 and "Recorded 1 session: 1 new." in active.out
    assert "Skipped 1 session written to in the last 5 minutes, because it may still go on." in said(active)
    assert person.claude.calls == [] and "There is no summary yet." in (person.stored(session) / "summary.md").read_text()
    assert row(person, session)["prompts"] == 1 and "Plant beans along the fence" in person.page(session)

    session.main.raw(line[200:])
    output.unlink()  # as Claude Code does soon after a session
    person.goes_on(session, "And peas", "Beans and peas are in.")
    finished = person("process")
    assert finished.code == 0 and "Recorded 1 session: 1 changed." in finished.out and "Wrote 1 summary" in finished.out
    is_whole(person, session)
    record = person.record(session)
    assert record[0]["capture"] == 2 and record[0]["open"] is False
    assert [line["state"] for line in record if line["k"] == "source"] == ["present", "gone"]
    assert "drip one" in person("search", "drip", "--full").out  # though its file vanished before the second capture
    assert "Beans and peas are in." in person.page(session)


def test_resumed_days_later(person):
    session = person.works("Plant beans", "Planted.", hours=200)
    person("process")
    first = person.stored(session)
    before = [line for line in person.record(session) if line["k"] == "event"]
    assert " yes " in listed(person, session)

    person.goes_on(session, "Now water them", "Watered.", days=6)
    person("process", "--no-summaries")
    assert " older " in listed(person, session)
    shown = said(person("show", "beans"))
    assert "The session went on after this was written: it covers everything up to" in shown and "2 prompts" in shown

    done = person("process")
    assert done.code == 0 and "Wrote 1 summary with 1 Claude call." in done.out
    assert " yes " in listed(person, session) and "went on after" not in person("show", "beans").out
    assert person.stored(session) == first
    assert "Now water them" in person.claude.calls[-1]["prompt"] and "Plant beans" in person.claude.calls[-1]["prompt"]
    assert [line for line in person.record(session) if line["k"] == "event"][:len(before)] == before
    is_whole(person, session)


def test_rewound(person):
    session = person.works("Mow the lawn")
    dead_end = session.main.prompt("Paint the fence red")
    session.main.reply("Painting it red.")
    session.main.rewind(dead_end)
    person.goes_on(session, "Paint the fence green", "Painting it green.")
    done = person("process")
    assert done.code == 0
    is_whole(person, session)
    assert row(person, session)["prompts"] == 2 and facts(person, session)["steps"] == 2
    page = person.page(session)
    rewound, live = page.index("Paint the fence red"), page.index("Paint the fence green")
    assert "Rewound: the session went back" in page[rewound - 400:rewound + 400]
    assert "Rewound: the session went back" not in page[live - 400:live + 400]
    assert "2 prompts, 2 steps" in person("show", "lawn").out
    assert "Paint the fence red" in person("search", "red").out  # it was asked all the same


def test_compacted(person):
    session = person.works("Plant beans", "Planted.")
    session.main.prompt("Plant peas too")
    session.main.reply("Peas are in.")
    person("process", "--no-summaries")
    session.main.compact("Summary: beans and peas are planted.", preserve=2)
    person.goes_on(session, "Now water them", "Watered.")
    done = person("process")
    assert done.code == 0
    is_whole(person, session)
    counted = facts(person, session)
    assert (counted["prompts"], counted["steps"], counted["compactions"]) == (3, 3, 1)
    assert counted["usage"]["output_tokens"] == 3 * 34  # rows that compaction wrote again are not counted again
    page = person.page(session)
    places = [page.index(text, page.index("<main>")) for text in (
        "Plant beans", "Plant peas too", "Peas are in.", "Conversation compacted", "Now water them", "Watered.")]
    assert places == sorted(places)
    assert not [line for line in person.record(session) if line.get("old")]


def test_nested_agents_and_a_workflow_that_crashed(person):
    session = person.works("Weed the beds", "I will send somebody.")
    main = session.main
    sent = main.reply(call("Agent", prompt="Weed the beds.", description="Weed beds"))[0]
    weeding = session.agent(sent)
    deeper = weeding.reply(call("Agent", prompt="Check the shed.", description="Check shed"))[0]
    shed = session.agent(deeper, parent=weeding)
    shed.reply("The shed is locked.")
    weeding.notification(shed.agent_id, result="The shed is locked.", tool_use_id=deeper.id, midturn=True)
    weeding.reply("Beds are weeded.")
    main.notification(weeding.agent_id, result="Beds are weeded.", tool_use_id=sent.id)
    main.reply("Weeded.")
    session.workflow("sow", ["carrot", "leek"], status=None)

    person.ended(session, seconds=30 * 60 - 8)
    assert person("process", "--no-summaries").code == 0
    assert "1 running" in shown_row(person, "Workflows")  # until nothing was written for 30 minutes
    time.sleep(9)
    done = person("process")  # no file has changed since
    assert done.code == 0 and "Recorded 1 session: 1 changed." in done.out and "Wrote 1 summary" in done.out
    assert shown_row(person, "Workflows") == "Workflows 1: 1 interrupted"
    assert shown_row(person, "Agents") == "Agents 4: 3 completed, 1 interrupted"
    is_whole(person, session)
    page = person.page(session)
    assert f'id="a-{weeding.agent_id}"' in page and f'id="a-{shed.agent_id}"' in page
    assert "The shed is locked." in person("search", "shed is locked", "--full").out
    prompt = person.claude.calls[-1]["prompt"]
    assert "Weed beds" in prompt and "Check shed" in prompt and "interrupted" in prompt


def shown_row(person, name: str) -> str:
    """A line of the facts that `show` prints, continued lines included."""
    text = person("show", "Weed").out
    return " ".join(re.search(rf"^{name} .*(?:\n {{10,}}.*)*", text, re.M)[0].split())


def test_agents_that_hand_their_reports_back(person):
    session = person.works("Look after the garden")
    main = session.main
    for background in (False, True):
        made, = main.reply(call("Agent", description="Dig", prompt="Dig"))
        child = session.agent(made, background=background)
        refused, = child.reply(call("SubagentHandback", message="Half of it"))
        child.result(refused, "A hook said no", error=True)
        deeper, = child.reply(call("Agent", description="Look", prompt="Look"))
        session.hand_back(deeper, session.agent(deeper, parent=child, background=False), "The shed is locked.", parent=child)
        session.hand_back(made, child, "All is dug.\nThe gate is stuck.", background=background)
        main.reply("Dug.")
    again = session.resume(child, "And the other bed")
    session.hand_back(again, child, "That one too.", background=True)
    main.reply("Both are dug.")
    assert person("process", "--no-summaries").code == 0
    is_whole(person, session)
    page = person.page(session)
    assert page.count("<h3>Message from an agent of this session") == 3 and "Message from another session" not in page.partition("<script>")[0]
    assert "4 completed" in person("show", session.id).out


def test_moved_to_another_project(person):
    """/cd and worktrees put the transcript into the folder of another project."""
    session = person.works("Plant beans", "Planted.")
    session.write("tool-results/list.txt", "beans\n" * 50)
    person("process")
    place = person.stored(session)

    shed = person.home.projects / "-work-shed"
    shed.mkdir()
    session.main.path = session.main.path.rename(shed / session.main.path.name)
    session.dir = session.dir.rename(shed / session.dir.name)
    person.goes_on(session, "Now paint the shed", "Painted.")
    done = person("process")
    assert done.code == 0 and "Recorded 1 session: 1 changed." in done.out
    assert person.stored(session) == place
    assert not [line for line in person.record(session) if line.get("old")]
    is_whole(person, session)
    assert person("list").out.count("Plant beans") == 1 and row(person, session)["prompts"] == 2
    assert "Nothing new" in person("process").out


def test_the_transcript_is_deleted_after_30_days(person):
    session = person.works("Plant beans", "Planted.", hours=31 * 24)
    session.write("tool-results/list.txt", "beans\n" * 50)
    person("process", "--no-summaries")
    page, shown = person.page(session), person("show", "beans").out
    session.main.path.unlink()
    shutil.rmtree(session.dir)

    done = person("process")
    assert done.code == 0 and "Wrote 1 summary" in done.out  # the record is enough for it
    is_whole(person, session, transcripts=[])
    assert person.page(session) == page
    assert "Plant beans" in listed(person, session) and "1 prompt, 1 step" in person("show", "beans").out and "1 prompt, 1 step" in shown
    assert "Planted." in person("search", "planted").out
    assert "Everything" not in person("doctor").err and person("doctor", "--verify").code == 0
    warned = person("delete", session.id[:8])
    assert "deleting it cannot be undone" in said(warned) and person.is_stored(session)


def test_only_the_main_transcript_is_deleted(person):
    """Claude Code removes files one by one, and an agent that wrote later outlives the session."""
    session = person.works("Weed the beds", "I will send somebody.")
    sent = session.main.reply(call("Agent", prompt="Weed the beds.", description="Weed beds"))[0]
    session.agent(sent).reply("Beds are weeded.")
    person.settle(session)
    person("process")
    known, changing = facts(person, session), {"captured", "missing"}
    assert (known["prompts"], known["steps"], len(person.claude.calls)) == (1, 3, 1)
    session.main.path.unlink()
    done = person("process")
    assert done.code == 0 and "Recorded 1 session: 1 changed." in done.out
    now = facts(person, session)
    assert {name for name in known if now[name] != known[name]} <= changing
    assert "1 prompt, 3 steps" in person("show", "Weed").out and " yes " in listed(person, session)
    assert len(person.claude.calls) == 1  # what happened is still the same


def test_the_same_words_twice(person):
    """Of requests that repeat earlier words, the page names the nodes just before them and not the first ones."""
    session = person.works("Go on", "Done.")
    for _ in range(3):
        person.goes_on(session, "Go on", "Done.")
    assert person("process").code == 0
    assert facts(person, session)["prompts"] == 4
    is_whole(person, session, [])
    shown = nodes(person, session)
    turns, steps = ([node for node in shown if node["t"] == kind] for kind in ("turn", "step"))
    assert [[one["ref"] for one in step["request"]["added"]] for step in steps] == [[turns[0]["id"]]] + [
        [steps[number]["id"], turns[number + 1]["id"]] for number in range(3)]
