"""Mask secrets in text.

A rule only sees strings, never serialized rows, so a replacement cannot break JSON. A secret is found by its own form
(FORMS), by its place in an address, a header or a command (here), or by the name it stands under (named.py). Plain
substring checks come first; a pattern runs only where one hits.
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Iterator

from . import named
from .judge import MIXED, is_credential, is_placeholder

VERSION = 1

# --- Keys that are recognisable by their own form ---

# A letter or digit before a key may belong to an escape in JSON text or to a terminal colour.
_START = re.compile(r"(?<![A-Za-z0-9_\-])|(?<=\\[nrtbf])|(?<=\\u00[01][0-9a-f])|(?<=[0-9\[]m)")

_FORMS = (
    ("anthropic-key", r"sk-ant-[A-Za-z0-9_\-]{20,}"),
    ("api-key", r"sk-(?:proj|svcacct|admin|or-v1|None)-[A-Za-z0-9_\-]{24,}|sk-(?=[A-Za-z]*[0-9])[A-Za-z0-9]{32,}"
                r"|gsk_[A-Za-z0-9]{40,}|xai-[A-Za-z0-9]{60,}|dop_v1_[0-9a-f]{64}"
                r"|SG\.[A-Za-z0-9_\-]{20,24}\.[A-Za-z0-9_\-]{39,50}|AGE-SECRET-KEY-1[0-9A-Z]{50,}"
                r"|(?:dckr_pat|lin_api|figd|glsa|sntry[su]|ntn|nvapi|pplx|tvly|PMAK)[_\-][A-Za-z0-9_\-]{24,}"
                r"|hv[sb]\.[A-Za-z0-9_\-]{24,}|shp(?:at|ca|pa|ss)_[0-9a-fA-F]{32}|r8_[A-Za-z0-9]{37}|sbp_[0-9a-f]{40}"
                r"|dapi[0-9a-f]{32}"),
    ("github-token", r"gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{50,}"),
    ("gitlab-token", r"glpat-[A-Za-z0-9_\-]{20,}"),
    ("slack-token", r"xox[abeoprs]-[A-Za-z0-9\-]{15,}|xapp-[0-9]-[A-Za-z0-9\-]{20,}"),
    ("aws-key", r"A[KS]IA[0-9A-Z]{16}"),
    ("google-key", r"AIza[0-9A-Za-z_\-]{35}|GOCSPX-[0-9A-Za-z_\-]{20,}|ya29\.[0-9A-Za-z_\-]{30,}"),
    ("stripe-key", r"[rs]k_(?:live|test)_[0-9A-Za-z]{16,}|whsec_[0-9A-Za-z]{24,}"),
    ("hugging-face-token", r"hf_[A-Za-z0-9]{30,}"),
    ("npm-token", r"npm_[A-Za-z0-9]{36,}"),
    ("pypi-token", r"pypi-[A-Za-z0-9_\-]{50,}"),
    ("telegram-token", r"AA(?<=\d:AA)[A-Za-z0-9_\-]{33}"),
    ("jwt", r"eyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"))
_FORM = re.compile("|".join(
    f"(?P<{rule.replace('-', '_')}>(?:{pattern})(?![A-Za-z0-9_\\-]))" for rule, pattern in _FORMS))
# Every form is a run of at least this many of these characters, and few other texts are.
_RUN = 20
_IN_RUN = bytes(97 if code < 128 and (chr(code).isalnum() or chr(code) in "_-.") else 32 for code in range(256))

_PEM_BEGIN = re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----")
_PEM_END = re.compile(r"-----END (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----")
_PEM_LINE = re.compile(r"[A-Za-z0-9+/=]{32,}")
# Line breaks (maybe escaped), line numbers and quotes may stand between the lines of a key.
_PEM_BETWEEN = r"(?:\\{1,16}[nrt]|[\s\d\u2192|\"'+>,:-]){0,24}"
_PEM_BODY = re.compile(
    rf"(?:{_PEM_BETWEEN}[A-Z][A-Za-z]+(?:-[A-Z][A-Za-z]+)*: [^\n\\]{{1,200}}){{0,6}}"
    rf"(?:{_PEM_BETWEEN}[A-Za-z0-9+/=]{{16,}})*"
    r"(?:(?:\\{1,16}n|\s)+[A-Za-z0-9+/=]+$)?")

# --- Addresses, headers and commands ---

_ADDRESS_STARTS = (b"://", b"hooks.")
_LOGIN = re.compile(r"://([^\s:/@\"'<>`\\]*)(?::([^\s/\"'<>`\\]+))?@(?=[\w\[.\-$\{])")
_ADDRESS = re.compile(r"[^\s\"'<>`\\]{1,4000}")
_BOT = re.compile(r"/bot\d+:([A-Za-z0-9_\-]{20,})")
_HOOK_PART = re.compile(r"(?<=/)[A-Za-z0-9_\-]{16,}(?=[/?#.,;:!)]|$)")
_SIGNATURE = re.compile(r"(?i)[?&;](?:[\w\-]*[_\-])?(?:signature|key)=([^&;#]{12,})")
_SIG = re.compile(r"(?i)(?<![a-z])sig=([^\s&;#\"'<>`\\]{12,1000})")
_BEARER = re.compile(r"(?i)bearer(?:\\{0,16}[\"'])?(?:\s+|\s?[:=]\s?)(?:\\{0,16}[\"'])?([A-Za-z0-9._~+/=\-]{8,})")
_BASIC = re.compile(r"(?i)basic\s+([A-Za-z0-9+/]{8,}={0,2})(?!\w)")
_SHORTEST = 6

_ARGUMENT = r"[=\s,\"'`\\]{0,12}"
_SECRET = r"([^\s\"'`\\]{4,200})"
_WEB = r"\b(?:curl|wget|https?|xh)\b"
_KEY_ALONE = rf"{_ARGUMENT}([^\s:\"'`\\]{{8,200}}):(?=[\"'\s\\]|$)"
_USER = rf"{_ARGUMENT}[^\s:\"'`\\]{{1,80}}:{_SECRET}"
_AFTER = rf"{_ARGUMENT}{_SECRET}"
# Options that hold a secret and do not say so: the commands, what follows the option, what it is.
_OPTIONS = {option: [(re.compile(commands), re.compile(follows), name) for commands, follows, name in rows]
            for option, rows in {
    "-u": [(_WEB, _USER, "password"), (_WEB, _KEY_ALONE, "auth")],
    "--user": [(_WEB, _USER, "password"), (_WEB, _KEY_ALONE, "auth")],
    "-a": [(_WEB, _USER, "password"), (r"\bredis-cli\b", _AFTER, "password")],
    "-b": [(_WEB, rf"{_ARGUMENT}([^\s=\"'`\\]+=[^\n\"'`\\]+)", "cookie")],
    "-p": [(r"\b(?:mysql\w*|mariadb[\w-]*|mycli|sshpass|7za?|unrar)\b", rf"\\{{0,16}}[\"']?{_SECRET}", "password"),
           (r"\bopenssl\b", rf"ass{_ARGUMENT}pass:{_SECRET}", "password"),
           (r"\bsshpass\b|\b(?:docker|podman|nerdctl|helm|crane|skopeo|oras|az)\s(?:[\w-]+\s)?login\b"
            r"|(?<![\w-])(?:mongo(?:sh|dump|restore|export|import|\s+-)|user(?:add|mod)\b)", _AFTER, "password")],
    "-P": [(r"\b(?:(?:un)?zip|sqlcmd|bcp)\b", _AFTER, "password")],
    "-U": [(r"\b(?:smb\w+|rpcclient|net)\b", rf"{_ARGUMENT}[^\s%\"'`\\]{{1,80}}%{_SECRET}", "password")],
    "-w": [(r"\bldap\w+\b|\bsecurity\s+add-", _AFTER, "password")]}.items()}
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
# One search finds them all: every letter of an option becomes "u", and what may stand before an option a space.
_ANY_OPTION = bytes(32 if chr(code) in "\t\"'`,[" else 117 if chr(code) in "uabpPwU" else code for code in range(256))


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
        flat = _flat(text)
        lower = flat.lower()
        return ("PRIVATE KEY" in text or next(_spans(text, flat, lower), None) is not None
                or next(named.names(text, lower), None) is not None or any(part in text for part in self._texts))

    def text(self, text: str, name: str = "", is_id: bool = False) -> str:
        """The text with its secrets masked; `name` is the key it is stored under.

        An id or a key of Claude Code's own rows may equal a value of a sensitive file and is still none.
        """
        if len(text) < _SHORTEST:
            return text
        for part in () if is_id else self._texts:
            if part in text:
                self.counts["sensitive-file"] += text.count(part)
                text = text.replace(part, "[redacted:sensitive-file]")
        if "PRIVATE KEY" in text:
            text = self._pem(text)
        flat = _flat(text)
        lower = flat.lower()
        return self._cut(text, [*named.spans_of(name, text), *_spans(text, flat, lower), *named.spans(text, lower)])

    def _cut(self, text: str, spans: list[tuple[int, int, str]]) -> str:
        if not spans:
            return text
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
            stop = _pem_stop(text, begin.end())
            out += text[at:begin.start()], self._mask("private-key") if stop else begin[0]
            at = stop or begin.end()
        return "".join(out) + text[at:]


def _pem_stop(text: str, at: int) -> int:
    """Where the key that begins before `at` ends, 0 when only the mark of a key stands there."""
    end = _PEM_END.search(text, at, at + 40_000)
    if end and sum(map(len, _PEM_LINE.findall(text, at, end.start()))) * 2 > end.start() - at:
        return end.end()
    body = _PEM_BODY.match(text, at)
    return body.end() if _PEM_LINE.search(body[0]) else 0


def _find(data: bytes, mark: bytes) -> Iterator[int]:
    at = data.find(mark)
    while at >= 0:
        yield at
        at = data.find(mark, at + len(mark))


def _runs(flat: bytes) -> Iterator[tuple[int, int]]:
    """(start, end) of every run of characters that is long enough for a key."""
    marked = flat.translate(_IN_RUN) + b" "
    at = marked.find(b"a" * _RUN)
    while at >= 0:
        end = marked.index(b" ", at)
        yield at, end
        at = marked.find(b"a" * _RUN, end)


def _spans(text: str, flat: bytes, lower: bytes) -> Iterator[tuple[int, int, str]]:
    """(start, end, rule) of every secret that its form or its place gives away."""
    for start, end in _runs(flat):
        for match in _FORM.finditer(text, start, end):
            if _START.match(text, match.start()):
                yield *match.span(), match.lastgroup.replace("_", "-")
    for mark in _ADDRESS_STARTS:
        end = 0
        for at in _find(flat, mark):
            if match := _LOGIN.match(text, at):
                if match[2] and not is_placeholder(match[2]):
                    yield *match.span(2), "url-password"
                if len(match[2] or "") < 4 or match[2] == "x-oauth-basic":  # a token stands where the user does
                    if is_credential(match[1]):
                        yield *match.span(1), "url-password"
            if at >= end:
                end = _ADDRESS.match(text, at).end()
                yield from ((*span, "address") for span in _in_address(text, at, end))
    for at in _find(lower, b"sig="):
        if (match := _SIG.match(text, at)) and is_credential(match[1]):
            yield *match.span(1), "address"
    for at in _find(lower, b"bearer"):
        if (match := _BEARER.match(text, at)) and is_credential(match[1], MIXED):
            yield *match.span(1), "authorization"
    for at in _find(lower, b"basic "):
        if (match := _BASIC.match(text, at)) and named.is_login(match[1]):
            yield *match.span(1), "authorization"
    if b"passw" in lower or b"secret " in lower or b"sudo -S " in flat or b"env add " in flat:
        for mark in _READERS:
            for at in _find(flat, mark):
                yield from _alone(_PIPED.search(text, max(0, at - 400), at) or _HERE.match(text, at))
    for name, takes in _TAKERS:
        for at in _find(flat, name):
            yield from _alone(takes.match(text, at))
    yield from _in_options(text, flat)


def _alone(match: re.Match | None) -> Iterator[tuple[int, int, str]]:
    if match and not is_placeholder(match[1]):
        yield *match.span(1), "named-secret"


def _in_options(text: str, flat: bytes) -> Iterator[tuple[int, int, str]]:
    marked = flat.translate(_ANY_OPTION)
    for mark, size in ((b" -u", 2), (b" --user", 6)):
        for at in _find(marked, mark):
            for commands, follows, name in _OPTIONS.get(text[at + 1:at + 1 + size], ()):
                match = follows.match(text, at + 1 + size)
                if match and commands.search(re.split(r"[\n|;&]|\\+[nr]", text[max(0, at - 300):at])[-1]):
                    yield from ((match.start(1) + start, match.start(1) + end, rule)
                                for start, end, rule in named.spans_of(name, match[1]))


def _in_address(text: str, at: int, end: int) -> Iterator[tuple[int, int]]:
    """The secrets of an address that lets in everybody who knows it."""
    yield from (match.span(1) for match in _BOT.finditer(text, at, end))
    hook = text.find("hook", at, end)
    if hook >= 0:
        yield from (match.span() for match in _HOOK_PART.finditer(text, hook, end) if is_credential(match[0]))
    yield from (match.span(1) for match in _SIGNATURE.finditer(text, at, end) if is_credential(match[1]))


def _flat(text: str) -> bytes:
    """One byte for each character: bytes are much faster to search than text."""
    return text.encode("latin-1", "replace")
