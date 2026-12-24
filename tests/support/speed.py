"""Whether work grows no faster than its input, on a slow computer as on a fast one."""
import time
from collections.abc import Callable


def assert_linear(work: Callable[[str], object], text: str, most: float = 30) -> None:
    """Twice the text takes at most about three times the time, and no text takes minutes."""
    quarter = len(text) // 4
    for _ in range(4):  # a busy computer may double the time of either
        half, whole = _seconds(work, text[:quarter] + text[-quarter:]), _seconds(work, text)
        if whole < 3 * half + 0.1:
            break
    assert whole < 3 * half + 0.1 and whole < most


def _seconds(work: Callable[[str], object], text: str) -> float:
    start = time.process_time()
    work(text)
    return time.process_time() - start
