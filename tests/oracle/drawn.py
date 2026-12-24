"""The outline of the reference page: contents, prompts, replies, cards and the closed parts between them.

Drawn from the nodes and the index of a page, not with the oracle's code.
"""

from __future__ import annotations

import html
from collections import Counter
from datetime import datetime

SPEAKERS = {"typed": "You", "command": "You", "midturn": "You, while Claude was working", "sdk": "Prompt from a program",
            "notification": "Task notification", "peer": "Message from another session",
            "agent": "Message from an agent of this session",
            "compaction": "Conversation compacted"}
APART = {"rewound": "Rewound: no part of how it ended", "old": "No longer in the transcript, but in an earlier capture"}
OTHERS = {"shapes": ("System prompts and tools", "set"), "model-calls": ("Claude Code\u2019s own requests", "item"),
          "files": ("Other files of the session", "file")}


def seconds(at: str) -> float:
    return datetime.fromisoformat(at).timestamp()


def many(number: int, unit: str) -> str:
    return f"{number} {unit}" if number == 1 else f"{number} {unit}s"


def length(time: float) -> str:
    return f"{time:.0f} s" if time < 60 else f"{time // 60:.0f} min"


def stamp(at: str | None) -> str:
    return f'<time datetime="{at}">{at[:10]} {at[11:16]}</time>' if at else ""


def spans(words: list) -> str:
    return "".join(f"<span>{html.escape(str(word))}</span>" for word in words if word)


def is_reply(node: dict) -> bool:
    return node["t"] == "step" and node["stop"] == "end_turn" and any(b["t"] == "text" for b in node["blocks"])


def heading(title: str, whens: list[str], worked: float, folder: str) -> str:
    """What stands on top."""
    return f"<h1>{html.escape(title)}</h1><p class='when'>{stamp(min(whens))}, over " \
           f"{length(seconds(max(whens)) - seconds(min(whens)))}, Claude worked {length(worked)}<br>" \
           f"<code>{folder}</code><br>Summary: <a href='summary.md'>summary.md</a>, a file beside this page</p>"


