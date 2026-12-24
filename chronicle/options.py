"""Find secrets that a command is given without saying so: curl -u dana:..., mysql -p..., echo ... | docker login."""
from __future__ import annotations

import re
from collections.abc import Iterator
from typing import NamedTuple

from .judge import SHORTEST
from .plain import places
from .syntax import QUOTE, QUOTED, inside

Span = tuple[int, int]


class _Option(NamedTuple):
    """An option that holds a secret, for some commands."""
    commands: re.Pattern
    flags: str  # the letters that may stand before it: curl -su
    holds: re.Pattern  # its argument, with the secret as the group
    name: str  # what the secret is
    is_joined: bool | None = None  # its argument stands only right behind it ("mysql -p garden" names a database), or never does


_ALL = r"(.+)"
_USER = r"[^\s:]{1,80}:(.+)"
_WEB = r"\b(?:curl|wget|https?|xh)\b"
_WEB_FLAGS = "aBfgGiIjJkKlLnNOqRsSvVZ#0123456"
_LOGIN = (r"\bsshpass\b|\b(?:docker|podman|nerdctl|buildah|helm|crane|skopeo|oras|regctl|az|cf|ibmcloud|oc)\s+(?:\S+\s+){0,6}?login\b"
          r"|\b(?:flit|poetry|uv)\s+(?:\S+\s+){0,4}?publish\b|\bsecurity\s+(?:create-keychain|set-keychain-password|unlock-keychain)\b"
          r"|\b(?:ncftp\w*|psexec\w*|twine)\b|(?<![\w-])(?:mongo(?:sh|dump|restore|export|import|\s+-)|user(?:add|mod)\b)")
_OPTIONS = {letter: [_Option(re.compile(commands), flags, re.compile(holds), name, *joined)
                     for commands, flags, holds, name, *joined in rows] for letter, rows in {
    "u": [(r"\blftp\b", "", r"[^\s,]+,(.+)", "password"), (_WEB, _WEB_FLAGS, _USER, "password"), (_WEB, _WEB_FLAGS, r"([^\s:]{8,200}):", "auth")],
    "a": [(_WEB, "", _USER, "password"), (r"\bredis-cli\b", "", _ALL, "password")],
    "b": [(_WEB, _WEB_FLAGS, r"([^\s=]+=.+)", "cookie")],
    "p": [(r"\b(?:mysql\w*|mariadb[\w-]*|mycli|sshpass|7za?|(?:un)?rar)\b", "", _ALL, "password", True),
          (r"\bsshpass\b", "v", _ALL, "password"),
          (_LOGIN, "", _ALL, "password")],
    "P": [(r"\b(?:(?:un)?zip|sqlcmd|bcp)\b|\bsecurity\s+import\b", "ejoqr0123456789", _ALL, "password")],
    "k": [(r"\bopenssl\s+\w|\bsecurity\s+set-key-partition-list\b", "", _ALL, "password", False)],
    "K": [(r"\bopenssl\s+\w", "", _ALL, "password", False)],
    "o": [(r"\bsecurity\s+set-keychain-password\b", "", _ALL, "password", False)],
    "t": [(r"\buv\s+publish\b|\bvercel\b|\bdoctl\b", "", _ALL, "token", False)],
    "N": [(r"\bssh-keygen\b", "", _ALL, "password")],
    "U": [(_WEB, _WEB_FLAGS, _USER, "password"), (r"\b(?:smb\w+|rpcclient|net)\b", "", r"[^\s%]{1,80}%(.+)", "password")],
    "w": [(r"\bldap\w+\b|\bsecurity\s+add-", "xvncZ", _ALL, "password")]}.items()}
_OPTIONS |= dict.fromkeys(("user", "proxy-user", "auth"), _OPTIONS["u"])
_OPTIONS["creds"] = [_Option(re.compile(r"\bskopeo\b"), "", re.compile(_USER), "password")]
_NAMES = re.compile(r"--(?:src-|dest-)?(?P<name>user|proxy-user|auth|creds)(?![\w-])|-(?P<letters>[\w#]{1,40})")
# What may stand before an option becomes a space, so that one search finds them all.
_BEFORE_OPTION = bytes(32 if chr(code) in "\t\"'`,[" else code for code in range(256))
_COMMAND_END = re.compile(r"(?<![,\[\s])[ \t]*\n|[;|&](?=[\s;|&])")
_LINES_BEFORE = re.compile(r"(?s:.*)(?<![,\[\s])[ \t]*\n")  # up to the last line that a command does not go on behind
_IN_QUOTES = re.compile(r"\"[^\"\n]*\"|'[^'\n]*'")
_BETWEEN_WORDS = re.compile(r"[\"'`,\[\]\s\\]+")
_LONGEST = 1000  # of a command up to its option
_COMMAND_BEHIND = re.compile(rf"[^\[\]{{}}]{{0,1000}}\]\s{{0,20}},\s{{0,20}}{QUOTE}(?:command|cmd){QUOTE}\s?:\s?{QUOTE}([\w./-]{{1,80}})")

