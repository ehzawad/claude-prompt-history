"""Agents and workflows: who started them, their runs, outcomes and reports."""
import json

import pytest

from tests.support import sessions
from tests.support.models import calls, derive, named, of, said
from tests.support.sessions import MODEL, call


@pytest.fixture
def home(tmp_path):
    return sessions.Home(tmp_path)


@pytest.fixture
def out(tmp_path):
    return tmp_path / "out"


def launch(session, prompt="Count the pots.", parent=None):
    return (parent or session.main).reply(call("Agent", prompt=prompt, description="Count pots"))[0]


# --- Agents ---

def test_an_agent_in_the_foreground(home, out):
    session = home.session()
    session.main.prompt("Go")
    made = launch(session)
    child = session.agent(made, background=False)
    child.reply("Twelve.")
    session.finish_agent(made, child, "There are 12 pots.")
    model = derive(home, out)
    agent, = model.agents
    assert (agent.id, agent.type, agent.description, agent.parent) == (
        f"a-{child.agent_id}", "general-purpose", "Count pots", "main")
    assert (agent.task, agent.call) == ([{"text": "Count the pots."}], next(calls(model, "main"))["id"])
    run, = agent.runs
    assert (run.outcome, said(run.report), run.reported) == ("completed", "There are 12 pots.", "result")
    assert next(calls(model, "main"))["agent"] == agent.id
    assert [turn["origin"] for turn in of(model, "turn", agent.id)] == ["coordinator"]
    assert [said(step) for step in of(model, "step", agent.id)] == ["Twelve."]


def test_an_agent_in_the_background_reports_by_notification(home, out):
    session = home.session()
    session.main.prompt("Go")
    made = launch(session)
    child = session.agent(made)
    child.reply("Counting.")
    session.main.notification(child.agent_id, status="failed", result="No &lt;pots&gt; here &amp; there", tool_use_id=made.id)
    model = derive(home, out)
    run, = model.agents[0].runs
    assert (run.outcome, said(run.report), run.reported) == ("failed", "No <pots> here & there", "notification")
    assert named(model, run.notice)["origin"] == "notification"


def test_a_notification_told_twice_is_one_outcome(home, out):
    session = home.session()
    session.main.prompt("Go")
    made = launch(session)
    child = session.agent(made)
    child.reply("Counting.")
    for midturn in (True, False):
        session.main.notification(child.agent_id, result="Twelve", tool_use_id=made.id, midturn=midturn)
    model = derive(home, out)
    run, = model.agents[0].runs
    assert named(model, run.notice)["src"] == of(model, "turn", origin="notification")[0]["src"]


def test_a_launch_that_failed(home, out):
    session = home.session()
    session.main.prompt("Go")
    made = launch(session)
    child = session.agent(made, background=False)
    session.main.result(made, "No such agent type", error=True)
    run, = derive(home, out).agents[0].runs
    assert (run.outcome, said(run.report)) == ("failed", "No such agent type")


def test_a_nested_agent_belongs_to_the_agent_that_started_it(home, out):
    session = home.session()
    session.main.prompt("Go")
    parent = session.agent(launch(session))
    made = launch(session, "Check the shed.", parent)
    child = session.agent(made, parent=parent)
    child.reply("Locked.")
    parent.notification(child.agent_id, result="Locked.", tool_use_id=made.id, midturn=True)
    model = derive(home, out)
    outer, inner = model.agents
    assert (outer.parent, inner.parent, inner.depth) == ("main", outer.id, 2)
    assert inner.call == next(calls(model, outer.id))["id"]
    assert (inner.outcome, model.unlinked) == ("completed", [])


