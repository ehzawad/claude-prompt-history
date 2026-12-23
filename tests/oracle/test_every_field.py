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

STATIC = {"figure": re.compile(r"(?<=<dt>)([^<]*)(</dt><dd>)([^<]+)"), "cell": re.compile(r"(?<=<td>)()()([^<]+)"),
          "card": re.compile(r"(?<=id=')([aw]-)([^']*'>)([^<]+)"), "title": re.compile(r"(?<=<title>)()()([^<]+)")}
NOT_NOTICED = {"notice.kind (str) changed": "the page's own word for a type of row; what the row holds is compared"}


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


def in_static(out: Path, kind: str):
    whole = (out / "detail.html").read_text()
    for found in STATIC[kind].finditer(whole):
        number = re.search(r"\d+", found[3])
        text = found[3].replace(number[0], str(int(number[0]) + 1), 1) if number else f"{found[3]}x"
        for how, words in ("changed", text), ("removed", ""):
            (out / "detail.html").write_text(whole[:found.start(3)] + words + whole[found.end(3):])
            yield f"{kind} {found[1] or found[3]} {how}"


@pytest.mark.parametrize("kind, damage", [
    *((kind, in_nodes) for kind in ("turn", "step", "notice", "shape")), *((kind, in_index) for kind in ("a", "w", "")),
    *((kind, in_static) for kind in STATIC)])
def test_every_field_is_read(kind, damage, correct, tmp_path):  # noqa: F811
    transcript, out = correct
    shutil.copytree(out, tmp_path / "out")
    usual = oracle.Oracle([transcript], out).report()["gaps"]
    missed = []
    for name in damage(tmp_path / "out", kind):
        report = oracle.Oracle([transcript], tmp_path / "out").report()
        if not report["faults"] and report["gaps"] == usual:
            missed.append(name)
    assert [name for name in missed if name not in NOT_NOTICED] == []
