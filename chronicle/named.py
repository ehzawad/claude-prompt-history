r"""Find secrets that stand under a name.

First the name is found, then the text after it (or before it) is read in the ways in which a value may follow: an
operator (password = "...", token: str = "...", "password": "..."), an element (<password>...</password>), a field of
its own ("name": "API_KEY", "value": "..."), the next argument or alternative (setenv("API_KEY", "..."), key or "..."),
a space (--password ..., PASSWORD '...'), or a column (columns.py). Each place says how much a text must look like a
secret there; judge.py says how much it does.

The text is one that plain.py gives.
"""
from __future__ import annotations

import re
from collections.abc import Iterator
from functools import lru_cache
from itertools import islice, pairwise
from typing import NamedTuple

from . import columns, headers
from .judge import ANY, AUTHORIZATION, COOKIE, LOGIN, MAYBE, MIXED, ODD, PASSWORD, RANDOM
from .judge import is_credential, is_plural, is_secret, kind_of
from .plain import flat
from .syntax import CLOSE, QUOTE, QUOTED, TO_QUOTE, inside

# --- Names ---

_STEMS = (b"pass", b"pw", b"psk", b"secret", b"token", b"cred", b"key", b"auth", b"cookie", b"login", b"log in",
          b"sign in", b"identified", b"signature", b"httponly", b"samesite", b"_pat")
_STEM = re.compile(
    rb"passphrase|passcode|passwor[dt]|passwd|pass|pwd?|psk|secret|token|cred(?:ential)?|key|auth(?:orization)?|cookie|login"
    rb"|log in|sign in|signature|httponly|samesite|_pat"
    rb"|identified(?:\s{1,9}with\s{1,9}\w{1,60})?\s{1,9}by(?:\s{1,9}values)?(?!\w)")
_REST = re.compile(r"[A-Za-z0-9_\-]{0,40}(?<!-)")
# Before key, secret or token: "api key", and as settings write it "stripe.api.key". "private.key" and "service.key"
# are files, and api.login is a method.
_TWO_WORDS = re.compile(
    r"(?i)(?<!\w)(?:(?:access|account|api|auth|client|encryption|master|secret|signing)[ .:/]"
    r"|(?:bearer|private|service) )$")
# "password for dana: ...", in SQL SET PASSWORD FOR 'dana'@'%' = '...', and fs.azure.account.key.HOST=...
_WHOSE = re.compile(
    rf" (?:for|of|on|in|to|at)(?: (?:{QUOTE})?[\w.@-]{{0,60}}\w(?:{QUOTE})?){{1,4}}?(?=:| is )"
    r"|(?<=key)(?:\.[\w-]{1,60}){1,8}\.(?:net|com|org|io|cn)(?![\w.-])"
    rf"| (?:FOR|for) (?:{QUOTE}[^\n\"'`]{{0,60}}{QUOTE}|[@\w.%-]{{1,60}}){{1,3}}(?=\s?=)")
_NO_VALUE = re.compile(
    rf"{CLOSE}\s?[:=]\s?(?:"
    r"-?\d[\d._]*+(?=[\s\"'`\\)\]}<>;]|,(?![^\s\d])|[.:!?](?!\S)|$)|(?:null|true|false|None)\b|\[\](?!\w)|\{(?:\}|\"\$)"
    r"|[\"']{2}(?![\"']))")
# How a test ends: "--- PASS: TestBeds/north_2 (0.00s)". A password under this name stands in quotes, behind "=" or
# beside other settings.
_PASSED = re.compile(rf"PASS(?!(?:[ \t]{{0,4}}:[ \t]{{1,9}})?{QUOTE}|\s{{0,20}}=)")
_ACCOUNT_SETTING = re.compile(
    r"(?:^|[\"'`])[ \t]*(?:- )?(?:\w*(?:USER(?:NAME)?|LOGIN|HOST(?:NAME)?|SERVER|DATABASE|EMAIL|ACCOUNT)|DB\w*|PORT|URL)(?::[ \t]|[ \t]:|:(?=\S+$))")
# A sentence goes on behind the name. What reads like one in a .netrc file does not.
_SENTENCE = re.compile(r"[,.;]? (?!(?:or|else|is|was|to|be|string|str|String)\b)[A-Za-z]{2,40}(?= (?!\s*\n)|[.;)]|,(?!\w)|$)")
_OF_REDIS = frozenset(("requirepass", "masterauth"))  # only a password stands behind them
# Around the name in a label of a field: "Enter your ...", but not "Reset ..." and other things to do.
_IN_LABEL = (r"(?!(?i:add|change|check|copy|create|delete|edit|forgot|generate|get|hide|how|invalid|manage|missing|no|of"
             r"|remember|remove|reset|revoke|rotate|save|send|set|show|to|update|use|verify|view|what|which|why|wrong)\b)")
_LABEL = re.compile(rf"\W*(?:{_IN_LABEL}[\w'.-]+\s+){{0,4}}")
_LABEL_END = re.compile(r"(?i)(?:\W|\([^()]*\)|field|text ?box|input|box|here|for\s.+)*")
_LABEL_GOES_ON = re.compile(r" (?!(?i:field|text ?box|input|box|here|for|in|on)\b)[A-Za-z]++(?!=)")  # "Password rules" is another thing
_ACTION = re.compile(r"(?:add|change|copy|delete|edit|forgot|generate|hide|remove|reset|show|toggle|update|verify)(?=[\W_A-Z])", re.I)
_PRESSED = re.compile(rf"(?i)\btype(?:{QUOTE})?\s?[:=]\s?(?:{QUOTE})?(?:button|checkbox|link|radio|submit)\b")


class Name(NamedTuple):
    text: str
    start: int
    end: int


def names(text: str, lower: bytes) -> Iterator[Name]:
    """Each name of a secret that may be given a value. `lower` is the text in lower case, a byte for each character."""
    for start, end in _names(text, lower):
        if text[max(0, start - 2):start] == "${":  # the name of a variable has no dash, ${API_KEY-...} has a default
            end = start + len(text[start:end].partition("-")[0])
        if _may_have_value(text, lower, start, end):
            whose = _WHOSE.match(text, end)
            yield Name(text[start:end], start, whose.end() if whose else end)


def _names(text: str, lower: bytes) -> Iterator[tuple[int, int]]:
    for stem in _STEMS:
        at = lower.find(stem)
        while at >= 0:
            word = _STEM.match(lower, at)
            end = word.end() if word else at + len(stem)
            after = text[end:end + 1]
            if word and (not after.isalpha() or after in "sS" or after.isupper() and text[end - 1].islower()):
                stop = _REST.match(text, end).end()
                if not _STEM.search(lower, end, stop):  # it is found again there
                    yield _start(text, at), stop
            at = lower.find(stem, end)


def name_in(label: str) -> str:
    """The name of a secret that a label gives a field: "Your password", "API key", but not "Reset the password"."""
    if kind_of(label) and not any(map(str.isspace, label)):
        return label
    text = label[:100]
    return next((text[start:end] for start, end in _names(text, flat(text).lower()) if kind_of(text[start:end])
                 and _LABEL.fullmatch(text[:start]) and _LABEL_END.fullmatch(text, end)), "")


