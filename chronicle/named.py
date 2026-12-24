r"""Find secrets that stand under a name.

First the name is found, then the text after it (or before it) is read in the ways in which a value may follow: an
operator (password = "...", token: str = "...", "password": "..."), an element (<password>...</password>), a field of
its own ("name": "API_KEY", "value": "..."), the next argument or alternative (setenv("API_KEY", "..."), key or "..."),
or a space (--password ..., PASSWORD '...', a table). judge.py says whether what stands there is a secret.

All of it may stand in JSON inside JSON, so a quote, a tab or a line break may have backslashes before it.
"""
from __future__ import annotations

import base64
import re
from collections.abc import Iterator
from typing import NamedTuple

from .judge import ANY, AUTHORIZATION, COOKIE, LOGIN, MAYBE, MIXED, PASSWORD, RANDOM, is_credential, is_secret, kind_of

_COLOUR = r"(?:\x1b|\\{1,16}(?:u001b|x1b|033|e))\[[\d;]{0,12}m"
_GAP = rf"(?:[ \t]|\\{{1,16}}t|{_COLOUR})"
_BREAK = r"(?:[\n\r]|\\{1,16}[nr])"
_SPACE = rf"(?:\s|\\{{1,16}}[nrt]|\\\n|{_COLOUR})"
_QUOTE = r"\\{0,16}[\"'`]"
_TO_QUOTE = rf"(?=[bfru]{{0,2}}{_QUOTE})"
_CLOSE = rf"(?:{_QUOTE}|\*\*|[\])]){{0,3}}"  # behind the name: its quote, its index, bold in Markdown

# --- Names ---

_STEMS = (b"pass", b"pw", b"secret", b"token", b"credential", b"key", b"auth", b"cookie", b"login", b"identified")
_STEM = re.compile(
    rb"passphrase|passcode|passwor[dt]|passwd|pass|pwd?|secret|token|credential|key|auth(?:orization)?|cookie|login"
    rb"|identified(?:\s{1,9}with\s{1,9}\w{1,60})?\s{1,9}by(?!\w)")
_REST = re.compile(r"[A-Za-z0-9_\-]{0,40}(?<!-)")
_COLOUR_END = re.compile(r"\d{0,3}m")
_NO_VALUE = re.compile(
    rf"{_CLOSE}\s?[:=]\s?(?:"
    r"-?\d[\d._]*(?![\w.+/=-])|(?:null|true|false|None)\b|\[\]|\{(?:\}|\"\$)|[\"']{2}(?![\"']))")

# A sentence goes on behind the name. What reads like one in a .netrc file does not.
_SENTENCE = re.compile(r"[,.;]? (?!(?:or|else|is|was|to|be|string|str|String)\b)[A-Za-z]{2,40}(?=[ .,;)]|$)")


class Name(NamedTuple):
    text: str
    start: int
    end: int


def names(text: str, lower: bytes) -> Iterator[Name]:
    """Each name of a secret that may be given a value. `lower` is the text in lower case, a byte for each character."""
    for stem in _STEMS:
        at = lower.find(stem)
        while at >= 0:
            word = _STEM.match(lower, at)
            end = word.end() if word else at + len(stem)
            after = text[end:end + 1]
            if word and (not after.isalpha() or after in "sS" or after.isupper() and text[end - 1].islower()):
                stop = _REST.match(text, end).end()
                if not _STEM.search(lower, end, stop):  # it is found again there
                    start = _start(text, at)
                    if _may_have_value(text, lower, start, stop):
                        yield Name(text[start:stop], start, stop)
            at = lower.find(stem, end)


def _may_have_value(text: str, lower: bytes, start: int, end: int) -> bool:
    kind = kind_of(text[start:end])
    if not kind or kind == LOGIN and "(" not in text[end:end + 6]:
        return False
    if _NO_VALUE.match(text, end) or text.endswith("[redacted:", 0, start):
        return False
    return not _SENTENCE.match(text, end) or b"login" in lower[max(0, start - 100):start]


def _start(text: str, at: int) -> int:
    start = at
    while start and at - start < 60 and (text[start - 1].isalnum() or text[start - 1] in "_-"):
        start -= 1
    if start and start < at:
        if text[start - 1] == "\\" and text[start] in "nrt":
            start += 1  # the letter belongs to an escaped line break
        elif text[start - 1] in "[;" and (colour := _COLOUR_END.match(text, start, at)):
            start = colour.end()
    return start


# --- Values ---

