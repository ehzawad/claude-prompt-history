r"""Find secrets that stand under a name.

First the name is found, then the text after it (or before it) is read in the ways in which a value may follow: an
operator (password = "...", token: str = "...", "password": "..."), an element (<password>...</password>), a field of
its own ("name": "API_KEY", "value": "..."), the next argument or alternative (setenv("API_KEY", "..."), key or "..."),
a space (--password ..., PASSWORD '...'), or a column (columns.py). Each place says how much a text must look like a
secret there; judge.py says how much it does.
"""
from __future__ import annotations

import re
from collections.abc import Iterator
from typing import NamedTuple

from . import columns, headers
from .judge import ANY, AUTHORIZATION, COOKIE, LOGIN, MAYBE, MIXED, ODD, PASSWORD, RANDOM
from .judge import is_plural, is_secret, kind_of
from .syntax import BREAK, CLOSE, COLOUR, GAP, QUOTE, QUOTED, SPACE, TO_QUOTE

# --- Names ---

_STEMS = (b"pass", b"pw", b"secret", b"token", b"credential", b"key", b"auth", b"cookie", b"login", b"log in",
          b"sign in", b"identified")
_STEM = re.compile(
    rb"passphrase|passcode|passwor[dt]|passwd|pass|pwd?|secret|token|credential|key|auth(?:orization)?|cookie|login"
    rb"|log in|sign in"
    rb"|identified(?:\s{1,9}with\s{1,9}\w{1,60})?\s{1,9}by(?!\w)")
_REST = re.compile(r"[A-Za-z0-9_\-]{0,40}(?<!-)")
_COLOUR_END = re.compile(r"\d{0,3}m")
_TWO_WORDS = re.compile(
    r"(?i)(?:(?<!\w)|(?<=\\n))"
    r"(?:access|account|api|auth|bearer|client|encryption|master|private|secret|service|signing) $")
# "password for dana: ...", and in SQL SET PASSWORD FOR 'dana'@'%' = '...'
_WHOSE = re.compile(
    rf" (?:for|of|on|in|to|at)(?: (?:{QUOTE})?[\w.@-]{{0,60}}\w(?:{QUOTE})?){{1,4}}?(?=:| is )"
    rf"| (?:FOR|for) (?:{QUOTE}[^\n\"'`]{{0,60}}{QUOTE}|[@\w.%-]{{1,60}}){{1,3}}(?=\s?=)")
_NO_VALUE = re.compile(
    rf"{CLOSE}\s?[:=]\s?(?:"
    r"-?\d[\d._]*(?![\w.+/=-])|(?:null|true|false|None)\b|\[\](?!\w)|\{(?:\}|\"\$)|[\"']{2}(?![\"']))")
# How a test ends: "--- PASS: TestBeds/north_2 (0.00s)". A password under this name stands behind "=" or in quotes.
_PASSED = re.compile(r"PASS(?!\\{0,16}[\"'`]|\s{0,20}=)")
# A sentence goes on behind the name. What reads like one in a .netrc file does not.
_SENTENCE = re.compile(r"[,.;]? (?!(?:or|else|is|was|to|be|string|str|String)\b)[A-Za-z]{2,40}(?=[ .;)]|,(?!\w)|$)")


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
                        whose = _WHOSE.match(text, stop)
                        yield Name(text[start:stop], start, whose.end() if whose else stop)
            at = lower.find(stem, end)


def _may_have_value(text: str, lower: bytes, start: int, end: int) -> bool:
    kind = kind_of(text[start:end])
    if not kind or kind == LOGIN and "(" not in text[end:end + 6] and not _SLASHED.match(text, end):
        return False
    if _NO_VALUE.match(text, end) or end - start == 4 and _PASSED.match(text, start) or text.endswith("[redacted:", 0, start):
        return False
    return (not _SENTENCE.match(text, end) or b"login" in lower[max(0, start - 100):start] or bool(
        _WHOSE.match(text, end) or _SLASHED.match(text, end) or columns.is_inserted(text, end)))


