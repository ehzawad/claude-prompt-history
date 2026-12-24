"""Mask secrets in text.

A rule only sees strings, never serialized rows, so a replacement cannot break JSON. A secret is found by its own form
(FORMS), by its place in an address (here), a header (headers.py) or a command (options.py), or by the name it stands
under (named.py). Plain substring checks come first; a pattern runs only where one hits.
"""
from __future__ import annotations

import contextlib
import json
import re
from collections import Counter
from collections.abc import Iterable, Iterator

from . import headers, named, options
from .judge import is_credential, is_placeholder, kind_of
from .plain import anywhere, flat, on_one_line, places, plain

VERSION = 1

# --- Keys that are recognisable by their own form ---

_START = re.compile(r"(?<![A-Za-z0-9_\-])")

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

_PEM_BEGIN = re.compile(r"----[- ]BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?[- ]----|Private-Lines: \d+(?=\s)")  # the last one of PuTTY
_PEM_END = re.compile(r"----[- ]END (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?[- ]----")
_PEM_RUN = re.compile(r"[A-Za-z0-9+/=]{32,}")
# Before a line of a key may stand what a tool puts there: its number, or the name of the file.
_PEM_LINE = re.compile(r"(?<![A-Za-z0-9+/=])([A-Za-z0-9+/=]{32,})(?:</\w+>|[^\w+/=])*$")
_PEM_REST = re.compile(r"(?<![A-Za-z0-9+/=])([A-Za-z0-9+/=]{1,31})[^\w+/=]*$")
_NUMBER = re.compile(r"[ \t]*\d+")
# Or its lines stand in one, as a shell prints them that takes the breaks away, and a page of HTML.
_PEM_JOINED = re.compile(r"(?<![A-Za-z0-9+/=])[A-Za-z0-9+/=]{32,}+(?:(?:[ \t]++|<br ?/?>)[A-Za-z0-9+/=]{32,}+)++")
_PEM_REST_JOINED = re.compile(r"(?:[ \t]+|<br ?/?>)([A-Za-z0-9+/=]{1,31})(?![\w+/=])")
_NO_WORD = re.compile(r"[\d+/=]|[a-z][A-Z]|[A-Z]{2}.*[a-z]")
_PEM_HEADER = re.compile(r"\b[A-Z][A-Za-z]+(?:-[A-Z][A-Za-z]+)*: ")
_LETTER = re.compile(r"[A-Za-z]")
_LONGEST_KEY = 40_000
_LONGEST_LINE = 400
_KEY_MARKS = ("PRIVATE KEY", "Private-Lines")

# --- Addresses ---

_LOGIN = re.compile(r"://([^\s:/@\"'<>`\\]*)(?::([^\s/\"'<>`\\]+))?@(?=[\w\[.\-$\{])")
_ADDRESS = re.compile(r"[^\s\"'<>`\\]{1,4000}")
_BOT = re.compile(r"/bot\d+:([A-Za-z0-9_\-]{20,})")
# https://hooks.example/..., /api/webhooks/...: who knows the rest may post there. Below blob/ or commit/ it is code.
_HOOK = re.compile(
    r"(?i)(?:(?:://(?:[\w-]+\.)*|(?<![\w./-]))(?:web)?hooks?\.[\w.:-]+/"
    r"|/(?:hooks?|(?:\w*|incoming[_-])webhooks?(?:b2|-test)?|with/key)/|ifttt\.com/use/)"
    r"(?!(?:[^/\s]+/){0,3}(?:blob|commits?|tree|raw|compare|pull|issues|releases)/)")
_HOOK_MARKS = (b"hook", b"/with/key/", b"/use/")
_HOOK_PART = re.compile(r"(?<=/)[A-Za-z0-9_\-]{16,}+(?!\.\w)")
_PARAMETER = re.compile(r"(?<=[?&;])([\w\-.]{0,60}?(?i:key|sig|signature|hmac))=([^\s&;#\"'<>`\\()*|]{12,1000}+)(?!\()")
_SIG = re.compile(r"(?i)(?:(?<![\w.$-])sig|(?<=[?&])signature)=([^\s&;#\"'<>`\\()*|]{12,1000}+)(?!\()")
_SHORTEST = 6
_VARIES = re.compile(r"[ \\\"']")  # what stands in another way when a text is wrapped or put into JSON

Span = tuple[int, int, str]


