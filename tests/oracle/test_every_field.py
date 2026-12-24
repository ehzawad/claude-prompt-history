"""Every field of a page, changed and taken away one at a time: the oracle has to notice each.

What it lets through is named in NOT_NOTICED with the reason, so a field cannot go unread without anyone knowing.
"""

from __future__ import annotations

import copy
import re
import shutil
from pathlib import Path

import pytest

import oracle
from test_oracle import correct, read_nodes, write_index, write_nodes  # noqa: F401
from unpack import Page

STATIC = re.compile(r"""<(script|style).*?</\1>|>(?P<text>[^<]*[^<\s][^<]*)(?=<)|\s(?P<name>[\w-]+)=(["'])(?P<value>.*?)\4""", re.S)
PARTS = 6
NOT_NOTICED = {"notice.kind (str) changed": "the page's own word for a type of row; what the row holds is compared",
               "class=changed": "how it looks", "class=removed": "how it looks",
               "No longer in the transcript, but in an earlier capture changed": "its first words are compared",
               "Rewound: no part of how it ended changed": "its first word is compared",
               "Quiet commits and pushes, which report nothing, are only in the calls. changed": "what it names is compared"}


def other(value):
    """A value of the same type that says something else."""
    if isinstance(value, bool) or value is None:
        return not value
    if isinstance(value, (int, float)):
        return value + 1
    return f"{value}x" if isinstance(value, str) else [*value, "x"] if isinstance(value, list) else {**value, "x": 1}


def places(value, name: str, seen: set[str], path: tuple = ()):
    """(name, path) of every place in a JSON value whose name has not come up yet."""
    for key, item in list(value.items() if isinstance(value, dict) else enumerate(value)):
        kind = item.get("t") or "" if isinstance(item, dict) else ""
        place = f"{name}.{key}" if isinstance(value, dict) else f"{name}[{kind}]"
        if (place, type(item)) not in seen:
            seen.add((place, type(item)))
            yield f"{place} ({type(item).__name__})", (*path, key)
        if isinstance(item, (dict, list)):
            yield from places(item, place, seen, (*path, key))


def damaged(value, path: tuple, remove: bool):
    value = copy.deepcopy(value)
    inner = value
    for key in path[:-1]:
        inner = inner[key]
    if remove:
        del inner[path[-1]]
    else:
        inner[path[-1]] = other(inner[path[-1]])
    return value


def in_nodes(out: Path, kind: str):
    nodes, seen = read_nodes(out), set()
    for at, node in enumerate(nodes):
        for name, path in places(node, kind, seen) if node["t"] == kind else ():
            for remove in (False, True):
                write_nodes(out, [*nodes[:at], damaged(node, path, remove), *nodes[at + 1:]])
                yield name + (" removed" if remove else " changed")


def in_index(out: Path, kind: str):
    index, seen = Page(out / "detail.html").index, set()
    for key, value in index["about"].items() if kind else [("", index)]:
        for name, path in places(value, kind, seen) if key[:1] == kind else ():
            if kind == "" and path[0] == "about" and len(path) > 1:
                continue
            for remove in (False, True):
                changed = damaged(value, path, remove)
                write_index(out, {**index, "about": {**index["about"], key: changed}} if key else changed)
                yield name + (" removed" if remove else " changed")


def in_static(out: Path, part: int):
    """Every text and every attribute that shows without a script, one in PARTS of them. Prose is also taken away."""
    page = out / "detail.html"
    whole = page.read_text()
    for found in list(STATIC.finditer(whole))[part::PARTS]:
        start, end = found.span("text" if found["text"] else "value")
        if found["text"] or found["value"]:
            number = re.search(r"\d+", whole[start:end])
            said = whole[start:end].replace(number[0], str(int(number[0]) + 1), 1) if number else f"{whole[start:end]}x"
            for how, words in [("changed", said), ("removed", "")][:1 if number else 2]:
                page.write_text(whole[:start] + words + whole[end:])
                yield f"{found['name']}={how}" if found["name"] else f"{whole[start:end]} {how}"


@pytest.mark.parametrize("kind, damage", [
    *((kind, in_nodes) for kind in ("turn", "step", "notice", "shape")), *((kind, in_index) for kind in ("a", "w", "")),
    *((part, in_static) for part in range(PARTS))])
def test_every_field_is_read(kind, damage, correct, tmp_path):  # noqa: F811
    transcript, out = correct
    shutil.copytree(out, tmp_path / "out")
    usual = oracle.Oracle([transcript], out).report()["gaps"]
    missed = []
    for name in damage(tmp_path / "out", kind):
        report = oracle.Oracle([transcript], tmp_path / "out").report()
        # The outline is drawn anew from the damaged nodes, so it must not be what gives them away.
        named = report["faults"] if damage is in_static else \
            [fault for fault in report["faults"] if not fault["code"].startswith("static-")]
        if not named and report["gaps"] == usual:
            missed.append(name)
    assert [name for name in missed if name not in NOT_NOTICED] == []
