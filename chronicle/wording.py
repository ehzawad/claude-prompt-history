"""Numbers in sentences, and texts in places that are too small for them."""
from __future__ import annotations


def many(count: int, one: str, several: str = "") -> str:
    """"1 step" or "2 steps"; `several` is for a word that takes more than an s."""
    return f"{count:,} {one if count == 1 else several or f'{one}s'}"


def size(count: int) -> str:
    return f"{count / 1e6:,.1f} MB" if count >= 100_000 else f"{count / 1e3:,.1f} kB"


def short(text: str, limit: int) -> str:
    """The text on one line, or its start with an ellipsis."""
    line = " ".join(text[:limit * 4].split())
    return line if len(line) <= limit else line[:limit - 1].rstrip() + "…"
