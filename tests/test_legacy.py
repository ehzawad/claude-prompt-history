"""Data of 0.12.x is read as it is, and nothing in it ever changes."""
import subprocess
import sys

import pytest

from chronicle import deletions, legacy, paths
from tests.support.notes import Project, tree

GARDEN = "-home-kim-garden"


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CHRONICLE_HOME", str(tmp_path / "chronicle"))
    return tmp_path / "chronicle"


@pytest.fixture
def garden():
    return Project(GARDEN)


def test_a_session_is_listed_with_what_the_file_says(garden):
    first = garden.add_old(1)
    second = garden.add_old(2, "Plant <beans>")
    shed = Project("-home-kim-shed").add_old(1.5)
    assert [old.id for old in legacy.sessions()] == [second, shed, first]
    old = legacy.sessions(GARDEN)[-1]
    assert (old.id, old.project, old.title, old.started, old.directory, old.turns) == (
        first, GARDEN, "Dig a bed", "2031-03-02T10:00:00Z", "/home/kim/garden", 12)
    assert [old.id for old in legacy.sessions(GARDEN)] == [second, first]
    assert legacy.sessions("-home-kim") == []


def test_no_data_at_all():
    assert legacy.sessions() == legacy.find("beans") == legacy.search("beans") == []


def test_what_1_0_holds_is_not_shown_twice(garden):
    whole, short, other = garden.add_old(1), garden.add_old(2, whole_id=False), garden.add_old(3)
    for session in (whole, short):
        directory = paths.make_dir(paths.sessions_dir() / "-home-kim-elsewhere" / session)
        assert len(legacy.sessions()) == 3 - (session == short)  # a directory without a record holds nothing yet
        (directory / paths.RECORD_NAME).write_text("invented")
    assert [old.id for old in legacy.sessions()] == [other]
    assert [old.id for old in legacy.sessions(covered=True)] == [other, short, whole]


def test_another_session_with_the_same_first_letters_stays(garden):
    session = garden.add_old(1)
    paths.make_dir(paths.sessions_dir() / GARDEN / f"{session[:8]}-0000-4000-8000-000000000000")
    (paths.sessions_dir() / GARDEN / f"{session[:8]}-0000-4000-8000-000000000000" / paths.RECORD_NAME).write_text("invented")
    assert [old.id for old in legacy.sessions()] == [session]


def test_what_the_user_deleted_is_never_shown(garden):
    gone, stays = garden.add_old(1), garden.add_old(2)
    deletions.mark(gone)
    assert [old.id for old in legacy.sessions(covered=True)] == [old.id for old in legacy.sessions()] == [stays]
    assert legacy.search("lawn")[0].session_id == stays


def test_a_session_that_was_restored_does_not_hide_its_old_entry(garden):
    old = garden.add_old(1, whole_id=False)
    whole = f"{old[:8]}-1111-4111-8111-111111111111"
    deletions.mark(whole)
    assert legacy.sessions(covered=True) == []
    deletions.undo(whole)
    assert [one.id for one in legacy.sessions(covered=True)] == [old[:8]]


def test_find_by_id_or_by_title(garden):
    beans, bed = garden.add_old(1, "Plant beans", whole_id=False), garden.add_old(2)
    assert [old.title for old in legacy.find(beans[:5])] == ["Plant beans"]
    assert [old.title for old in legacy.find(beans)] == ["Plant beans"]  # more than 0.12 noted
    assert [old.id for old in legacy.find(bed[:13].upper())] == [bed]
    assert [old.title for old in legacy.find("BED dig")] == ["Dig a bed"]
    assert legacy.find("") == legacy.find(" ") == legacy.find("abc") == legacy.find("0000") == []


def test_search_reads_the_whole_file(garden):
    first, second = garden.add_old(1), garden.add_old(2, "Plant beans", written="## Summary\n\nNothing (yet).\n")
    hit, = legacy.search("SPADE lawn")
    assert (hit.session_id, hit.project, hit.title, hit.kind, hit.at) == (first, GARDEN, "Dig a bed", "0.12", "2031-03-02T10:00:00Z")
    assert hit.in_session == 2 and "Then the spade broke." in hit.snippet and "\n" not in hit.snippet
    assert [hit.session_id for hit in legacy.search('"dig the new bed"')] == [second, first]  # a prompt
    assert [hit.session_id for hit in legacy.search("(yet)")] == [second]
    assert legacy.search('"new the dig"') == legacy.search("") == legacy.search("beans", "-home-kim-shed") == []


def test_the_text_is_the_file(garden):
    garden.add_old(1)
    old, = legacy.sessions()
    assert legacy.text(old) == old.path.read_text("utf-8")