def test_an_agent_woken_again_is_one_agent_with_two_runs(home, out):
    session = home.session()
    session.main.prompt("Go")
    made = launch(session)
    child = session.agent(made)
    child.reply("Twelve.")
    session.main.notification(child.agent_id, result="Twelve.", tool_use_id=made.id)
    woken = session.resume(child, "And the trays?")
    child.reply("Three.")
    session.main.notification(child.agent_id, status="killed")
    model = derive(home, out)
    agent, = model.agents
    first, second = agent.runs
    assert [run.call for run in agent.runs] == [one["id"] for one in calls(model, "main")]
    assert named(model, second.call)["tool_use_id"] == woken.id
    assert (first.outcome, said(first.report)) == ("completed", "Twelve.")
    assert (second.outcome, said(second.report), second.reported) == ("killed", "Three.", "last text")
    assert first.ended < second.started
    assert {one["agent"] for one in calls(model, "main")} == {agent.id}


def test_a_late_notification_still_belongs_to_its_run(home, out):
    session = home.session()
    session.main.prompt("Go")
    child = session.agent(launch(session))
    child.reply("Twelve.")
    session.resume(child, "And the trays?")
    child.reply("Three.")
    session.main.notification(child.agent_id, result="Twelve.")
    session.main.notification(child.agent_id, result="Three.")
    agent, = derive(home, out).agents
    assert [said(run.report) for run in agent.runs] == ["Twelve.", "Three."]


def test_a_failure_that_is_told_again_after_the_next_run_does_not_become_its_outcome(home, out):
    session = home.session()
    session.main.prompt("Go")
    made = launch(session)
    child = session.agent(made)
    child.reply("No key.")
    session.main.notification(child.agent_id, "failed", "No key.", tool_use_id=made.id)
    session.resume(child, "Try again")
    child.reply("Twelve.")
    session.main.notification(child.agent_id, result="Twelve.", tool_use_id=made.id)
    session.main.notification(child.agent_id, "failed", "No key.", tool_use_id=made.id)
    agent, = derive(home, out).agents
    assert [(run.outcome, said(run.report)) for run in agent.runs] == [("failed", "No key."), ("completed", "Twelve.")]


def test_an_agent_that_ends_the_same_way_each_time(home, out):
    """The notification of a hand-back never holds the report, so it reads the same after each run."""
    session = home.session()
    session.main.prompt("Go")
    handing, saying, weeding = [], [], []
    made = launch(session)
    child = session.agent(made)
    session.hand_back(made, child, "12 pots", background=True)
    handing.append("12 pots")
    for report in ("14 pots", "15 pots"):
        session.hand_back(session.resume(child, "Count again"), child, report, background=True)
        handing.append(report)
    for told, status, result in ((saying, "completed", "Done."), (weeding, "killed", None)):
        made = launch(session, "Water the beds")
        child = session.agent(made)
        for _ in range(2):
            child.reply("Done.")
            for midturn in (True, False):  # each one is told twice
                session.main.notification(child.agent_id, status, result, tool_use_id=made.id, midturn=midturn)
            if not told:
                session.resume(child, "Once more")
            told.append("Done.")
    agents = derive(home, out).agents
    assert [[(run.outcome, said(run.report)) for run in agent.runs] for agent in agents] == [
        [("completed", report) for report in handing], [("completed", "Done.")] * 2, [("killed", "Done.")] * 2]
    assert len({run.notice for agent in agents for run in agent.runs}) == 7


def test_equal_notifications_that_both_came_late(home, out):
    session = home.session()
    session.main.prompt("Go")
    made = launch(session)
    child = session.agent(made)
    child.reply("Done.")
    woken = session.resume(child, "Once more")
    child.reply("Done.")
    for call_id in (made.id, woken.id):
        session.main.notification(child.agent_id, result="Done.", tool_use_id=call_id)
    agent, = derive(home, out).agents
    assert [run.outcome for run in agent.runs] == ["completed", "completed"]


def test_a_late_notification_names_the_call_of_its_run(home, out):
    session = home.session()
    session.main.prompt("Go")
    made = launch(session)
    child = session.agent(made)
    child.reply("Twelve.")
    session.resume(child, "And the trays?")
    session.main.notification(child.agent_id, result="Twelve.", tool_use_id=made.id)
    child.reply("I look.")
    first, second = derive(home, out).agents[0].runs
    assert (first.outcome, first.reported, second.outcome, said(second.report)) == ("completed", "notification", "running", "I look.")