def _start(text: str, at: int) -> int:
    start = at
    while start and at - start < 60 and (text[start - 1].isalnum() or text[start - 1] in "_-"):
        start -= 1
    if start and start < at:
        if text[start - 1] == "\\" and text[start] in "nrt":
            return start + 1  # the letter belongs to an escaped line break
        if text[start - 1] in "[;" and (colour := _COLOUR_END.match(text, start, at)):
            return colour.end()
    elif start == at and (word := _TWO_WORDS.search(text, max(0, at - 12), at)):
        return word.start()
    return start


# --- Values ---

_THRICE = re.compile(r"(\\{0,16}[\"'])\1(?=\1)")  # as Python quotes a text of many lines
_BARE = re.compile(r"(?:\*(?!\*)|[^\s\"'`,;&|()\[\]{}<>\\\0\x1b*])++(?![(\[{])")
_TO_LINE_END = re.compile(
    rf"([^\s\"'`\\\0\x1b]*[^\s\"'`\\\0\x1b,;)\]}}])(?={QUOTE}(?!\w)|{GAP}{{0,20}}(?:$|{BREAK}))")
_COOKIES = re.compile(r"(?:(?!(?i:cookie:))[^\n\r\"'`\\])+")
_LONGEST = 4000

# The field that holds the value of a name in another field.
_VALUE_FIELD = (
    rf"(?:(?<![A-Za-z_])|(?<=\\n))(?!return)(?:\w{{0,20}}_?[Vv]alue|\w{{0,20}}_?VALUE|[Dd]efault)(?:{QUOTE})?"
    rf"{SPACE}{{0,20}}[:=]{SPACE}{{0,20}}")

# Behind the name: perhaps a type or an index, then an operator.
_OPERATOR = re.compile(
    rf"{CLOSE}{GAP}{{0,40}}(?:"
    r"[?!]?:[ \t]{0,4}[A-Za-z_&*](?:[^\s=;(){}\[\],\"`]|\[[^\]\n]{0,60}\]"
    r"|[ \t](?=[ \t|&=])|(?<=[|&])[ \t]|(?<=static)[ \t]|(?<=const)[ \t]){0,60}?"
    r"(?==\s{0,20}(?:[\w.]{1,40}\((?:default=)?)?[bfr]?\\{0,16}[\"'`])"
    r"|(?:\*?string|String|str|\[\]byte)[ \t]{0,4}(?=:?=)|\[\w{0,12}\][ \t]{0,4}(?==)|[?!](?=:))?"
    r"(?P<sign>[?|+:]{0,2}=(?![=~>])|={2,3}|=>|->|<-|:(?![:=])|\uff1a|\u2192)"
    rf"(?:\*\*)?{GAP}{{0,40}}(?:\*\*)?")
_BLOCK = re.compile(rf"[|>][+-]?\d?{GAP}{{0,20}}{BREAK}{SPACE}{{0,40}}([^\n\r\\\"]+)")  # YAML
_NESTED = re.compile(rf"{BREAK}[ \t]{{1,20}}{_VALUE_FIELD}")  # YAML
_ITEM = re.compile(rf"{BREAK}[ \t]{{0,40}}-[ \t]{{1,4}}(?:{QUOTE})?([^\s\"'`\\]+)(?<!:)(?:{QUOTE})?")  # YAML
_DEFAULT_IS = r"(?:default|fallback)(?:_?[Vv]alue)?\s{0,4}[=:]\s{0,4}"
_OTHER_ARGUMENTS = r"(?:\"[^\"\n]*\"|'[^'\n]*'|[^()\"']){0,100}?"
# What may stand before a text in quotes that is the value all the same: SecretStr("..."), []byte("..."), a default.
_TO_VALUE = re.compile(
    rf"{SPACE}{{0,60}}(?:(?P<made>(?:(?:new|await)\s)?[&*]?(?:(?:\[\]|[\w:.]{{0,60}}?(?<![\w]))"
    r"(?i:bytes?|bytearray|char|str|string\w*|secret\w*|securestring|password|from\w*|\w+encode|\w+decode|getbytes|quote"
    rf"|some|ok|just|ptr|field|new\w*|literal|text)\({SPACE}{{0,40}}){{1,3}}"
    r"|ConvertTo-SecureString[ \t]+(?:-String[ \t]+)?)"
    rf"|[\w.:]{{1,60}}\({SPACE}{{0,40}}(?:{_OTHER_ARGUMENTS},\s{{0,20}})?{_DEFAULT_IS})?{TO_QUOTE}")
