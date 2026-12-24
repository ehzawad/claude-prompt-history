"""Text as Markdown that a reader shows as it was written: no hidden link, image, tag, emphasis or block comes of it."""
from __future__ import annotations

import re
import unicodedata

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
_WRITTEN = re.compile(rf"{_CODE_SPAN}|<(?P<address>(?i:https?|ftp)://[^\s<>]*)>|\\(?P<sign>.)|\[(?P<label>[^]\\]+)\]\([^)]*\)|\*\*")
_LIST_NUMBER = re.compile(r"\A(\d+)(?=[.)](?:\s|$))")
_BLOCK_START = re.compile(r"\A(?=[#>+=|-])")
_ENDS = re.compile(r"FULL STOP|QUESTION MARK|EXCLAMATION|INTERROBANG|ELLIPSIS|DANDA|\bSHAD\b|SIGN (?:KHAN|SECTION)|MUCAAD|CHEIKHEI")
_FULL_STOPS = {  # of scripts that have their own, by the first word of the names of their letters; Thai and Lao have none
    **dict.fromkeys(("CJK", "HIRAGANA", "KATAKANA", "IDEOGRAPHIC", "BOPOMOFO"), "。"), "THAI": "", "LAO": "",
    **dict.fromkeys(("DEVANAGARI", "BENGALI", "GURMUKHI", "ORIYA"), "।"), "ARMENIAN": "։", "ETHIOPIC": "።", "KHMER": "។",
    "MYANMAR": "။", "TIBETAN": "།",
}
_QUOTED = re.compile("[\"“”„«‘'「『].+?[\"“”»’'」』]")


def one_line(text: str) -> str:
    return " ".join(_CONTROL.sub(" ", text).split())


def sentence(text: str) -> str:
    """The text with the full stop of its script, unless it has an end of its own, perhaps before a bracket or quotation mark."""
    last = next((sign for sign in reversed(text) if sign not in " \"'*_" and unicodedata.category(sign) not in ("Pe", "Pf", "Pi")), "")
    if last and _ENDS.search(unicodedata.name(last, "")):
        return text
    return text + _full_stop(re.sub(_CODE_SPAN, " ", text))


def _full_stop(text: str) -> str:
    """That of the language of a text. Names and commands have Latin letters in every language, so a few such words do not count."""
    unquoted = _QUOTED.sub(" ", text)
    letters = [*filter(str.isalpha, unquoted)] or [*filter(str.isalpha, text)]
    stops = [stop for stop in map(_own_stop, letters) if stop is not None]
    words = [word for place, word in enumerate(re.findall(r"[^\s,;:()]+", unquoted))
             if word.isalpha() and _own_stop(word[0]) is None and word[place == 0:] == word[place == 0:].lower()]
    if not stops or _own_stop(letters[0]) is None and len(words) > max(2, len(stops)):
        return "."
    return stops[0]


def _own_stop(letter: str) -> str | None:
    return _FULL_STOPS.get(re.split("[ -]", unicodedata.name(letter, "-"))[0])


def prose(text: str) -> str:
    """A text on one line, in which only `code` and addresses keep their meaning."""
    line = _MEANING.sub(_as_written, one_line(text))
    return _LIST_NUMBER.sub(r"\1\\", _BLOCK_START.sub(r"\\", line))


def _as_written(found: re.Match) -> str:
    if found["ticks"]:
        return found[0]
    if not found["word"]:
        return f"\\{found[0]}"
    # Many readers make a link of a bare address, and take a backslash in it or behind it for a part of it.
    if not _NOT_BARE.search(found["word"]):
        return found[0]
    return f"<{found[0]}>" if found["link"] else f"{found[0]}\\"


def code(text: str) -> str:
    """Any text as inline code."""
    text = one_line(text)
    fence = "`" * (max(map(len, re.findall("`+", text)), default=0) + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def unmarked(line: str, ticks: bool = True) -> str:
    """A line of the Markdown that `prose`, `code` and summary.render make, as it reads without the marks; `ticks` keeps those of code."""
    def shown(found: re.Match) -> str:
        if found["ticks"]:
            return found[0] if ticks else found[0].strip("`").strip()
        return found["address"] or found["sign"] or found["label"] or ""
    return _WRITTEN.sub(shown, line)
