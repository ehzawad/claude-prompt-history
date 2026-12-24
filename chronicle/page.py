"""detail.html: one session as one file that needs no network and no server.

The conversation, the facts and the list of agents are plain HTML. Every node of the
model is also in the page as data: `<script type="application/x-chronicle">` blocks of
base64 gzip JSON lines, one thread per block, which page.js opens on demand. The block `index`
says where every id is and holds what the lists of agents and workflows leave out.

A `work` element stands for a run of nodes of one thread: data-from and data-to are
their places in that thread. Without scripts it is a line that says how much was done.
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import html
import itertools
import json
import os
import re
import zlib
from collections import Counter
from collections.abc import Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path
from typing import NamedTuple

from . import __version__, facts as counted, paths, redact
from .agents import Agent, Workflow
from .bodies import dig, iso, seconds, string
from .model import FILES, MAIN, MODEL_CALLS, Session, every_call
from .speaker import as_typed

SEGMENT_BYTES = 2_000_000
SHAPES = "shapes"  # the pseudo thread of system prompts and tool sets

_RUNNING = '<meta name="chronicle-running" content="yes">\n'
_ASSETS = Path(__file__).with_name("assets")
_SEAL = re.compile(rb"<!-- SHA-256 of all above: [0-9a-f]{64} -->\n</body>\n</html>\n")
_INDEX_BLOCK = re.compile(rb'<script type="application/gzip" id="index">')
_SEGMENT = re.compile(rb'<script type="application/x-chronicle" data-seg="\d+" data-thread="([^"]*)"')
_FILE = re.compile(r"files/[0-9a-f]{64}\.\w{1,8}")
_SUMMARY = re.compile(r"<summary>(.*?)</summary>", re.S)
_SPEAKERS = {
    "typed": "You", "midturn": "You, while Claude was working", "command": "You",
    "notification": "Task notification", "peer": "Message from another session", "coordinator": "Coordinator",
    "schedule": "Scheduled prompt", "sdk": "Prompt from a program", "compaction": "Conversation compacted",
    "other": "Message",
}
_ONE = {  # of the things that facts.compute may call missing
    "requests not recorded": "request not recorded", "calls without a result": "call without a result",
    "saved outputs that are gone": "saved output that is gone",
    "files of which only the start was kept": "file of which only the start was kept",
    "queued texts of unknown fate": "queued text of unknown fate", "agents without a transcript": "agent without a transcript",
    "commands whose changes to files are not known": "command whose changes to files are not known",
    "unreadable rows": "unreadable row",
}
_BEFORE = "started before the branch"  # of what another session did, whose rows /branch copied
_APART = {
    "rewound": "Rewound: the session went back to before this, so it was no part of how it ended",
    "old": "No longer in the transcript: Claude Code removed or rewrote these rows after an earlier capture",
    "inherited": "Copied from another transcript",
}


def write(session: Session, facts: dict, record_sha256: str, path: Path) -> None:
    """Render the page. The same session gives the same bytes."""
    paths.write_atomic(path, _sealed(_page(session, facts, record_sha256)))


def is_current(path: Path, record_sha256: str, every_byte: bool = False) -> bool:
    """Whether the page was made from this record, by this version of Chronicle and with its styles and scripts.

    Damage is noticed at its beginning and end, or with `every_byte` wherever it is.
    """
    head = _head(record_sha256).encode()
    if _start(path, len(head)) != head:
        return False
    return is_whole(path) if every_byte else _SEAL.fullmatch(_end(path)) is not None


def is_whole(path: Path) -> bool:
    """Whether every byte of the page is as it was written."""
    seal = _end(path)
    if not _SEAL.fullmatch(seal):
        return False
    digest = hashlib.sha256()
    with open(path, "rb") as page:
        left = path.stat().st_size - len(seal)
        while left and (chunk := page.read(min(1 << 20, left))):
            digest.update(chunk)
            left -= len(chunk)
    return seal == _seal(digest.hexdigest())


def is_made_from(path: Path, record_sha256: str) -> bool:
    """Whether the page was made from this record, by whatever version of Chronicle."""
    return f'<meta name="chronicle-record" content="{record_sha256}">'.encode() in _start(path, 2000)


def sources(path: Path) -> list[dict] | None:
    """The sources of the record that the page was made from, or None if the page does not say it, being damaged or missing."""
    for _, lines in _blocks(path, _INDEX_BLOCK):
        return lines[0].get("sources")
    return None


def nodes(path: Path) -> Iterator[tuple[str, dict]]:
    """Every node that a page holds, with its thread. Of a damaged page those in its undamaged blocks."""
    for thread, lines in _blocks(path, _SEGMENT):
        for node in lines:
            yield thread, node


def _blocks(path: Path, begin: re.Pattern) -> Iterator[tuple[str, list[dict]]]:
    """The undamaged data blocks of a page that begin so, each with the thread it names."""
    if not path.exists():
        return
    with open(path, "rb") as page:
        for line in page:
            if named := begin.match(line):
                try:
                    data = gzip.decompress(base64.b64decode(line[line.index(b">") + 1:line.rindex(b"</script>")]))
                    yield html.unescape("".join(map(bytes.decode, named.groups()))), list(map(json.loads, data.splitlines()))
                except (ValueError, EOFError, OSError, zlib.error):
                    continue


def shows_running(path: Path) -> bool:
    """Whether the page shows an agent or workflow that had not ended when the session was captured."""
    return _RUNNING.encode() in _start(path, 2000)


def _start(path: Path, size: int) -> bytes:
    try:
        with open(path, "rb") as page:
            return page.read(size)
    except FileNotFoundError:
        return b""


def _end(path: Path) -> bytes:
    """As much of the end as the seal takes up."""
    try:
        with open(path, "rb") as page:
            page.seek(-len(_seal("0" * 64)), os.SEEK_END)
            return page.read()
    except OSError:  # missing or shorter
        return b""


def _sealed(parts: Iterable[bytes]) -> Iterator[bytes]:
    digest = hashlib.sha256()
    for part in parts:
        digest.update(part)
        yield part
    yield _seal(digest.hexdigest())


def _seal(sha256: str) -> bytes:
    """The end of a page. It names the hash of everything before it."""
    return f"<!-- SHA-256 of all above: {sha256} -->\n</body>\n</html>\n".encode()


def _page(session: Session, facts: dict, record_sha256: str) -> Iterator[bytes]:
    static = "".join((
        _head(record_sha256), _RUNNING if _is_running(session) else "", f"<title>{_text(_title(session, facts))}</title>\n",
        f"<style>{_asset('page.css')}</style>\n</head>\n<body>\n", _body(session, facts, record_sha256),
        f"<script>{_asset('page.js')}</script>\n"))
    yield static.encode("utf-8", "replace")
    yield b'<script type="application/gzip" id="index">' + _packed([_json(_index(session))]) + b"</script>\n"
    with ThreadPoolExecutor(4) as pool:
        packing = pool.map(lambda segment: (*segment[:2], _packed(segment[2])), _segments(session), buffersize=4)
        for number, (thread, first, data) in enumerate(packing):
            yield (f'<script type="application/x-chronicle" data-seg="{number}" data-thread="{_text(thread)}" '
                   f'data-first="{first}">').encode() + data + b"</script>\n"


def _head(record_sha256: str) -> str:
    """Everything that tells one version of a page from another, so it comes first."""
    script, style = (base64.b64encode(hashlib.sha256(_asset(name).encode()).digest()).decode()
                     for name in ("page.js", "page.css"))
    return (
        '<!doctype html>\n<html lang="en">\n<head>\n<meta http-equiv="Content-Security-Policy" content="'
        f"default-src 'none'; script-src 'sha256-{script}'; style-src 'sha256-{style}'; img-src file: data:; "
        "base-uri 'none'; form-action 'none'\">\n"
        '<meta charset="utf-8">\n<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<meta name="color-scheme" content="light dark">\n<meta name="referrer" content="no-referrer">\n'
        f'<meta name="generator" content="Chronicle {__version__}">\n'
        f'<meta name="chronicle-redaction" content="{redact.VERSION}">\n'
        f'<meta name="chronicle-record" content="{record_sha256}">\n')


def _is_running(session: Session) -> bool:
    return any(run.outcome == "running" for agent in session.agents for run in agent.runs) \
        or any(flow.status == "running" for flow in session.workflows)


def _asset(name: str) -> str:
    return (_ASSETS / name).read_text("utf-8")


# --- Data ---

def _segments(session: Session) -> Iterator[tuple[str, int, list[bytes]]]:
    """(thread, place of the first node, one line for each node), split between nodes."""
    for thread, nodes in (*((thread.id, thread.nodes) for thread in session.threads), (SHAPES, session.shapes)):
        lines, size, first = [], 0, 0
        for place, node in enumerate(nodes):
            line = _json(node)
            if lines and size + len(line) > SEGMENT_BYTES:
                yield thread, first, lines
                lines, size, first = [], 0, place
            lines.append(line)
            size += len(line)
        if lines:
            yield thread, first, lines


def _index(session: Session) -> dict:
    """Where every id is, and what the lists of agents and workflows do not say."""
    places = {thread.id: [" ".join((node["id"], *(call["id"] for call in every_call(node)))) for node in thread.nodes]
              for thread in session.threads}
    places[SHAPES] = [shape["id"] for shape in session.shapes]
    return {"places": places, "directories": session.state.directories, "sources": session.sources,
            "about": {one.id: _about(one) for one in (*session.agents, *session.workflows)}}


def _about(one: Agent | Workflow) -> dict:
    # The task is the first message of the agent's own thread.
    said = asdict(one)
    return {name: value for name, value in said.items() if name not in ("id", "task", "agents") and value}


def _json(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace")


def _packed(lines: list[bytes]) -> bytes:
    return base64.b64encode(gzip.compress(b"\n".join(lines), 6, mtime=0))


# --- The part that needs no script ---

def _body(session: Session, facts: dict, record_sha256: str) -> str:
    main = session.threads[0].nodes
    prompts = [node for node in main if node["t"] == "turn" and node["origin"] in counted.PROMPTS
               and node["branch"] == "live"]
    agents = _agents(session)
    more = _more(session)
    contents = "".join(f"<li>{_link_to(node)}</li>\n" for node in prompts)
    sections = [("agents", "Agents and workflows", agents), ("more", "Also in the record", more)]
    links = "".join(f'<li><a href="#{name}">{title}</a></li>' for name, title, content in sections if content)
    return (
        '<a class="skip" href="#conversation">Skip to the conversation</a>\n'
        '<div id="tools" role="search" hidden></div>\n<div class="columns">\n<div class="side">\n'
        f'<nav aria-label="Contents"><details open><summary>Prompts <small>{len(prompts)}</small></summary>\n'
        f'<ol>\n{contents}</ol>\n<ul>{links}<li><a href="#record">About this record</a></li></ul></details></nav>\n'
        f'<section id="found" aria-label="Search results" hidden></section>\n</div>\n<main>\n<header>\n'
        f'{_header(session, facts)}</header>\n'
        '<noscript><p class="notice">Scripts are off, so this page shows only the outline: prompts, replies, agents '
        'and facts. Steps, tool calls and search need scripts. Times are UTC.</p></noscript>\n'
        f'<section id="conversation">\n<h2 class="skip">Conversation</h2>\n{_conversation(main)}</section>\n'
        + "".join(f'<section id="{name}"><h2>{title}</h2>\n{content}</section>\n'
                  for name, title, content in sections if content)
        + f'<section id="record"><h2>About this record</h2>\n{_record(session, facts, record_sha256)}</section>\n'
        '</main>\n</div>\n')


def _title(session: Session, facts: dict) -> str:
    named = counted.naming_prompt(session)
    return facts["title"] or named and _short(_typed(named), 90) or f"Session {session.id[:8]}"


def _conversation(nodes: list[dict]) -> str:
    """The main thread by turns: what was said, and for the work in between a line that opens it."""
    parts = []
    named = {node["id"]: node for node in nodes if node["t"] == "turn"}
    for branch, turns in itertools.groupby(_turns(nodes), lambda turn: turn[0].branch):
        shown = "".join(_turn(turn, nodes[max(turn[0].place - 1, 0)]["at"], named) for turn in turns)
        parts.append(shown if branch == "live" else _set_apart(branch, shown))
    return "".join(parts) or '<p class="quiet">Nothing was said in this session.</p>\n'


def _set_apart(branch: str, shown: str) -> str:
    return f'<details class="apart"><summary>{_text(_APART[branch])}</summary>\n{shown}</details>\n'


class _Item(NamedTuple):
    place: int  # of the node in its thread
    node: dict
    branch: str  # that it is shown with


def _turns(nodes: list[dict]) -> list[list[_Item]]:
    """The nodes by turns. What goes on after a turn that is set apart, or goes back to an earlier one, stands by itself."""
    turns: list[list[_Item]] = []
    begun: str | None = ""  # the turn that the last group belongs to, "" as long as only notices are in it
    for item in map(_Item, itertools.count(), nodes, _shown_with(nodes)):
        node = item.node
        its = node["id"] if node["t"] == "turn" else node["turn"] if node["t"] == "step" else begun
        if not turns or node["t"] == "turn" or begun not in ("", its) or turns[-1][0].branch not in ("live", item.branch):
            turns.append([])
            its = "" if node["t"] == "notice" else its
        begun = its
        turns[-1].append(item)
    return turns


def _shown_with(nodes: list[dict]) -> list[str]:
    """The branch that each node is shown with: its own, but notices do not part what belongs together.

    One stands with what is before it, unless only what comes after it is on its branch.
    """
    now, shown = "live", []
    for node in nodes:
        now = now if node["t"] == "notice" else node["branch"]
        shown.append(now)
    now = "live"
    for place, node in reversed(list(enumerate(nodes))):
        if now == node["branch"]:
            shown[place] = now
        now = shown[place]
    return shown


def _turn(turn: list[_Item], begun: str | None, named: dict[str, dict]) -> str:
    """One turn, or the work that went on at `begun` without one. It names the turn that it goes back to, one of those `named`."""
    head = turn[0]
    node, is_turn = head.node, head.node["t"] == "turn"
    is_prompt = is_turn and node["origin"] in counted.PROMPTS
    parts = [f'<div class="said">{_prompt(node)}</div>\n'] if is_prompt else []
    begun = node["at"] if is_turn else begun
    for branch, group in itertools.groupby(turn[is_prompt:], lambda item: item.branch):
        items = list(group)
        shown = _answer(items, begun)
        parts.append(shown if branch == head.branch else _set_apart(branch, shown))
        begun = items[-1].node["at"]
    if not is_turn:
        earlier = named.get(next((item.node["turn"] for item in turn if item.node["t"] == "step"), None))
        back = f'<p class="back">Back to {_link_to(earlier)}</p>\n' if earlier else ""
        return f'<div class="turn start">\n{back}{"".join(parts)}</div>\n'
    kind = "prompt" if is_prompt else "aside"
    told = "" if is_prompt else f' <span class="told">{_text(_told(node))}</span>'
    return (f'<article class="turn {kind}" id="{_text(node["id"])}" tabindex="-1">\n<h3>{_SPEAKERS[node["origin"]]} '
            f'{_time(node["at"])}</h3>{told}\n{"".join(parts)}</article>\n')


def _answer(items: list[_Item], begun: str | None) -> str:
    """Replies, and the work before and after each of them."""
    parts = []
    waiting: list[_Item] = []
    for item in items:
        if not _is_reply(item.node):
            waiting.append(item)
            continue
        if waiting:
            parts.append(_work(waiting, begun, item.node["at"]))
        parts.append(_reply(item))
        begun, waiting = item.node["at"], []
    if waiting:
        parts.append(_work(waiting, begun))
    return "".join(parts)


def _is_reply(node: dict) -> bool:
    """A step that ends with words to the user, not with another tool call."""
    return node["t"] == "step" and node["stop"] != "tool_use" and any(block["t"] == "text" for block in node["blocks"])


def _reply(item: _Item) -> str:
    place, step, _ = item
    said = "".join(f'<div class="text prose">{_text(block["text"])}</div>\n'
                   for block in step["blocks"] if block["t"] == "text")
    ended = "" if step["stop"] in ("end_turn", None) else f' <span class="state bad">stopped: {_text(step["stop"])}</span>'
    calls = sum(1 for _ in every_call(step))
    label = f'<span>{"details" if step["request"]["status"] == "not recorded" else "prompt and tokens"}</span>'
    label += "<span>thinking</span>" if any(block["t"] == "note" for block in step["blocks"]) else ""
    label += f'<span>{_many(calls, "tool call")}</span>' if calls else ""
    return (f'<div class="reply" id="{_text(step["id"])}" tabindex="-1">\n<h4>Claude {_time(step["at"])}{ended}</h4>\n'
            f'{said}{_opener(MAIN, place, place, label, "about")}</div>\n')


def _prompt(node: dict) -> str:
    parts = []
    typed = _typed(node)
    text = "\n".join(string(part.get("text")) for part in node["body"])
    if typed != text:
        parts.append(f'<div class="text typed">{_text(typed)}</div>\n<details class="raw"><summary>As recorded</summary>'
                     f'<div class="text">{_text(text)}</div></details>\n')
    else:
        parts += [f'<div class="text">{_text(part["text"])}</div>\n' for part in node["body"] if "text" in part]
    if sent := "\n".join(string(part.get("text")) for part in node.get("sent", ())):
        parts.append(f'<details class="raw"><summary>As sent to Claude</summary><div class="text">{_text(sent)}</div>'
                     '</details>\n')
    return "".join(parts) + "".join(_file(part) for part in node["body"] if "file" in part)


def _link_to(turn: dict) -> str:
    said = _typed(turn) if turn["origin"] in counted.PROMPTS else _told(turn)
    return f'<a href="#{_text(turn["id"])}">{_text(_short(said, 90) or _files_said(turn))}</a>'


def _typed(node: dict) -> str:
    """A prompt as the user typed it: commands are recorded in tags."""
    text = "\n".join(string(part.get("text")) for part in node["body"])
    return node["origin"] == "command" and as_typed(text) or text


def _told(node: dict) -> str:
    """One line for a turn that no person started."""
    if node["origin"] == "compaction":
        return "Claude went on from a summary of everything before."
    text = "\n".join(string(part.get("text")) for part in node["body"])
    summaries = _SUMMARY.findall(text) if node["origin"] == "notification" else []
    return _short(" · ".join(summaries) or text, 280) or _files_said(node)


def _file(part: dict) -> str:
    name = string(part.get("file"))
    if not _FILE.fullmatch(name):
        return ""
    if string(part.get("media")).startswith("image/"):
        return f'<img src="{name}" alt="Image sent with this message" loading="lazy">\n'
    return f'<p><a href="{name}">{_text(part.get("media"))} file</a>, {_size(part.get("bytes"))}</p>\n'


def _files_said(node: dict) -> str:
    kinds = Counter("image" if string(part.get("media")).startswith("image/") else "file"
                    for part in node["body"] if "file" in part)
    return ", ".join(_many(count, kind) for kind, count in kinds.items()) or "(empty)"


def _work(items: list[_Item], begun: str | None, ended: str | None = None) -> str:
    nodes = [item.node for item in items]
    label = _done(nodes)
    times = [at for at in (seconds(begun), *(seconds(node["at"]) for node in nodes), seconds(ended)) if at]
    if any(node["t"] == "step" for node in nodes) and times and max(times) - min(times) >= 1:
        label += f"<span>{_duration(max(times) - min(times))}</span>"
    return _opener(MAIN, items[0].place, items[-1].place, label)


def _opener(thread: str, first: int, last: int, label: str, kind: str = "") -> str:
    return (f'<div class="work {kind}" data-thread="{_text(thread)}" data-from="{first}" data-to="{last}">'
            f'{label}</div>\n')


def _done(nodes: list[dict]) -> str:
    """What was done in these nodes, in a few words."""
    calls = [call for node in nodes for call in every_call(node)]
    states = Counter(map(_state, calls))
    steps = sum(node["t"] == "step" for node in nodes)
    errors = sum(node.get("kind") == "API error" for node in nodes)
    messages = sum(node["t"] == "turn" for node in nodes)
    counts = [
        ("", messages, "message"), ("", steps, "step"), ("", len(calls), "tool call"),
        ("bad", states["failed"], "failed"), ("bad", states["denied"], "denied"), ("bad", errors, "API error"),
        ("", sum(bool(call["agent"]) for call in calls), "agent"),
        ("", sum(bool(call["workflow"]) for call in calls), "workflow")]
    if not steps and not messages:
        counts.append(("", sum(node["t"] == "notice" for node in nodes) - errors, "note"))
    return "".join(f'<span class="{kind}">{f"{count:,} {what}" if what in ("failed", "denied") else _many(count, what)}</span>'
                   for kind, count, what in counts if count)


def _state(call: dict) -> str:
    if dig(call, "permission", "denial"):
        return "denied"
    return "failed" if dig(call, "result", "error") else ""


# --- Agents and workflows ---

def _agents(session: Session) -> str:
    """Workflows with their agents, and other agents below the one that started them."""
    nodes = {thread.id: thread.nodes for thread in session.threads}
    below: dict[str, list[Agent]] = {}
    known = {agent.id for agent in session.agents}
    for agent in session.agents:
        if not agent.workflow:
            below.setdefault(agent.parent if agent.parent in known and agent.parent != agent.id else "", []).append(agent)
    placed: set[str] = set()

    def entry(agent: Agent) -> str:
        if agent.id in placed:
            return ""
        placed.add(agent.id)
        return _agent(agent, nodes.get(agent.id, []), listed(below.get(agent.id, [])))

    def listed(agents: Iterable[Agent]) -> str:
        items = "".join(map(entry, agents))
        return f'<ul class="agents">\n{items}</ul>\n' if items else ""

    by_id = {agent.id: agent for agent in session.agents}
    flows = "".join(_workflow(flow, listed(by_id[name] for name in flow.agents if name in by_id))
                    for flow in session.workflows)
    loose = "".join(map(entry, below.get("", [])))
    # What is left can only be a ring of agents that name each other as parents.
    rest = "".join(map(entry, session.agents))
    return f'<ul class="agents">\n{flows}{loose}{rest}</ul>\n' if flows or loose or rest else ""


def _agent(agent: Agent, nodes: list[dict], inner: str) -> str:
    begun, ended = agent.runs[0].started, agent.runs[-1].ended
    work = _opener(agent.id, 0, len(nodes) - 1, _done(nodes)) if nodes else \
        f'<p class="quiet">Its transcript {"is with the session that started it" if agent.copied else "was not kept"}.</p>\n'
    notes = [agent.type, agent.model, "fork" if agent.fork else None, _BEFORE if agent.copied else None,
             f"{len(agent.runs)} runs" if len(agent.runs) > 1 else None]
    return _entry(agent.id, "Agent", agent.description or agent.id, agent.outcome, notes, begun, ended, work + inner)


def _workflow(flow: Workflow, inner: str) -> str:
    notes = [_many(len(flow.agents), "agent") if flow.agents else None, _BEFORE if flow.copied else None]
    if len(flow.agents) > 8:
        inner = f"<details><summary>{notes[0]}</summary>\n{inner}</details>\n"
    return _entry(flow.id, "Workflow", flow.name or flow.id, flow.status, notes, flow.started, flow.ended, inner)


def _entry(name: str, what: str, title: str, outcome: str, notes: list, begun: str | None, ended: str | None,
           inner: str) -> str:
    start, end = seconds(begun), seconds(ended)
    took = _duration(end - start) if start and end and end - start >= 1 else None
    state = "running when captured" if outcome == "running" else outcome
    kind = {"completed": "good", "running": "", "interrupted": "warn", "unknown": "warn"}.get(outcome, "bad")
    said = "".join(f"<span>{_text(note)}</span>" for note in (*notes, took) if note)
    return (f'<li id="{_text(name)}" tabindex="-1"><div class="card"><span class="what">{what}</span> '
            f'<strong>{_text(_short(title, 200))}</strong> <span class="state {kind}">{_text(state)}</span> '
            f'<span class="notes">{said}{_time(begun)}</span></div>\n{inner}</li>\n')


# --- Facts ---

def _header(session: Session, facts: dict) -> str:
    places, cost = counted.folders(facts), facts["recorded_cost_usd"]
    # A denied call also counts as failed there; here each is said once.
    states = Counter(_state(call) for node in session.nodes if node["branch"] == "live" for call in every_call(node))
    troubles = "".join(f' <span class="bad">{states[state]:,} {state}</span>' for state in ("failed", "denied")
                       if states[state])
    lines = sum(one["added"] for one in facts["files"]), sum(one["removed"] for one in facts["files"])
    figures = [
        ("Prompts", _number(facts["prompts"])), ("Steps", _number(facts["steps"])),
        ("Tool calls", _number(facts["calls"]) + troubles),
        ("Agents", _number(facts["agents"]["count"])), ("Workflows", _number(facts["workflows"]["count"])),
        ("Files changed", _number(len(facts["files"])) + (f" <small>+{lines[0]:,} −{lines[1]:,}</small>" if any(lines) else "")),
        ("Commits", _number(len(facts["commits"]))),
    ]
    into, how = counted.input_tokens(facts["usage"])
    tokens = [("Input tokens", f"{into:,} <small>{how}</small>" if into else "0"),
              ("Output tokens", _number(facts["usage"]["output_tokens"])),
              ("Cost", f"${cost:,.2f} <small>Claude Code's own estimate</small>" if isinstance(cost, (int, float)) else "0")]
    shown, spent = ([(name, value) for name, value in row if value != "0"] for row in (figures, tokens))
    start, end = seconds(facts["started"]), seconds(facts["ended"])
    when = [_time(facts["started"], full=True)] if start else []
    if start and end and end - start >= 60:
        when.append(f"over {_duration(end - start)}")
    if facts["worked_ms"]:
        when.append(f"Claude worked {_duration(facts['worked_ms'] / 1000)}")
    where = f"<code>{_text(places[0])}</code>" if places else ""
    if len(places) > 1:
        where += f" and {len(places) - 1} more"
    lines_said = [", ".join(when), where, 'Summary: <a href="summary.md">summary.md</a>, a file beside this page']
    lines_said += [f"A branch of session <code>{_text(name)}</code>. What was said there before is at the top, and not counted here."
                   for name, how in facts["origins"].items() if how == "branch"]
    if facts["open"]:
        lines_said.append('<strong class="warn">The session was still being written when this was captured.</strong>')
    times = {call["id"]: node["at"] for node in session.nodes for call in every_call(node)}
    lists = [(name, _details(name, count, table)) for name, count, table in _fact_lists(facts, times) if count]
    names = ", ".join(name for name, _ in lists)
    details = "".join(table for _, table in lists)
    return (f'<h1>{_text(_title(session, facts))}</h1>\n<p class="when">'
            + "<br>\n".join(line for line in lines_said if line) + '</p>\n'
            + "".join('<dl class="figures">' + "".join(f"<div><dt>{name}</dt><dd>{value}</dd></div>" for name, value in row)
                      + "</dl>\n" for row in (shown, spent) if row)
            + (f'<details class="lists"><summary>{names.capitalize()}</summary>\n{details}</details>\n' if lists else ""))


def _fact_lists(facts: dict, times: dict[str, str | None]) -> Iterator[tuple[str, int, str]]:
    """(name, how many, a table) for facts that are lists. `times` says when each call was made."""
    files, unknown = facts["files"], facts["missing"].get("commands whose changes to files are not known")
    yield "Files changed", len(files), _table(("File", "Lines", "When"), [(
        f'<code class="path">{_text(one["path"])}</code>' + (f" ({one['state']})" if one["state"] != "changed" else "")
        + "".join(f'<br><small>in a worktree: <code class="path">{_text(place)}</code></small>' for place in one["copies"]),
        f"+{one['added']:,} −{one['removed']:,}" + ("" if one["exact"] else " or more"),
        _links(one["calls"], times)) for one in files]) + (
            _quiet(f"Files may be missing here: Claude Code could not tell what {_many(unknown, 'command')} changed.")
            if unknown else "")
    yield "Commits", len(facts["commits"]), _table(("Commit", "Subject", "When"), [(
        f'<code>{_text(one["hash"])}</code>', _text(one["subject"] or "not reported"),
        _links([one["call"]], times)) for one in facts["commits"]]) + _quiet(
            "A quiet commit reports nothing, so it is only in the calls.")
    yield "Pushes", len(facts["pushes"]), _table(("To", "When"), [
        (_text(one["ref"]), _links([one["call"]], times)) for one in facts["pushes"]]) + _quiet(
            "A quiet push reports nothing, so it is only in the calls.")
    yield "Pull requests", len(facts["pull_requests"]), _table(("Pull request", "Repository", "When"), [
        (_link(one["url"]) + (f" ({_text(one['action'])})" if one["action"] else ""), _text(one["repository"]),
         _links(one["calls"], times) or _time(one["at"])) for one in facts["pull_requests"]])
    yield "Tools", len(facts["tools"]), _table(("Tool", "Calls", "Failed or denied"), [
        (_text(one["tool"]), _number(one["calls"]), _number(one["failed"]) if one["failed"] else "")
        for one in facts["tools"]])
    tokens = (*counted.INPUT, "output_tokens", "thinking_tokens")
    rows = [(_text(one["model"]), one) for one in facts["models"]]
    rows += [("All agents", facts["agent_usage"])] if any(facts["agent_usage"].values()) else []
    rows += [(f"Not counted: {branch}", usage) for branch, usage in facts["not_counted"].items()]
    rows += [("Claude Code's own requests", facts["own_requests"])] if facts["own_requests"]["count"] else []
    yield "Models and tokens", len(facts["models"]) or len(rows), _table(
        ("", "Steps", *(f"Input {name}" for name in counted.INPUT.values()), "Output", "of which thinking"),
        [(name, _number(one["steps"]) if "steps" in one else "", *(_number(one.get(key, 0)) for key in tokens))
         for name, one in rows])


def _record(session: Session, facts: dict, record_sha256: str) -> str:
    states = Counter(source["state"] for source in session.sources)
    rows = [
        ("Session", f"<code>{_text(session.id)}</code>"),
        ("Project folder", f"<code>{_text(session.project)}</code>"),
        ("Captured", f'{_time(facts["captured"], full=True)}, capture {session.capture}'),
        ("Came from", "<br>".join(f"<code>{_text(name)}</code>" + (f" ({_text(how)})" if how else "")
                                  for name, how in facts["origins"].items())),
        ("Other titles", "<br>".join(map(_text, facts["other_titles"]))),
        ("Directories", "<br>".join(f"<code>{_text(place)}</code>" for place in counted.folders(facts))),
        ("Claude Code", _text(", ".join(facts["versions"]))),
        ("Git branches", _text(", ".join(facts["git_branches"]))),
        ("Permission modes", _text(", ".join(facts["permission_modes"]))),
        ("Source files", ", ".join(f"{count} {state}" for state, count in states.items())),
        ("Could not be read", "<br>".join(map(_text, session.unread))),
        ("Prompts sent", ", ".join(f"{count:,} {status}" for status, count in facts["requests"].items())),
        ("Not there", "<br>".join(f"{count:,} {_ONE[what] if count == 1 else what}" for what, count in facts["missing"].items())),
        ("Masked", ", ".join(f"{count:,} {_text(rule)}" for rule, count in facts["redactions"].items())),
        ("Earlier pages", "<br>".join(f'<a href="{_text(name)}">{_text(name)}</a>' for name in session.earlier)
         + " The record they were made from was damaged. They may show what could not be read again." if session.earlier else ""),
        ("Record", f"<code>{record_sha256}</code>"),
    ]
    return ('<dl class="facts">' + "".join(f"<div><dt>{name}</dt><dd>{value}</dd></div>\n" for name, value in rows if value)
            + "</dl>\n<p class=\"quiet\">“Verified” means that the whole prompt of a request was put together again and "
            "matches the hash Claude Code kept. Text in the form <code>[redacted:…]</code> was masked by "
            "Chronicle.</p>\n")


def _more(session: Session) -> str:
    """Everything outside the conversation and the agents."""
    shown = {thread.id: list(enumerate(thread.nodes)) for thread in session.threads}
    shown[SHAPES] = list(enumerate(session.shapes))
    names = {SHAPES: ("System prompts and tools", "set"), MODEL_CALLS: ("Claude Code’s own requests", "item"),
             FILES: ("Other files of the session", "file")}
    rows = []
    for thread, (title, one) in names.items():
        if items := shown.get(thread):
            rows.append(_opener(thread, 0, len(items) - 1, f"<span>{title}</span><span>{_many(len(items), one)}</span>"))
    return "".join(rows)


# --- Small pieces ---

def _text(value: object) -> str:
    return html.escape("" if value is None else str(value)).replace("\0", "\N{SYMBOL FOR NULL}")  # HTML has no such character


def _short(text: str, limit: int) -> str:
    text = " ".join(text[:limit * 4].split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _many(count: int, what: str) -> str:
    return f"{count:,} {what}{'' if count == 1 else 's'}"


def _number(value: object) -> str:
    return f"{value:,}" if isinstance(value, int) else _text(value)


def _size(count: object) -> str:
    if not isinstance(count, int):
        return ""
    return _many(count, "byte") if count < 1000 else f"{count / 1000:,.0f} kB" if count < 1e6 else f"{count / 1e6:,.1f} MB"


def _duration(time: float) -> str:
    rest = round(time)
    if rest < 60:
        return f"{rest} s"
    if rest < 3600:
        return f"{rest // 60} min"
    if rest < 86400:
        return f"{rest // 3600} h {rest % 3600 // 60:02} min"
    return f"{rest // 86400} d {rest % 86400 // 3600} h"


def _time(at: str | None, full: bool = False) -> str:
    """A time in UTC, which page.js turns into the reader's own."""
    if seconds(at) is None:
        return ""
    at = iso(seconds(at))
    return f'<time datetime="{at}"{" data-full" if full else ""}>{at[:10]} {at[11:16]}</time>'


def _links(names: list[str], times: dict[str, str | None]) -> str:
    """Calls by the time of the step they were made in."""
    shown = ", ".join(f'<a href="#{_text(name)}">{_time(times[name]) or "call"}</a>' for name in names[:12])
    return shown + (f" and {len(names) - 12} more" if len(names) > 12 else "")


def _link(url: str) -> str:
    if not re.match(r"https?://", url):
        return _text(url)
    return f'<a href="{_text(url)}" rel="noreferrer noopener">{_text(url)}</a>'


def _table(names: tuple[str, ...], rows: list[tuple[str, ...]]) -> str:
    head = "".join(f'<th scope="col">{name}</th>' for name in names)
    return f"<table><thead><tr>{head}</tr></thead>\n<tbody>" + "".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>\n" for row in rows) + "</tbody></table>\n"


def _quiet(text: str) -> str:
    return f'<p class="quiet">{_text(text)}</p>\n'


def _details(name: str, count: int, content: str) -> str:
    return f'<details><summary>{name} <small>{count:,}</small></summary>\n<div class="wide">{content}</div></details>\n'