# print("token:", "...")
_LOGGED = re.compile(rf"(?:%[sr]|\{{\}})?{QUOTE}{SPACE}{{0,20}},{SPACE}{{0,20}}{TO_QUOTE}")
_FALLBACK = re.compile(
    rf"(?:[^\n;,{{}}()]|\([^()\n]{{0,200}}\)){{0,160}}?(?:\|\||\?\?|\bor\b|\belse\b){SPACE}{{0,40}}{TO_QUOTE}")

# Behind the name where there is no operator.
# ${DB_PASSWORD:-...}, PASSWORD="${1:-...}", and in Spring ${db.password:...}
_DEFAULT = re.compile(r"(?:\s?[:=]\s?[\"'\\]{0,16}\$\{\w{1,40})?:[-=]([^\s}\"'`]{1,400})\}")
_SPRING = re.compile(r":([^\s}\"'`:?+-][^\s}\"'`]{0,400})\}")
_CALL = re.compile(rf"[({{]{SPACE}{{0,40}}{TO_QUOTE}")
_PAIR = re.compile(
    rf"(?:\.\w{{1,20}})?\({SPACE}{{0,40}}(?:[\w.]{{1,60}}|[bu]?{QUOTE}[^\n\"'`\\]{{1,100}}{QUOTE})"
    rf"{SPACE}{{0,20}},{SPACE}{{0,40}}{TO_QUOTE}")
_PAIR_END = re.compile(rf",?{SPACE}{{0,40}}\)")
_NEXT = re.compile(
    rf"(?P<quote>{QUOTE})?{CLOSE}{SPACE}{{0,20}}"
    rf"(?:(?P<comma>,)|\|\||\?\?|(?P<word>or|else)\b)"
    rf"{SPACE}{{0,40}}{TO_QUOTE}")
_DEFAULT_ARGUMENT = re.compile(rf"{CLOSE}{SPACE}{{0,20}},{_OTHER_ARGUMENTS}\b{_DEFAULT_IS}{TO_QUOTE}")
_DECLARED = re.compile(rf"{QUOTE}\s{{0,4}}(?=\{{)")  # variable "db_password" { default = "..." }
_FILLED = re.compile(  # page.fill("#password", "...") is a pair, get("#password").type("...") is this
    rf"{CLOSE}{SPACE}{{0,20}}\){{1,3}}\.(?:fill|type|set\w{{0,10}}|send_?keys|val|press\w{{0,20}}|unwrap_or|or_?else)\({TO_QUOTE}"
    rf"|{CLOSE}\)\s?\{{\s?{TO_QUOTE}|(?:{QUOTE})?\]{QUOTE}\s?,\s?{TO_QUOTE}", re.I)
_CDATA = r"(?:<!\[CDATA\[)?"
_ELEMENT = re.compile(
    rf"(?:\s[^<>\n]{{0,200}})?>{SPACE}{{0,40}}{_CDATA}([^<>\n]{{1,4000}}?){SPACE}{{0,40}}(?:\]\]>)?</")
# <setting name="ApiKey"><value>...</value></setting>, <key>ApiKey</key><string>...</string>
_NEXT_ELEMENT = re.compile(
    rf"(?:{QUOTE}(?:\s[^<>]{{0,200}})?>|{SPACE}{{0,20}}</[\w:.]{{1,40}}>(?={SPACE}{{0,40}}<))"
    rf"{SPACE}{{0,40}}(?:<[\w:.]{{1,40}}(?:\s[^<>]{{0,200}})?>{SPACE}{{0,40}}){{0,2}}"
    rf"{_CDATA}([^<>\n]{{1,4000}}?){SPACE}{{0,40}}(?:\]\]>)?</")
