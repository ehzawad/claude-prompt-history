"""Chronicle's entries in Claude Code's settings.json.

The one hook is SessionStart, and only while the setting `session_titles` is on.
0.12.x put entries under four events; sync() and remove() take all of them out.
"""
from __future__ import annotations

import codecs
import contextlib
import json
import os
import re
import stat
from collections.abc import Callable
from pathlib import Path

from . import links, paths, settings

EVENT = "SessionStart"
MATCHER = "startup|clear|compact"  # a resumed or forked session already holds the titles


class HooksError(RuntimeError):
    """settings.json was left as it is; the message says why."""


def _here() -> Path:
    return paths.claude_root() / "settings.json"


def settings_files() -> list[Path]:
    """Where entries may be. 0.12.x used ~/.claude even when CLAUDE_CONFIG_DIR was set."""
    return _different([Path.home() / ".claude/settings.json", _here(), *_hooked()])


def _different(files: list[Path]) -> list[Path]:
    """Each file once, whatever links lead to it."""
    return list({os.path.realpath(file): file for file in files}.values())


def _hooked() -> list[Path]:
    """The files that sync() put the hook into: the next command may come from a shell with another CLAUDE_CONFIG_DIR."""
    try:
        return [Path(file) for file in json.loads(paths.hooked_file().read_bytes())]
    except (OSError, ValueError, TypeError):
        return []


def _wanted_in() -> list[Path]:
    """The files that should have the hook while the setting is on."""
    return _hooked() or [_here()]


def sync(here: bool = False) -> int:
    """Make the entries match the setting: in the files that have the hook, and with `here` also in the
    settings that this shell uses. Returns how many outdated entries were removed."""
    wanted = settings.load()["session_titles"]
    if wanted and links.is_of_others(links.command()):
        raise HooksError(f"{links.whose(links.command())}, and there is only one such command for each user.")
    hooked = _different([*_wanted_in(), *([_here()] if here else [])]) if wanted else []
    if hooked:
        paths.make_dir(paths.home())
        paths.write_atomic(paths.hooked_file(), json.dumps([str(file) for file in hooked], indent=2) + "\n")
    removed = 0
    for file in settings_files():
        if file == _here() or file.parent.is_dir():  # a directory of Claude Code that is gone does not come back
            removed += _edit(file, lambda hooks: _replace(hooks, [_entry_group()] if file in hooked else []))
    if not wanted:
        paths.hooked_file().unlink(missing_ok=True)
    return removed


def remove() -> int:
    """Take out every entry of Chronicle's, or leave all files as they were. Returns how many there were."""
    removed, done = 0, {}
    try:
        for file in filter(Path.exists, settings_files()):
            before = _load(file)[1]
            removed += _edit(file, lambda hooks: _replace(hooks, []))
            done[file] = before
    except BaseException:
        for file, before in done.items():
            if (now := file.read_bytes()) != before:
                _write(file, before, now)
        raise
    return removed


def count() -> int:
    return sum(len(_ours(_hooks(_load(file)[0], file))) for file in settings_files() if file.exists())


def problems() -> list[str]:
    """What `doctor` should report about the entries."""
    try:
        wanted = settings.load()["session_titles"]
    except settings.SettingsError:
        return []  # reported by whoever checks the settings
    if wanted and links.is_of_others(links.command()):
        return [f"session_titles is on, but {links.whose(links.command())}, so the titles of this one are not shown."]
    hooked = _wanted_in() if wanted else []
    found = []
    for file in settings_files():
        try:
            content = _load(file)[0] if file.exists() else {}
            hooks = _hooks(content, file)
        except HooksError as error:
            found.append(str(error))
            continue
        ours = _ours(hooks)
        here = file in hooked and file.parent.is_dir()
        if here and content.get("disableAllHooks"):
            found.append(f"session_titles is on, but {file} turns all hooks off (disableAllHooks).")
        if ours != ([(EVENT, _entry())] if here else []):
            found.append(f"{file} has outdated Chronicle hooks. Run `chronicle config session_titles "
                         f"{'on' if wanted else 'off'}`.")
        elif here and not os.access(links.command(), os.X_OK):
            found.append(f"{links.command()} is missing, so session titles are not shown. Run the installer again.")
    return found


def _entry() -> dict:
    # `args` makes Claude Code start the program directly, without a shell or its PATH.
    return {"type": "command", "command": str(links.command()), "args": links.TITLES, "timeout": 5}


def _entry_group() -> dict:
    return {"matcher": MATCHER, "hooks": [_entry()]}


