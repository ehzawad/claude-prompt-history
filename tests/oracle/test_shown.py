"""What a browser shows of each node once everything is open, compared with what the node holds.

The oracle reads the nodes themselves, so without this a script that drops a text or puts it at another call goes unseen.
"""

from __future__ import annotations

import re

import pytest

import invented
from test_chronicle import person, with_calls_inside_a_call, with_every_speaker  # noqa: F401
from tests.browser.chrome import drive, needs_chrome
from unpack import Page

OPEN = """(async () => {
  const closed = "main [aria-expanded=false], main button.more, main details:not([open]) > summary";
  for (let round = 0; round < 200; round++) {
    const left = document.querySelectorAll(closed);
    if (!left.length && round > 5) return true;
    left.forEach(one => one.click());
    await new Promise(done => setTimeout(done, 50));
  }
  return false;
})()"""
READ = "[...document.querySelectorAll('main [id], main [data-id]')].map(one => [one.dataset.id || one.id, one.innerText])"
SIGN = re.compile(r"^[ +-]", re.M)


def bare(text: str) -> str:
    return re.sub(r"\s+", "", text)


def leaves(value) -> list[str]:
    if isinstance(value, dict):
        return [leaf for item in value.values() for leaf in leaves(item)]
    if isinstance(value, list):
        return [leaf for item in value for leaf in leaves(item)]
    return [value] if isinstance(value, str) else []


def held(node: dict):
    """(the id under which a reader finds it, the text) for each text of a node."""
    parts = [*(node.get("body") or []), *(node.get("sent") or []), *(node.get("unsent") or []),
             *((node.get("request") or {}).get("added") or [])]
    for block in node.get("blocks") or []:
        if block["t"] != "call":
            parts.append(block)
            continue
        for call in (block, *(block.get("calls") or [])):
            result = call.get("result") or {}
            changes = [SIGN.sub("", lines) for lines in leaves(result.get("changes"))]
            yield from ((call["id"], text) for text in [*leaves(call.get("input")), *leaves(call.get("wire")), *changes,
                                                        *(part["text"] for part in result.get("body") or [] if "text" in part)])
    yield from ((node["id"], part["text"]) for part in parts if part.get("text"))


@needs_chrome
@pytest.mark.parametrize("write", [None, with_calls_inside_a_call, with_every_speaker])
def test_every_text_is_shown_at_its_node(write, person):  # noqa: F811
    person.writes(write) if write else invented.write_session(person.project)
    person.records()
    page = person.stored() / "detail.html"
    (_, opened, read), log = drive({"open": page.as_uri()}, {"run": OPEN, "within": 30000}, {"run": READ})
    assert opened and not log
    shown = {name: bare(text) for name, text in read}
    texts = [found for _, node in Page(page).nodes() for found in held(node)]
    assert texts
    assert [(name, text) for name, text in texts if bare(text) not in shown.get(name, "")] == []