_HTML = re.compile(r"<(?:a|b|code|d[dt]|div|h\d|label|li|p|span|strong|t[dh])\b")  # these hold words of a page
# In the object that holds the name: the field of the value, an object inside, and what ends it.
_IN_OBJECT = re.compile(rf"(?P<value>{_VALUE_FIELD})|(?P<open>\{{)|(?P<close>\}})|[<>]|{BREAK}[ \t]*(?:-[ \t]|\[)")
_OPTION = re.compile(
    rf"(?:{QUOTE})?{GAP}{{1,4}}(?:--?[\w-]{{1,40}}{GAP}{{1,4}}[^\s-]\S{{0,200}}{GAP}{{1,4}}){{0,3}}"
    rf"--(?:value|body)(?:=|{GAP}{{1,4}})")
_SPACES = re.compile(
    rf"{CLOSE}(?:(?P<table>{GAP}{{1,40}}(?:[|\u2502\u2503]|\\{{1,16}}u250[23]){GAP}{{0,40}}"
    rf"|(?:{COLOUR}){{0,3}}[ ]{{2,60}}|{GAP}{{0,20}}(?:\t|\\{{1,16}}t){GAP}{{0,20}})"
    rf"|{GAP}{{1,40}}(?P<told>(?:is|was|to|be):?{GAP}{{1,4}})?)(?:\*\*)?")
_SIGNS_IN = re.compile(
    r"(?i)(?:(?:add|basic|client|db|digest|ftp|git|http|network|new|proxy|registry|server|set|smtp|use|user)[_-]?)*"
    r"(?:auth|credentials?|login|log in|sign in)")
_SLASHED = re.compile(  # credentials: dana / ...
    r"(?::| are| is| with| as)? {1,2}[\w.@-]{1,60} ?/ ?([^\s\"'`,;/\\()]{6,100})(?=[\s\"'`,;)\\]|$)")

# Before the name.
_LINE_START = re.compile(
    rf"(?:{BREAK}|{QUOTE})(?:{COLOUR}|{GAP}{{0,40}}(?:- )?(?:(?:export|set|ENV|ARG) )?[\w.\-/:$]{{0,60}})$")
_WHOLE = re.compile(r"(?:\s?[:=]\s?|\s)\\{0,16}([\"'])(?=[\s)\]},;:.+*%]|$)(?!\s?,\s?\\{0,16}[\"'])")
_FIELD = re.compile(
    rf"(?i)(?:name|key|id|var|variable|field|param|parameter|header|property|label)(?:{QUOTE})?"
    rf"(?:\s{{0,20}}[:=]\s{{0,20}}(?:{QUOTE}/?(?:[\w-]{{1,40}}[./]){{0,6}})?|>\s{{0,40}})$|<t[dh]>\s{{0,40}}$|<$")
_HEADER = re.compile(r"[A-Z][A-Za-z]*(?:-[A-Z][A-Za-z]*)+")  # X-API-Key: ...
_SETTER = re.compile(
    rf"(?i)(?:env|fill|type|header|set|get|put|add|property|var|option|setting|config|fetch|default)\w{{0,20}}"
    rf"\({SPACE}{{0,40}}(?:{QUOTE}[#.]?(?:[\w-]{{1,40}}[./]){{0,6}})?$")
_ARGUMENT_START = re.compile(rf"[({{]{SPACE}{{0,40}}{QUOTE}$")
_LIST_START = re.compile(rf"\[\s{{0,4}}{QUOTE}$")
_LIST_END = re.compile(rf"{QUOTE}\s{{0,4}}\]")
_COMMAND = re.compile(
    r"(?:(?<!\w)|(?<=\\n))(?:ENV|ARG|setenv|setx|set|put|config)[ \t]+(?:-\w+[ \t]+)?(?:[\w./:\-]*[./:])?$")
