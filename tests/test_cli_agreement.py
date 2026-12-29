"""What one output says about a session, all others say too: `list`, `show`, summary.md, the page and what Claude gets."""
import html
import json
import re
import shutil

import pytest

from tests.support.sessions import call, everything
from tests.support.shell import Shell


@pytest.fixture
def shell(tmp_path):
    return Shell(tmp_path)


def said(done) -> str:
    return " ".join((done.out + done.err).split())


def stored(shell, session):
    directory, = shell.chronicle.glob(f"sessions/*/{session.id}")
    return directory


def page(shell, session) -> str:
    """The words of the page that stand there without a script."""
    source = re.sub(r"<(style|script)\b.*?</\1>", "", (stored(shell, session) / "detail.html").read_text(), flags=re.S)
    return " ".join(html.unescape(re.sub(r"<[^>]*>", " ", source)).split())


def test_a_denied_call_is_no_failed_one(shell):
    session = shell.settle(everything(shell.home))
    shell.session("/work/garden", seed=2)
    shell("process", "--no-summaries")
    shell("list")
    assert "Tool calls 29 1 failed 1 denied" in page(shell, session)
    assert "29 tool calls, 1 of them failed, 1 denied |" in (stored(shell, session) / "summary.md").read_text()
    assert "29 tool calls, 1 of them failed, 1 denied" in said(shell("show", session.id))
    compared = shell("show", session.id, "--diff", "which seeds").out
    assert re.search(r"^\* Failed calls +1 +-$", compared, re.M) and re.search(r"^\* Denied calls +1 +-$", compared, re.M)


def test_a_count_of_lines_that_is_only_the_least_is_never_told_as_exact(shell):
    session = shell.home.session()
    session.main.prompt("Rename the beds")
    for tool, given in (("Edit", {"file_path": "/work/garden/beds.py", "old_string": "a", "new_string": "b"}),
                        ("Edit", {"file_path": "/work/garden/beds.py", "old_string": "a", "new_string": "b", "replace_all": True}),
                        ("NotebookEdit", {"notebook_path": "/work/garden/plan.ipynb", "new_source": "x"})):
        made, = session.main.reply(call(tool, **given))
        session.main.result(made, "The file has been updated")
    session.main.reply("Renamed.")
    shell.settle(session)
    shell.session("/work/garden", seed=2)
    shell("process", "--no-summaries")
    shown, words = said(shell("show", session.id)), page(shell, session)
    written = (stored(shell, session) / "summary.md").read_text()
    assert "Files changed 2 +1 −1 or more" in words and "/work/garden/beds.py +1 −1 or more" in words
    assert "/work/garden/plan.ipynb not recorded" in words and "+0 −0" not in words
    assert "| Files changed | 2, lines +1 −1 or more |" in written and "\n- `beds.py` +1 −1 or more\n- `plan.ipynb`\n" in written
    assert "Files changed 2, lines +1 −1 or more" in shown and "- `beds.py` +1 −1 or more - `plan.ipynb` " in shown
    assert re.search(r"^\* Lines +\+1 −1 or more +-$", shell("show", session.id, "--diff", "which seeds").out, re.M)
    shell("process")
    told = next(one["prompt"] for one in shell.claude.calls if "Rename the beds" in one["prompt"])
    assert "beds.py (changed, +1 −1 or more); plan.ipynb (changed)\n" in told
    shell("insight")
    assert '"Lines added and removed","value":"+1 −1 or more"' in shell.claude.calls[-1]["prompt"].replace('": "', '":"').replace('", "', '","')
    charts = (shell.chronicle / "stories/insight.html").read_text()
    assert "lines +1 −1 or more" in charts and "+0 −0" not in charts


def test_a_session_that_moved_into_a_worktree_stays_in_one_project(shell):
    session = shell.session("/work/garden")
    shell("process", "--no-summaries")
    tree = "/work/garden/.claude/worktrees/blue"
    moved = shell.home.projects / "-work-garden--claude-worktrees-blue"
    moved.mkdir()
    session.main.path = shutil.move(session.main.path, moved / session.main.path.name)
    text = session.main.path.read_text()
    session.main.prompt("And onions?")
    session.main.reply("Red ones.")
    session.main.path.write_text(text + session.main.path.read_text().removeprefix(text).replace('"cwd":"/work/garden"', f'"cwd":"{tree}"'))
    shell.settle(session)
    shell("process")
    assert "Red ones." in page(shell, session) and "Project folder -work-garden " in page(shell, session)
    assert json.loads((stored(shell, session) / "summary.json").read_text())["project"] == "-work-garden"
    assert stored(shell, session).parent.name == "garden"
    assert "Folder /work/garden and 1 more " in said(shell("show", session.id))
    assert re.search(r"^ +1 .+ garden +yes ", shell("list", "--project", "garden").out, re.M)


def test_a_session_has_the_title_of_its_summary_as_well(shell):
    pruned, other = shell.session("/work/garden", "Prune the roses"), shell.session("/work/garden", "Prune the thorny hedge")
    shell("process", "--no-summaries")
    shell.claude.answer = {"title": "Cutting back thorny shrubs", "outcome": "Done.", "what_happened": [], "decisions": [], "open_items": []}
    assert "Cutting back thorny shrubs" in shell("process", "--session", pruned.id).out
    for words in ("Cutting shrubs", "Prune the roses"):
        assert pruned.id in shell("show", words).out, words
    several = shell("open", "thorny")
    assert several.code == 2 and "fits 2 sessions" in several.err and pruned.id[:8] in several.err and other.id[:8] in several.err


def test_a_session_without_a_folder_has_the_project_name_of_its_neighbours(shell):
    empty = shell.home.session(project="-work-garden")
    empty.main.note("mode", mode="normal")
    empty.main.note("last-prompt", leafUuid=None)
    shell.settle(empty, hours=30)
    other = shell.session("/work/garden")
    assert re.findall(r"  (\S*garden) \(new\)$", shell("process", "--dry-run").out, re.M) == ["garden", "garden"]
    assert "new: " in shell("process", "--no-summaries").out
    assert re.findall(r" (\S*garden) +", shell("list").out) == ["garden", "garden"]
    assert f"garden: Session {empty.id[:8]}" in shell("delete", empty.id, "--yes").out
    assert re.search(rf"^  {empty.id[:8]}  .+  garden$", shell("restore").out, re.M)
    shell("delete", other.id, "--yes")
    assert re.findall(r"  (\S*garden)$", shell("restore").out, re.M) == ["garden", "garden"]
