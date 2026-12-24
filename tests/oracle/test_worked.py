"""How many lines of a file the oracle takes for changed where it was changed in several worktrees."""

from __future__ import annotations

from collections import Counter

import pytest

from worked import Change, in_all

MAIN, NORTH, SOUTH = "/garden/a", "/garden/.claude/worktrees/north/a", "/garden/.claude/worktrees/south/a"
DIG, RAKE = ["+dig", "+}", "+"], ["+rake", "+}", "+"]


@pytest.mark.parametrize("changes, total", [
    ([(NORTH, DIG), (SOUTH, RAKE)], (6, 0, True)),
    ([(NORTH, DIG), (SOUTH, RAKE), (MAIN, "merge", DIG + RAKE)], (6, 0, True)),
    ([(NORTH, DIG), (MAIN, "merge", DIG), (SOUTH, "merge", DIG), (SOUTH, RAKE), (MAIN, "merge", RAKE)], (6, 0, True)),
    ([(NORTH, DIG), (NORTH, ["-dig", "+dig deep"]), (MAIN, "merge", ["+dig deep", "+}", "+"])], (4, 1, True)),
    ([(MAIN, DIG), (NORTH, DIG)], (6, 0, True)),
    ([(NORTH, DIG), (MAIN, "sed", RAKE)], (4, 0, False)),
    ([(NORTH, DIG), (MAIN, "merge", None)], (3, 0, False)),
    ([(MAIN, "sed", DIG), (MAIN, "sed", DIG)], (6, 0, True)),
])
def test_a_merge_is_no_second_change(changes, total):
    assert in_all([Change(path, None if lines is None else [Counter(lines)], "", bool(command))
                   for path, *command, lines in changes]) == total