def _is_ours(entry: object) -> bool:
    if not isinstance(entry, dict) or entry.get("type", "command") != "command":
        return False
    command = entry.get("command")
    if command == str(links.command()) and entry.get("args") == links.TITLES:
        return not links.is_of_others(links.command())
    if command == str(paths.runtime_dir() / "chronicle-hook"):
        return True
    if links.is_of_others(links.hook()):
        return False
    # The second is how 0.12.3 and older wrote it, for a shell.
    return command == str(links.hook()) or command == "chronicle-hook" and "args" not in entry


def _ours(hooks: dict) -> list[tuple[str, dict]]:
    return [(event, entry) for event, groups in hooks.items() if isinstance(groups, list)
            for group in groups if isinstance(group, dict) and isinstance(group.get("hooks"), list)
            for entry in group["hooks"] if _is_ours(entry)]


def _replace(hooks: dict, new_groups: list[dict]) -> int:
    """Take Chronicle's entries out of `hooks` and add `new_groups`. Returns how many went for good."""
    new_entries = [entry for group in new_groups for entry in group["hooks"]]
    removed = 0
    for event, groups in list(hooks.items()):
        if not isinstance(groups, list):
            continue
        kept = []
        for group in groups:
            entries = group.get("hooks") if isinstance(group, dict) else None
            ours = [entry for entry in entries if _is_ours(entry)] if isinstance(entries, list) else []
            if not ours:
                kept.append(group)
                continue
            removed += sum(entry not in new_entries for entry in ours)
            if len(ours) < len(entries):
                kept.append(group | {"hooks": [entry for entry in entries if not _is_ours(entry)]})
        if kept or not groups:
            hooks[event] = kept
        else:
            del hooks[event]
    if new_groups:
        groups = hooks.setdefault(EVENT, [])
        if not isinstance(groups, list):
            raise HooksError(f"hooks.{EVENT} is not a list")
        groups.extend(new_groups)
    return removed


# --- The file ---

def _edit(file: Path, change: Callable[[dict], int]) -> int:
    """Apply `change` to the hooks in `file`, written only if that alters them."""
    exists = file.exists()
    content, raw = _load(file) if exists else ({}, b"")
    hooks = _hooks(content, file)
    before = json.dumps(hooks)
    result = change(hooks)
    if json.dumps(hooks) == before:
        return 0
    if hooks:
        content["hooks"] = hooks
    else:
        del content["hooks"]
    _write(file, _dump(content, raw), raw if exists else None)
    return result


def _load(file: Path) -> tuple[dict, bytes]:
    try:
        raw = file.read_bytes()
        text = raw.decode("utf-8-sig")  # Claude Code also reads a file that begins with a byte order mark
        content = json.loads(text, parse_constant=_refuse_constant) if text.strip() else {}
    except (OSError, ValueError) as error:
        raise HooksError(f"cannot read {file}: {error}") from error
    if not isinstance(content, dict):
        raise HooksError(f"{file} does not hold a JSON object")
    return content, raw


def _refuse_constant(name: str):
    raise ValueError(f"{name} is not JSON")


def _hooks(content: dict, file: Path) -> dict:
    hooks = content.get("hooks")
    if hooks is None:
        return {}
    if not isinstance(hooks, dict):
        raise HooksError(f"`hooks` in {file} is not an object")
    return hooks


def _dump(content: dict, before: bytes) -> bytes:
    """JSON laid out like the text it replaces."""
    encoding = "utf-8-sig" if before.startswith(codecs.BOM_UTF8) else "utf-8"
    text = before.decode(encoding)
    indented = re.search(r"\n([ \t]+)\S", text)
    indent = indented[1] if indented else None if text.strip() and "\n" not in text.strip() else 2
    ending = text[len(text.rstrip()):] if text.strip() else "\n"
    try:
        return (json.dumps(content, indent=indent, ensure_ascii=False) + ending).encode(encoding)
    except UnicodeEncodeError:  # half of a surrogate pair, which only an escape can hold
        return (json.dumps(content, indent=indent) + ending).encode(encoding)


def _write(file: Path, data: bytes, expected: bytes | None) -> None:
    """Replace the file behind any links, unless it changed since `expected` was read."""
    target = Path(os.path.realpath(file))
    temp = paths.temp_name(target)
    try:
        if expected is None:
            paths.make_dir(target.parent)
            mode = 0o600
        else:
            if not os.access(target, os.W_OK):
                raise HooksError(f"{target} is read-only")
            mode = stat.S_IMODE(target.stat().st_mode)
        with open(temp, "xb") as out:
            os.fchmod(out.fileno(), mode)
            out.write(data)
            out.flush()
            if (target.read_bytes() if target.exists() else None) != expected:
                raise HooksError(f"{target} was changed by something else just now. Try again.")
            paths.commit(out, temp, target)
    except OSError as error:
        raise HooksError(f"cannot write {target}: {paths.told(error, target.parent)}") from error
    finally:
        with contextlib.suppress(OSError):
            temp.unlink(missing_ok=True)