class Drawing:
    def __init__(self, nodes: list[dict]):
        self.threads: dict[str, list[dict]] = {}
        for node in nodes:
            self.threads.setdefault(node.get("thread") or f"{node['t']}s", []).append(node)

    def outline(self, about: dict[str, dict], heading: str) -> str:
        conversation, contents = self.conversation(self.threads["main"])
        others = "".join(f'<div data-thread="{name}" data-from="0" data-to="{len(self.threads[name]) - 1}">'
                         f"{spans([label, many(len(self.threads[name]), unit)])}</div>"
                         for name, (label, unit) in OTHERS.items() if name in self.threads)
        return f"<main><nav><ol>{contents}</ol><a href='#record'>About this record</a></nav><header>{heading}</header>" \
               f"<section id='conversation'>{conversation}</section>" \
               f"<section id='agents'>{self.cards(about, 'main', None)}</section><section id='more'>{others}</section></main>"

    def conversation(self, nodes: list[dict]) -> tuple[str, str]:
        """(articles, contents): every turn with its replies and, for what lies between them, closed parts."""
        articles, contents, waiting, above = [], [], [], None
        for place, node in enumerate(nodes):
            if node["t"] == "turn":
                articles += [self.closed("main", waiting, above)] + ["</article>"] * bool(articles)
                own = node["origin"] in ("typed", "midturn", "command", "sdk")
                said, name = self.typed(node), html.escape(node["id"])
                contents += [f'<li><a href="#{name}">{html.escape(said[0] if said else "1 image")}</a></li>'] \
                    * (own and node["branch"] == "live")
                articles.append(f'<article id="{name}"><h3>{SPEAKERS[node["origin"]]} {stamp(node["at"])}</h3>'
                                f"{self.prompt(node, said) if own else self.told(node)}")
                waiting, above = [] if own else [place], node
            elif is_reply(node):
                about = "details" if node["request"]["status"] == "not recorded" else "prompt and tokens"
                texts = "".join(f"<p>{html.escape(block['text'])}</p>" for block in node["blocks"] if block["t"] == "text")
                articles.append(f'{self.closed("main", waiting, above, node)}<div id="{html.escape(node["id"])}"><h4>Claude '
                                f'{stamp(node["at"])}</h4>{texts}<div class="about" data-thread="main" data-from="{place}" '
                                f'data-to="{place}"><span>{about}</span></div></div>')
                waiting, above = [], node
            else:
                waiting.append(place)
        text = "".join([*articles, self.closed("main", waiting, above), "</article>"])
        for node in nodes:
            if node["t"] == "turn" and node["branch"] != "live":
                start = text.index(f'<article id="{node["id"]}"')
                end = text.index("</article>", start) + len("</article>")
                text = f'{text[:start]}<details class="apart"><summary>{APART[node["branch"]]}</summary>{text[start:end]}</details>{text[end:]}'
        return text, "".join(contents)

    @staticmethod
    def typed(node: dict) -> list[str]:
        texts = [part["text"] for part in node["body"] if "text" in part]
        if node["origin"] != "command" or "<command-name>" not in texts[0]:
            return texts
        words = [texts[0].partition(f"<command-{tag}>")[2].partition("</")[0] for tag in ("name", "args")]
        return [" ".join(words).strip()]

    @staticmethod
    def prompt(node: dict, said: list[str]) -> str:
        recorded = [part["text"] for part in node["body"] if "text" in part]
        folds = [("As sent to Claude", [part["text"] for part in node.get("sent", [])]),
                 ("As recorded", recorded if recorded != said else [])]
        return "".join([*(f"<p>{html.escape(text)}</p>" for text in said),
                        *(f'<img src="{part["file"]}">' for part in node["body"] if "file" in part),
                        *(f"<details><summary>{label}</summary>{''.join(f'<p>{html.escape(t)}</p>' for t in texts)}</details>"
                          for label, texts in folds if texts)])

    @staticmethod
    def told(node: dict) -> str:
        words = " ".join(node["body"][0]["text"].split())
        return f"<span>{html.escape(words[:200])}{'\u2026' * (len(words) > 200)}</span>"

    def closed(self, thread: str, places: list[int], above: dict | None = None, below: dict | None = None) -> str:
        nodes = [self.threads[thread][place] for place in places]
        kinds = Counter(node["t"] for node in nodes)
        calls = [block for node in nodes for block in node.get("blocks", []) if block["t"] == "call"]
        denied = sum((call["permission"] or {}).get("decision") == "reject" for call in calls)
        failed = sum(bool(call["result"] and call["result"]["error"]) for call in calls) - denied
        words = [many(number, unit) for number, unit in (
            (kinds["turn"], "message"), (kinds["step"], "step"), (len(calls), "tool call"),
            (sum(bool(call["agent"]) for call in calls), "agent"),
            (sum(bool(call["workflow"]) for call in calls), "workflow")) if number]
        words += [f"{number} {word}" for number, word in ((failed, "failed"), (denied, "denied")) if number]
        if above and kinds["step"]:
            end = seconds(below["at"]) if below else max(seconds(node["at"]) for node in nodes if node["at"])
            words += [length(end - seconds(above["at"]))]
        return f'<div data-thread="{html.escape(thread)}" data-from="{places[0]}" data-to="{places[-1]}">' \
               f"{spans(words or [many(kinds['notice'], 'note')])}</div>" if nodes else ""

    def cards(self, about: dict[str, dict], parent: str, flow: str | None) -> str:
        """The workflows and agents that one thread started, or the agents of a workflow, each with its own below it."""
        found = []
        for name, entry in about.items():
            runs = entry.get("runs", [{}])
            if name.startswith("w-") and parent == entry["parent"] and not flow:
                inside = sum(other.get("workflow") == name for other in about.values())
                words, began, ended = [entry["name"], entry["status"], many(inside, "agent")], entry["started"], entry["ended"]
                below = self.cards(about, parent, name)
            elif name.startswith("a-") and parent == entry["parent"] and entry.get("workflow") == flow:
                words = [entry["description"], runs[-1]["outcome"], entry["type"], entry.get("model"),
                         len(runs) > 1 and many(len(runs), "run"), entry.get("fork") and "fork"]
                began, ended = runs[0]["started"], runs[-1]["ended"]
                below = self.closed(name, list(range(len(self.threads[name])))) + self.cards(about, name, None)
            else:
                continue
            kind = "Workflow" if name.startswith("w-") else "Agent"
            found.append(f'<li id="{name}">{spans([kind, *words, length(seconds(ended) - seconds(began))])}{stamp(began)}'
                         f"{below}</li>")
        return f"<ul>{''.join(found)}</ul>" if found else ""
