r"""Pieces of the patterns that find a value, for text as plain.py gives it.

It may stand in JSON inside JSON, so a quote may have backslashes before it.
"""
from __future__ import annotations

import re

QUOTE = r"\\{0,16}[\"'`]"
TO_QUOTE = rf"(?=[bfruNE@]{{0,2}}{QUOTE})"
CLOSE = rf"(?:{QUOTE}|\*{{1,2}}|[\])]){{0,3}}"  # behind a name: its quote, its index, bold in Markdown

# A text in quotes: groups 1 and 2 hold the quote and the text, or 3 and 4 when the quote is escaped.
QUOTED = re.compile(
    r"[bfruLRNE@$]{0,2}(?:([\"'`])((?:\\.|(?!\1)[^\\\n])*)\1"
    r"|(\\{1,16}[\"'`])([^\n]*?)\3)")