QUOTED = re.compile(
    r"[bfruLR@$]{0,2}(?:([\"'`])((?:\\.|(?!\1)[^\\\n\r])*)\1"
    r"|(\\{1,16}[\"'`])([^\n\r]*?)\3)")
_BARE = re.compile(r"(?:\*(?!\*)|[^\s\"'`,;&|()\[\]{}<>\\\0\x1b*])++(?![(\[{])")
_TO_LINE_END = re.compile(rf"([^\s\"'`\\\0\x1b]*[^\s\"'`\\\0\x1b,;)\]}}])(?={_QUOTE}|{_GAP}{{0,20}}(?:$|{_BREAK}))")
_COOKIES = re.compile(r"(?:(?!(?i:cookie:))[^\n\r\"'`\\])+")
_LONGEST = 4000

# Behind the name: perhaps a type or an index, then an operator.
_OPERATOR = re.compile(
    rf"{_CLOSE}{_GAP}{{0,40}}(?:"
    r"[?!]?:[ \t]{0,4}[A-Za-z_&*](?:[^\s=;(){}\[\],\"`]|\[[^\]\n]{0,60}\]"
    r"|[ \t](?=[ \t|&=])|(?<=[|&])[ \t]|(?<=static)[ \t]|(?<=const)[ \t]){0,60}?(?==\s{0,20}[bfr]?\\{0,16}[\"'`])"
    r"|(?:\*?string|String|str|\[\]byte)[ \t]{0,4}(?=:?=)|\[\w{0,12}\][ \t]{0,4}(?==)|[?!](?=:))?"
    rf"(?P<sign>[?|+:]{{0,2}}=(?![=~>])|={{2,3}}|=>|->|:(?![:=]))(?:\*\*)?{_GAP}{{0,40}}(?:\*\*)?")
_BLOCK = re.compile(rf"[|>][+-]?\d?{_GAP}{{0,20}}{_BREAK}{_SPACE}{{0,40}}([^\n\r\\\"]+)")  # YAML
_ITEM = re.compile(rf"{_BREAK}[ \t]{{0,40}}-[ \t]{{1,4}}(?:{_QUOTE})?([^\s\"'`\\]+)(?<!:)(?:{_QUOTE})?")  # YAML
_TO_VALUE = re.compile(
    rf"{_SPACE}{{0,60}}("
    r"(?:new )?(?:\w{1,30}\.){0,3}(?:Secret\w{0,12}|SecureString|String|Password|str|bytes|bytearray|from)\("
    rf"|ConvertTo-SecureString[ \t]+(?:-String[ \t]+)?)?{_TO_QUOTE}")
_FALLBACK = re.compile(
    rf"(?:[^\n;,{{}}()]|\([^()\n]{{0,200}}\)){{0,160}}?(?:\|\||\?\?|\bor\b|\belse\b){_SPACE}{{0,40}}{_TO_QUOTE}")

# Behind the name where there is no operator.
_DEFAULT = re.compile(r":[-=]([^\s}\"'`]{1,400})\}")  # ${DB_PASSWORD:-...}
_CALL = re.compile(rf"\({_SPACE}{{0,40}}{_TO_QUOTE}")
_PAIR = re.compile(
    rf"\({_SPACE}{{0,40}}(?:[\w.]{{1,60}}|{_QUOTE}[^\n\"'`\\]{{1,100}}{_QUOTE})"
    rf"{_SPACE}{{0,20}},{_SPACE}{{0,40}}{_TO_QUOTE}")
_PAIR_END = re.compile(rf",?{_SPACE}{{0,40}}\)")
_NEXT = re.compile(
    rf"(?P<quote>{_QUOTE})?{_CLOSE}{_SPACE}{{0,20}}"
    rf"(?:(?P<comma>,)|\|\||\?\?|(?P<word>or|else)\b){_SPACE}{{0,40}}{_TO_QUOTE}")
_DECLARED = re.compile(rf"{_QUOTE}\s{{0,4}}(?=\{{)")  # variable "db_password" { default = "..." }
_ELEMENT = re.compile(r"(?:\s[^<>\n]{0,200})?>\s{0,40}(?:<!\[CDATA\[)?([^<>\n]{1,4000}?)\s{0,40}(?:\]\]>)?</")
_VALUE_FIELD = (r"(?:(?<![a-z])|(?<=\\n))(?:parameter|env|header|default)?_?(?:value|default)"
                rf"(?:{_QUOTE})?{_SPACE}{{0,20}}[:=]{_SPACE}{{0,20}}")