def _may_have_value(text: str, lower: bytes, start: int, end: int) -> bool:
    kind = kind_of(text[start:end])
    if not kind or kind == LOGIN and "(" not in text[end:end + 6] and not _SLASHED.match(text, end):
        return False
    if _is_mark_of_cookie(text[start:end]):
        return True
    if _NO_VALUE.match(text, end) or _is_result(text, start, end) or text.endswith("[redacted:", 0, start):
        return False
    return (not _SENTENCE.match(text, end) or b"login" in lower[max(0, start - 100):start] or text[start:end] in _OF_REDIS or bool(
        _is_in_field(text[max(0, start - 100):start]) or _WHOSE.match(text, end) or _SLASHED.match(text, end)
        or columns.is_inserted(text, end)))


def _is_in_field(before: str) -> bool:
    """Whether the name behind this text is itself a value: {"name": "API_KEY"."""
    return bool(_SIGN_OF_FIELD.search(before) and _FIELD.search(before))


def _is_mark_of_cookie(name: str) -> bool:
    return name.lower() in ("httponly", "samesite")


def _is_result(text: str, start: int, end: int) -> bool:
    if text.endswith("--- ", 0, start):  # go test
        return True
    if end - start != 4 or not _PASSED.match(text, start) or _NAMES_IT.search(text[max(0, start - 40):start]):
        return False
    value = _BARE.match(text, _OPERATOR.match(text, end).end()) if text[end:end + 1] == ":" else None
    return not (value and is_credential(value[0]) or any(map(_ACCOUNT_SETTING.search, _lines_around(text, start, end, 1))))


def _start(text: str, at: int) -> int:
    start = at
    while start and at - start < 60 and (text[start - 1].isalnum() or text[start - 1] in "_-"):
        start -= 1
    if start == at and text[at] in "KSTkst" and (words := _TWO_WORDS.search(text, max(0, at - 12), at)):
        return words.start()
    return start


# --- Values ---

_THRICE = re.compile(r"(\\{0,16}[\"'])\1(?=\1)")  # as Python quotes a text of many lines
_BARE = re.compile(r"(?:\*(?!\*)|[^\s\"'`,;&|()\[\]{}<>\\\0*])++(?![(\[{])")
_BARE_PASSWORD = re.compile(r"(?:\([\w.-]{1,40}\)(?=\w)|[^\s\"'`,;&|()\[\]{}<>\\\0]|&(?![\w.-]*=|&|\s)|,(?![\w.-]*=|[\s\"'`\\]|$))++(?![(\[{])")
_WORD = re.compile(r"(?:[^\s\"'`\\\0<]|<(?!/?[A-Za-z]+\s?/?>))+")  # where no code stands
_TO_LINE_END = re.compile(rf"{_WORD.pattern}(?=[ \t]{{0,20}}(?:{QUOTE}(?!\w)|$|\n)|[ \t]{{1,20}}(?:#|;|//|--)[ \t])")
# Words up to the end of their quotes or their line: walk to the barn, but not "tulip psql -U dana".
_PHRASE = re.compile(
    r"[^\s\"'`\\=,;&|]{1,80}+(?: (?![-#&|]|//|(?:psql|pg_\w+|mysql\w*|make|npm|node|python3?|docker|curl|env|sudo|sh|bash|go|cargo)\b)"
    rf"[^\s\"'`\\=|/]{{1,80}}+){{1,12}}(?={QUOTE}(?!\w)|[ \t]{{0,20}}(?:$|\n))")
# What tells about a password behind "password:" instead of being one: "stored as a hash", "used by the shop".
_DESCRIBES = re.compile(
    r"(?i)\b(?:an?|as|by|for|from|with|via|when|which|that|who|whose|if|or|and|because|used?|uses|using|stored|hashed|encrypted|encoded"
    r"|sent|passed|moved|known|kept|given|shared|rotated|checked|read|written|taken|generated|plain|string|text|value|users?|accounts?"
    r"|database|login|see|set|same|new|old|random|default|unique|this|these|not|no|none|never|only|is|are|was|be|has|have|can|may|will"
    r"|must|should|min|max|length|long|short|strong|secure|ok|fine|works|fails?|failed|passe[ds]|on|off|in|of|at)\b|[.!?:(){}<>\[\]]")
_CODE_BELOW = re.compile(r"[ \t]{0,20}(?:\n[ \t]{0,40}){1,2}[)}\]]")
_COOKIES = re.compile(r"(?:(?!(?i:cookie:))[^\n\"'`\\])+")
_LINE = re.compile(r"[^\s\\](?:[^\n]*[^\s\\])?")
_LONGEST = 4000

# The field that holds the value of a name in another field.
_VALUE_FIELD = (
    rf"(?<![A-Za-z_])(?!return)(?:\w{{0,20}}_?[Vv]alue|\w{{0,20}}_?VALUE|[Dd]efault|val"
    rf"|(?:text|data|input|v)(?=(?:{QUOTE})?\s{{0,20}}[:=]\s{{0,20}}{QUOTE}))(?:{QUOTE})?\s{{0,20}}[:=]\s{{0,20}}")

# Behind the name: perhaps a type, an index or accessors, then an operator.
_OF_TYPE = r"\[(?:[^\[\]\n]|\[[^\[\]\n]{0,40}\]){0,80}\]"
_OPERATOR = re.compile(
    rf"[?!]?{CLOSE}[ \t]{{0,40}}(?:"
    rf"[?!]?:[ \t]{{0,4}}(?=[A-Za-z_&*\[])(?:[^\s=;(){{}}\[\]<,\"`]|{_OF_TYPE}|<[^=>\n]{{0,60}}>"
    r"|[ \t](?=[ \t|&=])|(?<=[|&])[ \t]|(?<=static)[ \t]|(?<=const)[ \t]|(?<=readonly)[ \t]){1,60}?"
    r"(?==\s{0,20}(?:[\w.]{1,40}\((?:default=)?)?(?:[bfr]?\\{0,16}[\"'`]|[^\s\"'`=;(){}\[\]]{0,40}\s?[\[({]))"
    r"|(?:\*?string|String|str|\[\](?:byte|string))[ \t]{0,4}(?=:?=)|\[\w{0,12}\][ \t]{0,4}(?==)|[?!](?=:)"
    r"|\s{0,40}\{[^{}\"']{0,120}\}\s{0,4}(?==)|[ \t]{1,4}(?i:n?(?:var)?char|text)(?:\(\w{1,9}\))?[ \t]{0,4}(?==))?"
    r"(?P<sign>[?|+:.]{0,2}=(?![=~>])|={2,3}|=>|->|<-|:(?![:=])|\uff1a|[\u2190\u2192]|(?<=[ \t])[-\u2013\u2014](?=[ \t]))"
    r"(?:\*\*|__)?[ \t]{0,40}(?:\*\*)?(?:!!\w{1,30}[ \t]{1,4})?")  # a tag of YAML