def test_only_what_the_old_version_made_an_entity_is_turned_back(garden):
    garden.add_old(1, "Show &lt;details&gt; and &lt;!-- as &lt;b&gt;")
    old, = legacy.sessions()
    log = "````\nprintf '&lt;details&gt; &amp;nbsp;'\n````\n"
    content = old.path.read_text("utf-8").replace("## Turn-by-turn log\n\n", f"## Turn-by-turn log\n\noutput: a &lt; b &amp;&amp; &amp;lt;\n\n{log}")
    old.path.write_text(content, "utf-8")
    old, = legacy.sessions()
    assert old.title == "Show <details> and <!-- as &lt;b&gt;"  # the last one Claude wrote itself
    told = legacy.text(old)
    assert f"# {old.title}\n" in told and f"\noutput: a < b && &lt;\n\n{log}" in told
    assert [bool(legacy.search(wanted)) for wanted in ('"b && &lt;"', "&nbsp;")] == [True, False]


def test_a_block_of_code_right_behind_a_label_hides_its_own_headings_only(garden):
    garden.add_old(1, written="## Key decisions\n\n### Log\n**Context**: ```sh\n### Not this\n```\n**Rationale**: Short\n\n"
                              "### Name `a`\n**Rationale**: ~~~\n## Nor this\n~~~\n\n## Open questions\n\n- ```\n- one\n```\n- two\n- ```\nnever closed\n\n"
                              "- three\n\n")
    told = legacy.digest(legacy.sessions()[0])
    assert [one["what"] for one in told["decisions"]] == ["Log", "Name `a`"] and told["decisions"][1]["why"] == "~~~ ## Nor this ~~~"
    assert told["open_items"] == ["``` - one ```", "two", "``` never closed", "three"]


def test_headings_that_claude_quotes_in_a_block_of_code_do_not_end_what_it_wrote(garden):
    garden.add_old(1, written="## Key decisions\n\n### Fold the log\n**Rationale**: It writes\n\n```\n## Turn-by-turn log\n\n"
                              "<details><summary>User prompts (verbatim)</summary>\n```\n\n### Number the prompts\n**Rationale**: Short\n\n"
                              "## Open questions\n\n- Which beans?\n")
    old, = legacy.sessions()
    told = legacy.digest(old)
    assert [one["what"] for one in told["decisions"]] == ["Fold the log", "Number the prompts"] and told["open_items"] == ["Which beans?"]
    assert "quoted here" not in legacy.written(old) and legacy.text(old) == old.path.read_text("utf-8")


HEADING = "\n## Turn-by-turn log\n"
LOGS = {  # as the versions wrote them, from a text that somebody said
    "0.12": lambda said: f"### Turn index\n\n- `T001` · 10:00:00 · USER #1 — x\n\n### Full chronological log\n\n<details><summary>x</summary>\n\n"
                         f"T001 · [10:00:00] · USER #1\n\n`````\n{said}\n`````\n\n</details>\n",
    "0.10": lambda said: f"\n[10:00:00] USER #1:\n  Print it\n\n[10:00:05] TOOL OUTPUT:\n`````\n{said}\n`````\n",
    "0.9": lambda said: "````\n\n[10:00:00] USER #1:\n  " + said.replace("\n", "\n  ") + "\n````\n",
    "other": lambda said: f"### Full chronological log\n\n`````\n{said}\n`````\n"}


@pytest.mark.parametrize("version", LOGS)
@pytest.mark.parametrize("said", [f"# Old notes\n{HEADING}", f"# Old notes\n{HEADING}\n{LOGS['0.12']('a')}", "Dig", "```\nnever closed\n\n"])
@pytest.mark.parametrize("asked", ["Which line opens the block? ```", "Which ends it? ``` ## Turn-by-turn log ```",
                                   "Which ends it? ``` ## Turn-by-turn log ``` Or this? ```"])
def test_what_claude_wrote_ends_where_the_log_begins(garden, version, said, asked):
    """Claude left a block of code open or quoted the heading in one, and the log tells of a file with that heading."""
    garden.add_old(1, written="## Open questions\n\n- " + asked.replace(" ``` ", "\n```\n").replace(" ```", "\n```") + "\n")
    path = legacy.sessions()[0].path
    head, _, end = path.read_text("utf-8").rpartition("\n---\n")
    path.write_text(f"{head[:head.rindex(HEADING)]}{HEADING}\n{LOGS[version](said)}\n---\n{end}", "utf-8")
    old, = legacy.sessions()
    assert legacy.digest(old)["open_items"] == [asked]
    assert legacy.written(old).endswith(asked.split()[-1]) and legacy.text(old) == path.read_text("utf-8")