class Redactor:
    """Masks secrets and counts what it masked.

    `texts` holds what was read from or written to sensitive files (see
    sensitive.py); it is masked wherever it occurs.
    """

    def __init__(self, texts: Iterable[str] = ()):
        self.counts: Counter[str] = Counter()
        known = sorted(filter(None, map(on_one_line, texts)), key=len, reverse=True)
        self._words = [text for text in known if not _VARIES.search(text)]
        varied = [anywhere(text) for text in known if _VARIES.search(text)]
        self._varied = re.compile("|".join(varied)) if varied else None

    def suspicious(self, text: str) -> bool:
        """Whether JSON text may hold a secret; wrong only by saying yes."""
        text, _ = plain(text)
        if any(mark in text for mark in _KEY_MARKS) or next(self._known(text), None):
            return True
        flat_text = flat(text)
        lower = flat_text.lower()
        return next(_spans(text, flat_text, lower), None) is not None or next(named.names(text, lower), None) is not None

    def text(self, text: str, name: str = "", is_id: bool = False) -> str:
        """The text with its secrets masked; `name` is the key it is stored under.

        An id of Claude Code's own rows may equal a value of a sensitive file and is still none.
        """
        if len(text) < _SHORTEST:
            return text
        meant, place = plain(text)
        spans = [] if is_id else [(*span, "sensitive-file") for span in self._known(meant)]
        spans += *_keys(meant), *named.spans_of(name, meant), *_all_spans(meant)
        return self._cut(text, [(*place(start, end), rule) for start, end, rule in spans])

    def item(self, text: str, secrets: dict[str, str]) -> str:
        """A string of a row without the secret at its end, one of those that `secrets_in` found in the row."""
        for secret, rule in secrets.items():
            head = text.removesuffix(secret)
            if head != text and (not head or head[0] == "-" or not head[-1].isalnum()):
                self.counts[rule] += 1
                return f"{head}[redacted:{rule}]"
        return text

    def _known(self, text: str) -> Iterator[tuple[int, int]]:
        for word in self._words:
            yield from ((at, at + len(word)) for at in places(text, word))
        if self._varied:
            yield from (found.span() for found in self._varied.finditer(text))

    def _cut(self, text: str, spans: list[Span]) -> str:
        if not spans:
            return text
        out, at = [], 0
        for start, end, rule in sorted(spans, key=lambda span: (span[0], -span[1])):
            if start >= at:
                self.counts[rule] += 1
                out += text[at:start], f"[redacted:{rule}]"
            at = max(at, end)
        return "".join(out) + text[at:]


def secrets_in(data: str) -> dict[str, str]:
    """The secrets that only their place in a row gives away, with their rules: ["docker", "login", "-p", "..."]."""
    meant, _ = plain(data)
    found = {}
    for start, end, rule in _all_spans(meant):
        with contextlib.suppress(ValueError):
            found[json.loads(f'"{meant[start:end]}"')] = rule
    return found


def _all_spans(text: str) -> Iterator[Span]:
    flat_text = flat(text)
    lower = flat_text.lower()
    yield from _spans(text, flat_text, lower)
    yield from named.spans(text, lower)


def _keys(text: str) -> Iterator[Span]:
    """The private keys, also those that are cut off."""
    if not any(mark in text for mark in _KEY_MARKS):
        return
    begin = _PEM_BEGIN.search(text)
    while begin:
        stop = _end_of_key(text, begin.end())
        if stop:
            yield begin.start(), stop, "private-key"
        begin = _PEM_BEGIN.search(text, stop or begin.end())
    for end in _PEM_END.finditer(text):  # what tail shows of a key
        if (start := _start_of_key(text, end.start())) < end.start():
            yield start, end.end(), "private-key"


def _start_of_key(text: str, end: int) -> int:
    """Where the lines of a key begin that stand before its end, or `end` when there are none."""
    start, line_end, is_last = end, text.rfind("\n", max(0, end - _LONGEST_LINE), end), True
    while line_end > 0:
        before = text.rfind("\n", max(0, line_end - _LONGEST_LINE), line_end)
        line = text[before + 1:line_end] if before >= 0 or line_end <= _LONGEST_LINE else ""
        if (found := _PEM_LINE.search(line)) and _is_key(found[1]):
            start = before + 1
        elif not is_last or not _PEM_REST.search(line):
            break
        line_end, is_last = before, False
    return start