_SQL = re.compile(
    r"(?i)\b(?:create|alter|grant|set|connect)\s(?:[^\n;]{0,60}\s)?(?:role|user|login|database|link|to|mapping)\s"
    r"[^\n;]{0,80}$|\balter\s[^\n;]{0,80}\sset\s$")
_NETRC = re.compile(
    rf"(?:machine{SPACE}{{1,20}}\S{{1,80}}|(?:^|{BREAK})[ \t]*default){SPACE}{{1,20}}"
    rf"(?:login|user){SPACE}{{1,20}}\S{{1,80}}{SPACE}{{1,20}}$")
_ACCOUNT = re.compile(
    r"(?i)(?<![\w-])(?:login|user|username|user id|uid|account|machine|default|host|server|data source|dbname|database)"
    rf"(?:{GAP}{{1,20}}|=)[^\s=;]{{1,80}}(?:;\s?|{SPACE}{{1,20}})$")
_VALUE_BEFORE = re.compile(rf"{_VALUE_FIELD}{TO_QUOTE}")
_ANY_VALUE = re.compile(r"[Vv]alue|VALUE|[Dd]efault")
_VALUE_KEY = re.compile(rf"(?:{QUOTE})?{_VALUE_FIELD}")
_SEPARATOR = re.compile(rf"{SPACE}{{0,40}}(,)?{SPACE}{{0,40}}")
_IN_FIELDS = re.compile(rf"[{{}}]|(?:{QUOTE})?[\w.$-]{{0,60}}(?:{QUOTE})?{SPACE}{{0,20}}[:=]{SPACE}{{0,20}}{TO_QUOTE}")
_KEY_END = re.compile(r"\s{0,20}:(?![:=])")

# Whether a line stands among those of an object, a call or a class in code, or below the [head] of a settings file.
_CODE_ABOVE = re.compile(rf"[{{(\[,;]{GAP}{{0,20}}(?:{BREAK}){{1,2}}[^\n\\]{{0,200}}$|[{{(][^\n)}}]{{0,200}}$")
_CODE_BELOW = re.compile(rf"{GAP}{{0,20}}(?:{BREAK}{GAP}{{0,40}}){{1,2}}[)}}\]]")
_SECTION = re.compile(rf"(?:^|{BREAK})[ \t]*\[[\w .:@/-]{{1,60}}\][ \t]*{BREAK}")
_TYPE_NAME = re.compile(
    r"(?:\w+\.)*[A-Z]\w*(?:Str|String|Text|Bytes|Hash|Type|Field|Input|Schema|Model|Options|Buffer|Array|Param|Ref"
    r"|Reference|Data|Dto|DTO|Column)[!?]?|(?:Text|Hash|Bytes|Buffer|Any|Option|Char|Data|Type|Self)[!?]?")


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
    if not kind_of(name):
        return []
    start = len(value) - len(value.lstrip())
    return list(_secrets(name, value, _Value(start, max(start, len(value.rstrip())))))


def _secrets(name: str, text: str, value: _Value) -> Iterator[tuple[int, int, str]]:
    kind = kind_of(name)
    if kind == AUTHORIZATION:
        yield from ((*span, "authorization") for span in headers.authorization(text, *value[:3]))
    elif kind == COOKIE:
        yield from ((*span, "cookie") for span in headers.cookies(text, value.start, value.end))
    elif is_secret(name, text[value.start:value.end], value.least):
        yield value.start, value.end, "named-secret"


