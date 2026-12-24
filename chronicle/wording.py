"""Numbers in sentences."""
from __future__ import annotations


def many(count: int, one: str, several: str = "") -> str:
    """"1 step" or "2 steps"; `several` is for a word that takes more than an s."""
    return f"{count:,} {one if count == 1 else several or f'{one}s'}"