def test_a_run_of_which_nothing_was_told_takes_no_later_notification(home, out):
    session = home.session()
    session.main.prompt("Go")
    child = session.agent(launch(session))
    child.reply("Twelve.")
    session.main.notification(child.agent_id, result="Twelve.")
    session.resume(child, "And the trays?")
    child.reply("I look.")
    woken = session.resume(child, "Well?")
    child.reply("Three.")
    for midturn in (True, False):
        session.main.notification(child.agent_id, result="Three.", tool_use_id=woken.id, midturn=midturn)
    runs = derive(home, out).agents[0].runs
    assert [(run.outcome, said(run.report)) for run in runs] == [("completed", "Twelve."), ("running", "I look."), ("completed", "Three.")]


def test_a_handback_is_the_report_before_the_last_text(home, out):
    session = home.session()
    session.main.prompt("Go")
    child = session.agent(launch(session))
    done, = child.reply(call("SubagentHandback", message="Twelve pots."))
    child.result(done, "Delivered")
    child.reply("Bye.")
    run, = derive(home, out).agents[0].runs
    assert (said(run.report), run.reported) == ("Twelve pots.", "handback")


@pytest.mark.parametrize("background", [False, True])
def test_a_report_that_a_message_brought(home, out, background):
    """The result and the notification only say that it was handed back."""
    session = home.session()
    session.main.prompt("Go")
    made = launch(session)
    child = session.agent(made, background=background)
    session.hand_back(made, child, "Twelve pots.", background=background)
    model = derive(home, out)
    run, = model.agents[0].runs
    assert (run.outcome, said(run.report), run.reported) == ("completed", "Twelve pots.", "handback")
    assert [turn["origin"] for turn in of(model, "turn")][:2] == ["typed", "agent"]
    if not background:
        child.path.unlink()
        run, = derive(home, out.with_name("without its transcript")).agents[0].runs
        assert (said(run.report), run.reported) == ("Twelve pots.", "result")


def test_a_handback_that_was_refused_is_no_report(home, out):
    session = home.session()
    session.main.prompt("Go")
    made = launch(session)
    child = session.agent(made)
    refused, = child.reply(call("SubagentHandback", message="Twelve pots."))
    child.result(refused, "A hook said no", error=True)
    child.reply("I could not report.")
    session.main.notification(child.agent_id, result="I could not report.", tool_use_id=made.id)
    run, = derive(home, out).agents[0].runs
    assert (said(run.report), run.reported) == ("I could not report.", "notification")


@pytest.mark.parametrize("minutes, outcome", [(0, "running"), (29, "running"), (31, "interrupted")])
def test_an_agent_that_nobody_heard_from(home, out, minutes, outcome):
    session = home.session()
    session.clock = sessions.datetime.now(sessions.UTC) - sessions.timedelta(minutes=minutes, seconds=20)
    session.main.prompt("Go")
    child = session.agent(launch(session))
    child.reply("Counting.")
    run, = derive(home, out).agents[0].runs
    assert (run.outcome, said(run.report), run.reported) == (outcome, "Counting.", "last text")


def test_an_agent_that_was_stopped(home, out):
    session = home.session()
    session.main.prompt("Go")
    child = session.agent(launch(session))
    stop, = session.main.reply(call("TaskStop", task_id=child.agent_id))
    session.main.result(stop, "Stopped")
    assert derive(home, out).agents[0].outcome == "killed"


