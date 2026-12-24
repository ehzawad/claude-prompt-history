"""What Claude Code noted beside a result that neither the result nor the call says."""
from __future__ import annotations

from collections.abc import Iterator

from .bodies import dig, fields, string

_REMARKS = ("returnCodeInterpretation", "exitMeaning", "hiddenRunFailure")


def remarks(details: dict) -> dict[str, str]:
    """Its words about how a command ended or what became of a proposal, by the names it gave them."""
    found = {name: details[name] for name in _REMARKS if string(details.get(name))}
    if dig(details, "bashEditDiff", "unavailable"):
        found["bashEditDiff"] = "unavailable"
    if details.get("userModified") is True:
        found["userModified"] = "yes"
    return found


def changes(given: object, details: dict) -> list[dict]:
    """Changed files as {"path", "state", "text"}, the text being the diff or "" when only the name was noted.

    An edit is left out when its call holds every line that changed, unless the user changed what Claude proposed.
    """
    if files := list(shell_files(details)):
        return [{"path": path, "state": state, "text": _diff(hunks)} for path, state, hunks in files]
    is_new, written = details.get("type") == "create", string(details.get("content"))
    text = _diff(details.get("structuredPatch"))
    if is_new and not text and written:
        text = "\n".join(f"+{line}" for line in written.splitlines())
    if not text:
        return []
    known = {line for said in _strings(given) for line in said.splitlines()}
    if details.get("userModified") is not True and all(line[1:] in known for line in text.split("\n") if line[:1] in ("+", "-")):
        return []
    return [{"path": string(details.get("filePath")), "state": "created" if is_new else "changed", "text": text}]


def shell_files(details: dict) -> Iterator[tuple[str, str, list | None]]:
    """The files that a shell command changed: path, state and hunks, which are None when only the name was noted."""
    noted = fields(details.get("bashEditDiff"))
    states = {path: state for name, state in (("changedFiles", "changed"), ("createdFiles", "created"),
                                              ("deletedFiles", "deleted"))
              for path in _list(noted.get(name)) if string(path)}
    hunks = {}
    for file in _list(noted.get("files")):
        if path := string(dig(file, "filePath")):
            hunks[path] = file["hunks"] if isinstance(file.get("hunks"), list) else None
            states.setdefault(path, "created" if file.get("created") else "deleted" if file.get("deleted") else "changed")
    for path, state in states.items():
        yield path, state, hunks.get(path)


def _diff(hunks: object) -> str:
    lines = []
    for hunk in _list(hunks):
        changed = [string(line) for line in _list(dig(hunk, "lines"))]
        places = [dig(hunk, name) for name in ("oldStart", "oldLines", "newStart", "newLines")]
        if changed and all(isinstance(place, int) for place in places):
            lines.append("@@ -{},{} +{},{} @@".format(*places))
        lines += changed
    return "\n".join(lines)


def _list(value: object) -> list:
    return value if isinstance(value, list) else []


def _strings(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, (dict, list)):
        for item in value.values() if isinstance(value, dict) else value:
            yield from _strings(item)
