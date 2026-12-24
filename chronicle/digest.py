"""What Claude gets to see of a session: who said what, what was done, and how each agent ended.

Everything of the main conversation is told in order. A line quoted from the session starts with
"| " and any other text from it stands inside one line, so whatever a session holds, it cannot
pass for another speaker, for an id or for the end of the record.

When a session is too long, details go first: LEVELS says in which order. A prompt can be
shortened, which the text then says, but it is never left out.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from functools import cached_property

from .agents import NOTIFICATION, RESULT, Agent, Run, Workflow
from .bodies import dig, dump, string, unwrapped
from .claude_cli import estimate_tokens
from .facts import PROMPTS, folders, lines as changed_lines, output, short_path
from .model import MAIN, Session, every_call, is_repeated
from .speaker import as_typed
from .terminal import ESCAPES
from .wording import many

PART_TOKENS = 115_000  # of the text for one call, as claude_cli.estimate_tokens counts them
AN_ID = re.compile(r"\b[tscnaw]-[\w-]+")
_NUMBER = re.compile(r"\d+(?:[.,:]\d+)*")
_GROUPED = re.compile(r"(?<![\d.,:])\d{1,3}(?:[ \u00a0\u2009\u202f'’]\d{3})+(?:[.,]\d+)?(?!\d)")  # 12 500, or two numbers
REQUESTS = tuple(origin for origin in PROMPTS if origin != "command")  # what Claude has to answer


@dataclass(frozen=True)
class Digest:
    facts: str  # what code knows about the whole session
    parts: tuple[str, ...]  # the session in order; more than one when it is too long for one call
    ids: frozenset[str]  # what a decision may cite

    @property
    def text(self) -> str:
        return "\n".join((self.facts, *self.parts))

    @property
    def hash(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8", "replace")).hexdigest()

    @cached_property
    def numbers(self) -> frozenset[str]:
        """Every number in the text, as `digits` gives them, and its beginnings: 2.1 is there when 2.1.357 is."""
        text = AN_ID.sub("", self.text)
        found = {*_NUMBER.findall(text), *_GROUPED.findall(text)}
        return frozenset(digits(number[:end.end()]) for number in found for end in re.finditer(r"\d+", number))

    def unknown_numbers(self, text: str) -> int:
        """How many numbers of a text are not in this one, however they are written."""
        text = AN_ID.sub("", text)
        apart = {digits(number) for number in _NUMBER.findall(_GROUPED.sub(" ", text))}
        grouped = {digits(group) for group in _GROUPED.findall(text)
                   if not {digits(number) for number in _NUMBER.findall(group)} <= self.numbers}
        return len((apart | grouped) - self.numbers)


@dataclass(frozen=True)
class Level:
    """How many characters each kind of text may have."""
    prompt: int
    reply: int
    report: int  # what an agent, a workflow or a background task returned
    recap: int  # a summary Claude wrote at a compaction, when what it repeats is told as well
    note: int  # what Claude noted for itself between calls
    members: int  # all agents of one workflow together
    call: int
    error: int
    output: int  # of a call that went well
    run: int = 0  # all calls until Claude says something again; 0 gives each call its own line


LEVELS = (
    Level(prompt=20_000, reply=10_000, report=6_000, recap=6_000, note=2_000, members=12_000, call=300, error=800, output=300),
    Level(prompt=12_000, reply=6_000, report=4_000, recap=3_000, note=1_000, members=6_000, call=200, error=400, output=120),
    Level(prompt=8_000, reply=4_000, report=3_000, recap=1_500, note=600, members=3_000, call=140, error=300, output=0),
    Level(prompt=5_000, reply=3_000, report=2_000, recap=800, note=400, members=1_000, call=80, error=200, output=0, run=400),
    Level(prompt=2_500, reply=1_500, report=1_000, recap=400, note=200, members=300, call=60, error=150, output=0, run=200),
)
PARTED = LEVELS[3]  # when even the last level is too long for one call, several calls see this much

_SHOWN = {  # the inputs that say what a call did
    "Bash": ("description", "command"), "Read": ("file_path",), "Edit": ("file_path", "new_string"),
    "Write": ("file_path", "content"), "NotebookEdit": ("notebook_path", "new_source"), "Grep": ("pattern", "path"),
    "Glob": ("pattern", "path"), "WebFetch": ("url", "prompt"), "WebSearch": ("query",), "Skill": ("skill", "args"),
    "SendMessage": ("to", "message"), "REPL": ("description", "code"),
}
_PATHS = ("file_path", "notebook_path", "path")  # the inputs that are a path and nothing else
_SILENT = {"Read", "Edit", "MultiEdit", "Write", "NotebookEdit", "Grep", "Glob", "Skill", "ToolSearch"}  # output not told
_SHELL = {"Bash", "BashOutput", "REPL"}  # what matters stands at the end of the output
_SPEAKERS = {
    "typed": "USER", "midturn": "USER, while Claude was working", "command": "USER ran a command",
    "sdk": "PROMPT FROM A PROGRAM", "peer": "MESSAGE FROM ANOTHER SESSION", "agent": "MESSAGE FROM AN AGENT OF THIS SESSION",
    "coordinator": "MESSAGE FROM THE COORDINATOR",
    "schedule": "SCHEDULED PROMPT", "other": "MESSAGE",
}
_PRINTS = ("command output", "local_command")
_ATTACHED = ("file", "directory", "mcp_resource", "pdf_reference", "selected_lines_in_ide")
_NOTICES = {  # what says why Claude went on: who speaks, and the kind of text whose limit it has
    # Not the recap that Claude Code writes when the user is away: it is late, and only repeats what was said.
    "queued, delivery unknown": ("USER typed this, but it is not known whether Claude ever saw it", "prompt"),
    "interrupted": ("USER INTERRUPTED CLAUDE", "error"), "API error": ("API ERROR", "error"),
    "meta": ("CLAUDE CODE told Claude", "error"), "expanded command": ("WHAT THAT COMMAND TELLS CLAUDE", "note"),
    "edited_text_file": ("A FILE CHANGED since Claude last read it, by the user or a program", "error"),
    **dict.fromkeys(_ATTACHED, ("ATTACHED to that", "report")),
    **dict.fromkeys(_PRINTS, ("WHAT THAT COMMAND PRINTED", "error")),
}
_PRINTED = re.compile(r"</?(?:local-command|bash)-std(?:out|err)>")
_CHANGED = re.compile(r"\ANote: (.*?) (?:changed on disk|was modified)\b.*")  # the changed lines follow, if they are told
_ADDED = re.compile(r"\n?(?:Shell cwd was reset to .*|\(Bash completed with no output\))\s*\Z")  # by Claude Code to an output
_ROUTINE = re.compile(  # what Claude Code adds by itself: reminders, the names of a command it expands, the sizes of pictures
    r"\s*(?:<(system-reminder|local-command-caveat)>.*</\1>|<command-(?:name|message)>.*|(?:\[Image: [^\n]*\]\s*)+)\s*", re.S)
_APART = {"rewound": " (the user later went back to before this)", "old": " (no longer in the transcript)"}
_TAG = re.compile(r"<(task-id|summary|event)>(.*?)</\1>", re.S)
_OTHER_VERSION = re.compile(r"-old(-\d+)?$")  # the id of a row whose newer version is there as well
_BREAK = re.compile("\r\n|[\r\x0b\x0c\x1c-\x1f\x85\u2028\u2029]")
_INVISIBLE = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\U000e0000-\U000e007f]")


def has_work(facts: dict) -> bool:
    """Whether anything was asked or done, so that there is something to tell, also if it was taken back later."""
    return bool(facts["steps"] or facts["turns"].keys() & set(REQUESTS) or facts["not_counted"].keys() - {"inherited"})


def build(session: Session, facts: dict) -> Digest:
    """The same session gives the same digest, and one that only grew the same first parts."""
    about = _about(session, facts)
    room = PART_TOKENS - estimate_tokens(about)
    for level in LEVELS:
        told = _Told(session, level)
        text = "\n".join(entry for _, entry in told.entries)
        if estimate_tokens(text) <= room:
            return Digest(about, (text,), frozenset(told.ids))
    told = _Told(session, PARTED)
    return Digest(about, tuple(_parts(told.entries)), frozenset(told.ids))


def _parts(entries: list[tuple[str, str]]) -> Iterator[str]:
    """Entries packed from the start, so that parts stay the same when more is added at the end."""
    part: list[str] = []
    size = 0
    for prompt, entry in entries:
        tokens = estimate_tokens(entry) + 1
        if part and size + tokens > PART_TOKENS:
            yield "\n".join(part)
            part, size = [], 0
            if prompt:
                part = [f"(This goes on with the work on the prompt: {prompt})"]
        part.append(entry)
        size += tokens
    yield "\n".join(part)


# --- The session in order ---

class _Told:
    """The main thread at one level: `entries` holds pairs of the prompt being worked on and a text."""

    def __init__(self, session: Session, level: Level):
        self.session, self.level = session, level
        self.entries: list[tuple[str, str]] = []
        self.ids: set[str] = set()
        self._prompt = ""
        self._commanded = False  # whether Claude has done nothing yet since the user ran a command
        self._calls: list[tuple[str, dict]] = []  # the calls of a run that is not told yet, with their steps
        self._done: set[str] = set()  # agents and workflows whose end is told
        self._open: dict[str, Run] = {}  # by agent, what goes on in the background and ends without a notification
        self._reports: list[str] = []  # long ones that are told already, as `_words`: a message may bring the same
        self._messages: list[str] = []  # of agents, which are told already, in the same form
        self._agents = {agent.id: agent for agent in session.agents}
        self._flows = {flow.id: flow for flow in session.workflows}
        self._tasks = {flow.task_id: flow for flow in session.workflows if flow.task_id}
        self._back: dict[str, list[tuple[Agent, Run]]] = defaultdict(list)  # by the turn that brought a report
        for agent in session.agents:
            for run in agent.runs:
                if run.notice:
                    self._back[run.notice].append((agent, run))
        self._saved = {node["id"]: _text(node["body"]) for node in session.nodes
                       if node.get("kind") in ("saved output", "background output")}
        main = [node for node in session.threads[0].nodes
                if node["branch"] != "inherited" and not any(_OTHER_VERSION.search(one["id"]) for one in (node, *every_call(node)))]
        self._announced = {tags.get("task-id") for node in main if node.get("origin") == "notification"
                           for tags, _ in _tasks(_text(node["body"]))}
        self._last_words = next((node["id"] for node in reversed(main) if _speaks(node) and node["branch"] == "live"), None)
        self._copied([node for node in session.threads[0].nodes if node["branch"] == "inherited" and not is_repeated(node)])
        for node in main:
            {"turn": self._turn, "step": self._step, "notice": self._notice}[node["t"]](node)
        self._run()
        self._others(main)
        self._end(main)

    def _copied(self, nodes: list[dict]) -> None:
        """What a branch of another session goes on from: that is told where it was said."""
        parents = [name for name, how in self.session.state.origins.items() if how == "branch"]
        prompts = [_text(node["body"]) for node in nodes if node.get("origin") in REQUESTS]
        if parents and prompts:
            replies = ["\n".join(_said(block) or "" for block in node["blocks"] if block["t"] != "note")
                       for node in nodes if _speaks(node)]
            self._add(f"THIS SESSION IS A BRANCH of session {_line(', '.join(parents), 200)}. What came before it there, "
                      f"{many(len(prompts), 'prompt')}, is not told here and is no work of this session. The last prompt there was:",
                      _quote(prompts[-1], self.level.note),
                      "Claude's last reply there was:" if replies else "", _quote("".join(replies[-1:]), self.level.note))

    def _add(self, *lines: str) -> None:
        self.entries.append((self._prompt, "\n".join(line for line in lines if line)))

    def _say(self, name: str, label: str, text: str, limit: int) -> None:
        """One thing somebody said, under its id."""
        self._run()
        self._add(f"{self._id(name)} {label}:", _quote(text, limit))

    def _id(self, name: str) -> str:
        self.ids.add(name)
        return f"[{name}]"

    def _turn(self, node: dict) -> None:
        origin, text = node["origin"], "\n".join(filter(None, (_text(node["body"]), _files(node["body"]))))
        self._commanded = origin == "command"
        if origin == "notification":
            self._notification(node, text)
            return
        when = f", {node['at'][:16].replace('T', ' ')} UTC" if node["at"] else ""
        if origin == "compaction":
            limit = self.level.recap if self.entries else self.level.prompt
            self._say(node["id"], f"RECAP that Claude wrote when the conversation was compacted{when}", text, limit)
            return
        if origin == "command":
            text = as_typed(text) or text
        if origin in PROMPTS and node["branch"] != "rewound":
            self._prompt = _line(text, 200)
        label, limit = _SPEAKERS[origin] + when + _APART.get(node["branch"], ""), self.level.prompt
        if origin == "agent":
            limit, words = self.level.report, _words(text)
            if any(report in words for report in self._reports):
                self._run()
                self._add(f"{self._id(node['id'])} {label}: its report, which is told above.")
                return
            self._messages.append(words)
        self._say(node["id"], label, text, limit)

    def _notice(self, node: dict) -> None:
        kind, text = node["kind"], _text(node["body"])
        if kind == "meta" and _ROUTINE.fullmatch(text) or text.lstrip().startswith("<task-notification>"):
            return
        if kind in ("meta", "skill") and self._commanded:
            kind = "expanded command"
        if kind not in _NOTICES:
            return
        label, limit = _NOTICES[kind]
        if kind in _PRINTS:
            text = _PRINTED.sub("", text)
        elif kind in _ATTACHED:
            text = "\n".join(unwrapped(string(part.get("text"))) for part in node["body"])
        elif kind == "edited_text_file":
            text = _CHANGED.sub(r"\1", unwrapped(text))
            if self.level.run and "\n" not in text:
                return  # a name without a change is not worth a break in a run of calls
        if text.strip():
            limit = getattr(self.level, limit)
            self._say(node["id"], label + _APART.get(node["branch"], ""), _gist(text, limit), limit)

    def _step(self, node: dict) -> None:
        name, undone = node["id"], node["branch"] == "rewound"
        self._commanded = False
        for block in node["blocks"]:
            text = _said(block)
            if text is None:
                if not undone:
                    self._call(name, block)
            elif not text.strip():
                continue
            elif block["t"] == "note" and not undone:
                self._say(name, "Claude's note", text, self.level.note)
            elif block["t"] != "note":
                limit = LEVELS[0].reply if name == self._last_words else self.level.reply
                self._say(name, "CLAUDE" + _APART.get(node["branch"], ""), _gist(text, limit), limit)

    # --- Calls ---

    def _call(self, step: str, call: dict) -> None:
        tool = call["tool"]
        self._agent_stopped(call["agent"])  # before it is woken again
        if call["workflow"] in self._flows and tool == "Workflow":
            self._workflow_started(self._flows[call["workflow"]])
        elif call["agent"] in self._agents and tool in ("Agent", "Task"):
            self._agent_started(self._agents[call["agent"]], call)
        elif tool == "AskUserQuestion":
            self._question(call)
        elif tool == "ExitPlanMode":
            self._say(call["id"], "CLAUDE proposed a plan", string(dig(call["input"], "plan")), self.level.reply)
            self._add("Answer:", _quote(output(call), self.level.error))
        elif string(dig(call, "permission", "denial")).startswith("user"):
            refused = f"USER REFUSED this call: {self._what(call, self.level.call)}"
            self._say(call["id"], refused, output(call), self.level.prompt)
        elif dig(call, "result", "notes", "userModified"):
            written = "\n".join(change["text"] for change in call["result"].get("changes", ()))
            self._say(call["id"], f"USER CHANGED this before accepting it: {self._what(call, self.level.call)}. What was written instead",
                      written or output(call), self.level.prompt)
        elif self.level.run:
            self._calls.append((step, call))
        else:
            self._add(f"{self._id(step)} {self._what(call, self.level.call)}{self._came(call)}")
            for inner in every_call({"blocks": call.get("calls", ())}):
                self._add(f"  in it: {self._what(inner, self.level.call)}{self._came(inner)}")
        if tool == "SendMessage" and call["agent"] in self._agents:
            self._agent_goes_on(self._agents[call["agent"]], call)
        elif tool == "TaskStop" and dig(call, "result", "error") is False:
            self._stopped(string(dig(call["input"], "task_id")))

    def _what(self, call: dict, limit: int) -> str:
        """The tool and what it was asked, in one line."""
        given = call["input"]
        shown = [_line(text, limit) for name in _SHOWN.get(call["tool"], ()) if (text := self._input(given, name))]
        # Where there is room for one thing only, a description says more than the start of a command.
        if call["tool"] not in _SHOWN and isinstance(given, dict):  # words say more than coordinates and switches
            shown = [_line(value, limit) for value in given.values() if isinstance(value, str) and value]
        text = " · ".join(shown[:1] if self.level.run else shown) or (dump(given) if given else "")
        return f"{_line(call['tool'], 80) or 'A tool without a name'}: {_line(text, limit)}"

    def _input(self, given: object, name: str) -> str:
        """A text that a call was given. Only a path is told from the folder of the session: a command may be about that folder."""
        text = string(dig(given, name))
        return name in _PATHS and short_path(text, self.session.state.directories) or text

    def _came(self, call: dict) -> str:
        """How a call went, where that says something."""
        if call["result"] is None:
            return " → no result recorded"
        if denial := string(dig(call, "permission", "denial")):
            return f" → NOT RUN ({_line(denial, 40)}): {_line(output(call), self.level.error)}"
        if call["result"]["error"]:
            return f" → FAILED: {_line(self._output(call), self.level.error, tail=call['tool'] in _SHELL)}"
        if call["tool"] in _SILENT or not self.level.output:
            return ""
        text = " ".join(filter(None, (_line(self._output(call), self.level.output, tail=call["tool"] in _SHELL),
                                      _files(dig(call, "result", "body")))))
        return f" → {text}" if text else ""

    def _output(self, call: dict) -> str:
        """All that a call gave back: when that was too long for Claude or came later, the result has only a part or nothing."""
        return _ADDED.sub("", self._saved.get(string(dig(call, "result", "saved", "file"))) or output(call))

    def _last_line(self, calls: tuple[dict, ...]) -> str:
        """The last line that the last command printed: a short one with words in it often is its result."""
        last = next((call for call in reversed(calls) if call["tool"] in _SHELL), None)
        saved = dig(last, "result", "saved")
        if last is None or dig(last, "result", "error") or saved and saved["file"] not in self._saved:
            return ""
        output = self._output(last)
        line = _clean(output[_past_code(output, max(len(output) - 2000, 0)):]).rstrip().rpartition("\n")[2]
        return f". Last output: {_line(line, 200)}" if len(line) <= self.level.call and re.search(r"[^\W\d_]{2}", line) else ""

    def _run(self) -> None:
        """Tell the calls that waited, all in one line."""
        if not self._calls:
            return
        steps, calls = zip(*self._calls)
        self._calls = []
        if len(calls) == 1:
            self._add(f"{self._id(steps[0])} {self._what(calls[0], self.level.call)}{self._came(calls[0])}{self._last_line(calls)}")
            return
        groups: dict[str, list[dict]] = defaultdict(list)
        for call in calls:
            groups[_line(call["tool"], 80)].append(call)
        said = []
        for tool, group in groups.items():
            each = self.level.run // len(groups) // self.level.call or 1
            what = [self._what(call, self.level.call).partition(": ")[2] for call in group[:each]]
            said.append(f"{tool} ×{len(group)} ({'; '.join(what)}{'; …' if len(group) > each else ''})")
        line = f"{self._id(steps[0])} {len(calls)} calls: {', '.join(said)}"
        failed = [f"{self._what(call, self.level.call)}{self._came(call)}" for call in calls if dig(call, "result", "error")]
        if failed:
            line += f". {len(failed)} of them failed: {failed[0]}" + (f"; the last one: {failed[-1]}" if len(failed) > 1 else "")
        self._add(line + self._last_line(calls))

    def _question(self, call: dict) -> None:
        self._run()
        asked = [question for question in _items(dig(call["input"], "questions")) if isinstance(question, dict)]
        answers = dig(self.session.details.get(call["id"]), "answers")
        lines, label = [], f"{self._id(call['id'])} CLAUDE ASKED THE USER:"
        for question in asked or [{}]:
            text = string(question.get("question"))
            lines += [label, _quote(text, self.level.reply)]
            label = "CLAUDE ALSO ASKED:"
            options = "; ".join(filter(None, (_line(dig(option, "label"), 200) for option in _items(question.get("options")))))
            lines.append(f"The options: {options}" if options else "")
            if chosen := dig(answers, text):
                lines += ["THE USER ANSWERED:", _quote(chosen if isinstance(chosen, str) else dump(chosen), self.level.prompt)]
        if not isinstance(answers, dict):
            lines += ["What came back:", _quote(output(call), self.level.prompt)]
        if added := dig(self.session.details.get(call["id"]), "annotations"):
            lines += ["THE USER ADDED:", _quote(dump(added), self.level.prompt)]
        self._add(*lines)

    # --- Agents and workflows ---

    def _agent_started(self, agent: Agent, call: dict) -> None:
        self._run()
        kind = f" ({_line(agent.type, 60)})" if agent.type else ""
        self._add(f"{self._id(agent.id)} AGENT STARTED{kind}: {_line(agent.description, 200)}. Its task:",
                  _quote(_text(agent.task), self.level.report // 3))
        self._agent_goes_on(agent, call)

    def _agent_goes_on(self, agent: Agent, call: dict) -> None:
        """What a call started has ended with the call, or else where something says so: a notification, or a call that stops it."""
        for run in agent.runs:
            if run.call == call["id"] and not run.notice:
                self._open[agent.id] = run
        launched = string(dig(self.session.details.get(call["id"]), "status")).endswith("_launched")
        if call["tool"] != "SendMessage" and not launched:
            self._agent_stopped(agent.id)

    def _agent_stopped(self, name: str | None) -> None:
        if run := self._open.pop(name, None):
            self._agent_ended(self._agents[name], run)

    def _stopped(self, task: str) -> None:
        self._agent_stopped(f"a-{task}")
        flow = self._tasks.get(task)
        if flow and flow.id not in self._done and task not in self._announced:
            self._workflow_ended(flow)

    def _agent_ended(self, agent: Agent, run: Run) -> None:
        self._run()
        self._done.add(agent.id)
        report, words = _gist(_text(run.report), self.level.report), _words(_text(run.report))
        ended = f"{self._id(agent.id)} AGENT {_ended(run.outcome)}: {_line(agent.description, 200)}."
        if len(words) > 200:
            if any(words in message for message in self._messages):
                self._add(f"{ended} Its report is told above, in its message.")
                return
            self._reports.append(words)
        self._add(ended + (" It reported:" if report else ""), _quote(report, self.level.report))

    def _workflow_started(self, flow: Workflow) -> None:
        self._run()
        phases = ", ".join(_line(string(dig(phase, "title")), 80) for phase in flow.phases)
        self._add(f"{self._id(flow.id)} WORKFLOW STARTED: {_line(flow.name, 100)}. {_line(flow.summary, 600)}"
                  + (f" Phases: {_line(phases, 600)}." if phases else ""))

    def _workflow_ended(self, flow: Workflow) -> None:
        self._run()
        self._done.add(flow.id)
        lines = [f"{self._id(flow.id)} WORKFLOW {_ended(flow.status)}: {_line(flow.name, 100)}."
                 + (f" Error: {_line(flow.error, self.level.error)}" if flow.error else "")]
        lines += self._members([self._agents[name] for name in flow.agents if name in self._agents])
        if flow.result is not None:
            result = flow.result if isinstance(flow.result, str) else dump(flow.result)
            lines += ["Its result:", _quote(_gist(result, self.level.report), self.level.report)]
        self._add(*lines)

    def _members(self, agents: list[Agent]) -> Iterator[str]:
        """A line for each agent as long as there is room, those that did not complete first."""
        self._done.update(agent.id for agent in agents)
        if not agents:
            return
        outcomes = Counter(_line(agent.outcome, 40) for agent in agents)
        yield "Agents: " + ", ".join(f"{count} {name}" for name, count in outcomes.most_common())
        each = self.level.members // len(agents)
        if each < 200:  # too little to say what they found
            names = "; ".join(_line(agent.description, 80) for agent in agents)
            yield f"They were: {_line(names, max(self.level.members, 600))}"
            agents = [agent for agent in agents if agent.outcome != "completed"][:20]
        for agent in agents:
            report = _line(_gist(_text(agent.runs[-1].report), max(each, 200)), max(each, 200))
            yield (f"- {self._id(agent.id)} {_line(agent.description, 100)}, {_line(agent.outcome, 40)}"
                   + (f": {report}" if report else ""))

    def _notification(self, node: dict, text: str) -> None:
        for agent, run in self._back.get(node["id"], ()):
            self._agent_ended(agent, run)
        for tags, result in _tasks(text) or [({"summary": text}, "")]:
            name = tags.get("task-id", "")
            if flow := self._tasks.get(name):
                if flow.id not in self._done:
                    self._workflow_ended(flow)
            elif f"a-{name}" not in self._agents:
                self._run()
                said = _line(tags.get("summary") or f"Task {name}", self.level.error)
                event = _line(tags.get("event", ""), self.level.error)
                report = _gist(result, self.level.report)
                self._add(f"{self._id(node['id'])} NOTICE: {said}" + (f" → {event}" if event else "")
                          + (" It reported:" if report else ""), _quote(report, self.level.report))

    def _others(self, main: list[dict]) -> None:
        """Agents and workflows of whose end nothing told, and those that the main thread did not start."""
        self._prompt = ""
        for name in list(self._open):
            self._agent_stopped(name)
        undone = {call["id"] for node in main if node["branch"] == "rewound" for call in every_call(node)}
        for flow in self.session.workflows:
            if flow.id not in self._done and not flow.copied and not undone.intersection(flow.calls):
                self._workflow_ended(flow)
        loose = [agent for agent in self.session.agents
                 if agent.id not in self._done and not agent.copied and agent.call not in undone]
        if loose:
            self._add("AGENTS that other agents started, or of which it is not known who did.", *self._members(loose))

    def _end(self, main: list[dict]) -> None:
        """What the last rows say about how it ended."""
        live = [node for node in main if node["branch"] == "live"]
        asked = [place for place, node in enumerate(live) if node.get("origin") in REQUESTS]
        said = []
        after = live[asked[-1]:] if asked else []
        if asked and not any(map(_speaks, after)):
            said.append("The last prompt got no final reply.")
        elif asked and not any(map(_ends_turn, after)):
            said.append("Claude's last words came with another call, and nothing after them says that the work was done.")
        running = [one.id for one in (*self.session.agents, *self.session.workflows)
                   if (one.outcome if isinstance(one, Agent) else one.status) == "running"]
        if running:
            said.append(f"Still running then: {', '.join(running[:20])}.")
        self._add("THE RECORD ENDS HERE.", *said)


def _ended(outcome: str) -> str:
    return "WAS STILL RUNNING" if outcome == "running" else f"ENDED, {_line(outcome, 40)}"


def _items(value: object) -> list:
    return value if isinstance(value, list) else []


def _tasks(text: str) -> list[tuple[dict[str, str], str]]:
    """The tags and the report of every task notification in a text."""
    return [(dict(_TAG.findall(block.split("<result>")[0])), result[1] if (result := RESULT.search(block)) else "")
            for block in NOTIFICATION.findall(text)]


def _said(block: dict) -> str | None:
    """The words of a block, or None for a call. A program that asks for an answer in a form gets it by a call."""
    if _is_answer(block):
        return dump(block["input"])
    return None if block["t"] == "call" else string(block.get("text"))


def _is_answer(block: dict) -> bool:
    return block["t"] == "call" and block["tool"] == "StructuredOutput" and dig(block, "result", "error") is False


def _speaks(node: dict) -> bool:
    return node["t"] == "step" and any(block["t"] != "note" and (_said(block) or "").strip() for block in node["blocks"])


def _ends_turn(node: dict) -> bool:
    """Whether Claude stopped by itself: after a call it goes on, unless something keeps it from that."""
    return node["t"] == "step" and (any(map(_is_answer, node["blocks"]))
                                    or node["stop"] != "tool_use" and bool(node["stop"] or _speaks(node)))


# --- What code knows ---

def _about(session: Session, facts: dict) -> str:
    lines = [f"Folder: {_line(', '.join(folders(facts)[:5]), 600) or 'not recorded'}"]
    if facts["git_branches"]:
        lines.append(f"Git branches: {_line(', '.join(facts['git_branches']), 300)}")
    if facts["title"]:
        lines.append(f"Title in Claude Code: {_line(facts['title'], 200)}")
    files = facts["files"]
    if files:
        most = sorted(files, key=lambda file: (-file["added"] - file["removed"], file["path"]))[:40]
        named = [f"{_line(short_path(file['path'], facts['directories']), 200)} "
                 f"({', '.join(filter(None, (file['state'], changed_lines([file]))))})" for file in most]
        lines.append(f"Files changed with Claude's tools, {len(files)} in all, most changed first: {'; '.join(named)}")
    for commit in facts["commits"][:40]:
        lines.append(f"Commit {_line(commit['hash'], 64)}: {_line(commit['subject'], 200) or 'subject not reported'}")
    if facts["pushes"]:
        lines.append(f"Pushed to: {_line(', '.join(dict.fromkeys(push['ref'] for push in facts['pushes'])), 300)}")
    lines += [f"Pull request: {_line(pull['url'], 300)}" for pull in facts["pull_requests"][:10]]
    return "\n".join(lines)


# --- Text ---

def digits(number: str) -> str:
    """The digits of a number, however it is written: 1,804 and 1 804 are the same, and so are 03 and 3."""
    return "".join(str(unicodedata.decimal(sign)) for sign in number if sign.isdecimal()).lstrip("0") or "0"


def _text(parts: Iterable[dict] | None) -> str:
    return "\n".join(string(part.get("text")) for part in parts or ())


def _words(text: str) -> str:
    """To compare texts by: in the message that brings a report its lines are indented."""
    return " ".join(text.split())


def _files(parts: Iterable[dict]) -> str:
    """What came with a text."""
    kinds = Counter("image" if string(part.get("media")).startswith("image/") else "file" for part in parts if "file" in part)
    came = ", ".join(many(count, kind) for kind, count in kinds.items())
    return f"({came} came with this)" if came else ""


def _quote(text: str, limit: int) -> str:
    lines = _cut(_clean(text).strip("\n").rstrip(), limit).split("\n")
    return "\n".join(f"| {line.rstrip()}" for line in lines if line.strip())


def _clean(text: str) -> str:
    """What a person sees of a text, and one kind of line break: a terminal wrote its progress over one line with others."""
    if text.isprintable():  # which most of the short ones are
        return text
    return _INVISIBLE.sub("", _BREAK.sub("\n", ESCAPES.sub("", text)))


def _past_code(text: str, place: int) -> int:
    """The place, or the end of the code for a terminal in which it stands."""
    code = ESCAPES.match(text, max(text.rfind("\x1b", 0, place), 0))
    return max(place, code.end()) if code else place


def _cut(text: str, limit: int) -> str:
    """Two thirds from the start and one from the end, with a line that says what is missing."""
    if len(text) <= limit:
        return text
    start, end = limit * 2 // 3, limit // 3
    return f"{text[:start]}\n[… {many(len(text) - start - end, 'character')} left out here …]\n{text[-end:]}"


def _line(text: object, limit: int, tail: bool = False) -> str:
    """The start, or the tail, of a text as one line."""
    text = cut = string(text)
    if len(text) > limit * 4:
        place = _past_code(text, len(text) - limit * 4 if tail else limit * 4)
        cut = text[place:] if tail else text[:place]
    line = " ".join(_clean(cut).split())
    if len(line) <= limit and len(cut) == len(text):
        return line
    return "…" + line[-limit:].lstrip() if tail else line[:limit].rstrip() + "…"


def _gist(text: str, limit: int) -> str:
    """A long structured result as an outline of all of it: its long texts are cut, not its end."""
    if len(text) <= limit or not text.lstrip().startswith(("{", "[")):
        return text
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        return text
    for length, items in ((800, 40), (400, 20), (300, 8), (200, 4), (150, 2), (100, 1), (60, 1)):
        outline = dump(_outlined(value, length, items))
        if len(outline) <= limit:
            break
    return outline


def _outlined(value: object, length: int, items: int) -> object:
    if isinstance(value, str):
        return _line(value, length) if len(value) > length else value
    if isinstance(value, list):
        kept = [_outlined(item, length, items) for item in value[:items]]
        return [*kept, f"… {len(value) - items} more"] if len(value) > items else kept
    if isinstance(value, dict):
        return {key: _outlined(item, length, items) for key, item in value.items()}
    return value
