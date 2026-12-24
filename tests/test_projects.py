"""How a person names a project, tried on the rule alone: what a word or a path means, and what a project is called."""
import unicodedata

import pytest

from chronicle import paths, projects
from chronicle.projects import NO, PART, WHOLE

SRC = "/home/dana/src"
FOLDERS = [f"{SRC}/garden", f"{SRC}/garden/.claude/worktrees/beds", "/home/dana/notes - old/x", f"{SRC}/cellar", f"{SRC}/api"]


LONG = "/work/" + "a" * 220


def by_an_older_claude_code(folder):
    """The name of a project with a long folder as it was made with a hash that nobody told us."""
    return paths.project_of(folder)[:paths.PROJECT_LENGTH] + "-1x2y3z4a5b6c"


NAME, OLDER = paths.project_of(LONG), by_an_older_claude_code(LONG)


def left_out(entry, *folders):
    """Which of these folders an entry leaves out."""
    return [folder for folder in folders if projects.leaves_out([entry], projects.places([paths.project_of(folder)], [folder]))]


@pytest.fixture(autouse=True)
def home(monkeypatch):
    monkeypatch.setenv("HOME", "/home/dana")


@pytest.mark.parametrize("name", ["家", "é", "仕事", "家計簿", "сад", "C#", "R&D", "x_y", "🚀", "my_api", "secret notes"])
def test_a_name_with_other_letters_leaves_out_its_folder_and_no_other(name):
    meant = f"{SRC}/{name}"
    for entry in (name, f"{name}/", f"~/src/{name}", meant, f"src/{name}", unicodedata.normalize("NFD", name), name.upper()):
        assert left_out(entry, meant, *FOLDERS) == [meant], entry


@pytest.mark.parametrize("folder, end", [  # as a function in Anthropic's Agent SDK gave them
    (LONG, "-4e5xe9"), (f"{LONG}/deep", "-38kalw"), ("/work/🚀 家計/" + "é" * 300, "-tu8ir5"), ("/work/🚀 家計/" + "e\u0301" * 300, "-tu8ir5"),
    ("/w/" + "b" * 198, "-jtl6k9"), ("/w/" + "b" * 197, "")])
def test_the_name_of_a_long_folder_ends_with_a_hash_of_it(folder, end):
    assert paths.project_of(folder)[200:] == end


@pytest.mark.parametrize("entry, folder, expected", [
    ("notes", "/work/secret-notes", True), ("secret-notes", "/work/secret notes", True), ("private_notes", "/work/private-notes", False),
    ("-work-a", "/work/api", True), ("Cellar", "/work/cellar", True), ("work-alpha", "/work/alpha", True), ("garden", "/work/api", False),
    ("/work/api", "/work/api/deep", True), ("/work/api", "/work/api-gateway", False), ("/work/shop-web", "/work/shop/web", False),
    ("~/api", "/home/dana/api", True), ("~", "/home/dana/api", True), ("~", "/home/dan", False),
    ("/work/" + "a" * 220, "/work/" + "a" * 220, True), ("/work/" + "a" * 220, "/work/" + "a" * 221, False),
    ("/with\0nothing", "/work/api", False), ("/lone\ud800", "/work/api", False), ("x" * 5000, "/work/api", False),
    *((nothing, folder, False) for nothing in ("", " ", ".", "..", "-", "--", "_", "…", "~nobody") for folder in ("/work/.api_x-y", "/")),
    *((everything, folder, True) for everything in ("/", "//", "/.") for folder in ("/work/.api_x-y", "/", "-work-api", "tenant"))])
def test_what_an_entry_leaves_out(entry, folder, expected):
    assert bool(left_out(entry, folder)) == expected


def test_a_folder_behind_a_link_is_left_out(tmp_path):
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    real = str((tmp_path / "real").resolve())
    assert left_out(str(tmp_path / "link"), real, f"{real}/deep", f"{real}er") == [real, f"{real}/deep"]


@pytest.mark.parametrize("names, folders, chosen, passed", [
    (["-work-api"], ["/work/api", "/work/api/deep", "/work/api"], ["/work/api"], ["/work/api/deep"]),
    (["-work-my-api"], ["/work", "/work/my_api", "/work/shed"], ["/work", "/work/my_api"], ["/work/shed"]),
    (["-work-api"], ["/", "/work/other"], ["/", "-work-api"], ["/work/other"]), (["-work-api"], [], ["-work-api"], []),
    (["-work-api", "-work-web"], ["/work/api/deep"], ["/work/api/deep", "/work/api", "-work-web"], []), (["tenant"], ["/srv/jobs/17"], ["/srv/jobs/17", "tenant"], []),
    (["-work", "-work-api"], ["/work", "/work/api"], ["/work", "/work/api"], []), ([NAME], [LONG, f"{LONG}/deep"], [LONG], [f"{LONG}/deep"]),
    ([paths.project_of(f"{LONG}/deep")], [LONG, f"{LONG}/deep"], [LONG, f"{LONG}/deep"], []),
    ([paths.project_of(f"{LONG}/deep")], [LONG], [LONG, paths.project_of(f"{LONG}/deep")], []),
    ([OLDER], [LONG, f"{LONG}/deep"], [LONG, f"{LONG}/deep", OLDER], [])])
def test_the_places_of_a_session(names, folders, chosen, passed):
    found = list(projects.places(iter(names), iter(folders)))
    by_the_user = [place for place, is_chosen in found if is_chosen]
    assert sorted({*by_the_user}) == sorted(chosen) and [place for place, _ in found if place not in by_the_user] == passed


