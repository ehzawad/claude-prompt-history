"""The command line: what can be typed, how it is read, and with which exit code it ends."""
from __future__ import annotations

import argparse
import difflib
import os
import re
import sqlite3
import sys
from collections.abc import Callable
from dataclasses import dataclass
from itertools import pairwise

from . import (__version__, commands, daemon, db, doctor, install_hooks, library, listing, locks, naming, paths, process, record, removing,
               service, settings, uninstall, update)
from .terminal import INTERRUPTED, NEEDS_USER, OK, SOME_FAILED, USAGE, replace_what_the_locale_lacks, say, warn, wrap

ABOUT = "Keeps a readable record of every Claude Code session on this computer."
WORDS = (
    "ID is a number from the last `chronicle list`, the first 4 or more characters of a session's id, or words of its title in "
    "quotes.",
    "P is a project: its folder, the last part of that, or `.` for the current one.")
MORE = "`chronicle COMMAND -h` explains a command, `chronicle --version` prints the version."


_NUMBER_OR_ID = re.compile("[0-9]+|[0-9a-f-]{8,36}")


class _Parser(argparse.ArgumentParser):
    """Says what is wrong in one line, without repeating the whole usage."""

    def parse_args(self, words: list[str]) -> argparse.Namespace:
        given, left = self.parse_known_args(words)
        if left:
            self.error(f"unrecognized arguments: {' '.join(left)}"
                       + (". A title or name of several words needs quotes" if self._is_cut_name(given, words, left) else ""))
        return given

    def _is_cut_name(self, given: argparse.Namespace, words: list[str], left: list[str]) -> bool:
        """Whether the first word of a title or of a project's name was taken for all of it, and the next one is left over."""
        names = {getattr(given, action.dest) for action in self._actions
                 if action.metavar == "P" or action.metavar == "ID" and self.prog != "chronicle restore"}  # which knows no titles
        names.discard("")
        return any(names & {word, word.partition("=")[2]} and after in left and not re.match("-.", after)
                   and not (_NUMBER_OR_ID.fullmatch(word) and _NUMBER_OR_ID.fullmatch(after)) for word, after in pairwise(words))

    def error(self, message: str):
        if message == "argument P: not allowed with argument --session":  # P can be a project or the second word of a title
            message = "--session goes without a project, and a title of several words needs quotes"
        warn(f"{message}\nSee `{self.prog} -h`.")
        raise SystemExit(USAGE)


def _argument(*names: str, **options) -> tuple[tuple[str, ...], dict]:
    return names, options


def _count(text: str) -> int:
    if not text.isdigit() or int(text) == 0:
        raise argparse.ArgumentTypeError(f"{text!r} is not a whole number of 1 or more")
    return int(text)


@dataclass(frozen=True)
class Command:
    group: str
    help: str
    run: Callable[[argparse.Namespace], int]
    arguments: tuple[tuple[tuple[str, ...], dict], ...] = ()
    more: str = ""
    either: tuple[str, ...] = ()  # options of which only one can be meant

    def parser(self, name: str) -> argparse.ArgumentParser:
        parser = _Parser(prog=f"chronicle {name}", description=wrap(self.help[:1].upper() + self.help[1:] + "."), epilog=wrap(self.more) or None,
                         formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False, color=False)
        group = parser.add_mutually_exclusive_group()
        for names, options in self.arguments:
            (group if names[0] in self.either else parser).add_argument(*names, **options)
        return parser


_ID = _argument("id", metavar="ID", help="number from the last list, start of an id, or words of a title in quotes")
_PROJECT = _argument("--project", metavar="P", nargs="?", const=naming.HERE, help="only this project; without P the current folder's")

