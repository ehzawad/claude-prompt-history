"""What a shell command line runs."""
import itertools

import pytest

from chronicle.shell import commands


def ran(line):
    return [one.words for one in commands(line)]


@pytest.mark.parametrize("line, words", [
    ("dig bed | grep -E 'a|water|b'; echo done", [["dig", "bed"], ["grep", "-E", "a|water|b"], ["echo", "done"]]),
    ('WET="very wet" DRY=1 water "north bed"', [["water", "north bed"]]),
    ("water north\\ bed $'a\\nb' \"say \\\"hi\\\"\"", [["water", "north bed", "a\nb", 'say "hi"']]),
    ("dig \\\n  deep # water\nrake", [["dig", "deep"], ["rake"]]),
    ("python - <<'EOF'\nwater | dig\nEOF\nrake", [["python", "-"], ["rake"]]),
    ("cat <<-A > x && dig\n\twater\n\tA\nrake", [["cat"], ["dig"], ["rake"]]),
    ("if dry; then water; else rake; fi && dig", [["dry"], ["water"], ["rake"], ["dig"]]),
    ("(cd bed && water) & { dig; }", [["cd", "bed"], ["water"], ["dig"]]),
    ("case $x in wet|water) dig;; *) rake;; esac", [["case", "$x", "in", "wet"], ["dig"], ["rake"]]),
    ("[[ $x == (a|b) && c ]] || water", [["[[ $x == (a|b) && c ]]"], ["water"]]),
    ("wet=$(water | tail -1); echo \"$wet\"", [["water"], ["tail", "-1"], ["echo", "$(water | tail -1)"]]),
    ("echo $((1 + 2)) `water`", [["water"], ["echo", "$((1 + 2))", "`water`"]]),
    ("diff <(water) <<< dig 2>&1 >log", [["water"], ["diff", "<(water)"]]),
    ('RUN="water --deep"; $RUN "$BED" ${RUN}', [["water", "--deep", "$BED", "water --deep"]]),
    ("cost='$5'; pay \"$cost\" '$cost'", [["pay", "$5", "$cost"]]),
    ('dig -m "$(cat <<\'EOF\'\nPlant (beans)\n\nIn "rows"\nEOF\n)" bed', [["dig", "-m", 'Plant (beans)\n\nIn "rows"', "bed"]]),
    ('w() { local m="$1"; shift; water -m "$m" -- "$@"; }\nw "a b" x y; w c', [
        ["water", "-m", "a b", "--", "x", "y"], ["water", "-m", "c", "--"]]),
    ("function w { dig; }; w", [["dig"]]),
    ("water() { command water; }; water", [["command", "water"]]),
])
def test_the_commands_of_a_line(line, words):
    assert ran(line) == words


@pytest.mark.parametrize("line, decides", [
    ("dig && water", True), ("water && dig | tail", True), ("(water) && dig", True), ("water\n", True),
    ("water | tail", False), ("water; dig", False), ("water || true", False), ("water &", False),
    ("{ water; } | tail", False), ("for x in a b; do water; done", False), ("x=$(water)", False),
])
def test_whether_the_line_can_succeed_without_a_command(line, decides):
    assert next(one.decides for one in commands(line) if one.words == ["water"]) is decides


@pytest.mark.parametrize("line, hidden", [
    ("water", ""), ("water > log", "1"), ("water 2>/dev/null", "2"), ("water &> log", "12"), ("water > log 2>&1", "12"),
    ("water 2>&1 > log", "1"), ("water | tail", "1"), ("water 2>&1 | tail", "12"), ("water |& tail", "12"),
    ("(dig; water) | tail", "1"), ("{ water; dig; } > log", "1"), ("water >&2", ""), ("x=$(water 2>&1)", "12"),
    ("water > /dev/stderr", ""), ("w() { water; }; w | tail", "1"),
])
def test_where_the_output_of_a_command_goes(line, hidden):
    one = next(one for one in commands(line) if one.words == ["water"])
    assert "".join(stream for stream in "12" if one.hides(stream)) == hidden


def test_what_a_heredoc_gives_to_read():
    first, second = commands("a <<X && b <<'Y'\none\nX\ntwo\n\nthree\nY")
    assert (first.text, second.text) == ("one", "two\n\nthree")


def test_only_blanks_and_line_ends_separate_words():
    others = [chr(code) for code in range(1, 0x3100) if chr(code).isspace() and chr(code) not in " \t\r\n"]
    assert len(others) > 15
    assert [ran(f"water{one}bed {one}") for one in others] == [[[f"water{one}bed", one]] for one in others]


def test_every_short_line_is_read_to_its_end():
    signs = [*" \t\n'\"\\$`<>;&|()#{}=[-", "\u2028", "a"]
    for one in itertools.product(signs, repeat=3):
        commands("".join(one))


@pytest.mark.parametrize("line", [
    "", "'", '"', "`", "$", "\\", "<<", "<<E", "((", "))", "$(", "${", "a=(", "{", "}", "done", "|", "&& ;; ;", "function", "()", "[[ a",
    *(piece * 20_000 for piece in ("$(", "`$(", '"$(', "((", "{ ", "a=(", "[[ ", "$((a ", "<<E ", "if ", "a;", "x\n", "\\")),
    ":(){ :|:& };:", "a(){ b;b;}; b(){ a;a;}; a",
])
def test_no_line_is_too_odd(line):
    assert len(commands(line)) <= 20_001
