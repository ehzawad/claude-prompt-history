"""Find secrets that a command is given without saying so: curl -u dana:..., mysql -p..., echo ... | docker login."""
from __future__ import annotations

import re
from collections.abc import Iterator
from typing import NamedTuple

from .plain import places
from .syntax import QUOTE, QUOTED

Span = tuple[int, int]


class _Option(NamedTuple):
    """An option that holds a secret, for some commands."""
    commands: re.Pattern
    flags: str  # the letters that may stand before it: curl -su
    holds: re.Pattern  # its argument, with the secret as the group
    name: str  # what the secret is
    is_joined: bool = False  # only without a space before its argument: "mysql -p garden" names a database


_ALL = r"(.+)"
_USER = r"[^\s:]{1,80}:(.+)"
_WEB = r"\b(?:curl|wget|https?|xh)\b"
_WEB_FLAGS = "aBfgGiIjJkKlLnNOqRsSvVZ#0123456"
_LOGIN = (r"\bsshpass\b|\b(?:docker|podman|nerdctl|helm|crane|skopeo|oras|az)\s+(?:[\w-]+\s+)?login\b"
          r"|\b(?:ncftp\w*|psexec\w*|twine)\b|(?<![\w-])(?:mongo(?:sh|dump|restore|export|import|\s+-)|user(?:add|mod)\b)")
_OPTIONS = {letter: [_Option(re.compile(commands), flags, re.compile(holds), name, *joined)
                     for commands, flags, holds, name, *joined in rows] for letter, rows in {
    "u": [(r"\blftp\b", "", r"[^\s,]+,(.+)", "password"), (_WEB, _WEB_FLAGS, _USER, "password"), (_WEB, _WEB_FLAGS, r"([^\s:]{8,200}):", "auth")],
    "a": [(_WEB, "", _USER, "password"), (r"\bredis-cli\b", "", _ALL, "password")],
    "b": [(_WEB, _WEB_FLAGS, r"([^\s=]+=.+)", "cookie")],
    "p": [(r"\b(?:mysql\w*|mariadb[\w-]*|mycli|sshpass|7za?|(?:un)?rar)\b", "", _ALL, "password", True),
          (r"\bsshpass\b", "v", _ALL, "password"),
          (_LOGIN, "", _ALL, "password")],
    "P": [(r"\b(?:(?:un)?zip|sqlcmd|bcp)\b", "ejoqr0123456789", _ALL, "password")],
    "N": [(r"\bssh-keygen\b", "", _ALL, "password")],
    "U": [(_WEB, _WEB_FLAGS, _USER, "password"), (r"\b(?:smb\w+|rpcclient|net)\b", "", r"[^\s%]{1,80}%(.+)", "password")],
    "w": [(r"\bldap\w+\b|\bsecurity\s+add-", "xvncZ", _ALL, "password")]}.items()}
_OPTIONS |= dict.fromkeys(("user", "proxy-user", "auth"), _OPTIONS["u"])
_NAMES = re.compile(r"--(user|proxy-user|auth)(?![\w-])|-([\w#]{1,40})")
# What may stand before an option becomes a space, so that one search finds them all.
_BEFORE_OPTION = bytes(32 if chr(code) in "\t\"'`,[" else code for code in range(256))
_COMMAND_END = re.compile(r"(?<![,\[\s])[ \t]*\n|[;|&](?=[\s;|&])")
_IN_QUOTES = re.compile(r"\"[^\"\n]*\"|'[^'\n]*'")
_BETWEEN_WORDS = re.compile(r"[\"'`,\[\]\s\\]+")
_LONGEST = 1000  # of a command up to its option
_COMMAND_BEHIND = re.compile(rf"[^\[\]{{}}]{{0,1000}}\]\s{{0,20}},\s{{0,20}}{QUOTE}(?:command|cmd){QUOTE}\s?:\s?{QUOTE}([\w./-]{{1,80}})")

# Commands with a secret as an argument: htpasswd -b FILE USER ..., htpasswd -nb USER ..., sqlplus USER/...@HOST
_TAKERS = tuple((name, re.compile(name.decode() + before), re.compile(holds)) for name, before, holds in (
    (b"htpasswd", r"\s+(?:-\w+\s+)*?(?:-(?:\w*n\w*b|\w*b\w*n)\w*|-\w*b\w*\s+\S+)\s+\S+\s+", _ALL),
    (b"redis-cli", r"\b[^\n|;&]{0,200}?\s(?:AUTH|auth) +(?:\w+ +(?=\S))?", _ALL),
    (b"sqlplus", r"\s+(?:-\w+\s+)*", r"\w+/(.+?)(?:@[^@]*)?"),
    (b"wpa_passphrase", r"\s+\S+\s+", _ALL),
    (b"openssl", r"\b[^\n|;&]{0,400}?\s-pass(?:in|out|word)?[ =]+", r"pass:(.+)")))