COMMANDS = {
    "process": Command("Record", "record new and changed sessions, then summarize the newest", commands.record_and_summarize, (
        _argument("--project", metavar="P", nargs="?", const=naming.HERE, help="summarize only sessions of this project"),
        _argument("--session", metavar="ID", help="summarize only this session, even if it may go on or could not be summarized before"),
        _argument("--limit", metavar="N", type=_count, help=f"summarize at most N sessions (default {process.NEWEST})"),
        _argument("--all", action="store_true", help="summarize every session that needs it"),
        _argument("--failed", action="store_true", help="summarize only the sessions that Claude could not summarize before"),
        _argument("--no-summaries", action="store_true", help="only record; Claude is not used"),
        _argument("--force", action="store_true", help="also look into unchanged sessions, repair what is damaged, and write the summaries again"),
        _argument("--dry-run", action="store_true", help="only say what would be done")),
        "Recording works without Claude. Each summary is one call to Claude, paid by your plan.",
        either=("--limit", "--all", "--session")),
    "list": Command("Look", "list the recorded sessions, the newest first, and number them", commands.list_sessions, (
        _PROJECT,
        _argument("--limit", metavar="N", type=_count, help=f"how many (default {listing.LISTED})"),
        _argument("--all", action="store_true", help="all of them")),
        "Other commands take the numbers until the next list. The column Summary says yes, no, older (the session went on after "
        "it), failed (`chronicle show ID` says why), - (nothing to summarize) or 0.12 (written by Chronicle 0.12).",
        either=("--limit", "--all")),
    "show": Command("Look", "print the summary and the facts of a session", commands.show, (
        _ID, _argument("--diff", metavar="ID", nargs="?", const="", help="compare with another session; without ID the one before it"))),
    "open": Command("Look", "open the page with everything said and done in a session", commands.open_page, (_ID,)),
    "search": Command("Look", "find sessions by what was said or done in them", commands.search, (
        _argument("text", metavar="TEXT", nargs="+", help="words that stand in one text; words in quotes stand together"),
        _argument("--full", action="store_true", help="also in what tools printed and what Claude noted for itself; slow"),
        _PROJECT),
        "Without --full: prompts, replies, commands, errors, changed files, titles and summaries."),
    "prompts": Command("Look", "print every prompt of a project, the oldest session first", commands.print_prompts, (
        _argument("project", metavar="P", nargs="?", help="project (default: that of the current folder)"),
        _argument("--session", metavar="ID", help="only the prompts of this session"),
        _argument("--all", action="store_true", help="those of every project")),
        "Prompts are what was typed, commands such as /model, and what a program gave to Claude, as with `claude -p`. What was asked in "
        "the last minutes may not be recorded yet: `chronicle process --no-summaries` does that. `chronicle prompts > FILE` saves them.",
        either=("project", "--session", "--all")),
    "story": Command("Look", "tell how a project went, from the summaries of its sessions", commands.write_story, (
        _argument("project", metavar="P", nargs="?", help="project (default: that of the current folder)"),),
        "The text is one call to Claude, more for a long history."),
    "insight": Command("Look", "make a page of charts about how Claude Code was used", commands.write_insight, (
        _argument("project", metavar="P", nargs="?", help="project (default: all of them)"),),
        "The observations beside the charts are one call to Claude."),
    "delete": Command("Tidy up", "delete what is recorded of a session", commands.delete, (
        _argument("ids", metavar="ID", nargs="*", help=_ID[1]["help"]),
        _argument("--prune", action="store_true", help="delete a whole kind of sessions, which --empty names"),
        _argument("--empty", action="store_true", help="with --prune: sessions in which nothing was asked or done"),
        _argument("--yes", action="store_true", help="do not ask"))),
    "restore": Command("Tidy up", "record a deleted session again", lambda given: removing.restore(given.id), (
        _argument("id", metavar="ID", nargs="?", help="start of its id; without it the deleted sessions are listed"),)),
    "service": Command("Set up", "record in the background: turn it on or off, or say how it is", commands.switch_service, (
        _argument("state", choices=("on", "off", "status"), nargs="?", default="status", metavar="on|off|status",
                  help="without it: status"),)),
    "config": Command("Set up", "show or change settings", commands.configure, (
        _argument("key", metavar="KEY", nargs="?", help="a setting; without it all are shown"),
        _argument("value", metavar="VALUE", nargs="?", help="its new value; several are separated by commas")),
        f"Settings: {', '.join(settings.SETTINGS)}. `chronicle config` explains them."),
    "doctor": Command("Set up", "check that everything works, and say what to do if not", lambda given: doctor.run(given.json, given.verify), (
        _argument("--json", action="store_true", help="for programs"),
        _argument("--verify", action="store_true", help="also read every record and look for damage"))),
    "update": Command("Set up", "install the latest version", lambda given: update.update(given.version), (
        _argument("version", metavar="VERSION", nargs="?", help="another version than the latest"),)),
    "uninstall": Command("Set up", "remove Chronicle; what it recorded stays", lambda given: uninstall.uninstall(given.purge), (
        _argument("--purge", action="store_true", help="also delete what it recorded, after asking"),)),
    "daemon": Command("", "do what the background service does, in this terminal", lambda _: daemon.run()),
}
_WITHOUT_INDEX = {"config", "service", "doctor", "update", "uninstall", "daemon"}
_WITHOUT_HOME_LOCK = {"uninstall", "daemon"}  # the first takes it alone, and stops the second

# How commands of 0.12 are typed, and what they are now. N is a number, kept where the new command has it.
_OLD_NAMES = {
    "query projects": "list", "query timeline": "list", "query sessions": "list --project", "query search": "search",
    "query show": "list --project", "query": "list --project",
    "rewind --since N": "list --project", "rewind --summary N": "story", "rewind --diff N": "show N --diff",
    "rewind --delete N": "delete N", "rewind --prune": "delete --prune --empty", "rewind N": "show N", "rewind": "list --project",
    "install-daemon": "service on", "uninstall-daemon": "service off", "daemon --bg": "service on", "daemon --stop": "service off",
    "daemon --status": "service status", "install-hooks": "config session_titles on",
}


