"""The outline of a page, damaged in one place at a time while its nodes and its index stay as they are."""

from __future__ import annotations

import re

import pytest

from test_oracle import NESTED, WORKER, check, copied, correct, read_nodes, static, step, turn  # noqa: F401

TIME = '<time datetime="2030-01-02T03:0'
CASES = {
    "word of a prompt dropped": ("static-text", "<p>Run the workflow</p>", "<p>Run workflow</p>"),
    "prompt left empty": ("static-text", "<p>Run the workflow</p>", ""),
    "line break of a prompt lost": ("static-text", "\n&lt;command-args&gt;", " &lt;command-args&gt;"),
    "reply left empty": ("static-text", "<p>Both agents are done.</p>", ""),
    "reply that says more": ("static-text", "<p>Both agents are done.</p>", "<p>Both agents are done.</p><p>Really.</p>"),
    "replies exchanged": ("static-text", "<p>All read.</p>", "<p>One page.</p>"),
    "words around a prompt dropped": ("static-text", "<details><summary>As sent to Claude</summary>", "<details hidden>"),
    "words around a prompt changed": ("static-text", "While you worked:", "While you slept:"),
    "command without its record": ("static-text", "<summary>As recorded</summary>", "<summary>Something</summary>"),
    "message that says something else": ("static-text", "<span>A colleague says hello</span>",
                                         "<span>A colleague says goodbye</span>"),
    "message left empty": ("static-text", "<span>A colleague says hello</span>", ""),
    "prompt called a message": ("static-speaker", "<h3>You, while Claude was working", "<h3>Task notification"),
    "message called a prompt": ("static-speaker", "<h3>Task notification", "<h3>You"),
    "speaker left out": ("static-speaker", "<h4>Claude", "<h4>"),
    "time of a prompt": ("static-time", f'<h3>You {TIME}7:01.000Z">2030-01-02 03:07', f'<h3>You {TIME}8:01.000Z">2030-01-02 03:08'),
    "time in other words": ("static-time", f'<h3>You {TIME}7:01.000Z">2030-01-02 03:07', f'<h3>You {TIME}7:01.000Z">2030-01-02 03:17'),
    "picture left out": ("static-file", re.compile("<img [^>]*>"), ""),
    "rewound prompt set apart as an old one": ("static-branch", "<summary>Rewound:", "<summary>No longer in the transcript:"),
    "heading of nobody": ("static-id-of-nothing", "</article>", "</article><h3>You</h3>"),
    "rewound prompt among the others": ("static-branch", re.compile('<details class="apart"><summary>Rewound[^<]*</summary>'
                                                                    '(<article id="t-[^>]*><h3>You [^/]*/time></h3>'
                                                                    '<p>This prompt is.*?)</details>'), r"\1"),
    "closed part that begins later": ("static-closed-part", 'data-from="33"', 'data-from="34"'),
    "closed part of nothing": ("static-closed-part", re.compile('data-thread="files" data-from="0"'),
                               'data-thread="files" data-from="9"'),
    "closed part of another agent": ("static-closed-part", f'data-thread="{WORKER}"', f'data-thread="{NESTED}"'),
    "count of steps": ("static-closed-part", "<span>1 step</span><span>2 tool calls</span><span>2 agents</span>",
                       "<span>2 steps</span><span>2 tool calls</span><span>2 agents</span>"),
    "failure not mentioned": ("static-closed-part", "<span>1 failed</span>", ""),
    "length of the work": ("static-closed-part", re.compile("(<span>2 tool calls</span><span>2 agents</span><span>)[^<]*"), r"\g<1>7 s"),
    "nodes that nothing opens": ("static-closed-part", re.compile('<div data-thread="shapes".*?</div>'), ""),
    "agent left out": ("static-agent-missing", re.compile(f'<li id="{NESTED}">.*?</li>'), ""),
    "agent under a name of its own": ("static-id-of-nothing", f'<li id="{NESTED}">', '<li id="a-a0000000000000000">'),
    "task of an agent": ("static-card", "<span>Deeper</span>", "<span>Fork</span>"),
    "state of an agent": ("static-card", "<span>Deeper</span><span>completed</span>", "<span>Deeper</span><span>killed</span>"),
    "model of an agent": ("static-card", "<span>invented</span><span>model-one</span><span>fork</span>",
                          "<span>invented</span><span>model-two</span><span>fork</span>"),
    "runs of an agent": ("static-card", "<span>2 runs</span>", ""),
    "start of a workflow": ("static-time", f'{TIME}4:05.005000Z">', f'{TIME}4:06.005000Z">'),
    "agent listed under another one": ("static-card-misplaced", re.compile(f'(</li>)(<li id="{WORKER}">.*?</li>)(</ul>)'),
                                       None),
    "contents without a prompt": ("static-contents", re.compile('<li><a href="#t-[^<]*Go on after the summary</a></li>'), ""),
    "contents that name another prompt": ("static-contents", ">Go on after the summary</a>", ">Go on before the summary</a>"),
    "link to nothing": ("static-link", "<a href='#record'>", "<a href='#records'>"),
    "link of a table to another call": ("static-link", re.compile('<a href="#(c-[^"]*)">(c-[^<]*)</a></td></tr><tr><td>def5678'
                                                                  '(.*?)<a href="#(c-[^"]*)">'), None),
    "address of a pull request": ("static-link", 'href="https://example.invalid/pull/7"', 'href="https://example.invalid/pull/8"'),
    "heading": ("static-heading", re.compile("<h1>[^<]*"), "<h1>Another title"),
    "length of the session": ("static-heading", re.compile(r", over \d+ min"), ", over 1 min"),
    "time Claude worked": ("static-heading", "Claude worked 9 s", "Claude worked 8 s"),
    "folder of the session": ("static-heading", "<br><code>/invented/place", "<br><code>/invented/other"),
}


@pytest.mark.parametrize("name", CASES)
def test_damage_to_the_outline(name, copied):  # noqa: F811
    transcript, out = copied
    code, old, new = CASES[name]
    page = out / "detail.html"
    whole = page.read_text()
    if name == "agent listed under another one":
        card = re.search(f'<li id="{WORKER}">.*?</li>', whole)[0]
        changed = whole.replace(card, "").replace(f'<li id="{NESTED}">', f'{card}<li id="{NESTED}">')
    elif name == "link of a table to another call":
        one, other = re.findall(r'<a href="#(c-[^"]*)">', whole)[:2]
        changed = whole.replace(f'<a href="#{one}">', f'<a href="#{other}">', 1)
    elif isinstance(old, re.Pattern):
        changed = old.sub(new, whole, count=1)
    else:
        changed = whole.replace(old, new, 1)
    assert changed != whole
    page.write_text(changed)
    assert code in check(transcript, out)["faults_by_code"]


def test_reply_under_another_prompt(copied):  # noqa: F811
    transcript, out = copied
    page, nodes = out / "detail.html", read_nodes(out)
    whole = page.read_text()
    reply = re.search(f'<div id="{step(nodes, "One page.")["id"]}">.*?</div></div>', whole)[0]
    other = f'<article id="{turn(nodes, "Run the workflow")["id"]}">'
    page.write_text(whole.replace(reply, "").replace(other, other + reply))
    assert "static-misplaced" in check(transcript, out)["faults_by_code"]