_BLOCK = re.compile(r"[|>][+-]?\d?[ \t]{0,20}(?=\n)")  # YAML
_LINE_OF_BLOCK = re.compile(r"\n([ \t]{1,40})([^\n\"\\]*[^\s\"\\])[ \t]*")
_LINE_BELOW = re.compile(r"\n+([ \t]+)(?=\S)")
_VALUE_BELOW = re.compile(rf"(?:{QUOTE})?(?:[Vv]alue|[Dd]efault)(?:{QUOTE})?:[ \t]{{1,20}}")
_ENTRY_BELOW = re.compile(rf"(?:{QUOTE})?[\w.@-]{{1,60}}(?:{QUOTE})?:[ \t]{{1,20}}")
_ITEM = re.compile(rf"\n[ \t]{{0,40}}-[ \t]{{1,4}}(?:{QUOTE})?([^\s\"'`\\]+)(?<!:)(?:{QUOTE})?[ \t]{{0,20}}")  # YAML
_DEFAULT_IS = r"(?:default|fallback)(?:_?[Vv]alue)?\s{0,4}[=:]\s{0,40}"
_DEFAULTS = re.compile("default|fallback")
_OTHER_ARGUMENTS = r"(?:\"[^\"\n]*\"|'[^'\n]*'|[^()\"']){0,100}?"
# What may stand before a text in quotes that is the value all the same: SecretStr("..."), []byte("..."), a default.
_TO_VALUE = re.compile(
    r"\s{0,60}(?:(?P<made>(?:(?:new|await)\s)?[&*]?(?:(?:\[\]|[\w:.]{0,60}?(?<![\w]))"
    r"(?i:bytes?|bytearray|char|str|string\w*|secret\w*|securestring|password|from\w*|\w+encode|\w+decode|getbytes|quote"
    r"|some|ok|just|ptr|to|ref|field|new\w*|literal|text)(?:\[\w+\])?\(\s{0,40}){1,3}"
    r"|<\w{1,20}>|ConvertTo-SecureString[ \t]+(?:-String[ \t]+)?)"
    rf"|[\w.:]{{1,60}}\(\s{{0,40}}(?:{_OTHER_ARGUMENTS},\s{{0,20}})?{_DEFAULT_IS})?{TO_QUOTE}")
_MAKES_SECRET = re.compile("PASSWORD|[Ss]ecret|Secure")
_BRACKET = re.compile(r"\s{0,60}((?:[^\s\"'`=;,(){}\[\]]|[ \t]|\[[\w.*]{0,20}\]|\(\)){0,60}+)([\[({])\s{0,40}")
# What may stand before the bracket of a list: []string{...}, new[] {...}, List.of(...), vec![...], new Set([...])
_MAKES_LIST = re.compile(
    r"[@&]?|%[wW]|.*\](?:[*&]?[\w.]{1,30})?|.*(?i:list|set|tuple|array|vec|of|from|freeze|dict|map)!?(?:<[^<>]*>)?(?:\(\))?")
_METHOD = re.compile(r"(?:\.|::)\w{1,20}\(\s{0,40}")
_KEYWORD = re.compile(rf"([\w-]{{1,60}})\s{{0,4}}=\s{{0,4}}{TO_QUOTE}")  # dict(sid="...")
_JOINED = re.compile(rf"\s{{0,40}}(?:[+&~]|\.\.?|\|\|)\s{{0,40}}{TO_QUOTE}")  # "..." + "..."
# print("token:", "...")
_LOGGED = re.compile(rf"(?:%[sr]|\{{\}})?{QUOTE}\s{{0,20}},\s{{0,20}}{TO_QUOTE}")
_FALLBACK = re.compile(
    rf"(?:[^\n;,{{}}()]|\([^()\n]{{0,200}}\)){{0,160}}?(?:\|\||\?\?|\bor\b|\belse\b|\+)\s{{0,40}}{TO_QUOTE}")

# Behind the name where there is no operator.
# ${DB_PASSWORD:-...}, PASSWORD="${1:-...}", and in Spring ${db.password:...}
_DEFAULT = re.compile(
    r"(?:\s?[:=]\s?[\"'\\]{0,16}\$\{\w{1,40})?:?[-=]"
    rf"(?:([^\s}}\"'`\\][^\s}}\"'`]{{0,400}})|{QUOTE}([^}}\"'`\n]{{1,400}}?){QUOTE})\}}")
_SPRING = re.compile(r":([^\s}\"'`:?+-][^\s}\"'`]{0,400})\}")
_CALL = re.compile(rf"[({{]\s{{0,40}}{TO_QUOTE}")
_PAIR = re.compile(
    rf"(?:(?:\.|::)\w{{1,20}})?[(\[]\s{{0,40}}(?:[\w.]{{1,60}}|[bu]?{QUOTE}[^\n\"'`\\]{{1,100}}{QUOTE})"
    rf"\s{{0,20}}(?:,|\]\s{{0,4}}=)\s{{0,40}}{TO_QUOTE}")
_LOOKED_UP = re.compile(r"(?:\.|::)(?i:get|pop|fetch|read)")  # credentials.get("region", "...")
_PAIR_END = re.compile(r",?\s{0,40}[)\]]")
_NEXT = re.compile(
    rf"(?P<quote>{QUOTE})?{CLOSE}\s{{0,20}}"
    rf"(?:(?P<comma>,)|\|\||\?\?|(?:in [\w.]{{1,40}} )?(?P<word>or|else)\b)"
    rf"\s{{0,40}}{TO_QUOTE}")
_DEFAULT_ARGUMENT = re.compile(rf"{CLOSE}\s{{0,20}},{_OTHER_ARGUMENTS}\b{_DEFAULT_IS}{TO_QUOTE}")
_DECLARED = re.compile(rf"{QUOTE}\s{{0,4}}(?=\{{)")  # variable "db_password" { default = "..." }
_FILLED = re.compile(  # page.fill("#password", "...") is a pair, get("#password").type("...") is this
    rf"{CLOSE}\s{{0,20}}\){{1,3}}\.(?:fill|type|set\w{{0,10}}|send_?keys|val|press\w{{0,20}}|(?:unwrap_)?or(?:_?else)?)\("
    rf"(?:\|\w*\| ?)?{TO_QUOTE}|\)?\.(?:fill|type|send_?keys|eq|equals\w*|to(?:be|equal|strictequal))\({TO_QUOTE}"
    rf"|{CLOSE}\)\s?\{{\s?{TO_QUOTE}|(?:{QUOTE})?\]{QUOTE}\s?,\s?{TO_QUOTE}", re.I)
_TAG = re.compile(r"</?(?:[\w-]{1,60}[.:])*$")
_CDATA = r"(?:<!\[CDATA\[)?"
_ELEMENT = re.compile(rf"(?:\s[^<>\n]{{0,200}})?>\s{{0,40}}{_CDATA}([^<>\n]{{1,4000}}?)\s{{0,40}}(?:\]\]>)?</")
# <setting name="ApiKey"><value>...</value></setting>, <key>ApiKey</key><string>...</string>
_NEXT_ELEMENT = re.compile(
    rf"(?:{QUOTE}(?:\s[^<>]{{0,200}})?>|\s{{0,20}}</[\w:.]{{1,40}}>(?=\s{{0,40}}<))"
    rf"\s{{0,40}}(?:<[\w:.]{{1,40}}(?:\s[^<>]{{0,200}})?>\s{{0,40}}){{0,2}}"
    rf"{_CDATA}([^<>\n]{{1,4000}}?)\s{{0,40}}(?:\]\]>)?</")