@pytest.mark.parametrize("notified", ["at once", "late", "never"])
@pytest.mark.parametrize("minutes, outcome", [(0, "running"), (31, "interrupted")])
def test_an_agent_that_was_stopped_and_sent_on(home, out, notified, minutes, outcome):
    session = home.session()
    session.clock = sessions.datetime.now(sessions.UTC) - sessions.timedelta(minutes=minutes, seconds=60)
    session.main.prompt("Go")
    made = launch(session)
    child = session.agent(made)
    child.reply("Counting.")
    stop, = session.main.reply(call("TaskStop", task_id=child.agent_id))
    session.main.result(stop, "Stopped")
    if notified == "at once":
        session.main.notification(child.agent_id, "killed", tool_use_id=made.id)
    session.resume(child, "Count the shed only")
    if notified == "late":
        session.main.notification(child.agent_id, "killed", tool_use_id=made.id)
    child.reply("Looking into the shed.")
    agent, = derive(home, out).agents
    assert [run.outcome for run in agent.runs] == ["killed", outcome]


def test_an_agent_without_a_transcript_is_still_listed(home, out):
    session = home.session()
    session.main.prompt("Go")
    made = launch(session)
    session.main.result(made, "Launched", structured={"status": "remote_launched", "taskId": "r1", "resolvedModel": "claude-far"})
    model = derive(home, out)
    agent, = model.agents
    assert (agent.id, agent.recorded, agent.outcome, agent.model) == ("a-r1", False, "unknown", "claude-far")
    assert (agent.description, agent.call) == ("Count pots", next(calls(model))["id"])


def test_an_agent_shows_the_model_that_ran(home, out):
    session = home.session()
    session.main.prompt("Go")
    for asked in ("inherit", "short-name"):
        made = launch(session)
        child = session.agent(made, fork=asked == "inherit")
        meta = child.path.with_suffix(".meta.json")
        meta.write_text(json.dumps({**json.loads(meta.read_text()), "model": asked, "pickedEffortModel": "claude-other"}))
        child.reply("Twelve.")
    started = launch(session)
    waiting = session.agent(started)
    meta = waiting.path.with_suffix(".meta.json")
    meta.write_text(json.dumps({**json.loads(meta.read_text()), "model": "short-name"}))
    assert [agent.model for agent in derive(home, out).agents] == [MODEL, MODEL, "short-name"]


def test_a_fork_shows_its_prefix_as_inherited(home, out):
    session = home.session()
    session.main.prompt("Plant")
    session.main.reply("Planted.", usage={"output_tokens": 5})
    session.main.prompt("Compare")
    made = launch(session, "Compare greens.")
    child = session.agent(made, fork=True)
    child.reply("Moss green.")
    session.main.notification(child.agent_id, result="Moss green.", tool_use_id=made.id)
    model = derive(home, out)
    agent, = model.agents
    assert (agent.fork, agent.parent, agent.outcome) == (True, "main", "completed")
    assert [(said(one), one["branch"]) for one in of(model, "turn", agent.id)] == [
        ("Plant", "inherited"), ("Compare", "inherited"), ("Compare greens.", "live")]
    assert [step["branch"] for step in of(model, "step", agent.id)] == ["inherited", "inherited", "live"]
    assert {step["branch"] for step in of(model, "step")} == {"live"}
    assert agent.runs[0].started > of(model, "step")[0]["at"]


def test_an_agent_that_no_call_started_is_reported(home, out):
    session = home.session()
    session.main.prompt("Go")
    child = session.agent(sessions.Call("Agent", {"prompt": "Go"}, id="toolu_gone"), background=False)
    assert derive(home, out).unlinked == [f"a-{child.agent_id}"]


# --- Workflows ---

def test_a_workflow_that_completed(home, out):
    session = home.session()
    session.main.prompt("Go")
    run = session.workflow("harvest", ["beans", "peas"])
    model = derive(home, out)
    flow, = model.workflows
    assert (flow.id, flow.name, flow.status, flow.ms) == (f"w-{run.run_id}", "harvest", "completed", 9000)
    assert (flow.result, flow.phases, flow.parent) == ({"ok": True}, [{"title": "Work"}], "main")
    assert flow.calls == [next(calls(model, "main"))["id"]]
    assert next(calls(model, "main"))["workflow"] == flow.id
    assert flow.agents == [f"a-{child.agent_id}" for child in run.agents]
    assert "return await agent" in said(named(model, flow.script))
    beans = model.agents[0]
    assert (beans.description, beans.phase, beans.workflow, beans.call) == ("beans", "Work", flow.id, flow.calls[0])
    assert (said(beans.task), beans.runs[0].started) == ("Do beans.", "2031-02-27T23:06:40.000Z")
    assert (beans.outcome, beans.runs[0].reported) == ("completed", "journal")
    assert json.loads(said(beans.runs[0].report)) == {"answer": "beans is done"}