_APART = re.compile(
    rf"(?i)(?:(?!name\b|key\b)[^{{}}<>]){{0,200}}?{_VALUE_FIELD}"
    rf"|{_QUOTE}(?:\s[^<>]{{0,200}})?>\s{{0,40}}(?=[^\s<][^<\n]{{0,400}}</)"
    rf"|{_SPACE}{{0,20}}</[\w:]{{1,40}}>{_SPACE}{{0,40}}<[\w:]{{1,40}}>{_SPACE}{{0,20}}")
_OPTION = re.compile(
    rf"{_GAP}{{1,4}}(?:--?[\w-]{{1,40}}{_GAP}{{1,4}}[^\s-]\S{{0,200}}{_GAP}{{1,4}}){{0,3}}"
    rf"--(?:value|body)(?:=|{_GAP}{{1,4}})")
_SPACES = re.compile(
    rf"{_CLOSE}(?:(?P<table>{_GAP}{{1,40}}(?:[|\u2502\u2503]|\\{{1,16}}u250[23]){_GAP}{{0,40}}"
    rf"|(?:{_COLOUR}){{0,3}}[ ]{{2,60}}|{_GAP}{{0,20}}(?:\t|\\{{1,16}}t){_GAP}{{0,20}})"
    rf"|{_GAP}{{1,40}}(?:(?:is|was|to|be):?{_GAP}{{1,4}})?)(?:\*\*)?")

# Before the name.
_LINE_START = re.compile(
    rf"(?:{_BREAK}|{_QUOTE})(?:{_COLOUR}|{_GAP}{{0,40}}(?:- )?(?:(?:export|set|ENV|ARG) )?[\w.\-/:]{{0,60}})$")
_FIELD = re.compile(
    rf"(?i)(?:name|key|id|var|variable|field|param|parameter|header|property|label)(?:{_QUOTE})?"
    rf"(?:\s{{0,20}}[:=]\s{{0,20}}(?:{_QUOTE})?|>\s{{0,40}})$|<t[dh]>\s{{0,40}}$|<$")
_SETTER = re.compile(
    rf"(?i)(?:env|header|set|get|put|add|property|var|option|setting|config)\w{{0,20}}\({_SPACE}{{0,40}}(?:{_QUOTE})?$")
_COMMAND = re.compile(r"(?:(?<!\w)|(?<=\\n))(?:ENV|ARG|setenv|setx|set|put|config)[ \t]+(?:[\w./:\-]*[./:])?$")
_SQL = re.compile(r"(?i)\b(?:role|user|with|encrypted|set|login|for)\s(?:[^\n;]{0,80}\s)?$")
_NETRC = re.compile(
    rf"(?:machine{_SPACE}{{1,20}}\S{{1,80}}|default){_SPACE}{{1,20}}"
    rf"(?:login|user){_SPACE}{{1,20}}\S{{1,80}}{_SPACE}{{1,20}}$")
_ACCOUNT = re.compile(
    r"(?i)(?<![\w-])(?:login|user|username|user id|uid|account|machine|default|host|dbname)"
    rf"(?:{_GAP}{{1,20}}|=)[^\s=]{{1,80}}{_SPACE}{{1,20}}$")
_VALUE_BEFORE = re.compile(rf"(?i){_VALUE_FIELD}{_TO_QUOTE}")
_KEY_END = re.compile(r"\s{0,20}:(?![:=])")


class _Value(NamedTuple):
    start: int
    end: int
    least: int = ANY  # how much it must look like a secret, see judge.is_secret
    name: str = ""  # what it is, when the name tells only about a pair


def spans(text: str, lower: bytes) -> Iterator[tuple[int, int, str]]:
    """(start, end, rule) of every secret under a name."""
    for name in names(text, lower):
        for value in _values(text, name):
            yield from _secrets(value.name or name.text, text, value)


def spans_of(name: str, value: str) -> list[tuple[int, int, str]]:
    """The secrets in a text that is stored under a key."""
    return list(_secrets(name, value, _Value(0, len(value)))) if kind_of(name) else []


def _secrets(name: str, text: str, value: _Value) -> Iterator[tuple[int, int, str]]:
    kind = kind_of(name)
    if kind == AUTHORIZATION:
        yield from ((*span, "authorization") for span in _authorization(text, value))
    elif kind == COOKIE:
        yield from ((*span, "cookie") for span in _cookies(text, value))
    elif is_secret(name, text[value.start:value.end], value.least):
        yield value.start, value.end, "named-secret"


