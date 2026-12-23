"""Mask secrets in text.

A rule only sees strings, never serialized rows, so a replacement cannot break
JSON. Plain substring checks come first; a pattern runs only where one hits.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Iterable, Iterator

VERSION = 1

# --- Keys that are recognisable by their own form ---

# A letter or digit before a key may belong to an escape in JSON text or to a terminal colour.
_START = r"(?:(?<![A-Za-z0-9_\-])|(?<=\\[nrtbf])|(?<=\\u00[01][0-9a-f])|(?<=[0-9\[]m))"
_END = r"(?![A-Za-z0-9_\-])"

# (rule, how each key starts, the whole key)
_FORMS = [(rule, starts, re.compile(f"{_START}(?:{pattern}){_END}")) for rule, starts, pattern in (
    ("anthropic-key", ("sk-ant-",), r"sk-ant-[A-Za-z0-9_\-]{20,}"),
    ("api-key", ("sk-", "gsk_", "xai-", "dop_v1_", "SG.", "AGE-SECRET-KEY-"),
     r"sk-(?:proj|svcacct|admin|or-v1|None)-[A-Za-z0-9_\-]{24,}|sk-(?=[A-Za-z]*[0-9])[A-Za-z0-9]{32,}"
     r"|gsk_[A-Za-z0-9]{40,}|xai-[A-Za-z0-9]{60,}|dop_v1_[0-9a-f]{64}"
     r"|SG\.[A-Za-z0-9_\-]{20,24}\.[A-Za-z0-9_\-]{39,50}|AGE-SECRET-KEY-1[0-9A-Z]{50,}"),
    ("github-token", ("ghp_", "gho_", "ghu_", "ghs_", "ghr_", "github_pat_"),
     r"gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{50,}"),
    ("gitlab-token", ("glpat-",), r"glpat-[A-Za-z0-9_\-]{20,}"),
    ("slack-token", ("xox", "xapp-"), r"xox[abeoprs]-[A-Za-z0-9\-]{10,}|xapp-[0-9]-[A-Za-z0-9\-]{20,}"),
    ("slack-webhook", ("hooks.slack.com/",),
     r"hooks\.slack\.com/(?:services|workflows|triggers)/[A-Za-z0-9/_\-]{20,}"),
    ("aws-key", ("AKIA", "ASIA"), r"A[KS]IA[0-9A-Z]{16}"),
    ("google-key", ("AIza", "GOCSPX-", "ya29."),
     r"AIza[0-9A-Za-z_\-]{35}|GOCSPX-[0-9A-Za-z_\-]{20,}|ya29\.[0-9A-Za-z_\-]{30,}"),
    ("stripe-key", ("sk_live_", "rk_live_", "sk_test_", "whsec_"),
     r"[rs]k_(?:live|test)_[0-9A-Za-z]{16,}|whsec_[0-9A-Za-z+/=]{24,}"),
    ("hugging-face-token", ("hf_",), r"hf_[A-Za-z0-9]{30,}"),
    ("npm-token", ("npm_",), r"npm_[A-Za-z0-9]{36,}"),
    ("pypi-token", ("pypi-",), r"pypi-[A-Za-z0-9_\-]{50,}"),
    ("jwt", ("eyJ",), r"eyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"),
)]
_FORM_STARTS = [(start, rule, pattern) for rule, starts, pattern in _FORMS for start in starts]

_PEM_BEGIN = re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----")
_PEM_END = re.compile(r"-----END (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----")
_PEM_BODY = re.compile(r"[A-Za-z0-9+/=]{32,}")
# For a key that is cut off: line breaks (maybe escaped), line numbers, quotes, base64.
_PEM_REST = re.compile(
    r"(?:(?:\\[nrt]|[\s\d\u2192|\"'+>,:-]){0,24}[A-Za-z0-9+/=]{16,})*(?:(?:\\n|\s)+[A-Za-z0-9+/=]+$)?")

_URL_LOGIN = re.compile(r"://[^\s:/@\"'<>`\\]*:([^\s/\"'<>`\\]+)@(?=[\w\[.\-$\{])")
_AUTH_HEADER = re.compile(
    r"(?i)authorization\\*[\"']?\s*[:=]\s*(?:[bf]?\\*[\"'])?((?:bearer|basic|token|digest|apikey)\s+)?"
    r"([A-Za-z0-9._~+/=\-]{8,})")
_BEARER = re.compile(r"(?i)bearer\s+([A-Za-z0-9._~+/=\-]{16,})")

# --- name = value ---

_PASSWORD_WORDS = ("password", "passwd", "passphrase", "pwd")
_STEMS = (*_PASSWORD_WORDS, "secret", "token", "credential", "key")
_SECRET_NAME = re.compile(
    r"(?:.*[^A-Za-z]|)(?i:(password|passwd|passphrase|pwd)|secret|token|credential"
    r"|(?:api|access|secret|private|auth|account|signing|encryption)[_-]?key)"
    r"|.*[a-z0-9](?:(Password|Passwd|Passphrase|Pwd)|Secret|Token|Credential"
    r"|(?:Api|API|Access|Secret|Private|Auth|Account|Signing|Encryption)Key)", re.S)
_OPERATOR = re.compile(r"\\*[\"']?[ \t]{0,20}(?:=>|:=|[:=](?!=))[ \t]{0,20}")
_FLAG_GAP = re.compile(r"[ \t]+(?!-)")
QUOTED = re.compile(
    r"[bfru]{0,2}(?:([\"'`])((?:\\.|(?!\1)[^\\\n\r])*)\1"
    r"|(\\+[\"'`])([^\n\r]*?)\3)")
_BARE = re.compile(r"[^\s\"'`,;&|()\[\]{}<>\\\0]++(?![(\[{])")
_PLACEHOLDER = re.compile(
    r"(?i)[$%<*\[]|.*(?:\{[a-z_][^{}]*\}|\{\{|<[a-z_ -]+>|\.\.\.|\u2026|\*\*\*|xxxx|\[redacted|\[[a-z0-9]-)"
    r"|(?:none|null|undefined|string|optional|required|changeme|change-me|example|placeholder|redacted)$"
    r"|(?:your|my)[_-]")
_OPENING = ("{", "[", "(", "")
_SHORTEST = 6
_PROSE = re.compile(r"(?i)\b(?:the|your|its|an?|is|are|for|to|of|and|or|not|no|must|enter|user|password|with|in)\b")
_CODE = re.compile(r"[A-Za-z_]\w*(?:(?:[?!]?\.[A-Za-z_]\w*)+(?:\([^()]*\))?|\([^()]*\))")
_NAME = re.compile(r"(?:[A-Za-z]{2,}\d{0,3}|\d{1,4})(?:[_\-./](?:[A-Za-z]+\d{0,3}|\d{1,4}))*")

_UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")


def _entropy(text: str) -> float:
    size = len(text)
    return -sum(n / size * math.log2(n / size) for n in Counter(text).values())


def looks_random(text: str) -> bool:
    """Long, mixed characters that no person would choose as a name."""
    if len(text) < 12 or not any(c.isdigit() for c in text) or not any(c.isalpha() for c in text):
        return False
    return _entropy(text) >= (3.0 if len(text) < 20 else 3.4)


def secret_kind(name: str) -> str | None:
    """"password" or "key" when a whole secret word ends the name: DB_PASSWORD, apiKey, not tokens."""
    match = _SECRET_NAME.fullmatch(name)
    if not match:
        return None
    return "password" if match[1] or match[2] else "key"


def is_secret_value(kind: str, value: str, literal: bool) -> bool:
    """Whether `value`, given to a name of this kind, is a secret and not code or prose.

    `literal` means quoted, or otherwise certain not to be a variable.
    """
    password = kind == "password"
    if len(value) < 4 or _PLACEHOLDER.match(value):
        return False
    if any(c.isspace() for c in value):
        return literal and password and len(value) <= 64 and not _PROSE.search(value)
    if _path_like(value) or _CODE.fullmatch(value):
        return False
    if value.replace(".", "").replace("-", "").isdigit():
        return literal and password
    if literal:
        return password or len(value) >= 8
    if password and len(value) >= 6 and any(c.isdigit() for c in value) and not _NAME.fullmatch(value):
        return True
    return looks_random(value) and not _NAME.fullmatch(value)


def is_unmistakable(name: str, value: str) -> bool:
    """Whether a value from a sensitive file is safe to mask on sight, without its name beside it."""
    kind = secret_kind(name)
    if len(value) < 8 or value.isalpha() or value.startswith("---") or _UUID.fullmatch(value) and not kind:
        return False
    if kind == "password":
        return is_secret_value(kind, value, literal=True)
    return is_secret_value("key", value, literal=bool(kind)) and not _NAME.fullmatch(value)


def _path_like(value: str) -> bool:
    return value.startswith(("/", "~", "./", "../", "http://", "https://")) or value.count("/") > 1 and "=" not in value


class Redactor:
    """Masks secrets and counts what it masked.

    `texts` holds what was read from or written to sensitive files (see
    sensitive.py); it is masked wherever it occurs.
    """

    def __init__(self, texts: Iterable[str] = ()):
        self.counts: Counter[str] = Counter()
        self._texts = sorted(set(texts), key=len, reverse=True)

    def suspicious(self, text: str) -> bool:
        """Whether JSON text may hold a secret; wrong only by saying yes."""
        lower = _lower(text)
        return ("PRIVATE KEY" in text or next(_spans(text, lower), None) is not None
                or next(_secret_names(text, lower), None) is not None or any(part in text for part in self._texts))

    def text(self, text: str) -> str:
        if len(text) < _SHORTEST:
            return text
        for part in self._texts:
            if part in text:
                self.counts["sensitive-file"] += text.count(part)
                text = text.replace(part, "[redacted:sensitive-file]")
        if "PRIVATE KEY" in text:
            text = self._pem(text)
        lower = _lower(text)
        spans = [*_spans(text, lower), *((*span, "named-secret") for span in _assigned(text, lower))]
        return self._cut(text, spans) if spans else text

    def value(self, name: str, value: str) -> str:
        """Text stored under a key: masked whole when the key names a secret."""
        kind = secret_kind(name)
        if kind and is_secret_value(kind, value, literal=True):
            return self._mask("named-secret")
        if name.lower().endswith("authorization"):
            return self.text(f"authorization: {value}").removeprefix("authorization: ")
        return self.text(value)

    def _cut(self, text: str, spans: list[tuple[int, int, str]]) -> str:
        out, at = [], 0
        for start, end, rule in sorted(spans, key=lambda span: (span[0], -span[1])):
            if start >= at:
                out += text[at:start], self._mask(rule)
                at = end
        return "".join(out) + text[at:]

    def _mask(self, rule: str) -> str:
        self.counts[rule] += 1
        return f"[redacted:{rule}]"

    def _pem(self, text: str) -> str:
        out, at = [], 0
        while begin := _PEM_BEGIN.search(text, at):
            end = _PEM_END.search(text, begin.end(), begin.end() + 40_000)
            if end and _PEM_BODY.search(text, begin.end(), end.start()):
                stop = end.end()
            else:
                rest = _PEM_REST.match(text, begin.end())
                stop = rest.end() if _PEM_BODY.search(rest[0]) else begin.end()
            if stop == begin.end():
                out.append(text[at:stop])
            else:
                out += text[at:begin.start()], self._mask("private-key")
            at = stop
        return "".join(out) + text[at:]


def _matches(pattern: re.Pattern, text: str, haystack: str, mark: str) -> Iterator[re.Match]:
    """Matches of a pattern that can only begin where `mark` stands."""
    at = haystack.find(mark)
    while at >= 0:
        match = pattern.match(text, at)
        if match:
            yield match
        at = haystack.find(mark, match.end() if match else at + len(mark))


def _spans(text: str, lower: str) -> Iterator[tuple[int, int, str]]:
    """(start, end, rule) of every secret that its form or its place gives away."""
    for start, rule, pattern in _FORM_STARTS:
        if start in text:
            for match in _matches(pattern, text, text, start):
                yield *match.span(), rule
    if "://" in text and "@" in text:
        for match in _matches(_URL_LOGIN, text, text, "://"):
            if not _PLACEHOLDER.match(match[1]):
                yield *match.span(1), "url-password"
    for match in _matches(_AUTH_HEADER, text, lower, "authorization"):
        if _credential(match[2]) if match[1] else looks_random(match[2]):
            yield *match.span(2), "authorization"
    for match in _matches(_BEARER, text, lower, "bearer "):
        if _credential(match[1]):
            yield *match.span(1), "authorization"


def _credential(value: str) -> bool:
    return any(c.isdigit() for c in value) and not _CODE.fullmatch(value) and _entropy(value) > 2.5


def _lower(text: str) -> str:
    """Lower case with every character at its old index."""
    lower = text.lower()
    return lower if len(lower) == len(text) else "".join(c.lower() if len(c.lower()) == 1 else c for c in text)


def _secret_names(text: str, lower: str) -> Iterator[tuple[str, str, re.Match]]:
    """Each secret name that is given a value, as (kind, name, operator)."""
    for stem in _STEMS:
        at = lower.find(stem)
        while at >= 0:
            end = at + len(stem)
            operator = _OPERATOR.match(text, end) or _FLAG_GAP.match(text, end)
            if operator:
                name = _name_before(text, at) + text[at:end]
                kind = secret_kind(name)
                follows = text[operator.end():operator.end() + 1]
                if kind and (operator.re is _OPERATOR or name.startswith("--")) and follows not in _OPENING:
                    yield kind, name, operator
            at = lower.find(stem, end)


def _assigned(text: str, lower: str) -> Iterator[tuple[int, int]]:
    """Spans of secret values that follow a secret name on the same line."""
    for kind, name, operator in _secret_names(text, lower):
        start = operator.end()
        match = QUOTED.match(text, start, start + 4000) or _BARE.match(text, start, start + 4000)
        if match:
            quote = match.re is QUOTED and (match[1] or match[3])
            # NAME=value without spaces is a shell or .env line, where a bare word is text.
            shell = operator[0] == "=" and (name.isupper() or name.startswith("--"))
            literal = shell or bool(quote) and not quote.endswith("`")
            group = 0 if not quote else 2 if match[1] else 4
            if is_secret_value(kind, match[group], literal):
                yield match.span(group)


def _name_before(text: str, at: int) -> str:
    start = at
    while start and at - start < 60 and (text[start - 1].isalnum() or text[start - 1] in "_-"):
        start -= 1
    if start and start < at and text[start - 1] == "\\" and text[start] in "nrt":
        start += 1  # the letter belongs to an escaped line break
    return text[start:at]