_HTML = re.compile(r"<(?:a|b|code|d[dt]|div|h\d|label|li|p|span|strong|t[dh])\b")  # these hold words of a page
# In the object that holds the name: the field of the value, an object inside, and what ends it.
_IN_OBJECT = re.compile(rf"(?P<value>{_VALUE_FIELD})|(?P<open>\{{)|(?P<close>\}})|[<>]|\n[ \t]*(?:-[ \t]|\[)")
# In code: the end of a call that is a statement, of any statement, also where code stands in a text of many lines, and the
# name under which one keeps what it finds.
_CALL_ENDS = re.compile(r"\)(?:;[ \t]*\n|[ \t]*\n(?=[ \t]*(?:await )?\w[\w.]{0,80}\())")
_STATEMENT_ENDS = re.compile(rf"{_CALL_ENDS.pattern}|;[ \t]*\n|{_THRICE.pattern}\1")
_KEPT = re.compile(
    r"(?:^|[\"'`](?=[^\n=]{1,80} =))[^\n=(\"'`]{0,80}?(?<![\w$])((?!(?:this|self)\.)[\w$][\w$.]*|[\[{][^\n=]{1,80}[\]}])"
    r"[ \t]?(?::[^\n=]{1,80})?=(?![=>])", re.M)
_WORDS = re.compile(r"(?<![\w$])[A-Za-z_$][\w$]*(?![\w$]|\s?[(:])")
_LOOKS_FOR = re.compile(rf"\(\s{{0,40}}{QUOTE}")  # querySelector("..., in which the name stands
# A statement that finds a field by itself, and what one is about: change(bed, ...), bed.value = ..., bed.simulate(...)
_FINDS = re.compile(rf"(?:find|get|query|locator)\w*\(\s{{0,40}}{QUOTE}(?!(?:input|textbox)\\*[\"'`])|\bname(?:{QUOTE})?\s?[:=]\s?{QUOTE}|{QUOTE}#")
_GIVEN = re.compile(
    r"\(\s{0,40}\(?(?=[A-Za-z_$])([\w$]+)(?![\w$]|\s{0,4}[(=]|\s{1,4}function)|(?<![\w$.])([\w$]+)(?:\.[\w$]+){0,9}\.(?=\w{0,20}[Vv]alue\b)")
_OWNER = re.compile(r"\A\s{0,80}(?:await )?([\w$]+)\s{0,40}[.\[]")
_OPTION = re.compile(
    rf"(?:{QUOTE})?[ \t]{{1,4}}(?:--?[\w-]{{1,40}}[ \t]{{1,4}}[^\s-]\S{{0,200}}[ \t]{{1,4}}){{0,3}}"
    r"--(?:value|body)(?:=|[ \t]{1,4})")
_SPACES = re.compile(
    rf"{CLOSE}(?:(?P<table>[ \t]{{1,40}}[|\u2502\u2503][ \t]{{0,40}}|(?=[ \t]{{2}}|\t)[ \t]{{1,60}})"
    r"|[ \t]{1,40}(?P<told>(?:(?:is|was|has been|will be|to|be)(?: (?:now|set|changed|reset|updated))?(?: to)?|now):?[ \t]{1,4})?)"
    r"(?:\*\*)?")
_SIGNS_IN = re.compile(
    r"(?i)(?:(?:add|basic|client|db|digest|ftp|git|http|network|new|password|proxy|registry|server|set|smtp|use|user|username)"
    r"[_-]?)*"
    r"(?:auth|cred(?:ential)?s?|login|log in|sign in)")
_SLASHED = re.compile(  # credentials: dana / ...
    r"(?::| are| is| with| as)? {1,2}[\w.@-]{1,60} ?/ ?([^\s\"'`/\\]{6,100})(?=[\s\"'`\\]|$)")

_USER_AND_PASSWORD = re.compile(r"[\w.@-]{1,60}:(\S{6,})")

# Before the name.
_LINE_START = re.compile(
    rf"(?:\n|{QUOTE})[ \t]{{0,40}}(?:(?:[-*#>;]|//|\d\.)[ \t]{{0,4}})?(?:(?:export|set|ENV|ARG) )?[\w.\-/:$]{{0,60}}$")
_WHOLE = re.compile(r"(?:\s?[:=]\s?|\s)\\{0,16}([\"'])(?=[\s)\]},;:.+*%]|$)(?!\s?,\s?\\{0,16}[\"'])")
_FIELD = re.compile(
    rf"(?i)(?:name|key|(?<!\w)k|id|var|variable|field|param|parameter|header|property|label|title|description|element|selector|placeholder|target|string)"
    rf"(?:{QUOTE})?(?:\s{{0,20}}[:=]\s{{0,20}}(?:(?:\w+ ){{0,2}}(?:[\w.\-]{{1,40}}[./:]){{0,6}}"
    rf"|{QUOTE}(?:(?:{_IN_LABEL}[^\"'`\s\\=]{{1,40}} ){{0,4}}(?:[^\"'`\s\\=]{{0,60}}(?:[^\w\"'`\s\\]|\[\w+=(?:{QUOTE})?))?)(?:{QUOTE})?)"
    rf"|>\s{{0,40}})$"
    r"|<t[dh]>\s{0,40}$|<$|>(?:[\w-]{1,40}[./:]){1,6}$")
_SIGN_OF_FIELD = re.compile("[:=<>]")
_BULLET = re.compile(r"^[ \t]*(?:[-*#>;]|//|\d\.)")
_LABEL_CLOSES = re.compile(rf" ?[:*]{{1,2}} ?{QUOTE}(?=\s{{0,20}}[,}}])")  # "name": "Password:", "value": ...
_LAST_LINE = re.compile(r"[^\n\"'`]*$")
_TYPE_FIELD = re.compile(rf"(?i)\btype(?:{QUOTE})?\s?[:=]\s?(?:{QUOTE})?$")  # <input type="password" value="...">
_AFTER_WORD = re.compile(r"[\w\"'/.@-] $")  # an argument of a command, but not of a function in code
_HEADER = re.compile(r"[A-Z][A-Za-z]*(?:-[A-Z][A-Za-z]*)+")  # X-API-Key: ...
_SETTER = re.compile(
    rf"(?i)(?:env|fill|type|header|set|get|put|add|property|var|option|setting|config|fetch|default)\w{{0,20}}"
    rf"\(\s{{0,40}}(?:{QUOTE}[^\"'`\n\\]{{0,60}}{QUOTE}\s{{0,4}},\s{{0,20}}){{0,2}}"
    rf"(?:{QUOTE}[#.]?(?:[\w-]{{1,40}}[./:]){{0,6}})?$")
_ARGUMENT_START = re.compile(rf"[({{]\s{{0,40}}(?:[\w.]{{1,40}}\s{{0,4}},\s{{0,4}}){{0,2}}{QUOTE}$")
_LIST_START = re.compile(rf"\[\s{{0,4}}{QUOTE}$")
_LIST_END = re.compile(rf"{QUOTE}\s{{0,4}}\]")
_COMMAND = re.compile(
    r"(?<!\w)(?:ENV|ARG|setenv|setx|set|put|config)[ \t]+(?:-\w+[ \t]+)?(?:[\w./:\-]*[./:])?$")