def _values(text: str, name: Name) -> Iterator[_Value]:
    """Each text that may be the value of a name."""
    before = "\n" * (name.start < 120) + text[max(0, name.start - 120):name.start]
    is_field = _FIELD.search(before[-40:])
    operator = _OPERATOR.match(text, name.end)
    if pair := _login(text, name, operator.end() if operator else name.end):
        yield pair
    elif default := _DEFAULT.match(text, name.end):
        yield _Value(*default.span(1))
    elif operator:
        yield from _assigned(text, name, before, operator)
    elif is_field and (between := _APART.match(text, name.end)) or (between := _OPTION.match(text, name.end)):
        yield from _one(text, between.end(), ANY if name.text.isupper() else MIXED)
    elif between := _DECLARED.match(text, name.end):
        yield from _listed(text, between.end(), name)
    elif between := _NEXT.match(text, name.end):
        code = not between["word"] or before[-1] == "." or not name.text.islower()
        if not between["comma"]:
            yield from _quoted(text, between.end(), ANY if code else MIXED)
        elif between["quote"] and between["quote"][-1] != "`":
            least = ANY if name.text.startswith("-") or _SETTER.search(before) else MIXED
            yield from _quoted(text, between.end(), least, is_item=True)
    elif between := _CALL.match(text, name.end):
        yield from _quoted(text, between.end(), MIXED)
    elif before[-1] in "</:" and (between := _ELEMENT.match(text, name.end)):
        yield _Value(*between.span(1))
    elif before[-1] not in "${" and (between := _SPACES.match(text, name.end)):
        yield from _after_space(text, name, before, between)
    if is_field and not operator:
        yield from _before(text, name)


def _assigned(text: str, name: Name, before: str, operator: re.Match) -> Iterator[_Value]:
    at = operator.end()
    follows = text[at:at + 1]
    if block := _BLOCK.match(text, at) if follows in "|>" else None:
        yield _Value(*block.span(1))
    elif follows in ("[", "(", "{"):
        yield from _listed(text, at, name)
    elif between := _TO_VALUE.match(text, at):
        yield from _quoted(text, between.end(), MIXED if between[1] else ANY, is_item="\n" in between[0])
    elif item := _ITEM.match(text, at):
        while item:
            yield _Value(*item.span(1), MIXED)
            item = _ITEM.match(text, item.end())
    elif kind_of(name.text) == AUTHORIZATION:
        yield _Value(at, min(at + _LONGEST, len(text)))
    elif kind_of(name.text) == COOKIE:
        if value := _COOKIES.match(text, at, at + _LONGEST):
            yield _Value(*value.span())
    else:
        yield from _bare(text, name, before, operator)
        if fallback := _FALLBACK.match(text, at):
            yield from _quoted(text, fallback.end())


def _bare(text: str, name: Name, before: str, operator: re.Match) -> Iterator[_Value]:
    """A value without quotes, which may as well be code."""
    at = operator.end()
    value = _BARE.match(text, at, at + _LONGEST)
    if not value:
        return
    line = _TO_LINE_END.match(text, at, at + _LONGEST) if _LINE_START.search(before) else None
    tight = operator[0] == "="
    if line and operator[0][0] in "=: \t":
        yield _Value(*line.span(1))
    elif tight and (name.text.isupper() or name.text.startswith("-") or before[-1] in "?&=" or _ACCOUNT.search(before)):
        yield _Value(*value.span())
    else:
        code = value[0].isidentifier() and (tight or kind_of(name.text) != PASSWORD)
        yield _Value(at, at + len(value[0].rstrip(".:!?")), RANDOM if code else MIXED)


def _after_space(text: str, name: Name, before: str, between: re.Match) -> Iterator[_Value]:
    at = between.end()
    option = name.text.startswith("-")
    if quoted := QUOTED.match(text, at, at + _LONGEST):
        sure = option or name.text[:10].lower() == "identified" or "'" in quoted[0] and _SQL.search(before)
        yield from _quoted(text, at, ANY if sure else MIXED)
        return
    value = _BARE.match(text, at, at + _LONGEST)
    if not value or value[0][0] == "-" or kind_of(name.text) == MAYBE and not between["table"]:
        return
    if _NETRC.search(before):
        least = ANY
    elif option or _COMMAND.search(before) or _ACCOUNT.search(before) or between["table"]:
        least = MIXED
    else:
        is_told = kind_of(name.text) == PASSWORD and name.text.islower() and not set("/:") & set(value[0])
        least = MIXED if is_told else RANDOM
    yield _Value(at, at + len(value[0].rstrip(".:!?")), least)


