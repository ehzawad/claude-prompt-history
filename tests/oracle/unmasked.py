"""Secrets that show themselves by their form: none may stand on the page or in the record, whatever hid the others.

The forms are written down here from what those who issue them say, not taken from Chronicle's rules. A hit is reported
by the name of its form and never by its text.
"""

from __future__ import annotations

import re
from collections import Counter

START = rb"(?:(?<![A-Za-z0-9_-])|(?<=\\[nrt]))"  # not inside a word, but after an escaped line break
# How each begins, its name and the whole of it.
FORMS = {
    b"sk-ant-": ("Anthropic key", START + rb"sk-ant-[\w-]{24,}"),
    b"sk-": ("OpenAI key", START + rb"sk-(?:proj-)?[A-Za-z0-9]{32,}"),
    **{b"gh%c_" % kind: ("GitHub token", START + rb"gh._[A-Za-z0-9]{36}") for kind in b"pousr"},
    b"github_pat_": ("GitHub token", START + rb"github_pat_\w{50,}"),
    **{b"xox%c-" % kind: ("Slack token", START + rb"xox.-[A-Za-z0-9-]{20,}") for kind in b"abprs"},
    b"AKIA": ("AWS key", START + rb"AKIA[0-9A-Z]{16}(?![0-9A-Za-z])"),
    b"AIza": ("Google key", START + rb"AIza[\w-]{35}(?![\w-])"),
    b"eyJ": ("web token", START + rb"eyJ[\w-]{16,}\.eyJ[\w-]{16,}\.[\w-]{16,}"),
    b"PRIVATE KEY-----": ("private key", rb"PRIVATE KEY-----(?:\\[rn]|\s)*[A-Za-z0-9+/=]{40,}"),
    b"://": ("password in an address",
             rb"://[\w.%+-]{1,80}:(?=[^\s/@\"'<>\\]*[0-9])[^\s/@\"'<>\\${}*]{8,80}@[\w-]"),
    b"earer ": ("bearer token", rb"earer +(?=[\w.~+/-]*[0-9])[\w.~+/-]{24,}"),
}
PATTERNS = {sign: (name, re.compile(form)) for sign, (name, form) in FORMS.items()}


def forms_in(data: bytes) -> Counter:
    """How often each form occurs. The same few characters over and over are a placeholder."""
    found: Counter = Counter()
    for sign, (name, pattern) in PATTERNS.items():
        at = data.find(sign)
        while at >= 0:
            hit = pattern.match(data, at)
            found[name] += bool(hit) and len(set(hit[0][-24:])) > 6
            at = data.find(sign, at + len(sign))
    return +found