def _end_of_key(text: str, at: int) -> int:
    """Where the key that begins before `at` ends, 0 when only the mark of a key stands there."""
    next_begin = text.find("-----BEGIN ", at)
    most = min(len(text), at + _LONGEST_KEY, next_begin if next_begin >= 0 else len(text))
    mark = _PEM_END.search(text, at, most)
    if mark and _is_mostly_key(text[at:mark.start()]):
        return mark.end()
    stop = others = 0
    before, is_ended = "", False  # what stands before the lines of the key; whether the short one at its end was there
    while at < most and others < 3:
        end = text.find("\n", at, most)
        end = most if end < 0 else end
        has_mark = mark and mark.start() <= end
        last = mark.start() if has_mark else end
        line = text[max(at, last - _LONGEST_LINE // 2):last]
        found, joined = _PEM_LINE.search(line), _PEM_JOINED.search(text, at, last)
        rest = _PEM_REST.search(line) if stop else None
        if joined and any(map(_is_key, _PEM_RUN.findall(joined[0]))):
            stop, others = joined.end(), 0
            while (rest := _PEM_REST_JOINED.match(text, stop, last)) and _NO_WORD.search(rest[1]):
                stop = rest.end()
        elif found and _is_key(found[1]):
            stop, others, before, is_ended = last, 0, _shape(line[:found.start(1)]), False
        elif rest and _shape(line[:rest.start(1)]) == before and (  # behind it comes only the checksum of PGP, =ab1C
                rest[1][0] == "=" if is_ended else end == len(text) or _NO_WORD.search(rest[1])):
            stop, is_ended = last, True
        elif _LETTER.search(line) and not _PEM_HEADER.search(line):
            others += 1
        if has_mark:
            return mark.end() if stop else 0
        at = end + 1
    return stop


def _is_mostly_key(text: str) -> bool:
    return 2 * sum(len(run) for run in _PEM_RUN.findall(text) if _is_key(run)) > len("".join(text.split()))


def _shape(before: str) -> str:
    """What a tool puts before each line, whatever number is in it."""
    return _NUMBER.sub("0", before)[-40:]


def _is_key(line: str) -> bool:
    return not line.islower() and not line.isupper() and is_credential(line)


def _runs(flat_text: bytes) -> Iterator[tuple[int, int]]:
    """(start, end) of every run of characters that is long enough for a key."""
    marked = flat_text.translate(_IN_RUN) + b" "
    at = marked.find(b"a" * _RUN)
    while at >= 0:
        end = marked.index(b" ", at)
        yield at, end
        at = marked.find(b"a" * _RUN, end)


def _spans(text: str, flat_text: bytes, lower: bytes) -> Iterator[Span]:
    """(start, end, rule) of every secret that its form or its place gives away."""
    for start, end in _runs(flat_text):
        for match in _FORM.finditer(text, start, end):
            if _START.match(text, match.start()):
                yield *match.span(), match.lastgroup.replace("_", "-")
    yield from _in_addresses(text, flat_text, lower)
    yield from ((*span, "authorization") for span in headers.signs_in(text, lower))
    for start, end, name in options.arguments(text, flat_text):
        yield from ((start + first, start + last, rule) for first, last, rule in named.spans_of(name, text[start:end]))


def _in_addresses(text: str, flat_text: bytes, lower: bytes) -> Iterator[Span]:
    """What lets in everybody who knows the address."""
    stop = 0
    for at in sorted((*places(flat_text, b"://"), *places(flat_text, b"hooks."))):
        if match := _LOGIN.match(text, at):
            if match[2] and not is_placeholder(match[2]):
                yield *match.span(2), "url-password"
            if len(match[2] or "") < 4 or match[2] == "x-oauth-basic":  # a token stands where the user does
                if is_credential(match[1]):
                    yield *match.span(1), "url-password"
        if at < stop:
            continue
        stop = _ADDRESS.match(text, at).end()
        for match in _BOT.finditer(text, at, stop):
            yield *match.span(1), "address"
        for match in _PARAMETER.finditer(text, at, stop):
            if _is_open(match[1]) and is_credential(match[2]):
                yield *match.span(2), "address"
        if any(lower.find(mark, at, stop) >= 0 for mark in _HOOK_MARKS) and (hook := _HOOK.search(text, at, stop)):
            for match in _HOOK_PART.finditer(text, hook.end() - 1, stop):
                if is_credential(match[0]):
                    yield *match.span(), "address"
    for at in (*places(lower, b"sig="), *places(lower, b"signature=")):
        if (match := _SIG.match(text, at)) and is_credential(match[1]):
            yield *match.span(1), "address"


def _is_open(name: str) -> bool:
    """Whether a parameter of an address holds what signs in: key, api-key and X-Amz-Signature do, cache_key does not."""
    return name.lower() == "key" or not name.lower().endswith("key") or bool(kind_of(name))