def test_the_notes_have_the_names_of_a_summary(garden):
    garden.add_old(1, "Dig &lt;details&gt; bed")
    assert legacy.digest(legacy.sessions()[0]) == {
        "title": "Dig <details> bed", "outcome": "The bed is dug. It is two metres long.",
        "what_happened": ["First the lawn was cut away.", "Then the spade broke.", "Problem: The spade broke Solution: Borrow one"],
        "decisions": [{"what": "Dig by hand", "why": "A digger would crush the roots.", "alternatives": ["Rent a digger"]},
                      {"what": "Fence the bed (deferred)", "why": None, "alternatives": []}],
        "open_items": ["Which beans?", "How deep?", "The fence"]}


@pytest.mark.parametrize("content", ["", "\n\n\n", "# \n", "no header\n", "**Session**: x\n" * 5, "\udcff\udcfe\x00# x", "# T\n\n**Session**: "])
def test_a_damaged_file_is_still_listed(garden, content):
    session = garden.add_old(1)
    path = legacy.sessions()[0].path
    path.write_bytes(content.encode("utf-8", "surrogateescape"))
    old, = legacy.sessions()
    assert (old.id, old.started, old.turns) == (session, "2031-03-02T10:00:00Z", 0)
    assert legacy.digest(old)["decisions"] == [] and isinstance(legacy.text(old), str)


def test_a_file_without_a_date_and_files_that_are_not_sessions(garden):
    garden.add_old(1)
    path = legacy.sessions()[0].path
    path.rename(path.with_name("unknown_1a2b3c4d.md"))
    path.with_name("notes.md").write_text("mine")
    path.with_name("unknown_1a2b3c4d.md").write_text("# T\n\n**Session**: 1a2b3c4d | **Date**: unknown | **Branch**:  | **Turns**: 0\n")
    old, = legacy.sessions()
    assert (old.id, old.title, old.started, old.directory) == ("1a2b3c4d", "T", "", "")


def test_nothing_changes(garden, home):
    for day in range(3):
        garden.add_old(day)
    (home / "projects" / "home-kim-garden" / "chronicle.md").write_text("# Chronicle: garden\n")
    before = tree(home)
    old = legacy.sessions(covered=True)[0]
    for use in (lambda: legacy.sessions(GARDEN), lambda: legacy.find("bed"), lambda: legacy.search("bed"), lambda: legacy.text(old),
                lambda: legacy.digest(old)):
        use()
        assert tree(home) == before


def test_no_file_is_opened_for_writing(garden, home):
    garden.add_old(1)
    watched = """if 1:
        import os, sys
        def watch(event, given):
            if event == "open" and given[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
                raise SystemExit(f"opened for writing: {given}")
            if event.split(".")[0] in ("shutil", "tempfile") or event in ("os.remove", "os.rename", "os.mkdir", "os.utime", "os.chmod"):
                raise SystemExit(f"{event} {given}")
        from chronicle import legacy
        sys.addaudithook(watch)
        old, = legacy.sessions()
        assert legacy.find("bed") and legacy.search("bed") and legacy.text(old) and legacy.digest(old)["outcome"]
        """
    done = subprocess.run([sys.executable, "-c", watched], capture_output=True, text=True)
    assert (done.returncode, done.stderr) == (0, "")


def test_a_file_that_cannot_be_read_hides_no_other(garden, capsys):
    session, gone = garden.add_old(1), garden.add_old(2, "Mow the lawn")
    (paths.home() / ".processed/a-folder").mkdir()
    (paths.home() / ".processed/dangling").symlink_to("nowhere")
    found = legacy.by_id()
    found[gone].path.unlink()  # after it was found
    assert legacy.text(found[gone]) == legacy.written(found[gone]) == legacy.digest(found[gone])["outcome"] == ""
    found[gone].path.symlink_to("nowhere")
    for _ in range(2):
        assert [old.id for old in legacy.sessions()] == [hit.session_id for hit in legacy.search("dig")] == [session]
    said = capsys.readouterr().err.splitlines()
    assert len(said) == len(set(said)) and all("one file of Chronicle 0.12 cannot be read: " in line for line in said if line[0] != " ")


def test_accents_are_found_in_either_form(garden):
    session = garden.add_old(1, "Open the cafe\u0301")
    for wanted in ("caf\u00e9", "cafe\u0301", '"the  CAF\u00c9"'):
        assert [hit.session_id for hit in legacy.search(wanted)] == [old.id for old in legacy.find(wanted.strip('"'))] == [session]