def _values(text: str, name: Name) -> Iterator[_Value]:
    """Each text that may be the value of a name."""
    before = "\n" * (name.start < 120) + text[max(0, name.start - 120):name.start]
    if before[-1] in "\"'" and (whole := _WHOLE.match(text, name.end)) and whole[1] == before[-1]:
        return  # the quote ends the text that begins with the name: "token: "
    is_field = _FIELD.search(before[-80:])
    operator = _OPERATOR.match(text, name.end)
    if pair := _login(text, name, operator.end() if operator else name.end):
        yield pair
    elif default := _DEFAULT.match(text, name.end) or "${" in before[-60:] and _SPRING.match(text, name.end):
        yield _Value(*default.span(1))
    elif operator:
        yield from _assigned(text, name, before, operator)
    elif is_field and (element := _NEXT_ELEMENT.match(text, name.end)):
        yield _Value(*element.span(1), ODD if _HTML.search(element[0]) else ANY)
    elif between := _OPTION.match(text, name.end):
        yield from _one(text, between.end())
    elif between := _FILLED.match(text, name.end):
        yield from _quoted(text, between.end(), MIXED)
    elif between := _DECLARED.match(text, name.end):
        yield from _fields(text, between.end() + 1, name)
    elif "default" in text[name.end:name.end + 300] and (between := _DEFAULT_ARGUMENT.match(text, name.end)):
        yield from _quoted(text, between.end())
    elif not is_field and (between := _NEXT.match(text, name.end)):
        yield from _beside(text, name, before, between)
    elif between := _CALL.match(text, name.end):
        yield from _quoted(text, between.end(), MIXED if kind_of(name.text) == PASSWORD else RANDOM)
    elif before[-1] in "</:" and (between := _ELEMENT.match(text, name.end)):
        yield _Value(*between.span(1))
    elif before[-1] not in "${" and (between := _SPACES.match(text, name.end)):
        yield from _after_space(text, name, before, between)
    if is_field and not operator:
        yield from _in_object(text, name)
    if not operator:
        yield from (_Value(*found) for found in columns.inserted(text, name.start, name.end))
        yield from (_Value(*found) for found in columns.in_column(text, name.start, name.end))


def _assigned(text: str, name: Name, before: str, operator: re.Match) -> Iterator[_Value]:
    at, sign = operator.end(), operator["sign"]
    follows = text[at:at + 1]
    if block := _BLOCK.match(text, at) if follows in "|>" else None:
        yield _Value(*block.span(1))
    elif between := _LOGGED.match(text, at):
        yield from _quoted(text, between.end(), MIXED)
    elif between := _TO_VALUE.match(text, at):
        doubtful = between["made"] or sign in ("+=", "==", "===")
        yield from _quoted(text, between.end(), MIXED if doubtful else ANY, is_item="\n" in between[0])
    elif follows in ("[", "(", "{"):
        yield from _fields(text, at + 1, name) if follows == "{" else _listed(text, at)
    elif nested := _NESTED.match(text, at):
        yield from _one(text, nested.end())
    elif item := _ITEM.match(text, at):
        while item:
            yield _Value(*item.span(1), MIXED)
            item = _ITEM.match(text, item.end())
    elif kind_of(name.text) == AUTHORIZATION:
        yield _Value(at, min(at + _LONGEST, len(text)), RANDOM if operator[0].endswith("= ") else ODD)
    elif kind_of(name.text) == COOKIE:
        if value := _COOKIES.match(text, at, at + _LONGEST):
            yield _Value(*value.span())
    elif sign not in ("+=", "==", "===") and not (before[-1] == "$" and sign == ":"):  # not PATH=$PWD:/usr/bin
        yield from _bare(text, name, before, operator)
        if fallback := _FALLBACK.match(text, at):
            yield from _quoted(text, fallback.end())


def _bare(text: str, name: Name, before: str, operator: re.Match) -> Iterator[_Value]:
    """A value without quotes, which may as well be code."""
    at = operator.end()
    value = _BARE.match(text, at, at + _LONGEST)
    if not value:
        return
    tight = operator[0] == "="
    if tight and (name.text.isupper() or name.text.startswith("-")) and is_plural(name.text):
        yield from _items(text, value)
        return
    line = _TO_LINE_END.match(text, at, at + _LONGEST) if _LINE_START.search(before) else None
    in_code = text[value.end():value.end() + 1] == "," or _CODE_BELOW.match(text, value.end())
    if tight and (line or name.text.isupper() or name.text.startswith("-") or before[-1] in "?&;=" or _ACCOUNT.search(before)):
        yield _Value(*(line or value).span(line is not None))
    elif ":" in operator["sign"] and _HEADER.fullmatch(name.text):
        yield _Value(at, value.end())
    elif line and _is_setting(text, name, before, operator, line[1], line.end()):
        yield _Value(*line.span(1), ANY if kind_of(name.text) == PASSWORD or name.text.isupper() else MIXED)
    else:
        told = kind_of(name.text) == PASSWORD and ":" in operator["sign"] and not tight and "{" not in before[-80:]
        yield _Value(at, at + len(_without_stop(value[0])), MIXED if told and not in_code else ODD)