_NAMES_IT = re.compile(rf"{_COMMAND.pattern}|(?i:name|key)(?:{QUOTE})?\s{{0,20}}[:=]\s{{0,20}}(?:{QUOTE})?$")
_SQL = re.compile(
    r"(?i)\b(?:create|alter|grant|set|connect)\s(?:[^\n;]{0,60}\s)?(?:role|user|login|database|link|to|mapping)\s"
    r"[^\n;]{0,80}$|\balter\s[^\n;]{0,80}\sset\s$|\bpragma\s$")
_VALUE_ATTRIBUTE = re.compile(rf"\s[^<>]{{0,200}}?\b[Vv]alue\s?=\s?{TO_QUOTE}")  # <password value="..."/>
_NETRC = re.compile(
    r"(?:machine\s{1,20}\S{1,80}|(?:^|\n)[ \t]*default)\s{1,20}(?:login|user)\s{1,20}\S{1,80}\s{1,20}$")
_ACCOUNT = re.compile(
    r"(?i)(?<![\w-])(?:login|user|username|user id|uid|account|machine|default|host|server|data source|dbname|database)"
    r"(?:[ \t]{1,20}|=)[^\s=;]{1,80}(?:;\s?|\s{1,20})$")
# java -Ddb.password=..., helm --set auth.user=dana,auth.password=...
_IN_ARGUMENT = re.compile(
    r"(?:^|[\s\"'])-(?:[\w.\-/:]*|[\w\-]+(?:=|[ \t]{1,4})[\"']?(?:[\w.\-/]+=[^\s,=]*,)*[\w.\-/]*)$")
# "..." is the password
_SECTION = re.compile(r"^[ \t]*\[[\w .:\"-]+\][ \t]*$", re.M)  # of a settings file
_OF_ACCOUNT = re.compile(r"(?i)[\w.-]*(?:user(?:name)?|login|host(?:name)?|server|port|database|db|url)[ \t]*=[ \t]*[^\s(\[{,;]+")
_SAID_BEFORE = re.compile(r"[\"'`]([^\s\"'`]{6,100})[\"'`] (?:as|is) (?:the|your|my|our|its|a|an) (?:[\w.-]+ ){0,2}$")
_VALUE_ELEMENT = re.compile(r"<[Vv]alue>\s{0,40}([^<>\n]{1,400}?)\s{0,40}</[Vv]alue>\s{0,40}<(?:[Nn]ame|[Kk]ey)>\s{0,40}$")
_VALUE_BEFORE = re.compile(rf"{_VALUE_FIELD}{TO_QUOTE}")
_ANY_VALUE = tuple(re.compile(word) for word in ("val", "Val", "VALUE", "default", "Default", "text", "data", "input", r"v(?<!\wv)\b"))
# In YAML, - value: ... in the lines above "name:", and what begins the item they belong to.
_ITEM_START = re.compile(rf"(?:^|{QUOTE})[ \t]*-(?=[ \t])", re.M)
_VALUE_ABOVE = re.compile(rf"(?:\n[ \t]*|-[ \t]{{1,4}}){_VALUE_FIELD}(?=\S)")
_NAME_KEY = re.compile(rf"(?i)(?:{QUOTE})?(?:name|key)\b")
_SURE_VALUE = re.compile("(?i)value|default")
_VALUE_KEY = re.compile(rf"(?:{QUOTE})?{_VALUE_FIELD}")
_SEPARATOR = re.compile(r"\s{0,40}(,)?\s{0,40}")
_IN_FIELDS = re.compile(rf"[{{}}\[\]]|(?:{QUOTE})?[\w.$-]{{0,60}}(?:{QUOTE})?\s{{0,20}}[:=]\s{{0,20}}{TO_QUOTE}")
_TELLS = re.compile(rf"(?i)(?:{QUOTE})?\w*(?:name|type|kind|user|id|url|provider|policy|description|scope|at|on)\b")
_KEY_END = re.compile(r"\s{0,20}(?::(?![:=])|=)")

# A line of code, unlike those of a settings file or a letter.
_CODE_LINE = re.compile(
    r"(?![#;]\s).*(?:[{(\[;]$|\w\()|\S+(?:\s?[:=].*)?,$|[)}\]]|@\w|#include|//|/?\*"
    r"|(?:def|class|const|func|fn|public|private|protected|static|struct|enum|interface|import|raise|throw|assert)\s\w"
    r"|(?:let|var|from)\s[\w.]+\s?(?:[:=]|import\b)|(?:if|for|while|elif|else|try|with|except|finally)\b.*:$|return(?:\s\S+)?$")
