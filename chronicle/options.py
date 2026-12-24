"""Find secrets that a command is given without saying so: curl -u dana:..., mysql -p..., echo ... | docker login."""
from __future__ import annotations

import re
from collections.abc import Iterator

from .judge import is_placeholder
from .plain import places

_ARGUMENT = r"[=\s,\"'`\\]{0,12}"
_SECRET = r"([^\s\"'`\\]{4,200})"
_WEB = r"\b(?:curl|wget|https?|xh)\b"
_KEY_ALONE = rf"{_ARGUMENT}([^\s:\"'`\\]{{8,200}}):(?=[\"'\s\\]|$)"
_USER = rf"{_ARGUMENT}[^\s:\"'`\\]{{1,80}}:{_SECRET}"
_AFTER = rf"{_ARGUMENT}{_SECRET}"
# The commands, what follows the option, and the name that a secret there would have.
_OPTIONS = {option: [(re.compile(commands), re.compile(follows), name) for commands, follows, name in rows]
            for option, rows in {
    "-u": [(_WEB, _USER, "password"), (_WEB, _KEY_ALONE, "auth")],
    "--user": [(_WEB, _USER, "password"), (_WEB, _KEY_ALONE, "auth")],
    "-a": [(_WEB, _USER, "password"), (r"\bredis-cli\b", _AFTER, "password")],
    "-b": [(_WEB, rf"{_ARGUMENT}([^\s=\"'`\\]+=[^\n\"'`\\]+)", "cookie")],
    "-p": [(r"\b(?:mysql\w*|mariadb[\w-]*|mycli|sshpass|7za?|unrar)\b", rf"\\{{0,16}}[\"']?{_SECRET}", "password"),
           (r"\bopenssl\b", rf"ass{_ARGUMENT}pass:{_SECRET}", "password"),
           (r"\bsshpass\b|\b(?:docker|podman|nerdctl|helm|crane|skopeo|oras|az)\s+(?:[\w-]+\s+)?login\b"
            r"|(?<![\w-])(?:mongo(?:sh|dump|restore|export|import|\s+-)|user(?:add|mod)\b)", _AFTER, "password")],
    "-P": [(r"\b(?:(?:un)?zip|sqlcmd|bcp)\b", _AFTER, "password")],
    "-U": [(r"\b(?:smb\w+|rpcclient|net)\b", rf"{_ARGUMENT}[^\s%\"'`\\]{{1,80}}%{_SECRET}", "password")],
    "-w": [(r"\bldap\w+\b|\bsecurity\s+add-", _AFTER, "password")]}.items()}
_MARKS = ((b" -u", 2), (b" --user", 6))
# One search finds them all: every letter of an option becomes "u", and what may stand before an option a space.
_ANY_OPTION = bytes(32 if chr(code) in "\t\"'`,[" else 117 if chr(code) in "uabpPwU" else code for code in range(256))
_COMMAND_END = re.compile(r"[\n|;&]|\\+[nr]")
_LONGEST = 1000  # of a command up to its option

# What reads a secret from its input: echo ... | docker login --password-stdin, sudo -S <<< ...
_READERS = (b" --password-stdin", b"chpasswd", b"secret put ", b"secret set ", b"env add ", b"sudo -S ")
_PIPED = re.compile(
    r"(?:\b|(?<=\\n))(?:echo|printf)\s+(?:-n\s+|[\"'\\]*%s[\"'\\]*\s+)?"
    r"[\"'\\]*(?:\w{1,40}:)?([^\s\"'`$|\\]{4,200})[\"'\\]*\s*\|[^\n|;&]*$")
_HERE = re.compile(r"[^\n|;&<]{0,200}<<<\s*[\"'\\]*(?:\w{1,40}:)?([^\s\"'`$|;&\\]{4,200})")
# Commands that take a secret as an argument: htpasswd -b FILE USER ..., htpasswd -nb USER ..., sqlplus USER/...
_TAKERS = tuple((name, re.compile(f"{name.decode()}{given}[\"']?([^\\s\"'`\\\\;&|@]{{4,200}})")) for name, given in {
    b"htpasswd": r"\s+(?:-\w+\s+)*?(?:-(?:\w*n\w*b|\w*b\w*n)\w*|-\w*b\w*\s+\S+)\s+\S+\s+",
    b"redis-cli": r"\b[^\n|;&]{0,200}?\s(?:AUTH|auth) +(?:\w+ +)?",
    b"sqlplus": r"\s+(?:-\w+\s+)*\w+/"}.items())


def in_options(text: str, flat: bytes) -> Iterator[tuple[int, int, str]]:
    """(start, end, name) of what may be a secret behind an option. `flat` is the text, a byte for each character."""
    marked = flat.translate(_ANY_OPTION)
    for mark, size in _MARKS:
        for at in places(marked, mark):
            for commands, follows, name in _OPTIONS.get(text[at + 1:at + 1 + size], ()):
                match = follows.match(text, at + 1 + size)
                if match and commands.search(_COMMAND_END.split(text[max(0, at - _LONGEST):at])[-1]):
                    yield *match.span(1), name


def as_arguments(text: str, flat: bytes) -> Iterator[tuple[int, int]]:
    """Secrets that a command gets as an argument, or on its input."""
    found = [takes.match(text, at) for name, takes in _TAKERS for at in places(flat, name)]
    if b"passw" in flat or b"secret " in flat or b"sudo -S " in flat or b"env add " in flat:
        found += [_PIPED.search(text, max(0, at - 400), at) or _HERE.match(text, at)
                  for mark in _READERS for at in places(flat, mark)]
    yield from (match.span(1) for match in found if match and not is_placeholder(match[1]))