def _items(text: str, value: re.Match | None) -> Iterator[_Value]:
    """The parts of KEYS=first,second."""
    while value:
        if "=" not in value[0]:
            yield _Value(*value.span())
        value = _BARE.match(text, value.end() + 1, value.end() + _LONGEST) if text[value.end():value.end() + 1] == "," else None


def _is_setting(text: str, name: Name, before: str, operator: re.Match, value: str, end: int) -> bool:
    """Whether a line NAME: value or name = value is one of a settings file and not of code."""
    begins_text = before[-1] in "\"'`" and operator[0][0] not in "\"'`\\"
    if begins_text and operator[0] == ":":
        return False
    above = "" if begins_text else text[max(0, name.start - 600):name.start]
    if operator["sign"] == "=":
        return bool(_SECTION.search(above))
    return operator["sign"] == ":" and not (
        _CODE_ABOVE.search(above) or _CODE_BELOW.match(text, end) or _TYPE_NAME.fullmatch(value))


def _beside(text: str, name: Name, before: str, between: re.Match) -> Iterator[_Value]:
    """The text in quotes that is the next argument, or the alternative to what stands under the name."""
    option = name.text.startswith("-")
    if not between["comma"]:
        code = not between["word"] or before[-1] == "." or not name.text.islower() and " " not in name.text
        yield from _quoted(text, between.end(), ANY if code else MIXED)
    elif between["quote"] and between["quote"][-1] != "`":
        least = ANY if option or _SETTER.search(before) else MIXED if _ARGUMENT_START.search(before) and name.text != "PASS" else RANDOM
        for value in _quoted(text, between.end(), least, is_item=True):
            is_pair = least == RANDOM and _LIST_START.search(before) and _LIST_END.match(text, value.end)
            yield value._replace(least=MIXED) if is_pair else value


def _after_space(text: str, name: Name, before: str, between: re.Match) -> Iterator[_Value]:
    at, word, kind = between.end(), name.text.lower(), kind_of(name.text)
    option = word.startswith("-")
    in_sql = _SQL.search(before) or name.text.isupper()
    if word == "pass" and not between["table"]:
        return  # "pass `beds` to it"
    if quoted := QUOTED.match(text, at, at + _LONGEST):
        sure = option or in_sql and ("'" in quoted[0] or word.startswith("identified"))
        yield from _quoted(text, at, ANY if sure else MIXED)
        return
    value = _BARE.match(text, at, at + _LONGEST)
    if not value or value[0][0] == "-" or kind == MAYBE and not between["table"] or word.startswith("identified") and not in_sql:
        return
    if option and (between["told"] or not between[0][0].isspace()):
        return  # "--password is needed", name == "--password" and
    if option and is_plural(word):
        yield from _items(text, value)
        return
    if _NETRC.search(before) or word.startswith("identified"):
        least = ANY
    elif option or _COMMAND.search(before) or _ACCOUNT.search(before) or between["table"]:
        least = MIXED
    else:
        is_told = kind == PASSWORD and word == name.text and not set("/:") & set(value[0])
        least = MIXED if is_told or between["told"] and kind != MAYBE else RANDOM
    yield _Value(at, at + len(_without_stop(value[0])), least)


def _without_stop(word: str) -> str:
    """A word without the end of its sentence. "eyJh..." stays as it is: that is a token cut short."""
    return word if word.endswith("...") else word.rstrip(".:!?")