def _renamed(words: list[str]) -> tuple[list[str], str]:
    """The command line in today's words, and the number of a session in it, which today's command may have no use for."""
    for old, new in _OLD_NAMES.items():
        pattern = old.split()
        begin = words[:len(pattern)]
        if len(begin) == len(pattern) and all(given.isdigit() if known == "N" else given == known for known, given in zip(pattern, begin)):
            number = next((given for known, given in zip(pattern, begin) if known == "N"), "")
            now = [number if word == "N" else word for word in new.split()]
            warn(f"`{' '.join(['chronicle', *begin])}` is now `{' '.join(['chronicle', *now])}`.")
            return now + words[len(pattern):], number
    return words, ""


def _with_dashes(words: list[str], command: Command, parser: argparse.ArgumentParser) -> list[str]:
    """Names of projects begin with dashes, two for a folder like /.config, and argparse would take them for options."""
    if "--" in words:
        return words
    known = {"-h", "--help", *(name for names, _ in command.arguments for name in names if name.startswith("-"))}
    takes_project, takes_text = (any(names == (one,) for names, _ in command.arguments) for one in ("project", "text"))
    options, names = [], []
    for word in words:
        if not re.match("-.", word) or word.partition("=")[0] in known:
            options.append(word)
        elif options and options[-1] == "--project":
            options[-1] += f"={word}"
        elif takes_project or re.match(r"-[^-]" if takes_text else r"-[^-].", word):
            names.append(word)
        elif takes_text:
            parser.error(f"there is no option {word}. To look for it, type `{parser.prog} -- {word}`")
        else:
            options.append(word)
    return [*options, "--", *names] if names else options


def _help() -> str:
    groups: dict[str, list[str]] = {}
    for name, command in COMMANDS.items():
        if command.group:
            groups.setdefault(command.group, []).append(wrap(command.help, f"  {name:10} "))
    listed = ("\n".join((group, *lines)) for group, lines in groups.items())
    return "\n\n".join(("usage: chronicle COMMAND ...", wrap(ABOUT), *listed, "\n".join(map(wrap, WORDS)), wrap(MORE)))


def main(words: list[str]) -> int:
    """Run one command line. Returns the exit code."""
    replace_what_the_locale_lacks()
    code = OK
    try:
        code = _run(words)
        if sys.stdout:
            sys.stdout.flush()
    except BrokenPipeError:
        # `| head` has seen enough. Python would flush again at the end and complain.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
    return code


def _run(words: list[str]) -> int:
    try:
        words, number = _renamed(words)
        if not words or words[0] in ("-h", "--help") or words == ["help"]:
            say(_help())
            return OK
        if words[0] in ("-V", "--version"):
            say(f"chronicle {__version__}")
            return OK
        if words[0] == "help":
            words = [words[1], "-h"]
        name, *rest = words
        if name not in COMMANDS:
            return _unknown(name)
        parser = COMMANDS[name].parser(name)
        given = parser.parse_args(_with_dashes(rest, COMMANDS[name], parser))
        if name in _WITHOUT_HOME_LOCK or name in _WITHOUT_INDEX and not paths.home().is_dir():
            return COMMANDS[name].run(given)
        with locks.home_lock() as free:
            if not free:
                warn("`chronicle uninstall` is at work in another terminal. Nothing was done.")
                return SOME_FAILED
            if name not in _WITHOUT_INDEX:
                _fill_index()
            if number:
                naming.listed(number)  # an old command with a number that no session has did nothing either
            return COMMANDS[name].run(given)
    except SystemExit as end:  # argparse
        return end.code
    except KeyboardInterrupt:
        return INTERRUPTED
    except BrokenPipeError:
        raise
    except library.Ambiguous as error:
        warn(f"{error}. Name one by its id:\n{listing.candidates(error.candidates)}")
        return USAGE
    except (library.NotFound, naming.AmbiguousProject, paths.NoFolder) as error:
        warn(str(error))
        return USAGE
    except (settings.SettingsError, install_hooks.HooksError, db.NotUsable, paths.NoPlace) as error:
        warn(str(error))
        return NEEDS_USER
    except sqlite3.Error as error:
        warn(db.explain(error))
    except OSError as error:
        warn(library.said(error))
    except (library.LibraryError, service.ServiceError, record.Damaged) as error:
        warn(str(error))
    except Exception as error:
        warn(f"this is a mistake in Chronicle, please report it: {library.said(error)}")
    return SOME_FAILED


# What is spelled like another command that does something else, or even the opposite.
_MEANT = {"undelete": "restore", "remove": "delete", "start": "service on", "stop": "service off"}


def _unknown(name: str) -> int:
    alike = [known for known in COMMANDS if known[0] == name[:1]]  # `install` is not `uninstall`
    near = _MEANT.get(name) or next(iter(difflib.get_close_matches(name, alike, 1)), "")
    warn(f"there is no command {name!r}." + (f" Did you mean `chronicle {near}`?" if near else "") + " `chronicle -h` lists them all.")
    return USAGE


def _fill_index() -> None:
    """Say why the command takes long when the index was lost."""
    with db.connect() as conn:
        lost = db.needs_rebuild(conn)
    if lost:
        warn("the index is missing or was damaged. It is filled again from the stored sessions, which can take a minute.")
        library.rebuild()
