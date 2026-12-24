"""Text and value comparison that allows for redaction markers and nothing else."""

from __future__ import annotations

import functools
import json
import re

from rawsession import canonical, leaves

MARK = re.compile(r"\[redacted:([^\]\s]{1,60})\]")
SURROGATE = re.compile("[\ud800-\udfff]")
NAMES = r"pass(?:word|wd|phrase)?|pwd|secret|token|api_?key|credential|auth|cookie|private_?key"
SECRET_NAME = re.compile(NAMES, re.I)
# What stands before a value that a reader takes for a secret: its name with a sign, or an address with a user.
NAMED_BEFORE = re.compile(rf"(?:{NAMES})[\w-]*[\"'`\\]*(?:\s*(?:[:=]|<<|\|)+|\s)\s*\S{{0,4}}\Z"
                          r"|://[^\s/]*:\Z|\b(?:bearer|basic)\s+\S?\Z", re.I)
REMINDER = re.compile(r"\A\s*<system-reminder(?: [^>]*)?>\n?(.*?)\n?</system-reminder>\s*\Z", re.S)
LONG_TEXT_WORDS = 4


def clean(text: str) -> str:
    """Lone surrogates cannot be written as UTF-8, so both sides carry the replacement character."""
    return SURROGATE.sub("\ufffd", text)


type Span = tuple[str, str, bool]


def hidden(shown: str, source: str) -> list[Span] | None:
    """[(rule, text a marker stands for, whether the words before it name a secret)], or None when `shown` is not
    `source` with markers put in."""
    if shown == source:
        return []
    if "[redacted:" not in shown and len(shown) != len(source):
        return None
    shown, source = clean(shown), clean(source)
    if shown == source:
        return []
    pieces = MARK.split(shown)
    texts, rules = pieces[::2], pieces[1::2]
    end = len(source) - len(texts[-1])
    at = len(texts[0])
    if not rules or not source.startswith(texts[0]) or not source.endswith(texts[-1]) or end < at:
        return None
    spans = []
    for rule, before, text in zip(rules, texts, texts[1:]):
        found = end if len(spans) == len(rules) - 1 else source.find(text, at, end)
        if found < at:
            return None
        spans.append((rule, source[at:found], bool(NAMED_BEFORE.search(before[-80:].rpartition("\n")[2]))))
        at = found + len(text)
    return [span for span in spans if span[1] != f"[redacted:{span[0]}]"]


def masks_a_part(shown: str, source: str) -> bool:
    """Whether `shown` is `source` with less than half of it masked, so that it still says which text it is."""
    spans = hidden(shown, source)
    return spans is not None and 2 * sum(len(masked) for _, masked, _ in spans) < len(source)


def hidden_in(shown, source, name: str = "") -> list[Span] | None:
    """The same for JSON values, where the name of a field may name the secret."""
    if isinstance(source, str) and isinstance(shown, str):
        spans = hidden(shown, source)
        return spans and [(rule, text, named or bool(SECRET_NAME.search(name))) for rule, text, named in spans]
    if isinstance(shown, str) and (mark := MARK.fullmatch(shown)):
        return [(mark[1], canonical(source), bool(SECRET_NAME.search(name)))]
    if isinstance(source, dict) and isinstance(shown, dict) and source.keys() == shown.keys():
        found = [hidden_in(shown[key], source[key], key) for key in source]
    elif isinstance(source, list) and isinstance(shown, list) and len(source) == len(shown):
        found = [hidden_in(a, b, name) for a, b in zip(shown, source)]
    else:
        same = type(shown) is type(source) or {type(shown), type(source)} == {int, float}
        return [] if same and shown == source else None
    return None if None in found else [span for spans in found for span in spans]


def unwrapped(text: str) -> str:
    """Injected text without its <system-reminder> tags, which is how a system message carries it."""
    match = REMINDER.match(text)
    return match[1] if match else text


def spans_in(shown: str, options: list[str]) -> list[Span] | None:
    if "[redacted:" not in shown:
        options = [option for option in options if len(option) == len(shown)]
    for option in options:
        spans = hidden(shown, option)
        if spans is not None:
            return spans
    return None


def scalars(value) -> list:
    if isinstance(value, dict) and "$omitted" in value:
        return []
    if isinstance(value, dict):
        return [leaf for item in value.values() for leaf in scalars(item)]
    if isinstance(value, list):
        return [leaf for item in value for leaf in scalars(item)]
    return [value]


class Known:
    """The values of some source rows. Text that no source item asked for must at least be one of them."""

    def __init__(self, rows: list):
        self.rows = rows

    @functools.cached_property
    def texts(self) -> list[str]:
        found = [leaf for row in self.rows for leaf in leaves(row)]
        return list(dict.fromkeys(found + [unwrapped(leaf) for leaf in found]))

    @functools.cached_property
    def values(self) -> set:
        return {(type(leaf), leaf) for row in self.rows for leaf in scalars(row)}

    def explains(self, shown: str) -> list[Span] | None:
        if (str, shown) in self.values:
            return []
        spans = spans_in(shown, self.texts)
        if spans is not None or not shown.lstrip().startswith(("{", "[")):
            return spans
        try:
            value = json.loads(shown)
        except ValueError:
            return None
        found = []
        for leaf in scalars(value):
            if (type(leaf), leaf) in self.values:
                continue
            spans = spans_in(leaf, self.texts) if isinstance(leaf, str) else None
            if spans is None:
                return None
            found += spans
        return found


def too_much(text: str, named: bool, secrets: str) -> bool:
    """Whether a marker hides more than a secret.

    A line with a secret name before it may hold any value, and a sensitive file is hidden line by line or whole.
    Anything else that is masked has to be a key block or one word that nobody would say.
    """
    bare = text.strip()
    if "PRIVATE KEY" in bare or named and "\n" not in bare or bare in secrets and (
            len(bare) >= 16 or f"\n{bare}\n" in f"\n{secrets}\n"):
        return False
    return len(bare.split()) != 1 or len(bare) < 8 or bare.isalpha() and bare.islower()