def _one(text: str, at: int, least: int) -> Iterator[_Value]:
    if QUOTED.match(text, at, at + _LONGEST):
        yield from _quoted(text, at, least)
    elif value := _BARE.match(text, at, at + _LONGEST):
        yield _Value(*value.span(), least)


def _quoted(text: str, at: int, least: int = ANY, is_item: bool = False) -> Iterator[_Value]:
    """The text in quotes that begins at `at`. An item before a colon is itself a name."""
    value = QUOTED.match(text, at, at + _LONGEST)
    if value and not (is_item and _KEY_END.match(text, value.end())):
        yield _inside(value, MIXED if (value[1] or value[3])[-1] == "`" else least)


def _inside(quoted: re.Match, least: int, name: str = "") -> _Value:
    return _Value(*quoted.span(2 if quoted[1] else 4), least, name)


def _listed(text: str, at: int, name: Name) -> Iterator[_Value]:
    """The texts in quotes inside the bracket at `at`."""
    end = text.find({"[": "]", "(": ")", "{": "}"}[text[at]], at, at + _LONGEST)
    if end < 0:
        return
    items = [item for item in QUOTED.finditer(text, at + 1, end) if not _KEY_END.match(text, item.end())]
    for item in items:
        if text[at] == "(" and len(items) == 1:
            yield _inside(item, ANY)
        else:
            is_field = text[at] == "{" and not _VALUE_BEFORE.search(text[max(0, item.start() - 40):item.start() + 20])
            yield _inside(item, RANDOM if is_field else MIXED)


def _login(text: str, name: Name, at: int) -> _Value | None:
    """The password in auth=("dana", "...") and login("dana", "...")."""
    pair = _PAIR.match(text, at) if name.text.lower().endswith(("auth", "credentials", "login")) else None
    password = QUOTED.match(text, pair.end(), pair.end() + 200) if pair else None
    if not password or not _PAIR_END.match(text, password.end()):
        return None
    return _inside(password, MIXED if name.text == "auth" and at == name.end else ANY, "password")


def _before(text: str, name: Name) -> Iterator[_Value]:
    """A value that stands before the name in the same object: {"value": "...", "name": "API_KEY"}."""
    start = max(0, name.start - 400)
    start = max(start, text.rfind("{", start, name.start), text.rfind("<", start, name.start))
    for field in _VALUE_BEFORE.finditer(text, start, name.start):
        yield from _quoted(text, field.end(), ANY if name.text.isupper() else MIXED)


# --- Headers ---

_CREDENTIAL = re.compile(
    r"(?i)\s*(?:(?P<known>bearer|basic|token|apikey|api-key|bot|key|ssws)\s+|(?P<other>[a-z][\w-]*)\s+)?"
    r"(?P<value>(?=\S{6})[A-Za-z0-9._~+/=\-]++(?::[A-Za-z0-9._~+/=\-]++)?+)(?![(\[{])")
_PARAMETER = re.compile(r"(?i)\b(?:response|signature|oauth_token|mac)=\\{0,16}\"?([^\s\",\\]{12,})")
_COOKIE_PAIR = re.compile(r"([^\s=;,{\"'\\]+)=([^\s;,\"'\\]+)")
_SESSION = re.compile(r"(?i)sess|sid|auth|token|jwt|remember|csrf|login")


def _authorization(text: str, value: _Value) -> Iterator[tuple[int, int]]:
    found = _CREDENTIAL.match(text, value.start, value.end)
    if not found:
        return
    known = (found["known"] or "").lower()
    if is_credential(found["value"], MIXED if known else RANDOM) or known == "basic" and is_login(found["value"]):
        yield found.span("value")
    if found["other"]:
        for parameter in _PARAMETER.finditer(text, value.start, value.start + 1000):
            yield parameter.span(1)


def is_login(value: str) -> bool:
    """Whether this is user:password in base64."""
    try:
        login = base64.b64decode(value, validate=True).decode()
    except ValueError:
        return False
    return ":" in login and login.isprintable()


def _cookies(text: str, value: _Value) -> Iterator[tuple[int, int]]:
    pairs = list(_COOKIE_PAIR.finditer(text, value.start, value.end))
    if not pairs and is_credential(text[value.start:value.end].strip(" ;,")):
        yield value.start, value.end
    for pair in pairs:
        if is_credential(pair[2], MIXED if _SESSION.search(pair[1]) else RANDOM):
            yield pair.span(2)
