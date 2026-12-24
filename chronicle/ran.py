"""What a session ran in a shell, and the commits and pushes it made there."""
from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass

from .bodies import dig, string
from .programs import behind_options, is_script, programs
from .shell import Command
from .transcript import IN_BACKGROUND

_KILLED = 128  # exit codes above it stand for a signal
_ENDED = re.compile(r"^\[(?:exited with code (\d+)|killed)\]\s*\Z", re.M)  # how the output of a background command ends

_GIT_VALUES = "-C -c --git-dir --work-tree --namespace"
_COMMITTED = re.compile(r"^\[(.+?) (?:\(root-commit\) )?([0-9a-f]{7,40})\] (.*)$", re.M)
_HASH = re.compile(r"[^\w\n]*(?:commit )?([0-9a-f]{7,40})\b(?: \([^)\n]*\))? ?(.*)")
_NEAR = 8  # lines between a hash and its subject in the longest form of git's log
_SENT = re.compile(r"^ ?[ *+][ \t]*(?:[0-9a-f]+\.{2,3}[0-9a-f]+|\[new (?:branch|tag|reference)\])\s+\S+ -> (\S+)", re.M)
_SENT_TO = re.compile(r"^To \S+\n((?: ?[ *+!=-].*(?:\n|\Z))+)", re.M)
_NOT_SENT = re.compile(r"^(?:error|fatal): |rejected\]", re.M)
_NOTHING_TO_SEND = re.compile(r"^Everything up-to-date", re.M)
_UNKNOWN = re.compile(r"\$(?:\w+|\{.*\}|\(.*\))|`.*`", re.S)  # a text of which the line does not tell a word


@dataclass
class Ran:
    """A shell command that ran."""
    id: str
    line: str
    output: str  # all of it, also when the model saw only its start
    succeeded: bool | None  # None when it is not known how it ended
    details: dict


def output(call: dict) -> str:
    """The text of a call's result, as the model saw it."""
    return _text(dig(call, "result", "body"))


def failed(call: dict) -> bool:
    return bool(dig(call, "result", "error"))


def in_shell(calls: list[dict], details: dict[str, dict], notices: dict[str, dict]) -> list[Ran]:
    """The shell commands among the calls. `notices` holds the saved outputs by id."""
    found = []
    for call in calls:
        line, noted = string(dig(call["input"], "command")), details.get(call["id"], {})
        if not line or not call["result"] or dig(call, "permission", "denial"):
            continue
        said, saved = output(call), _text(dig(notices.get(dig(call, "result", "saved", "file")), "body"))
        succeeded: bool | None = not failed(call)
        if ended := _ENDED.search(saved):
            succeeded = ended[1] == "0" if ended[1] and int(ended[1]) <= _KILLED else None
        elif noted.get("interrupted") or call["tool"] == "Monitor" or dig(call, "input", "run_in_background") \
                or noted.get("backgroundTaskId") or IN_BACKGROUND.search(said):
            succeeded = None
        found.append(Ran(call["id"], line, saved if saved.strip() else said, succeeded, noted))
    return found


def _text(body: object) -> str:
    return "\n".join(string(part.get("text")) for part in body or ())


# --- Commits ---

def commits(calls: list[Ran]) -> list[dict]:
    """Commits made. The hash is None when neither the commit nor a log in the same output printed it."""
    found: dict[object, dict] = {}
    for call in calls:
        ran = programs(call.line)
        made = [(place, options, one) for place, (words, one) in enumerate(ran)
                if (options := _git(words, "commit")) is not None]
        makers = [words for words, _ in ran if is_script(words) or _git(words, "cherry-pick", "revert") is not None]
        printed = _COMMITTED.findall(call.output) if made or makers else []
        for branch, name, subject in printed:
            found.setdefault(name, {"hash": name, "branch": branch, "subject": subject, "call": call.id})
        lines = call.output.splitlines()
        if not made and not printed:
            # A script that was given a subject and printed it behind a hash. A single word may be anything.
            given = {word.strip().split("\n", 1)[0] for words in makers for word in words[1:] if " " in word.strip()}
            for name, subject in (match.groups() for match in map(_HASH.match, lines) if match):
                if (subject := subject.strip()) in given:
                    found.setdefault(name, {"hash": name, "branch": None, "subject": subject, "call": call.id})
        files = {place: one.text for _, one in ran if one.text for place in one.files}
        silent = []
        for place, options, one in made:
            subject = _subject(options, one, files)
            if ("q" in options or "quiet" in options or one.hides("1")) and subject not in {said for *_, said in printed}:
                silent.append((place, subject, one))
        silent = silent[:max(0, len(made) - len(printed))]
        for place, subject, one in silent:
            name = subject and _logged(subject, lines, found)
            if not name and len(silent) == 1 and not printed:
                name = _newest(ran, place, lines)
            if name or call.succeeded is not False or not one.decides:
                found[name or len(found)] = {"hash": name, "branch": None, "subject": subject, "call": call.id}
    return list(found.values())


