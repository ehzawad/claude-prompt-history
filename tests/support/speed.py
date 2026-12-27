"""Whether work grows no faster than its input, on a slow computer as on a fast one."""
import math
import time
from collections.abc import Callable


def assert_linear(work: Callable[[str], object], text: str, most: float = 30) -> None:
    """Twice the text takes at most about three times the time, and no text takes minutes."""
    quarter, half, whole = len(text) // 4, math.inf, math.inf
    for _ in range(8):  # a busy computer can only make either slower, so the fastest of each counts
        half, whole = min(half, _seconds(work, text[:quarter] + text[-quarter:])), min(whole, _seconds(work, text))
        if whole < 3 * half + 0.1:
            break
    assert whole < min(3 * half + 0.1, most), f"half of it took {half:.2f} s, all of it {whole:.2f} s"


def _seconds(work: Callable[[str], object], text: str) -> float:
    start = time.process_time()
    work(text)
    return time.process_time() - start