def test_a_workflow_that_was_killed(home, out):
    session = home.session()
    session.main.prompt("Go")
    session.workflow("prune", ["apple", "pear"], status="killed")
    model = derive(home, out)
    flow, = model.workflows
    assert (flow.status, flow.error) == ("killed", "Workflow stopped by the user")
    assert [agent.outcome for agent in model.agents] == ["completed", "killed"]


@pytest.mark.parametrize("minutes, status", [(5, "running"), (40, "interrupted")])
@pytest.mark.parametrize("run_file", [False, True], ids=["no run file", "a run file that says running"])
def test_a_workflow_of_which_no_end_is_known(home, out, minutes, status, run_file):
    session = home.session()
    session.clock = sessions.datetime.now(sessions.UTC) - sessions.timedelta(minutes=minutes)
    session.main.prompt("Go")
    run = session.workflow("sow", ["carrot", "leek"], status=None)
    if run_file:
        session.write(f"workflows/{run.run_id}.json", {"runId": run.run_id, "status": "running"})
    model = derive(home, out)
    assert [flow.status for flow in model.workflows] == [status]
    assert [agent.outcome for agent in model.agents] == ["completed", status]
    assert model.agents[1].runs[0].reported is None


def test_a_workflow_that_crashed_but_was_told(home, out):
    session = home.session()
    session.main.prompt("Go")
    run = session.workflow("sow", ["carrot"], status=None)
    session.main.notification(run.task_id, status="failed")
    flow, = derive(home, out).workflows
    assert flow.status == "failed" and flow.ended


def test_a_workflow_that_ended_with_its_session_is_stopped_as_the_next_one_tells(home, out):
    """That notice is for the user alone; Claude is not sent it."""
    session = home.session()
    session.main.prompt("Go")
    run = session.workflow("sow", ["carrot"], status=None)
    launched, = derive(home, out).workflows
    session.main.prompt(f"<task-notification>\n<task-id>{launched.task_id}</task-id>\n<status>stopped</status>\n"
                        "<summary>It didn't finish before the previous session ended</summary>\n</task-notification>",
                        origin="task-notification", source="system", sent=False, queueTranscriptOnly=True)
    flow, = derive(home, out).workflows
    assert (flow.id, flow.status, flow.ended is None) == (f"w-{run.run_id}", "stopped", False)


def test_background_commands_of_a_workflow_agent(home, out):
    session = home.session()
    session.main.prompt("Go")
    child = session.workflow("harvest", ["beans"]).agents[0]
    kept, lost, stopped, watched, read = child.reply(
        call("Bash", command="water", run_in_background=True), call("Bash", command="weed"), call("Bash", command="dig"),
        call("Monitor", command="tail"), call("Read", file_path="log"))
    child.result(kept, "Command running in background with ID: b1. Output is being written to: /tmp/tasks/b1.output.")
    child.result(lost, "half a bed\nCommand did not complete within its 5s timeout and was moved to the background "
                       "(ID: b2). Output is being written to: /tmp/tasks/b2.output.\nThe directory stays the same.")
    child.result(stopped, "Command was manually backgrounded by user with ID: b3")
    child.result(watched, "Monitor started (task b4, expires in 5m)")
    child.result(read, "Command running in background with ID: b1")
    session.task_output("b1", "dripping\n")
    session.task_output("b4", "a drop\n")
    model = derive(home, out)
    kept, lost, stopped, watched, read = (one["result"]["saved"] for one in list(calls(model, f"a-{child.agent_id}"))[-5:])
    assert (said(named(model, kept["file"])), kept["complete"]) == ("dripping\n", True)
    assert lost == stopped == {"file": None, "bytes": None, "complete": False}
    assert said(named(model, watched["file"])) == "a drop\n"
    assert read is None
    assert of(model, "notice", "files", kind="background output") == []