_TYPE_NAME = re.compile(  # or a value of code: hash, form_data
    r"(?:[a-z]+_)*(?:arg|bytes|data|digest|env|field|hash|hashed|input|obj|param|ref|str|text|val|value|var)"
    r"|(?:\w+\.)*[A-Z]\w*(?:Str|String|Text|Bytes|Hash|Type|Field|Input|Schema|Model|Options|Buffer|Array|Param|Ref"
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
    is_field = _is_in_field(before[-100:]) or kind_of(name.text) == PASSWORD and _TYPE_FIELD.search(before[-40:])
    if is_field and (_LABEL_GOES_ON.match(text, name.end) or _ACTION.match(name.text)):
        is_field = False
    if is_field and _LABEL_CLOSES.match(text, name.end):
        yield from _in_object(text, name)
        return
    if before[-1] in "\"'" and (whole := _WHOLE.match(text, name.end)) and whole[1] == before[-1]:
        return  # the quote ends the text that begins with the name: "token: "
    operator = _OPERATOR.match(text, name.end)
    if _is_mark_of_cookie(name.text):
        yield from _in_object(text, name)
        if before[-2:] == "; ":  # session=...; Path=/; HttpOnly
            yield _Value(max(0, name.start - 1000, text.rfind("\n", 0, name.start) + 1), name.start)
    elif pair := _login(text, name, operator.end() if operator else name.end):
        yield pair
    elif default := _default(text, name, before):
        yield _Value(*inside(default))
    elif operator:
        yield from _assigned(text, name, before, operator)
    elif is_field and (element := _NEXT_ELEMENT.match(text, name.end)):
        yield _Value(*element.span(1), ODD if _HTML.search(element[0]) or "<string" in before[-20:] else ANY)
    elif between := _OPTION.match(text, name.end):
        yield from _one(text, between.end())
    elif between := _FILLED.match(text, name.end):
        yield from _quoted(text, between.end(), MIXED)
    elif between := _DECLARED.match(text, name.end):
        yield from _fields(text, between.end() + 1, name)
    elif _DEFAULTS.search(text, name.end, name.end + 300) and (between := _DEFAULT_ARGUMENT.match(text, name.end)):
        yield from _quoted(text, between.end())
    elif not is_field and (between := _NEXT.match(text, name.end)):
        yield from _beside(text, name, before, between)
    elif kind_of(name.text) == COOKIE and (between := _PAIR.match(text, name.end)):
        yield from _quoted(text, between.end())
    elif kind_of(name.text) == COOKIE and (opened := _brackets(text, name.end)):
        yield from _in_brackets(text, name, opened)
    elif kind_of(name.text) == COOKIE and (method := _METHOD.match(text, name.end)):
        if opened := _brackets(text, method.end()):
            yield from _in_brackets(text, name, opened)
        else:
            yield from _keywords(text, method.end(), name)
    elif between := _CALL.match(text, name.end):
        yield from _arguments(text, name, between.end())
    elif _TAG.search(before) and (between := _VALUE_ATTRIBUTE.match(text, name.end)):
        yield from _quoted(text, between.end())
    elif _TAG.search(before) and (between := _ELEMENT.match(text, name.end)):
        yield _Value(*between.span(1))
    elif before[-1] not in "${" and (between := _SPACES.match(text, name.end)):
        yield from _after_space(text, name, before, between)
    if is_field and not operator:
        yield from _in_object(text, name)
    if said := _SAID_BEFORE.search(before):
        yield _Value(name.start - len(before) + said.start(1), name.start - len(before) + said.end(1), ODD)
    if not operator:
        yield from (_Value(*found) for found in columns.inserted(text, name.start, name.end))
        yield from (_Value(*found) for found in columns.in_column(text, name.start, name.end))


def _default(text: str, name: Name, before: str) -> re.Match | None:
    if "${" in before[-60:]:
        return _DEFAULT.match(text, name.end) or _SPRING.match(text, name.end)
    return _DEFAULT.match(text, name.end) if "${" in text[name.end:name.end + 20] else None


def _assigned(text: str, name: Name, before: str, operator: re.Match) -> Iterator[_Value]:
    at, sign, kind = operator.end(), operator["sign"], kind_of(name.text)
    if sign in "-\u2013\u2014":
        if kind == PASSWORD and _LINE_START.search(before) and (end := _to_line_end(text, at)):
            yield _Value(at, end, ODD)
    elif block := _BLOCK.match(text, at):
        yield from _lines_of_block(text, block.end())
    elif between := _LOGGED.match(text, at):
        yield from _quoted(text, between.end(), MIXED)
    elif between := _TO_VALUE.match(text, at):
        doubtful = between["made"] and not _MAKES_SECRET.search(between["made"]) or sign in ("==", "===")
        yield from _quoted(text, between.end(), MIXED if doubtful else ANY, is_item="\n" in between[0])
    elif opened := _brackets(text, at):
        yield from _in_brackets(text, name, opened)
    elif nested := _nested(text, name, at):
        yield from nested
    elif item := _ITEM.match(text, at):
        while item:
            yield _Value(*item.span(1), MIXED)
            item = _ITEM.match(text, item.end())
    elif kind == AUTHORIZATION:
        yield _Value(at, min(at + _LONGEST, len(text)), RANDOM if operator[0].endswith("= ") else ODD)
    elif kind == COOKIE:
        if value := _COOKIES.match(text, at, at + _LONGEST):
            yield _Value(*value.span())
    elif sign not in ("==", "===") and not (before[-1] == "$" and sign == ":"):  # not PATH=$PWD:/usr/bin
        if sign[0] not in "+." or name.text.isupper():
            yield from _bare(text, name, before, operator)
        if fallback := _FALLBACK.match(text, at):
            yield from _quoted(text, fallback.end(), ODD if fallback[0].rstrip()[-1] == "+" else ANY)


def _nested(text: str, name: Name, at: int) -> list[_Value]:
    """The value in the lines of YAML below a name, "DbPassword:", "Type: String", "Default: ...", or below "passwords:" each."""
    if not _LINE_BELOW.match(text, at):
        return []
    each = []
    start = text.rfind("\n", max(0, name.start - 400), name.start) + 1
    indent = name.start - start - len(text[start:name.start].lstrip(" \t"))
    for _ in range(12):
        line = _LINE_BELOW.match(text, at)
        if not line or len(line[1]) <= indent:
            break
        if field := _VALUE_BELOW.match(text, line.end()):
            return list(_one(text, field.end()))
        if is_plural(name.text) and not _TELLS.match(text, line.end()) and (entry := _ENTRY_BELOW.match(text, line.end())):
            each += _one(text, entry.end(), ODD if kind_of(name.text) == PASSWORD else RANDOM)
        at = text.find("\n", line.end())
        if at < 0:
            break
    return each


def _lines_of_block(text: str, at: int) -> Iterator[_Value]:
    first = line = _LINE_OF_BLOCK.match(text, at)
    while line and len(line[1]) >= len(first[1]):
        yield _Value(*line.span(2))
        line = _LINE_OF_BLOCK.match(text, line.end())


def _bare(text: str, name: Name, before: str, operator: re.Match) -> Iterator[_Value]:
    """A value without quotes, which may as well be code."""
    at, sign, kind = operator.end(), operator["sign"], kind_of(name.text)
    marked = name.text.isupper() or name.text.startswith("-")
    tight = operator[0] == "="
    of_address = before[-1] in "?&"  # /login?password=...&user=dana
    value = (_BARE_PASSWORD if kind == PASSWORD and not of_address else _BARE).match(text, at, at + _LONGEST)
    if tight and marked and is_plural(name.text):
        yield from _items(text, value)
        return
    if phrase := kind == PASSWORD and _phrase(text, name, before, operator):
        yield phrase
        return
    around = before[-80:] if operator[0][0] in "\"'`\\" else _LAST_LINE.search(before)[0]
    told = kind == PASSWORD and ":" in sign and not tight and "{" not in around
    line = _to_line_end(text, at) if _LINE_START.search(before) else 0
    if line and (tight or _is_setting(text, name, before, operator, at, line)):
        # Beside x = 1, password = marigold may as well be code.
        lines = [other for other in _lines_around(text, name.start, line, 2) if " = " in other]
        sure = marked or tight or kind == PASSWORD and (
            ":" in sign or not lines or any(map(_OF_ACCOUNT.fullmatch, lines))
            or _SECTION.search(text, max(0, name.start - 600), name.start))
        yield _Value(at, line, ANY if sure else MIXED)
    elif not value:  # a bracket is in it
        if told and (word := _WORD.match(text, at, at + _LONGEST)):
            yield _Value(at, at + len(_without_stop(word[0])), MIXED)
    elif tight and (marked or before[-1] in "?&;=" or _ACCOUNT.search(before) or _IN_ARGUMENT.search(before)):
        yield _Value(*value.span())
    elif tight and kind == PASSWORD and _AFTER_WORD.search(before):
        yield _Value(*value.span(), MIXED)
    elif ":" in sign and _HEADER.fullmatch(name.text):
        yield _Value(at, value.end())
    else:
        in_code = text[value.end():value.end() + 1] == "," or _CODE_BELOW.match(text, value.end())
        end = value.end() if in_code else at + len(_without_stop(_WORD.match(text, at)[0] if told else value[0]))
        yield _Value(at, end, MIXED if told and not in_code else ODD)


def _phrase(text: str, name: Name, before: str, operator: re.Match) -> _Value | None:
    """Words without quotes of their own that are a password: "password=walk to the barn", or a line of settings."""
    phrase, tight = _PHRASE.match(text, operator.end()), operator[0] == "="
    if not phrase:
        return None
    is_quoted = tight and before[-1] in "\"'`"
    is_line = _LINE_START.search(before) and not _BULLET.search(_LAST_LINE.search(before)[0]) and not _DESCRIBES.search(phrase[0]) \
        and (tight or _is_setting(text, name, before, operator, *phrase.span()))
    return _Value(*phrase.span()) if is_quoted or is_line else None


def _items(text: str, value: re.Match | None) -> Iterator[_Value]:
    """The parts of KEYS=first,second."""
    while value:
        if "=" not in value[0]:
            yield _Value(*value.span())
        value = _BARE.match(text, value.end() + 1, value.end() + _LONGEST) if text[value.end():value.end() + 1] == "," else None


def _to_line_end(text: str, at: int) -> int:
    """Where a word ends that is the last of its line, 0 when there is none or code goes on there."""
    word = _TO_LINE_END.match(text, at, at + _LONGEST)
    return word.end() if word and word[0][-1] not in ",;([{" and not _closes(word[0]) else 0


def _closes(word: str) -> bool:
    """Whether a bracket ends in a word that began before it."""
    return any(word.endswith(close) and word.count(start) < word.count(close) for start, close in ("()", "[]", "{}"))


def _is_setting(text: str, name: Name, before: str, operator: re.Match, at: int, end: int) -> bool:
    """Whether a line NAME: value or name = value is one of a settings file, a form or a letter, and not of code."""
    begins_text = before[-1] in "\"'`" and operator[0][0] not in "\"'`\\"
    if begins_text and operator[0] == ":" or _TYPE_NAME.fullmatch(text, at, end):
        return False
    return not any(map(_CODE_LINE.match, _lines_around(text, name.start, end, 3, begins_text)))


def _lines_around(text: str, start: int, end: int, most: int, begins_text: bool = False) -> list[str]:
    """The next lines above and below that are not empty. Where the text begins at `start`, those above are of another."""
    above = [] if begins_text else text[max(0, start - 600):start].split("\n")[-2::-1]
    below = text[end:end + 600].split("\n")[1:] if text[end:end + 1] not in ("\\", '"', "'", "`") else []
    return [line.strip() for lines in (above, below) for line in islice(filter(str.strip, lines), most)]


def _beside(text: str, name: Name, before: str, between: re.Match) -> Iterator[_Value]:
    """The text in quotes that is the next argument, or the alternative to what stands under the name."""
    option = name.text.startswith("-")
    if not between["comma"]:
        code = not between["word"] or before[-1] == "." or not name.text.islower() and " " not in name.text
        yield from _quoted(text, between.end(), ANY if code else MIXED)
    elif between["quote"] and between["quote"][-1] != "`" or before[-1] == ":":  # and set :password, "..." in Ruby
        is_first = _ARGUMENT_START.search(before) and name.text != "PASS"
        least = ANY if option or "(" in before and _SETTER.search(before) else MIXED if is_first else RANDOM
        for value in _quoted(text, between.end(), least, is_item=True):
            is_pair = least == RANDOM and _LIST_START.search(before) and _LIST_END.match(text, value.end)
            yield value._replace(least=MIXED) if is_pair and not kind_of(text[value.start:value.end]) else value


def _arguments(text: str, name: Name, at: int) -> Iterator[_Value]:
    """The arguments in quotes of set_password("shop", "dana", "...")."""
    least = MIXED if kind_of(name.text) == PASSWORD else RANDOM
    while quoted := QUOTED.match(text, at, at + _LONGEST):
        yield _inside(quoted, least)
        at = _SEPARATOR.match(text, quoted.end()).end()


def _after_space(text: str, name: Name, before: str, between: re.Match) -> Iterator[_Value]:
    at, word, kind = between.end(), name.text.lower(), kind_of(name.text)
    option = word.startswith("-")
    in_sql = _SQL.search(before) or name.text.isupper()
    told = between["told"] and between["told"][:2] != "to" and _to_line_end(text, at)
    if word == "pass" and not (between["table"] or told or _COMMAND.search(before)):
        return  # "pass `beds` to it"
    if quoted := QUOTED.match(text, at, at + _LONGEST):
        words = text[slice(*inside(quoted))]
        said = kind == PASSWORD and (between["told"] and between["told"][:2] != "to" or words.count(" ") > 1 and not _DESCRIBES.search(words))
        sure = said or option or in_sql and (quoted[0][-1] in "'$" or word.startswith("identified"))
        yield from _quoted(text, at, ANY if sure else MIXED)
        return
    value = _WORD.match(text, at, at + _LONGEST)
    if not value or value[0][0] == "-" or kind == MAYBE and not (between["table"] or option) or word.startswith("identified") and not in_sql:
        return
    if option and (between["told"] or not between[0][0].isspace()):
        return  # "--password is needed", name == "--password" and
    if option and is_plural(word):
        yield from _items(text, _BARE.match(text, at, at + _LONGEST))
        return
    if _NETRC.search(before) or word.startswith("identified") or word in _OF_REDIS:
        least = ANY
    elif option or _COMMAND.search(before) or _ACCOUNT.search(before) or between["table"] or before[-1] == ".":
        least = MIXED
    else:
        is_told = kind == PASSWORD and word == name.text and not set("/:") & set(value[0])
        least = MIXED if is_told or between["told"] and kind != MAYBE else RANDOM
        if kind == PASSWORD and _LINE_START.search(before) and _to_line_end(text, at):
            least = min(least, ODD)
    yield _Value(at, at + len(_without_stop(value[0])), least)


def _without_stop(word: str) -> str:
    """A word without the end of its sentence. "eyJh..." stays as it is: that is a token cut short."""
    while word and not word.endswith("...") and (word[-1] in ".,;:!?*" or _closes(word)):
        word = word[:-1]
    return word


def _one(text: str, at: int, least: int = ANY) -> Iterator[_Value]:
    if QUOTED.match(text, at, at + _LONGEST):
        yield from _quoted(text, at, least)
    elif value := _BARE.match(text, at, at + _LONGEST):
        yield _Value(at, _to_line_end(text, at) or value.end(), least)


def _quoted(text: str, at: int, least: int = ANY, is_item: bool = False) -> Iterator[_Value]:
    """The text in quotes that begins at `at`. An item before a colon is itself a name."""
    if thrice := _THRICE.match(text, at):
        end = text.find(thrice[1] * 3, at + 3 * len(thrice[1]), at + _LONGEST)
        lines = list(_LINE.finditer(text, at + 3 * len(thrice[1]), end)) if end >= 0 else []
        if len(lines) == 1:
            yield _Value(*lines[0].span(), least)
        return
    value = QUOTED.match(text, at, at + _LONGEST)
    if value and is_item and _KEY_END.match(text, value.end()):
        return
    while value:
        yield _inside(value, max(MIXED, least) if value[0][-1] == "`" else least)
        joined = _JOINED.match(text, value.end())
        value = QUOTED.match(text, joined.end(), joined.end() + _LONGEST) if joined else None


def _inside(quoted: re.Match, least: int, name: str = "") -> _Value:
    return _Value(*inside(quoted), least, name)


def _brackets(text: str, at: int) -> list[re.Match]:
    """The brackets that open a list or an object at `at`, with what makes one of them."""
    opened = []
    while len(opened) < 3 and (bracket := _BRACKET.match(text, at)) and _MAKES_LIST.fullmatch(bracket[1].strip()):
        opened.append(bracket)
        at = bracket.end()
    return opened


def _in_brackets(text: str, name: Name, opened: list[re.Match]) -> Iterator[_Value]:
    """The values in the lists and objects that these brackets begin."""
    last, at = opened[-1][2], opened[-1].end()
    first = QUOTED.match(text, at, at + _LONGEST)
    if last == "(" and _KEYWORD.match(text, at):
        yield from _keywords(text, at, name)
    elif last == "{" and (not first or _KEY_END.match(text, first.end())):
        yield from _fields(text, next((bracket.end() for bracket in opened if bracket[2] == "["), at), name)
    else:
        yield from _listed(text, at, is_alone=last == "(")


def _listed(text: str, at: int, is_alone: bool) -> Iterator[_Value]:
    """The texts that are items of the bracket before `at`, not those further inside."""
    items, end = [], at + _LONGEST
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
            yield _Value(*item.span(), ODD)


def _keywords(text: str, at: int, name: Name) -> Iterator[_Value]:
    """The texts in quotes among the arguments of a call that makes an object: dict(sid="...", theme="dark")."""
    while (keyword := _KEYWORD.match(text, at)) and (quoted := QUOTED.match(text, keyword.end(), keyword.end() + _LONGEST)):
        yield _of_field(quoted, name, keyword[1])
        at = _SEPARATOR.match(text, quoted.end()).end()


def _of_field(quoted: re.Match, name: Name, field: str) -> _Value:
    """The text of a field in an object under a name: cookies = {"sid": "..."}, passwords = {"dana": "..."}."""
    if kind_of(name.text) == COOKIE and headers.SESSION.search(field):
        return _inside(quoted, MIXED, "token")
    return _inside(quoted, ODD if is_plural(name.text) and not _TELLS.match(field) else RANDOM)


def _fields(text: str, at: int, name: Name) -> Iterator[_Value]:
    """The texts in quotes in an object or a list of them that begins before `at`: {value: "..."}, {"dana": "..."}."""
    depth, is_cookie, others = 0, kind_of(name.text) == COOKIE, 0
    while 0 <= depth < 4 and (mark := _IN_FIELDS.search(text, at, at + _LONGEST)):
        at = mark.end()
        if mark[0] in "{}[]":
            depth += 1 if mark[0] in "{[" else -1
            others = min(others, depth)
        elif quoted := QUOTED.match(text, at, at + _LONGEST):
            if depth and not is_cookie and _NAME_KEY.match(mark[0]) and not kind_of(quoted[quoted.lastindex]):
                others = depth  # {"name": "minLength", "value": "..."}
            elif _VALUE_KEY.fullmatch(text, mark.start(), at) and not (depth and others == depth):
                yield _inside(quoted, MIXED if depth else ANY)
            elif not depth:
                yield _of_field(quoted, name, mark[0])
            at = quoted.end()


def _in_object(text: str, name: Name) -> Iterator[_Value]:
    """The value in another field of the object that holds the name: {"name": "API_KEY", "value": "..."}."""
    start = max(0, name.start - 400)
    if not any(word.search(text, start, name.end + 600) for word in _ANY_VALUE):  # each by itself is found much faster
        return
    if element := _VALUE_ELEMENT.search(text, start, name.start):
        yield _Value(*element.span(1))
    start = max(start, text.rfind("{", start, name.start), text.rfind("<", start, name.start))
    elsewhere = _elsewhere(text, name)
    for field in _VALUE_BEFORE.finditer(text, start, name.start):
        if field.start() not in elsewhere:
            yield from _quoted(text, field.end())
    for item in list(_ITEM_START.finditer(text, start, name.start))[-1:]:
        for field in _VALUE_ABOVE.finditer(text, item.start(), name.start):
            yield from _one(text, field.end())
    depth = 0
    if _PRESSED.search(text, start, name.end + 200):
        return
    for mark in _IN_OBJECT.finditer(text, name.end, name.end + 600):
        if mark["value"]:
            if (not depth or _SURE_VALUE.search(mark[0])) and mark.start() not in elsewhere:
                yield from _one(text, mark.end(), ODD if " = " in mark[0] else ANY)
        elif mark["open"]:
            depth += 1
        elif mark["close"] and depth:
            depth -= 1
        else:
            return


def _elsewhere(text: str, name: Name) -> set[int]:
    """The places around a name in statements of code about another field, beyond a call that ends between them and the name.

    What the statement with the name keeps is the same field, and so is what is kept of that: field = find("password").
    """
    first, last = max(0, name.start - 400), name.end + 600
    calls = [end.end() for end in _CALL_ENDS.finditer(text, first, last)]
    places: set[int] = set()
    if not calls:
        return places
    before, after = max((end for end in calls if end <= name.start), default=first), min((end for end in calls if end > name.start), default=last)
    statements = list(pairwise([first, *(end.end() for end in _STATEMENT_ENDS.finditer(text, first, last)), last]))
    own = text[next(start for start, end in statements if name.start < end):name.start]
    same = {word for kept in list(_KEPT.finditer(own))[-1:] for word in _WORDS.findall(kept[1])}
    *_, end = None, *(looks.start() for looks in _LOOKS_FOR.finditer(own))
    known = same or set(_WORDS.findall(own[:end]))
    for start, end in statements:
        if before < end <= after:
            continue
        statement = _statement(text[start:end])
        if not same.isdisjoint(statement.words):
            same.update(statement.keeps)
        elif statement.finds or not known.issuperset(statement.about):
            places.update(range(start, end))
    return places


class _Statement(NamedTuple):
    words: list[str]
    keeps: list[str]  # the names under which it keeps something
    about: list[str]  # what it does something with
    finds: bool       # a field by itself


@lru_cache(1000)  # the same ones stand around many names
def _statement(text: str) -> _Statement:
    code = QUOTED.sub("", text)
    if "activeElement" in code:  # what has the focus may be any field
        return _Statement([], [], [], False)
    keeps = [word for kept in _KEPT.finditer(text) for word in _WORDS.findall(kept[1])]
    given = [word for words in _GIVEN.findall(code) for word in words if word]
    return _Statement(_WORDS.findall(code), keeps, given or _OWNER.findall(code) or keeps, bool(_FINDS.search(text)))


def _login(text: str, name: Name, at: int) -> _Value | None:
    """The password in auth=("dana", "..."), login("dana", "...") and credentials: dana / ..."""
    if not _SIGNS_IN.fullmatch(name.text):
        return None
    if name.text.lower() != "auth" and (slashed := _SLASHED.match(text, name.end)):
        return _Value(slashed.start(1), slashed.start(1) + len(_without_stop(slashed[1])), MIXED, "password")
    both = QUOTED.match(text, at, at + 200) if at != name.end else None
    if both and (login := _USER_AND_PASSWORD.fullmatch(both[both.lastindex])):
        end = inside(both)[1]
        return _Value(end - len(login[1]), end, ODD, "password")  # basicAuth: "dana:..."
    pair = None if _LOOKED_UP.match(text, at) else _PAIR.match(text, at)
    password = QUOTED.match(text, pair.end(), pair.end() + 200) if pair else None
    if not password or not _PAIR_END.match(text, password.end()):
        alone = _CALL.match(text, name.end)
        token = QUOTED.match(text, alone.end(), alone.end() + _LONGEST) if alone else None
        return _inside(token, RANDOM, "token") if token and _PAIR_END.match(text, token.end()) else None  # client.login("...")
    is_list = text[pair.start():pair.end()].lstrip(". ")[0] == "["
    return _inside(password, ODD if is_list else MIXED if name.text == "auth" and at == name.end else ANY, "password")
