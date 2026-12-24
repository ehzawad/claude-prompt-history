"""The part of the page that needs no script, against the nodes and the index behind it.

Other modules compare nodes and index with the transcripts. Here every prompt, reply, card, time, count and link of the
outline has to say what they say, under the id they have, and every node must be reachable from it.
"""

from __future__ import annotations

import html
import re
from collections import Counter, defaultdict

from bodies import FILE_REFERENCE
from placing import instant
from silent import Silent
from unpack import Element, drawable, in_lines, one_line

# Who speaks, in the page's words. Only the first four are prompts, and those stand there whole.
SPEAKERS = {"typed": "You", "command": "You", "midturn": "You, while Claude was working", "sdk": "Prompt from a program",
            "notification": "Task notification", "peer": "Message from another session",
            "agent": "Message from an agent of this session", "coordinator": "Coordinator",
            "compaction": "Conversation compacted", "schedule": "Message", "other": "Message"}
PROMPTS = {"typed", "command", "midturn", "sdk"}
# How the page names what is no part of how the session ended.
APART = {"rewound": "Rewound", "old": "No longer in the transcript", "inherited": "Copied from another transcript"}
COMPACTED = "Claude went on from a summary of everything before."
# Threads that belong to nobody, with the name and the unit they are listed by.
ASIDE = {"shapes": ("System prompts and tools", "set"), "model-calls": ("Claude Code\u2019s own requests", "item"),
         "files": ("Other files of the session", "file")}
# What a closed part says it holds. Notes are mentioned only where there is nothing else.
COUNTED = ("message", "step", "tool call", "agent", "workflow", "API error")
SHORTEST_CUT = 80
SUMMARY = ("summary.md", "summary.md")
BESIDE = "Summary: summary.md, a file beside this page"
OPEN = "The session was still being written when this was captured."
BRANCH = "A branch of session {}. What was said there before is at the top, and not counted here."


def amount(number: int, unit: str) -> str:
    return f"{number:,} {unit}{'' if number == 1 else 's'}"


def lasted(seconds: float) -> str:
    """A length of time in the two largest units, as the page writes it."""
    seconds = round(seconds)
    if seconds < 60:
        return f"{seconds} s"
    minutes, hours, days = seconds // 60, seconds // 3600, seconds // 86400
    if minutes < 60:
        return f"{minutes} min"
    return f"{hours} h {minutes % 60:02} min" if hours < 24 else f"{days} d {hours % 24} h"


def calls_of(node: dict) -> list[dict]:
    """The calls of a step, and those that the program in a call made."""
    calls = [block for block in node.get("blocks") or [] if isinstance(block, dict) and block.get("t") == "call"]
    return [each for call in calls for each in (call, *(call.get("calls") or []))]


def tally(node: dict) -> Counter:
    """What a closed part of the page says it holds."""
    kind = node.get("t")
    if kind != "step":
        return Counter({"message" if kind == "turn" else "API error" if node.get("kind") == "API error" else "note": 1})
    calls = calls_of(node)
    said = [(call.get("permission"), call.get("result")) for call in calls]
    denied = sum(isinstance(asked, dict) and asked.get("decision") == "reject" for asked, _ in said)
    failed = sum(isinstance(result, dict) and bool(result.get("error")) for _, result in said)
    return Counter({"step": 1, "tool call": len(calls), "agent": sum(bool(call.get("agent")) for call in calls),
                    "workflow": sum(bool(call.get("workflow")) for call in calls), "denied": denied,
                    "failed": failed - denied})


def texts_of(parts) -> list[str]:
    return [drawable(part["text"]) for part in parts or [] if isinstance(part, dict) and part.get("text")]


def files_of(parts) -> list[str]:
    return [part["file"] for part in parts or [] if isinstance(part, dict) and part.get("file")]


def begins(shown: str, whole: str) -> bool:
    """Whether a line of the page is a text, or a good part of its start with a sign that it goes on."""
    whole, cut = one_line(whole), shown.removesuffix("\u2026")
    return shown == whole or cut != shown and len(cut) >= SHORTEST_CUT and whole.startswith(cut.rstrip())


def tagged(text: str) -> list[str]:
    """What stands in each tag of a message that Claude Code wrote."""
    return [html.unescape(text[tag.end():end]) for tag in re.finditer(r"<([\w-]+)>", text)
            if (end := text.find(f"</{tag[1]}>", tag.end())) >= 0]