def _one(text: str, at: int, least: int = ANY) -> Iterator[_Value]:
    if QUOTED.match(text, at, at + _LONGEST):
        yield from _quoted(text, at)
    elif value := _BARE.match(text, at, at + _LONGEST):
        yield _Value(*value.span(), least)


def _quoted(text: str, at: int, least: int = ANY, is_item: bool = False) -> Iterator[_Value]:
    """The text in quotes that begins at `at`. An item before a colon is itself a name."""
    if thrice := _THRICE.match(text, at):
        at = thrice.end()
    value = QUOTED.match(text, at, at + _LONGEST)
    if value and not (is_item and _KEY_END.match(text, value.end())):
        yield _inside(value, max(MIXED, least) if (value[1] or value[3])[-1] == "`" else least)


def _inside(quoted: re.Match, least: int, name: str = "") -> _Value:
    return _Value(*quoted.span(2 if quoted[1] else 4), least, name)


def _listed(text: str, at: int) -> Iterator[_Value]:
    """The texts that are items of the bracket at `at`, not those further inside."""
    items, end = [], at + _LONGEST
    is_alone = text[at] == "("
    at = _SEPARATOR.match(text, at + 1).end()
    while item := QUOTED.match(text, at, end) or text[at:at + 1] != "(" and _BARE.match(text, at, end):
        if _KEY_END.match(text, item.end()):
            break
        items.append(item)
        between = _SEPARATOR.match(text, item.end())
        is_alone &= not between[1]
        at = between.end()
    for item in items:
        if item.re is QUOTED:
            yield _inside(item, ANY if is_alone else MIXED)
        else:
            yield _Value(*item.span(), RANDOM)


def _fields(text: str, at: int, name: Name) -> Iterator[_Value]:
    """The texts in quotes in an object that begins before `at`: {value: "..."}, {"dana": "..."}."""
    depth, is_cookie = 0, kind_of(name.text) == COOKIE
    while 0 <= depth < 4 and (mark := _IN_FIELDS.search(text, at, at + _LONGEST)):
        at = mark.end()
        if mark[0] in "{}":
            depth += 1 if mark[0] == "{" else -1
        elif quoted := QUOTED.match(text, at, at + _LONGEST):
            if _VALUE_KEY.fullmatch(text, mark.start(), at):
                yield _inside(quoted, MIXED if depth else ANY)
            elif not depth:
                yield _inside(quoted, MIXED, "token") if is_cookie and headers.SESSION.search(mark[0]) else _inside(quoted, RANDOM)
            at = quoted.end()


def _in_object(text: str, name: Name) -> Iterator[_Value]:
    """The value in another field of the object that holds the name: {"name": "API_KEY", "value": "..."}."""
    start = max(0, name.start - 400)
    if not _ANY_VALUE.search(text, start, name.end + 600):
        return
    start = max(start, text.rfind("{", start, name.start), text.rfind("<", start, name.start))
    for field in _VALUE_BEFORE.finditer(text, start, name.start):
        yield from _quoted(text, field.end())
    depth = 0
    for mark in _IN_OBJECT.finditer(text, name.end, name.end + 600):
        if mark["value"]:
            yield from _one(text, mark.end(), ODD if " = " in mark[0] else ANY)
        elif mark["open"]:
            depth += 1
        elif mark["close"] and depth:
            depth -= 1
        else:
            return


def _login(text: str, name: Name, at: int) -> _Value | None:
    """The password in auth=("dana", "..."), login("dana", "...") and credentials: dana / ..."""
    if not _SIGNS_IN.fullmatch(name.text):
        return None
    if name.text.lower() != "auth" and (slashed := _SLASHED.match(text, name.end)):
        return _Value(*slashed.span(1), MIXED, "password")
    pair = _PAIR.match(text, at)
    password = QUOTED.match(text, pair.end(), pair.end() + 200) if pair else None
    if not password or not _PAIR_END.match(text, password.end()):
        return None
    return _inside(password, MIXED if name.text == "auth" and at == name.end else ANY, "password")
