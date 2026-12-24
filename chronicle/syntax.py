r"""Pieces of the patterns that find a value, for text as plain.py gives it.

It may stand in JSON inside JSON, so a quote may have backslashes before it.
"""
from __future__ import annotations

import re

QUOTE = r"\\{0,16}[\"'`]"
_PERL = r"qq?(?:\((?=[^()\n]*[^()\w\n])|\{(?=[^{}\n]*[^{}\w\n]))"
_RAW = r"r?#{1,3}\\{0,16}\""  # of Rust and Swift
TO_QUOTE = rf"(?=[bfruNE@]{{0,2}}{QUOTE}|{_RAW}|%[qQ][({{\[]|{_PERL}|\$\$[^$\n]{{1,200}}\$\$)"
CLOSE = rf"(?:{QUOTE}|\*{{1,2}}|[\])]){{0,3}}"  # behind a name: its quote, its index, bold in Markdown

# A text in quotes, those of Ruby, Perl and PostgreSQL too. The last group that matched is the text.
QUOTED = re.compile(
    r"[bfruLRNE@$]{0,2}(?:([\"'`])((?:\\.|(?!\1)[^\\\n])*)\1"
    r"|(\\{1,16}[\"'`])([^\n]*?)\3)"
    rf"|{_RAW}([^\n]*?)\\{{0,16}}\"#{{1,3}}"
    r"|%[qQ](?:\(([^()\n]*)\)|\{([^{}\n]*)\}|\[([^\[\]\n]*)\])"
    rf"|{_PERL}([^(){{}}\n]*)[)}}]|\$\$([^$\n]+)\$\$")


def inside(quoted: re.Match) -> tuple[int, int]:
    """Where the text in quotes stands."""
    return quoted.span(quoted.lastindex)
