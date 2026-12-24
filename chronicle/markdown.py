"""Text as Markdown that a reader shows as it was written: no hidden link, image, tag, emphasis or block comes of it."""
from __future__ import annotations

import re

_CONTROL = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029\U000e0000-\U000e007f]+")
_CODE_SPAN = r"(?<!`)(?P<ticks>`+)(?!`).+?(?<!`)(?P=ticks)(?!`)"
_IN_ADDRESS = r"[\w!#-'*-/:;=?@[\]^{}~]"
_PAIR = rf"\({_IN_ADDRESS}*\)"
_ADDRESS = (r"(?<![A-Za-z])(?=(?P<word>(?i:(?:https?|ftp)://|www\.)\S{,2000}))(?:(?i:www)"
            rf"|(?P<link>(?:{_IN_ADDRESS}|{_PAIR})*(?:[^\W_]|[#$%&+/=@^-]|{_PAIR})))")  # without the punctuation behind it
# Only where they mean something: * and < between spaces, _ inside a word and ~ before one are left as they are.
_MARK = re.compile(r"[\\`\[\]]|\*(?!\s)|(?<!\s)\*|~(?=~)|(?<=\S)~|(?<![^\W_])_|_(?![^\W_])|<(?=[A-Za-z/!?])|&(?=#?\w+;)|(?<=\s)#(?=#*\Z)")
_NOT_BARE = re.compile(rf"{_MARK.pattern}|[>|]")
_MEANING = re.compile(f"{_CODE_SPAN}|{_ADDRESS}|{_MARK.pattern}")
_LIST_NUMBER = re.compile(r"\A(\d+)(?=[.)](?:\s|$))")
_BLOCK_START = re.compile(r"\A(?=[#>+=|-])")


def one_line(text: str) -> str:
    return " ".join(_CONTROL.sub(" ", text).split())


def prose(text: str) -> str:
    """A text on one line, in which only `code` and addresses keep their meaning."""
    line = _MEANING.sub(_as_written, one_line(text))
    return _LIST_NUMBER.sub(r"\1\\", _BLOCK_START.sub(r"\\", line))


def code(text: str) -> str:
    """Any text as inline code."""
    text = one_line(text)
    fence = "`" * (max(map(len, re.findall("`+", text)), default=0) + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{pad}{text}{pad}{fence}"
def _as_written(found: re.Match) -> str:
    if found["ticks"]:
        return found[0]
    if not found["word"]:
        return f"\\{found[0]}"
    # Many readers make a link of a bare address, and take a backslash in it or behind it for a part of it.
    if not _NOT_BARE.search(found["word"]):
        return found[0]
    return f"<{found[0]}>" if found["link"] else f"{found[0]}\\"