# What reads a secret from its input: echo ... | docker login --password-stdin, sudo -S <<< ...
_READERS = (b" --password-stdin", b"chpasswd", b"secret put ", b"secret set ", b"env add ", b"sudo -S ")
_PRINTS = re.compile(r"\b(?:echo|printf)\s+(?:-\w+\s+|[\"'\\]*%s\S*\s+)*")
_TO_READER = re.compile(rf"(?:{QUOTE})?\s*\|[^\n|;&]*")
_GETS = re.compile(r"[^\n|;&<]{0,200}<<<\s*")
_LINE = re.compile(r"(?:[\w.-]{1,40}:)?(.+)")  # chpasswd reads USER:...

_BEFORE_ARGUMENT = re.compile(rf"(?:{QUOTE})?(?:\s{{0,4}},\s{{0,12}}|[ \t=]{{1,12}})")
_BARE = re.compile(r"(?:\\{1,16}[^\s\w\"'`\\]|\\{1,16} |[^\s\"'`\\;|&<>()])+")


def arguments(text: str, flat: bytes) -> Iterator[tuple[int, int, str]]:
    """(start, end, name) of what may be a secret. `flat` is the text, a byte for each character."""
    for at in places(flat.translate(_BEFORE_OPTION), b" -"):
        if option := _NAMES.match(text, at + 1):
            yield from _behind_option(text, at, option)
    given = [(_argument(text, found.end()), holds) for name, before, holds in _TAKERS for at in places(flat, name)
             if (found := before.match(text, at))]
    if b"passw" in flat or b"secret " in flat or b"sudo -S " in flat or b"env add " in flat:
        given += [(_input(text, at), _LINE) for mark in _READERS for at in places(flat, mark)]
    for span, holds in given:
        if secret := span and holds.fullmatch(text, *span):
            yield *secret.span(1), "password"


def _behind_option(text: str, at: int, found: re.Match) -> Iterator[tuple[int, int, str]]:
    letters = [found[1]] if found[1] else found[2]
    for place, letter in enumerate(letters):
        for option in _OPTIONS.get(letter, ()):
            end = found.end() if found[1] else found.start(2) + place + 1
            span = _argument_of(text, at, end, option.is_joined) if set(letters[:place]) <= set(option.flags) else None
            secret = option.holds.fullmatch(text, *span) if span else None
            if secret and (_is_of(text[max(0, at - _LONGEST):at], option.commands)
                           or (behind := _COMMAND_BEHIND.match(text, span[1])) and option.commands.search(behind[1])):
                yield *secret.span(1), option.name


def _is_of(before: str, commands: re.Pattern) -> bool:
    """Whether the command that the text ends with is one of these."""
    return any(commands.search(_BETWEEN_WORDS.sub(" ", _COMMAND_END.split(text)[-1]))
               for text in (before, _IN_QUOTES.sub("", before)))


def _argument_of(text: str, at: int, end: int, is_joined: bool) -> Span | None:
    """The argument of the option that stands between `at` and `end`."""
    if behind := _BEFORE_ARGUMENT.match(text, end):
        return None if is_joined else _argument(text, behind.end())
    if text[at] in "\"'`":  # "-pwalk to the barn"
        while text[at - 1:at] == "\\":
            at -= 1
        whole = QUOTED.match(text, at)
        return (end, whole.end(2 if whole[1] else 4)) if whole and whole.end() > end + 1 else None
    return _argument(text, end)


def _argument(text: str, at: int) -> Span | None:
    """What stands at `at` up to the end of its quotes, or to the next space."""
    start = end = at
    while part := QUOTED.match(text, end) or (end == at or text[end:end + 1] not in ",]}") and _BARE.match(text, end):
        inside = part.span() if part.re is _BARE else part.span(2 if part[1] else 4)
        start, stop, end = inside[0] if end == at else start, inside[1], part.end()
    return (start, stop) if end > at else None


def _input(text: str, at: int) -> Span | None:
    """What the command around `at` reads: the output of echo, or a text behind <<<."""
    for prints in _PRINTS.finditer(text, max(0, at - 400), at):
        span = _argument(text, prints.end())
        if span and _TO_READER.fullmatch(text, span[1], at):
            return span
    gets = _GETS.match(text, at)
    return _argument(text, gets.end()) if gets else None
