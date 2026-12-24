"""Find what signs in: the headers Authorization and Cookie, and the words Bearer and Basic anywhere."""
from __future__ import annotations

import base64
import re
from collections.abc import Iterator

from .judge import MIXED, RANDOM, is_credential
from .plain import places

_QUOTE = r"(?:\\{0,16}[\"'])?"
_BEARER = re.compile(rf"(?i)bearer{_QUOTE}(?:\s+|\s?[:=]\s?){_QUOTE}([A-Za-z0-9._~+/=\-]{{8,}})")
_BASIC = re.compile(r"(?i)basic\s+([A-Za-z0-9+/]{8,}={0,2})(?!\w)")
_SCHEMES = frozenset("bearer basic token apikey api-key bot key ssws".split())
_VALUE = r"(?=\S{6})[A-Za-z0-9._~+/=\-]++(?::[A-Za-z0-9._~+/=\-]++)?+(?![(\[{])"
_ALONE = re.compile(rf"\s*({_VALUE})")
_END = re.compile(r"[ \t]*(?:[\n\"'`,;]|\\+[\"']|$)")
_AFTER_SCHEME = re.compile(rf"\s*([A-Za-z][\w-]*):?\s+({_VALUE})")
_QUOTED_PARAMETER = re.compile(r"[A-Za-z_-]{1,30}=\\{0,16}\"")
_PARAMETER = re.compile(r"(?i)\b(?:response|signature|oauth_token|mac)=\\{0,16}\"?([^\s\",\\]{12,})")
# A cookie holds no brackets, code around the word cookie does.
_COOKIE_PAIR = re.compile(r"(?<![^\s;,\"'\\])([\w.$!%*-]+)=([^\s;,\"'\\()\[\]{}<>]+)(?=[\s;,\"'\\]|$)")
_COOKIE_ALONE = re.compile(r"\s*([\w.~+/=%:-]+)[\s;,]*")
# A line of the files in which curl and browsers keep cookies.
_JAR = re.compile(r"\s(?i:true|false)\s+/\S*\s+(?i:true|false)\s+\d+\s+[^\s=]+\s+([^\s\"'\\]+)")
SESSION = re.compile(r"(?i)sess|(?<![a-z])sid(?![a-z])|[a-z]sid$|auth(?!or)|token|jwt|remember|csrf|login")

Span = tuple[int, int]


def signs_in(text: str, lower: bytes) -> Iterator[Span]:
    """What stands behind Bearer or Basic, wherever that is. `lower` is the text in lower case."""
    for at in places(lower, b"bearer"):
        if (found := _BEARER.match(text, at)) and is_credential(found[1], MIXED):
            yield found.span(1)
    for at in (*places(lower, b"\ttrue"), *places(lower, b"\tfalse")):
        if (found := _JAR.match(text, at)) and is_credential(found[1]):
            yield found.span(1)
    for at in places(lower, b"basic "):
        if (found := _BASIC.match(text, at)) and is_login(found[1]):
            yield found.span(1)


def authorization(text: str, start: int, end: int, least: int) -> Iterator[Span]:
    """The secrets in the value of an Authorization header: a token alone, one behind its scheme, or parameters.

    `least` is how much a token must look like one where nothing but its header ends behind it.
    """
    alone = _ALONE.match(text, start, end)
    if alone and is_credential(alone[1], max(MIXED, least) if _END.match(text, alone.end()) else RANDOM):
        yield alone.span(1)
        return
    found = _AFTER_SCHEME.match(text, start, end)
    if not found:
        return
    scheme = found[1].lower()
    if scheme in _SCHEMES or "=" not in found[2].rstrip("=") and not _QUOTED_PARAMETER.match(text, found.start(2)):
        if is_credential(found[2], MIXED if scheme in _SCHEMES else RANDOM) or scheme == "basic" and is_login(found[2]):
            yield found.span(2)
    else:
        yield from (parameter.span(1) for parameter in _PARAMETER.finditer(text, start, start + 1000))


def cookies(text: str, start: int, end: int) -> Iterator[Span]:
    pairs = list(_COOKIE_PAIR.finditer(text, start, end))
    if not pairs and (alone := _COOKIE_ALONE.fullmatch(text, start, end)) and is_credential(alone[1]):
        yield alone.span(1)
    for pair in pairs:
        if is_credential(pair[2], MIXED if SESSION.search(pair[1]) else RANDOM):
            yield pair.span(2)


def is_login(value: str) -> bool:
    """Whether this is user:password in base64."""
    try:
        login = base64.b64decode(value, validate=True).decode()
    except ValueError:
        return False
    return ":" in login and login.isprintable()
