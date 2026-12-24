"""Text as Markdown that a reader shows as it was written: no hidden link, image, tag, emphasis or block comes of it."""
from __future__ import annotations

import re

_CONTROL = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029\U000e0000-\U000e007f]+")
_CODE_SPAN = re.compile(r"(`+)(?!`)(.+?)(?<!`)\1(?!`)")
# Only where they mean something: * and < between spaces, _ inside a word and ~ before one are left as they are.
_MARKS = re.compile(r"[\\`\[\]]|\*(?=\S)|(?<=\S)\*|~(?=~)|(?<=\S)~|(?<![^\W_])_|_(?![^\W_])|<(?=[A-Za-z/!?])|&(?=#?\w+;)")
_LIST_NUMBER = re.compile(r"\A(\d+)(?=[.)](?:\s|$))")
_BLOCK_START = re.compile(r"\A(?=[#>+=|-])")


def one_line(text: str) -> str:
    return " ".join(_CONTROL.sub(" ", text).split())


def prose(text: str) -> str:
    """A text on one line, in which only `code` keeps its meaning."""
    parts, end, text = [], 0, one_line(text)
    for code_span in _CODE_SPAN.finditer(text):
        parts += [_MARKS.sub(r"\\\g<0>", text[end:code_span.start()]), code_span[0]]
        end = code_span.end()
    line = "".join((*parts, _MARKS.sub(r"\\\g<0>", text[end:])))
    return _LIST_NUMBER.sub(r"\1\\", _BLOCK_START.sub(r"\\", line))


def code(text: str) -> str:
    """Any text as inline code."""
    text = one_line(text)
    fence = "`" * (max(map(len, re.findall("`+", text)), default=0) + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{pad}{text}{pad}{fence}"