def test_a_workflow_links_to_the_script_it_ran(home, out):
    session = home.session()
    session.main.prompt("Go")
    path = session.write("workflows/scripts/tend.js", "first")
    runs = [session.workflow(name, ["beans"]) for name in ("sow", "water", "prune", "rake")]

    def ran(run, script):
        file = session.dir / "workflows" / f"{run.run_id}.json"
        file.write_text(json.dumps({**json.loads(file.read_text()), "scriptPath": str(path), "script": script}))

    ran(runs[0], "first")
    derive(home, out)
    path.write_text("third")
    ran(runs[1], "second")
    ran(runs[2], "third")
    ran(runs[3], None)
    model = derive(home, out)
    first, second, third, unknown = (named(model, flow.script) for flow in model.workflows)
    assert [said(one) for one in (first, second, third)] == ["first", "second", "third"]
    assert (first["branch"], third["branch"], unknown) == ("old", "live", third)
    assert (second["kind"], second["src"]) == (
        "workflow script", [[f"{session.project}/{session.id}/workflows/{runs[1].run_id}.json", 1]])


def test_a_workflow_links_to_its_output_file(home, out):
    session = home.session()
    session.main.prompt("Go")
    kept, _ = (session.workflow(name, ["beans"]) for name in ("sow", "water"))
    session.task_output(kept.task_id, "half")
    derive(home, out)
    session.task_output(kept.task_id, "whole")
    model = derive(home, out)
    first, second = model.workflows
    assert said(named(model, first.output)) == "whole"
    assert named(model, first.output)["kind"] == "background output"
    assert second.output is None
    assert [said(one) for one in of(model, "notice", "files", kind="background output")] == ["half", "whole"]


def test_a_workflow_known_only_by_its_files_is_reported(home, out):
    session = home.session()
    session.main.prompt("Go")
    session.write("subagents/workflows/wf_1-a/journal.jsonl",
                  '{"type":"started","agentId":"a1","label":"dig","phase":"Work"}\n')
    model = derive(home, out)
    assert model.unlinked == ["a-a1", "w-wf_1-a"]
    assert (model.agents[0].description, model.agents[0].recorded) == ("dig", False)


def test_the_time_of_a_relayed_prompt_is_not_the_start(home, out):
    """A workflow agent's file opens with the user's own prompt and the time of that."""
    session = home.session()
    session.main.prompt("Go")
    run = session.workflow("sow", ["carrot"], status=None)
    path = run.agents[0].path
    rows = [json.loads(line) for line in path.read_bytes().splitlines()]
    relayed = {**rows[0], "uuid": session.uuid(), "timestamp": "2031-01-01T00:00:00.000Z",
               "message": {"role": "user", "content": "The user asked: go"}}
    path.write_bytes(b"".join(json.dumps(row).encode() + b"\n" for row in (relayed, *rows)))
    agent, = derive(home, out).agents
    assert agent.runs[0].started == rows[0]["timestamp"]
    assert said(agent.task) == "Do carrot."


def test_structured_output_is_not_shown_twice(home, out):
    session = home.session()
    session.main.prompt("Go")
    child = session.agent(launch(session))
    made, = child.reply(call("StructuredOutput", answer=12))
    child.result(made, "ok")
    child.structured(made)
    child.linked("attachment", attachment={"type": "structured_output", "toolUseID": "other", "data": {"answer": 13}})
    model = derive(home, out)
    notice, = of(model, "notice", model.agents[0].id)
    assert '"answer": 13' in said(notice)