@pytest.mark.parametrize("entry, for_claude, from_record", [
    ("/work/shop/diary", True, True), ("shop/diary", True, True), ("diary", True, False), ("shop", True, True), ("garden", False, False)])
def test_a_word_alone_does_not_keep_a_session_out_of_the_record_because_of_a_folder_where_claude_went(entry, for_claude, from_record):
    been = list(projects.places(["-work-shop"], ["/work/shop", "/work/shop/diary", "/work/shop"]))
    assert (projects.leaves_out([entry], been), projects.leaves_out([entry], been, from_record=True)) == (for_claude, from_record)


@pytest.mark.parametrize("project, folders, expected", [
    ("-work-shop-web", ["/work", "/work/shop-web/src", "/work/shop/web"], ["/work/shop-web"]), ("-work-shop-web", ["/work", "/work/shop"], []), ("-work", [], []),
    *((NAME, folders, [LONG]) for folders in ([f"{LONG}/deep", LONG], [LONG, f"{LONG}/deep"], [f"{LONG}er", f"{LONG}/deep"])),
    (NAME, ["", "/work"], []), (NAME, [f"{LONG}er", "/work", f"{LONG}er"], [f"{LONG}er"]),
    (OLDER, [f"{LONG}/deep", "/work", LONG, f"{LONG}/deep"], [f"{LONG}/deep", LONG])])
def test_the_folders_that_a_project_may_be_named_after(project, folders, expected):
    assert projects.homes(project, iter(folders)) == expected
    assert projects.folder_of(project, folders) == next(iter(expected), "")
    assert projects.folder_or_first(project, folders) == (expected or folders or [""])[0]


def test_a_project_whose_folder_is_unknown_is_left_out_by_its_name():
    for entry, expected in (("/work/my_api", True), ("my-api", True), ("my_api", False), ("家", False)):
        assert projects.leaves_out([entry], projects.places(["-work-my-api"], [])) == expected, entry


@pytest.mark.parametrize("entry, name, expected", [
    (LONG, NAME, True), (LONG, OLDER, True), (LONG, paths.project_of(f"{LONG}/deep"), True), (LONG, paths.project_of("/work/" + "b" * 220), False),
    ("/w/" + "b" * 197, paths.project_of("/w/" + "b" * 198), False), ("/work/api", "-work-api-deep", False)])
def test_the_name_of_a_project_with_a_long_folder_that_is_unknown_is_left_out_with_all_that_it_may_mean(entry, name, expected):
    assert projects.leaves_out([entry], projects.places(["-work-garden", name], ["/work/garden"])) == expected


def test_an_entry_that_looks_at_nothing_asks_for_no_place():
    def reading():
        raise AssertionError("read")
        yield
    assert not projects.leaves_out([], reading()) and not projects.leaves_out(["", "-"], reading())


@pytest.mark.parametrize("text, folder, expected", [
    ("api", "/work/api", WHOLE), ("API", "/work/api", WHOLE), ("-work-api", "/work/api", WHOLE), ("ap", "/work/api", PART), ("work", "/work/api", PART),
    ("work-api", "/work/api", PART), ("my-api", "/work/my api", PART), ("家計簿", "/work/家計簿", WHOLE), ("計", "/work/家計簿", PART),
    ("cafe\u0301", "/work/caf\u00e9", WHOLE), ("caf\u00e9", "/work/cafe\u0301", WHOLE), ("🚀", "/work/🚀", WHOLE), ("家", "/work/🚀", NO),
    ("north…-api", "/work/northwind-billing-api", WHOLE), ("north…-web", "/work/northwind-billing-api", NO), ("_", "/work/_", WHOLE),
    *((nothing, "/work/my_api", NO) for nothing in ("-", "--", "_", " ", ".", "...", "…"))])
def test_how_well_a_word_fits(text, folder, expected):
    assert projects.fits(text, paths.project_of(folder), [folder]) == expected


@pytest.mark.parametrize("project, folders, name", [
    ("-work-my-api", ["/work/my_api"], "my_api"), ("-work-my-api", ["", "/work/my_api/deep"], "my_api"), ("-work-beta", ["/work/alpha", "/work/beta"], "beta"),
    ("-work-shop-web", ["/work/shop-web", "/work/shop/web", "/work/shop/web"], "web"), ("-", ["/"], "/"), ("-work-api", [], "-work-api"),
    ("-work-api", ["/other/place"], "place"), ("tenant-a", ["/srv/jobs/17"], "tenant-a"),
    (NAME, [f"{LONG}/deep", f"{LONG}/deep", LONG], "a" * 220), (OLDER, [LONG], "a" * 220)])
def test_what_a_project_is_called(project, folders, name):
    assert projects.called(project, folders) == name


@pytest.mark.parametrize("config, name, expected", [
    ("/srv/tenant-a", "work", "work"), ("/srv/tenant-a", "a" * 64, "a" * 64), (None, "work", ""), ("/srv/tenant-a", "", ""),
    ("/srv/tenant-a", "a" * 65, ""), ("/srv/tenant-a", "my work", ""), ("/srv/tenant-a", "家", ""), ("/srv/tenant-a", "CON", ""), ("/srv/tenant-a", "work\n", "")])
def test_the_name_chosen_for_every_project_is_read_as_claude_code_does(monkeypatch, config, name, expected):
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    if config:
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", config)
    monkeypatch.setenv("CLAUDE_CODE_PROJECT_DIR_NAME", name)
    assert paths.chosen_project() == expected