class Outline(Silent):
    def __init__(self, *given, **options):
        self.outlined: dict[str, dict] = {}
        self.tallies: dict[str, list[Counter]] = defaultdict(list)
        self.moments: dict[str, list[float | None]] = defaultdict(list)
        self.place: dict[str, int] = {}
        self.homes: dict[str, str] = {}  # what each reply of the conversation has to stand in
        self.home, self.home_branch, self.home_turn = "conversation", "live", None
        self.branches: dict[str, list[str | None]] = defaultdict(list)  # of each node; notices have no say in where they stand
        self.moment_of: dict[str, str | None] = {}
        super().__init__(*given, **options)

    def check_node(self, node: dict) -> None:
        super().check_node(node)
        thread, name = str(node.get("thread") or f"{node.get('t')}s"), str(node.get("id"))
        self.place[name] = len(self.tallies[thread])
        self.tallies[thread].append(tally(node))
        self.moments[thread].append(instant(node.get("at")))
        self.moment_of.update((str(part.get("id")), node.get("at")) for part in (node, *calls_of(node)))
        self.branches[thread].append(None if node.get("t") == "notice" else str(node.get("branch")))
        if thread == "main" and node.get("t") == "turn":
            self.home, self.home_branch, self.home_turn = name, str(node.get("branch")), name
        elif thread == "main" and node.get("t") == "step":
            if node.get("turn") != self.home_turn or node.get("branch") != self.home_branch != "live":
                self.home, self.home_branch, self.home_turn = "conversation", "live", node.get("turn")  # it goes back to another
            self.homes[name] = self.home
        if name in self.page.static.by_id:
            self.outlined[name] = node
        elif thread == "main" and node.get("branch") == "live":
            if node.get("origin") in PROMPTS and node.get("t") == "turn":
                self.fault("static-prompt-missing", name)
            elif node.get("t") == "step" and node.get("stop") == "end_turn" and texts_of(node.get("blocks")):
                self.fault("static-reply-missing", name)

    def check_outline(self) -> None:
        static = self.page.static
        for name, times in Counter(element.id for element in static.elements if element.id).items():
            if times > 1:
                self.fault("static-id-used-twice", name)
        self.opened: list[tuple[str, int, int]] = []
        for element in static.elements:
            if element.id in self.outlined:
                self.check_spoken(element, self.outlined[element.id])
            elif re.match(r"[a-z]-", element.id):
                self.check_card(element)
            elif element.tag == "time" and element.lines() != element.attrs.get("datetime", "")[:16].replace("T", " "):
                self.fault("static-time", element.owner() or "header", why="its words")
            elif element.tag == "a":
                self.check_link(element)
            elif element.tag in ("h3", "h4") and element.owner() not in self.place and element.owner()[:2] not in ("a-", "w-"):
                self.fault("static-id-of-nothing", element.owner(), why="a heading of nobody")
            if "data-from" in element.attrs:
                self.check_closed(element)
        self.check_everything_opens()
        self.check_contents()
        self.check_heading()

    # Prompts, messages and replies

    def check_spoken(self, element: Element, node: dict) -> None:
        name, is_turn = element.id, node.get("t") == "turn"
        home = "conversation" if is_turn else self.homes.get(name)
        if element.owner() != name or (element.outer.owner() if element.outer else "") != home \
                or home not in ("conversation", node.get("turn")):
            self.fault("static-misplaced", name)
        own = [part for part in element.all(own=True) if not self.is_closed_part(part)]
        if not self.is_set_apart(element, str(node.get("branch"))):
            self.fault("static-branch", name)
        if home != node.get("turn") in self.outlined and not is_turn and not any(
                link.attrs.get("href") == f"#{node['turn']}" and self.is_named(link, self.outlined[node["turn"]])
                for outer in element.around() if "start" in outer.attrs.get("class", "").split()
                for link in outer.all() if link.tag == "a" and link.outer.attrs.get("class") == "back"):
            self.fault("static-link", name, why="a reply that stands alone does not name what it answers")
        heads = [part for part in own if part.tag in ("h3", "h4")]
        speaker = SPEAKERS.get(str(node.get("origin")), "Message") if is_turn else "Claude"
        if [part.words() for part in heads] != [speaker]:
            self.fault("static-speaker", name)
        times = [part.attrs.get("datetime") for part in own if part.tag == "time"]
        if times != ([node["at"]] if node.get("at") else []):
            self.fault("static-time", name)
        folded = {part for part in own if any(outer.tag == "details" and outer in own for outer in part.around())}
        links = {outer for part in own if part.tag == "a" and part.attrs.get("href") in files_of(node.get("body"))
                 for outer in (part, *part.around())}
        texts = [part for part in own if part.words() and part.tag not in ("h3", "h4", "time", "summary") and part not in links]
        open_texts = [part.raw() for part in texts if part not in folded]
        wanted = texts_of(node.get("body") if is_turn else [b for b in node.get("blocks") or [] if b.get("t") == "text"])
        if is_turn and node.get("origin") not in PROMPTS:
            if len(open_texts) != bool(wanted) or not all(self.is_told(text, wanted, node) for text in open_texts):
                self.fault("static-text", name, why="not what the message says")
        elif [text.strip() for text in open_texts] != [text.strip() for text in self.as_said(wanted, node)]:
            self.fault("static-text", name, source=len(wanted), page=len(open_texts))
        if node.get("origin") in PROMPTS:
            folds = [part for part in own if part.tag == "details" and part.attrs.get("class") != "apart"]
            self.check_folded(name, folds, node, open_texts, wanted)
            pictures = [part.attrs.get("src") or part.attrs.get("href") for part in own if part.tag in ("img", "a")]
            if pictures != files_of(node.get("body")):
                self.fault("static-file", name)

    @staticmethod
    def is_set_apart(element: Element, branch: str) -> bool:
        """Whether an element stands in one box that names this branch, or in none if it is the live one."""
        apart = [part.lines() for outer in element.around() if outer.tag == "details" and outer.attrs.get("class") == "apart"
                 for part in outer.parts if isinstance(part, Element) and part.tag == "summary"]
        label = APART.get(branch)
        return apart[0].startswith(label) if label and len(apart) == 1 else not label and not apart

    @staticmethod
    def is_closed_part(element: Element) -> bool:
        return any("data-from" in part.attrs for part in (element, *element.around()))

    def as_said(self, wanted: list[str], node: dict) -> list[str]:
        """A slash command stands there as it was typed, without the tags Claude Code records it in."""
        typed = self.as_typed({"type": "user", "message": {"content": "\n".join(wanted)}}) \
            if node.get("origin") == "command" else None
        return [typed] if typed else wanted

    @staticmethod
    def is_told(shown: str, wanted: list[str], node: dict) -> bool:
        """The one line of a message nobody typed: its start, or what one of its tags says."""
        said = [text for whole in wanted for text in (whole, *tagged(whole))]
        return any(begins(one_line(shown), text) for text in said) or \
            node.get("origin") == "compaction" and shown == COMPACTED

    def check_folded(self, name: str, folds: list[Element], node: dict, shown: list[str], recorded: list[str]) -> None:
        """What else there is to a message: how it was recorded, and what Claude got around it."""
        wanted = {"As sent to Claude": texts_of(node.get("sent"))}
        if node.get("origin") in PROMPTS and shown != recorded:
            wanted["As recorded"] = recorded
        found = {}
        for fold in folds:
            label = next((part.lines() for part in fold.parts if isinstance(part, Element) and part.tag == "summary"), "")
            found[label] = [part.raw() for part in fold.all() if part.words() and part.tag != "summary"]
        if found != {label: texts for label, texts in wanted.items() if texts}:
            self.fault("static-text", name, why="beside the message")

    # What opens only with a script

    def check_closed(self, bar: Element) -> None:
        thread, owner = bar.attrs.get("data-thread", ""), bar.owner()
        try:
            first, last = int(bar.attrs["data-from"]), int(bar.attrs["data-to"])
        except (KeyError, ValueError):
            first = last = -1
        held = self.tallies.get(thread, [])[max(first, 0):last + 1]
        if first < 0 or last < first or len(held) != last - first + 1:
            self.fault("static-closed-part", owner or thread, why="no such nodes")
            return
        self.opened.append((thread, first, last))
        if thread == "main" and not all(self.is_set_apart(bar, branch) for branch in self.branches[thread][first:last + 1] if branch):
            self.fault("static-branch", owner, why="a closed part")
        words = [part.words() for part in bar.all() if part.words()]
        if "about" in bar.attrs.get("class", "").split():
            status = (self.outlined.get(owner, {}).get("request") or {}).get("status")
            right = first == last == self.place.get(owner) and \
                words == ["details" if status == "not recorded" else "prompt and tokens"]
        elif thread in ASIDE:
            label, unit = ASIDE[thread]
            right = owner == "more" and words == [label, amount(len(held), unit)]
        else:
            total = sum(held, Counter())
            wanted = [amount(total[unit], unit) for unit in COUNTED if total[unit]]
            if total["note"] and not total["step"] and not total["message"]:
                wanted.append(amount(total["note"], "note"))
            wanted += [f"{total[word]} {word}" for word in ("failed", "denied") if total[word]]
            took = self.time_in(bar, thread, first, last) if total["step"] and thread == "main" else None
            right = sorted(words) == sorted(wanted + ([lasted(took)] if took is not None and took >= 1 else []))
            right &= owner == thread if thread != "main" else owner[:2] == "t-" or owner == "conversation"
        if not right:
            self.fault("static-closed-part", owner or thread, why="says something else than it holds", nodes=len(held))

    def time_in(self, bar: Element, thread: str, first: int, last: int) -> float | None:
        """From what stands above a closed part to the reply below it, or to the last thing in it."""
        beside = [part for part in bar.outer.parts if isinstance(part, Element)]
        after = beside[beside.index(bar) + 1:][:1]
        end = self.moments[thread][last + 1] if after and after[0].id[:2] == "s-" else max(
            (time for time in self.moments[thread][first:last + 1] if time is not None), default=None)
        begin = self.moments[thread][max(first - (self.place.get(bar.outer.id) != first), 0)]
        return None if end is None or begin is None else end - begin

    def check_everything_opens(self) -> None:
        """Every node stands in the outline or in one closed part, and those come in the order of the thread."""
        found: dict[str, list[int]] = defaultdict(list)
        for element in self.page.static.elements:
            if element.id[:2] == "t-" and element.id in self.place and self.nodes[element.id][3] == "main":
                found["main"].append(self.place[element.id])
            elif "data-from" in element.attrs and self.opened:
                thread, first, last = self.opened.pop(0)
                found[thread] += [number for number in range(first, last + 1)
                                  if thread != "main" or number not in found["main"][-1:]]
        for thread in found.keys() | self.tallies.keys():
            if found[thread] != list(range(len(self.tallies[thread]))):
                self.fault("static-closed-part", thread[:40], why="nodes that cannot be opened, or out of order")

    # Cards of agents and workflows

    def check_card(self, element: Element) -> None:
        name = element.id
        entry = ((self.page.index or {}).get("about") or {}).get(name)
        if not isinstance(entry, dict):
            self.fault("static-id-of-nothing", name if len(name) < 40 else "a long name")
            return
        own = [part for part in element.all(own=True) if not self.is_closed_part(part)]
        runs = [run for run in entry.get("runs") or [] if isinstance(run, dict)]
        if name.startswith("w-"):
            inside = sum(agent.run == name[2:] for agent in self.session.agents.values())
            began, ended = entry.get("started"), entry.get("ended")
            title, notes = entry.get("name"), [inside and amount(inside, "agent")]
            # The list of its agents may be folded, under the same number.
            notes += [amount(inside, "agent") for part in own if part.tag == "summary"]
        else:
            began, ended = (runs[0].get("started"), runs[-1].get("ended")) if runs else (None, None)
            title = entry.get("description")
            notes = [entry.get("type"), entry.get("model"), len(runs) > 1 and amount(len(runs), "run"),
                     entry.get("fork") and "fork"]
            if not entry.get("recorded"):
                notes.append(f"Its transcript {'is with the session that started it' if entry.get('copied') else 'was not kept'}.")
        notes.append(entry.get("copied") and "started before the branch")
        took = instant(ended) - instant(began) if instant(ended) and instant(began) else None
        state = entry.get("status") if name.startswith("w-") else runs and runs[-1].get("outcome")
        wanted = ["Workflow" if name.startswith("w-") else "Agent", state, *notes, took is not None and lasted(took)]
        wanted = [one_line(str(word)) for word in wanted if word]
        words = [part.words().removesuffix(" when captured") for part in own if part.words() and part.tag != "time"]
        named = [word for word in words if title and begins(word, str(title))][:1]
        if len(named) != bool(title) or sorted(words) != sorted(wanted + named):
            self.fault("static-card", name)
        if [part.attrs.get("datetime") for part in own if part.tag == "time"] != ([began] if began else []):
            self.fault("static-time", name)
        above = next((outer.id for outer in element.around() if outer.id), "")
        if above != (entry.get("workflow") or entry.get("parent") or "main").replace("main", "agents"):
            self.fault("static-card-misplaced", name)

    # Links and headings

    def check_link(self, link: Element) -> None:
        """A call is named by its time, an address by itself. The contents have a check of their own."""
        target, words, where = link.attrs.get("href", ""), link.lines(), link.owner() or "header"
        name, times = target[1:], [part.attrs.get("datetime") for part in link.all() if part.tag == "time"]
        if target.startswith("#"):
            if name not in self.nodes and name not in self.call_named and name not in self.page.static.by_id:
                self.fault("static-link", where, why="to nothing")
            elif times != ([self.moment_of[name]] if name[:2] == "c-" else []) or \
                    any(not heading or not words.lower().endswith(heading.lower()) for heading in self.headings(name)):
                self.fault("static-link", where, why="its words name something else")
        elif not FILE_REFERENCE.fullmatch(target) and target != words and (target, words) != SUMMARY:
            self.fault("static-link", where, why="its words name another address")

    def headings(self, name: str) -> list[str]:
        """The heading of a section, if that is what a link leads to."""
        section = self.page.static.by_id.get(name)
        return [part.lines() for part in section.all() if part.tag == "h2"][:1] if section else []

    def check_contents(self) -> None:
        """The list of prompts beside the page: each prompt of the live branch once, in order, by its first words."""
        links = [part for nav in self.page.static.elements if nav.tag == "nav" for part in nav.all()
                 if part.tag == "a" and part.attrs.get("href", "").startswith("#t-")]
        wanted = [name for name in self.outlined if self.outlined[name].get("origin") in PROMPTS
                  and self.outlined[name].get("branch") == "live"]
        wanted.sort(key=self.place.get)
        if [link.attrs["href"][1:] for link in links] != wanted:
            self.fault("static-contents", "nav", source=len(wanted), page=len(links))
            return
        for link, name in zip(links, wanted):
            if not self.is_named(link, self.outlined[name]):
                self.fault("static-contents", name, why="its words")

    def is_named(self, link: Element, node: dict) -> bool:
        """Whether a link has the first words of the message that it leads to."""
        said, files = self.as_said(texts_of(node.get("body")), node), files_of(node.get("body"))
        return begins(link.lines(), " ".join(said) or amount(len(files), "image")) if node.get("origin") in PROMPTS \
            else self.is_told(link.lines(), said, node)

    def check_heading(self) -> None:
        """The title once more, when the session began, how long it went on and how long Claude worked in it."""
        static = self.page.static
        if [element.lines() for element in static.elements if element.tag == "h1"] != [static.title]:
            self.fault("static-heading", "title")
        prompts = sorted((node for node in self.outlined.values() if node.get("origin") in PROMPTS
                          and node.get("branch") in ("live", "old")), key=lambda node: self.place[node["id"]])
        first = [next((" ".join(self.as_said(texts_of(node.get("body")), node)) for node in prompts
                       if node["branch"] == branch), "") for branch in ("live", "old")]
        if any(first) and not self.last_of("custom-title") and not self.last_of("ai-title") and \
                not any(begins(static.title, words) for words in first if words):
            self.fault("static-heading", "title", why="not how the first prompt begins")
        whens = [row.when for source in self.session.sources.values() for row in source.rows
                 if instant(row.when) and row.branch != "inherited"]
        began, ended = min(whens, key=instant, default=None), max(whens, key=instant, default=None)
        over = instant(ended) - instant(began) if whens else 0
        worked = sum(self.session.row(source, p).get("durationMs") or 0 for source in self.session.mains
                     for p, row in enumerate(source.rows)
                     if row.type == "system/turn_duration" and row.first == p and row.branch != "inherited") / 1000
        folders, origins = self.values_of("cwd"), self.origins()
        wanted = [(f"{began[:10]} {began[11:16]}" if began else "") + (f", over {lasted(over)}" if over >= 60 else "")
                  + (f", Claude worked {lasted(worked)}" if worked else ""),
                  "".join(folders[:1]) + (f" and {len(folders) - 1} more" if len(folders) > 1 else ""), BESIDE,
                  *(BRANCH.format(one) for one, way in origins.items() if way == "branch"),
                  *([OPEN] if self.record and self.record.header.get("open") else [])]
        for line in [element for element in static.elements if element.attrs.get("class") == "when"]:
            times = [part.attrs.get("datetime") for part in line.all() if part.tag == "time"]
            if in_lines(line.raw()) != in_lines(drawable("\n".join(wanted))) or times != [began][:len(whens)]:
                self.fault("static-heading", "when the session was")