def _logged(subject: str, lines: list[str], known: dict) -> str | None:
    """The hash that a log printed before this subject, in the same line or some lines above."""
    name, begun = None, 0
    for place, line in enumerate(lines):
        if match := _HASH.match(line):
            name, begun = match[1], place
        if name and name not in known and subject in line and place - begun <= _NEAR:
            return name
    return None


def _newest(ran: list[tuple[list[str], Command]], commit: int, lines: list[str]) -> str | None:
    """The only hash in the output, when the line asked for that of the newest commit after this one and not before."""
    asked = [place for place, (words, one) in enumerate(ran) if _asks_newest(words) and not one.files]
    names = {match[1] for match in map(_HASH.match, lines) if match}
    return names.pop() if len(names) == 1 and asked and min(asked) > commit else None


def _asks_newest(words: list[str]) -> bool:
    """`git log -1`, `git show -s` or `git rev-parse HEAD`."""
    options = _git(words, "log", "show", "rev-parse")
    if options is None or not set(options.get("", ["HEAD"])) <= {"HEAD", "1"}:
        return False
    return words[1] != "log" or "1" in (*options, *options.get("", ()))


def _git(words: list[str], *what: str) -> dict[str, list[str]] | None:
    """The options of a git command, when the words are that command and it is meant."""
    rest = behind_options(words[1:], _GIT_VALUES) if words[:1] == ["git"] else []
    if not rest or rest[0] not in what:
        return None
    options: dict[str, list[str]] = {}
    with_value = {"commit": ("mFCct", ("message", "file")), "push": ("o", ("repo",))}.get(rest[0], ("", ()))
    for name, value in _options(rest[1:], *with_value):
        options.setdefault(name, []).append(value)
    unmeant = {"help", "h", "dry-run", *(("n", "d", "delete") if rest[0] == "push" else ())}
    return None if options.keys() & unmeant else options


def _options(words: list[str], letters: str, names: tuple[str, ...]) -> Iterator[tuple[str, str]]:
    """The options of a git command with their values, and its other arguments as ("", argument)."""
    rest = iter(words)
    for word in rest:
        if word == "--":
            yield from (("", one) for one in rest)
        elif word.startswith("--"):
            name, equals, value = word[2:].partition("=")
            yield name, value if equals or name not in names else next(rest, "")
        elif word.startswith("-") and word != "-":
            for place, letter in enumerate(word[1:], 2):
                if letter in letters:
                    yield letter, word[place:] or next(rest, "")
                    break
                yield letter, ""
        else:
            yield "", word


def _subject(options: dict[str, list[str]], one: Command, files: dict[str, str]) -> str | None:
    message = next(iter(options.get("m", []) + options.get("message", [])), None)
    if message is None:
        file = next(iter(options.get("F", []) + options.get("file", [])), "")
        message = one.text if file in ("-", "/dev/stdin") else files.get(file, "")
    message = message.strip()
    return None if not message or _UNKNOWN.fullmatch(message) else message.split("\n", 1)[0].strip()


# --- Pushes ---

def pushes(calls: list[Ran]) -> list[dict]:
    """Pushes made: the refs that git printed, or what is known of one that printed nothing."""
    found = []
    for call in calls:
        noted = string(dig(call.details, "gitOperation", "push", "branch"))
        ran = programs(call.line)
        made = [(options, one) for words, one in ran if (options := _git(words, "push")) is not None]
        printed = _SENT.findall(call.output) if made or any(_creates_and_sends(words) for words, _ in ran) else []
        if not made and not printed and any(is_script(words) for words, _ in ran):
            printed = [ref for block in _SENT_TO.findall(call.output) for ref in _SENT.findall(block)]
        refs, is_loud = [], bool(printed)
        for options, one in made:
            is_quiet = "q" in options or "quiet" in options
            if not is_quiet and (is_loud or not one.hides("2")):
                refs, printed = refs + printed, []
            elif not (_NOT_SENT.search(call.output) or not is_quiet and _NOTHING_TO_SEND.search(call.output)
                      or call.succeeded is False and one.decides):
                refs.append(len(made) == 1 and noted or _target(options))
        found += [{"ref": ref, "call": call.id} for ref in dict.fromkeys(refs + printed or filter(None, [noted]))]
    return found


def _creates_and_sends(words: list[str]) -> bool:
    return words[:3] == ["gh", "repo", "create"] and "--push" in words


def _target(options: dict[str, list[str]]) -> str:
    """The branch that the command names: `git push origin HEAD:peas`."""
    named = options.get("", [])[1:]
    branch = named[0].rpartition(":")[2].removeprefix("refs/heads/") if named else ""
    return branch if branch not in ("", "HEAD") and not _UNKNOWN.search(branch) else "branch not printed"
