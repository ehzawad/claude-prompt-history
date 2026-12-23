"""Nothing is lost: every row of a record becomes a node or is counted as what it is."""
import json
import random

import pytest

from chronicle import facts, model, record
from tests.support import sessions
from tests.support.models import calls, derive, named, of, said

BOOKKEEPING = {
    "message of a request", "queue entry", "reply", "request", "system prompt and tools", "tool result", "turn",
    "notice", "written again after a compaction", "agent-meta", "journal", "workflow-run", "title", "file"}


@pytest.fixture
def home(tmp_path):
    return sessions.Home(tmp_path)


@pytest.fixture
def out(tmp_path):
    return tmp_path / "out"


def test_every_shape_of_a_session(home, out):
    made = sessions.everything(home)
    session = derive(home, out)
    assert (session.id, session.project, session.state.title) == (made.id, made.project, "Garden work")
    assert session.unlinked == []
    assert {name for name in session.rows if not name.startswith("state: ")} == BOOKKEEPING
    assert [agent.outcome for agent in session.agents if agent.workflow] == [
        "completed", "completed", "completed", "killed", "completed", "running"]
    assert sorted(len(agent.runs) for agent in session.agents if not agent.workflow) == [1, 1, 1, 2]
    assert [flow.status for flow in session.workflows] == ["completed", "killed", "running"]
    assert set(session.proofs) == {"verified"}
    json.dumps([*session.nodes, *session.shapes])


def test_every_row_behind_a_node_is_named_by_it(home, out):
    """Rows that are counted as turns, notices, replies, requests, results or files are the source of a node."""
    sessions.everything(home)
    session = derive(home, out)
    sources = [place for node in session.nodes for place in node["src"]]
    sources += [place for one in calls(session) if one["result"] for place in one["result"]["src"]]
    shown = {tuple(place) for place in sources}
    kinds = ("turn", "notice", "reply", "request", "tool result", "file")
    assert len(shown) == sum(session.rows[kind] for kind in kinds)


def test_every_reference_leads_somewhere(home, out):
    sessions.everything(home)
    session = derive(home, out)
    threads = {thread.id for thread in session.threads}
    for step in (node for node in session.nodes if node["t"] == "step"):
        assert named(session, step["turn"])["t"] == "turn"
        for part in step["request"].get("added", ()):
            assert "ref" not in part or named(session, part["ref"])
    for one in calls(session):
        saved = one["result"] and one["result"]["saved"]
        assert not saved or saved["file"] is None or saved["file"].startswith("files/") or named(session, saved["file"])
        assert one["agent"] is None or one["agent"] in threads
    for agent in session.agents:
        assert named(session, agent.call)
        assert all(run.notice is None or named(session, run.notice) for run in agent.runs)


def test_files_that_nothing_refers_to_are_listed(home, out):
    made = sessions.small(home)
    made.write("notes/unknown.bin", b"\0\1\2" * 100)
    made.write("notes/unknown.txt", "Left here")
    made.write("precompact.json", {"summaryText": "Beans planted."})
    session = derive(home, out)
    assert [thread.id for thread in session.threads] == ["main", "files"]
    kinds = {notice["kind"]: notice for notice in of(session, "notice", "files")}
    assert set(kinds) == {"file", "prepared summary"}
    assert "Beans planted." in said(kinds["prepared summary"])
    bodies = [notice["body"] for notice in of(session, "notice", "files", kind="file")]
    assert {"text": "Left here"} in [body[0] for body in bodies]
    assert any("file" in body[0] for body in bodies)


def test_the_requests_claude_code_made_itself(home, out):
    made = sessions.small(home)
    made.model_calls()
    session = derive(home, out)
    assert [thread.id for thread in session.threads] == ["main", "model-calls"]
    assert [one["source"] for one in session.state.model_calls] == ["compact"]


def test_a_session_without_a_word(home, out):
    home.session().bookkeeping()
    session = derive(home, out)
    assert [thread.nodes for thread in session.threads] == [[]]
    assert session.state.title == "Plant the garden"
    assert session.state.cost["totalCostUSD"] == 0.25


def test_the_model_follows_from_the_record_alone(home, out):
    sessions.everything(home)
    first = derive(home, out)
    again = model.derive(record.load(out / "record.jsonl.gz"))
    assert list(first.nodes) == list(again.nodes)
    assert (first.agents, first.workflows, first.rows) == (again.agents, again.workflows, again.rows)


def test_damaged_rows_are_shown(home, out):
    made = sessions.small(home)
    for line in sessions.damaged_rows():
        made.main.raw(line)
    session = derive(home, out)
    unreadable = of(session, "notice", kind="unreadable row")
    assert "{" in [said(notice) for notice in unreadable]
    assert "Beans and peas." in [said(step) for step in of(session, "step")]
    facts.compute(session)


ODD = [None, 5, -1.5, True, "", "x", [], {}, [None], {"a": 1}, ["x"], 1e300, "2031-99-99T00:00:00Z", {"type": "text"},
       [{"type": "tool_result"}], [{"type": "tool_use"}], [5]]


def damage(value, chance: random.Random, rate: float):
    """The same JSON with some values replaced, dropped or in another order."""
    if chance.random() < rate:
        return chance.choice(ODD)
    if isinstance(value, dict):
        changed = {name: damage(item, chance, rate) for name, item in value.items()}
        if changed and chance.random() < rate:
            changed.pop(chance.choice(list(changed)))
        return changed
    if isinstance(value, list):
        return [damage(item, chance, rate) for item in chance.sample(value, len(value))]
    return value


@pytest.mark.parametrize("seed", range(24))
def test_no_damage_stops_the_model(home, out, seed):
    """`derive` checks that every row is accounted for."""
    made = sessions.everything(home)
    chance = random.Random(seed)
    rate = chance.choice([0.002, 0.01, 0.05])
    for path in (made.main.path, *made.dir.rglob("*.json*")):
        lines = [json.dumps(damage(json.loads(line), chance, rate)) for line in path.read_bytes().splitlines()]
        path.write_text("\n".join(lines))
    session = derive(home, out)
    json.dumps([*session.nodes, *session.shapes, facts.compute(session)])