# Commands with a secret as an argument: htpasswd -b FILE USER ..., htpasswd -nb USER ..., sqlplus USER/...@HOST. A token is
# only taken for one when it looks like one: "vault login works".
_TAKERS = tuple((name, re.compile(name.decode() + before), re.compile(holds), kind) for name, before, holds, kind in (
    (b"htpasswd", r"\s+(?:-\w+\s+)*?(?:-(?:\w*n\w*b|\w*b\w*n)\w*|-\w*b\w*\s+\S+)\s+\S+\s+", _ALL, "password"),
    (b"redis-cli", r"\b[^\n|;&]{0,200}?\s(?:AUTH|auth) +(?:\w+ +(?=\S))?", _ALL, "password"),
    (b"sqlplus", r"\s+(?:-\w+\s+)*", r"\w+/(.+?)(?:@[^@]*)?", "password"),
    (b"wpa_passphrase", r"\s+\S+\s+", _ALL, "password"),
    (b"openssl", r"\b[^\n|;&]{0,400}?\s-pass(?:in|out|word)?[ =]+", r"pass:(.+)", "password"),
    (b"openssl", r"\s+passwd\s+(?:-\w+\s+)*", _ALL, "token"),
    (b"net us", r"(?:er\s+[\w.]+|e\s+(?:\w:\s+)?\\\\\S+)\s+", _ALL, "token"),
    (b"encrypt_string", r"\s+", _ALL, "password"),
    (b"freerdp", r"\s[^\n|;&]{0,400}?/p:", _ALL, "password"),
    (b"poetry", r"\s+config\s+(?:pypi-token\.\S+|http-basic\.\S+\s+\S+)\s+", _ALL, "token"),
    *((name, r"\s+(?:-\S+\s+)*", _ALL, "token") for name in (
        b"vault login", b"cargo login", b"snyk auth", b"ngrok authtoken", b"add-authtoken"))))
# What reads a secret from its input: echo ... | docker login --password-stdin, sudo -S <<< ...
_READERS = (b" --password-stdin", b"chpasswd", b"secret put ", b"secret set ", b"env add ", b"sudo -S ", b"passwd --stdin",
            b" --passphrase-fd 0", b"cryptsetup ", b" --with-token")
_READER = re.compile(rb"passw|secret |sudo -S |env add |--passphrase-fd|cryptsetup|--with-token")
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
    given = [(_argument(text, found.end()), holds, kind) for name, before, holds, kind in _TAKERS for at in places(flat, name)
             if (found := before.match(text, at))]
    if _READER.search(flat):
        given += [(_input(text, at), _LINE, "password") for mark in _READERS for at in places(flat, mark)]
    for span, holds, kind in given:
        if secret := span and holds.fullmatch(text, *span):
            yield *secret.span(1), kind


def _behind_option(text: str, at: int, found: re.Match) -> Iterator[tuple[int, int, str]]:
    letters, commands = [found["name"]] if found["name"] else found["letters"], set()
    for place, letter in enumerate(letters):
        for option in _OPTIONS.get(letter, ()):
            end = found.end() if found["name"] else found.start("letters") + place + 1
            span = _argument_of(text, at, end, option.is_joined) if set(letters[:place]) <= set(option.flags) else None
            secret = option.holds.fullmatch(text, *span) if span else None
            if not secret or len(secret[1]) < SHORTEST or secret[1][0] == "-":
                continue
            commands = commands or _commands(text, at, _COMMAND_BEHIND.match(text, span[1]))
            if any(map(option.commands.search, commands)):
                yield *secret.span(1), option.name


def _commands(text: str, at: int, behind: re.Match | None) -> set[str]:
    """The command before `at`, as it is and without what stands in quotes, or the one named behind its arguments."""
    start = max(0, at - _LONGEST)
    lines = _LINES_BEFORE.match(text, start, at)
    before = text[lines.end() if lines else start:at]
    return {_BETWEEN_WORDS.sub(" ", _COMMAND_END.split(part)[-1]) for part in {before, _IN_QUOTES.sub("", before)}} | (
        {behind[1]} if behind else set())


def _argument_of(text: str, at: int, end: int, is_joined: bool | None) -> Span | None:
    """The argument of the option that stands between `at` and `end`."""
    if behind := _BEFORE_ARGUMENT.match(text, end):
        return None if is_joined else _argument(text, behind.end())
    if is_joined is False:
        return None
    if text[at] in "\"'`":  # "-pwalk to the barn"
        while text[at - 1:at] == "\\":
            at -= 1
        whole = QUOTED.match(text, at)
        return (end, inside(whole)[1]) if whole and whole.end() > end + 1 else None
    return _argument(text, end)


def _argument(text: str, at: int) -> Span | None:
    """What stands at `at` up to the end of its quotes, or to the next space."""
    start = end = at
    while text[end:end + 1] != "`" and (
            part := QUOTED.match(text, end) or (end == at or text[end:end + 1] not in ",]}") and _BARE.match(text, end)):
        first, stop = part.span() if part.re is _BARE else inside(part)
        start, end = first if end == at else start, part.end()
    return (start, stop) if end > at else None


def _input(text: str, at: int) -> Span | None:
    """What the command around `at` reads: the output of echo, or a text behind <<<."""
    for prints in _PRINTS.finditer(text, max(0, at - 400), at):
        span = _argument(text, prints.end())
        if span and _TO_READER.fullmatch(text, span[1], at):
            return span
    gets = _GETS.match(text, at)
    return _argument(text, gets.end()) if gets else None
