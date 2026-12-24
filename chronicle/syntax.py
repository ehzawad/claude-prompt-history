r"""Pieces of the patterns that find a value: quotes, spaces and line breaks as text, code and JSON write them.

All of it may stand in JSON inside JSON, so a quote, a tab or a line break may have backslashes before it.
"""
from __future__ import annotations

import re

COLOUR = r"(?:\x1b|\\{1,16}(?:u001b|x1b|033|e))\[[\d;]{0,12}m"
GAP = rf"(?:[ \t]|\\{{1,16}}t|{COLOUR})"
BREAK = r"(?:[\n\r]|\\{1,16}[nr])"
SPACE = rf"(?:\s|\\{{1,16}}[nrt]|{COLOUR})"
QUOTE = r"\\{0,16}[\"'`]"
TO_QUOTE = rf"(?=[bfruNE@]{{0,2}}{QUOTE})"
CLOSE = rf"(?:{QUOTE}|\*\*|[\])]){{0,3}}"  # behind a name: its quote, its index, bold in Markdown

# A text in quotes: groups 1 and 2 hold the quote and the text, or 3 and 4 when the quote is escaped.
QUOTED = re.compile(
    r"[bfruLRNE@$]{0,2}(?:([\"'`])((?:\\.|(?!\1)[^\\\n\r])*)\1"
    r"|(\\{1,16}[\"'`])([^\n\r]*?)\3)")
LINE_BREAK = re.compile(BREAK)
