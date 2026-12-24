"""Facts that code counts from a derived session."""
import os
import subprocess

import pytest

from chronicle import facts, sources
from tests.support import sessions
from tests.support.models import calls, derive
from tests.support.sessions import MODEL, call


@pytest.fixture
def home(tmp_path):
    return sessions.Home(tmp_path)


@pytest.fixture
def out(tmp_path):
    return tmp_path / "out"


def tokens(given, made, written=0, read=0, thought=0):
    return {"input_tokens": given, "output_tokens": made, "cache_creation_input_tokens": written,
            "cache_read_input_tokens": read, "output_tokens_details": {"thinking_tokens": thought}}


def run(main, command, output="", *, error=False, structured=None, **given):
    made, = main.reply(call("Bash", command=command, **given))
    main.result(made, output, error=error, structured=structured)


def test_usage_counts_each_reply_once(home, out):
    main = home.session().main
    main.prompt("Plant")
    first, = main.reply(main.thinking("Hm"), "Planting.", call("Bash", command="ls"), usage=tokens(1, 10, 100, 1000, 5))
    main.result(first, "north")
    main.compact("Summary", preserve=2)
    main.reply("Done.", usage=tokens(2, 20, 200, 2000))
    found = facts.compute(derive(home, out))
    assert found["usage"] == {"input_tokens": 3, "output_tokens": 30, "cache_creation_input_tokens": 300,
                              "cache_read_input_tokens": 3000, "thinking_tokens": 5}
    assert found["models"] == [{"model": MODEL, "steps": 2, **found["usage"]}]
    assert (found["steps"], found["compactions"], found["prompts"]) == (2, 1, 1)


def test_forks_rewound_and_old_steps_are_counted_apart(home, out):
    session = home.session()
    main = session.main
    main.prompt("Plant")
    main.reply("Planted.", usage=tokens(1, 1))
    dead = main.prompt("Red")
    main.reply("Red.", usage=tokens(10, 10))
    main.rewind(dead)
    main.prompt("Compare")
    made, = main.reply(call("Agent", prompt="Compare"), usage=tokens(100, 100))
    child = session.agent(made, fork=True)
    child.reply("Moss.", usage=tokens(1000, 1000))
    found = facts.compute(derive(home, out))
    assert found["usage"]["input_tokens"] == 1101
    assert (found["main_usage"]["input_tokens"], found["agent_usage"]["input_tokens"]) == (101, 1000)
    assert {branch: (one["steps"], one["input_tokens"]) for branch, one in found["not_counted"].items()} == {
        "rewound": (1, 10), "inherited": (3, 111)}
    assert found["prompts"] == 2


def test_who_spoke_how_often(home, out):
    main = home.session().main
    main.prompt("Plant")
    main.midturn("Quickly")
    main.command("/model")
    main.notification("b1")
    main.reply(answered=False)
    main.queued("And water")
    found = facts.compute(derive(home, out))
    assert found["turns"] == {"typed": 1, "midturn": 1, "command": 1, "notification": 1}
    assert (found["prompts"], found["unanswered"]) == (3, 1)
    assert found["missing"] == {"queued texts of unknown fate": 1}


def test_tools_errors_and_denials(home, out):
    main = home.session().main
    main.prompt("Go")
    run(main, "ls", "north")
    run(main, "false", "Exit code 1", error=True)
    denied, waiting = main.reply(call("Edit", file_path="/bed"), call("Read", file_path="/bed"))
    main.result(denied, "No", error=True, toolDenialKind="user")
    found = facts.compute(derive(home, out))
    assert found["tools"] == [{"tool": "Bash", "calls": 2, "failed": 1}, {"tool": "Edit", "calls": 1, "failed": 1},
                              {"tool": "Read", "calls": 1, "failed": 0}]
    assert (found["calls"], found["failed_calls"], found["denied_calls"]) == (4, 1, 1)
    assert found["missing"] == {"calls without a result": 1}


def test_files_that_were_changed(home, out):
    main = home.session().main
    main.prompt("Go")
    patch = [{"oldStart": 1, "lines": [" a", "-b", "+c", "+d"]}]

    def change(tool, output="The file has been updated", structured=None, error=False, **given):
        made, = main.reply(call(tool, **given))
        main.result(made, output, structured=structured or {}, error=error)

    change("Write", "File created successfully at: /new", file_path="/new", content="one\ntwo\n")
    change("Edit", structured={"filePath": "/new", "structuredPatch": patch}, file_path="/new")
    change("Edit", file_path="/plain", old_string="a\nb\nc", new_string="a\nx\ny\nc")
    change("Edit", file_path="/many", old_string="a", new_string="b", replace_all=True)
    change("Write", file_path="/replaced", content="one")
    change("Edit", "No match", error=True, file_path="/untouched", old_string="a", new_string="b")
    run(main, "sed -i s/b/c/ shell", structured={"bashEditDiff": {
        "changedFiles": ["/shell", "/big"], "deletedFiles": ["/gone"],
        "files": [{"filePath": "/shell", "hunks": patch}]}})
    session = derive(home, out)
    files = {one["path"]: one for one in facts.compute(session)["files"]}
    assert {path: (one["state"], one["added"], one["removed"], one["exact"]) for path, one in files.items()} == {
        "/new": ("created", 4, 1, True), "/plain": ("changed", 2, 1, True), "/many": ("changed", 0, 0, False),
        "/replaced": ("changed", 0, 0, False), "/shell": ("changed", 2, 1, True), "/big": ("changed", 0, 0, False),
        "/gone": ("deleted", 0, 0, False)}
    assert files["/new"]["calls"] == [one["id"] for one in calls(session)][:2]


def test_a_file_in_a_worktree_is_the_file_itself(home, out):
    session = home.session()
    main, copy = session.main, "/work/garden/.claude/worktrees/north/bed.py"
    main.prompt("Go")

    def edit(thread, path, *lines, tool="Edit", **details):
        made, = thread.reply(call(tool, file_path=path, old_string="", new_string="", content=""))
        thread.result(made, "ok", structured={"filePath": path, "structuredPatch": [{"lines": list(lines)}], **details})

    made, = main.reply(call("Agent", prompt="Dig"))
    child = session.agent(made)
    child.prompt("Dig")
    edit(child, copy, "+dig", "+rake", "+}")
    edit(child, copy, "-rake", "+rake it", "+}")
    edit(child, "/work/garden/.claude/worktrees/north/new.py", "+a", tool="Write", type="create")
    edit(main, "/work/garden/bed.py", "+}", "+water")
    run(main, "git merge north", structured={"bashEditDiff": {"files": [
        {"filePath": "/work/garden/bed.py", "hunks": [{"lines": ["+dig", "+rake it", "+}", "+}"]}]},
        {"filePath": "/work/garden/new.py", "created": True, "hunks": [{"lines": ["+a"]}]}]}})
    found = facts.compute(derive(home, out))
    bed, new = found["files"]
    assert (bed["path"], bed["copies"], bed["state"], len(bed["calls"])) == ("/work/garden/bed.py", [copy], "changed", 4)
    # Merging brought "dig", "rake it" and two of the three braces, which the agent had written.
    assert (bed["added"], bed["removed"]) == (7, 1)
    assert (new["path"], new["state"], new["added"], len(new["calls"])) == ("/work/garden/new.py", "created", 1, 2)


NORTH, SOUTH = ["+dig", "+}", "+"], ["+rake", "+}", "+"]


@pytest.mark.parametrize("shell, added, exact", [
    ({}, 6, True),
    ({"garden": [NORTH + SOUTH]}, 6, True), ({"garden": [NORTH, SOUTH]}, 6, True),
    ({"garden": [NORTH], "garden/.claude/worktrees/south": [NORTH]}, 6, True),
    ({"garden": [["+water"]]}, 7, True),
    ({"garden": [["+water", "+}"]]}, 7, False),  # its own brace, or that of a merge
])
def test_different_changes_with_equal_lines_all_count_and_a_merge_counts_once(home, out, shell, added, exact):
    session = home.session()
    main = session.main
    main.prompt("Go")
    for name, lines in (("north", NORTH), ("south", SOUTH)):
        started, = main.reply(call("Agent", prompt=name))
        agent = session.agent(started)
        path = f"/work/garden/.claude/worktrees/{name}/bed.py"
        made, = agent.reply(call("Edit", file_path=path, old_string="", new_string=""))
        agent.result(made, "ok", structured={"filePath": path, "structuredPatch": [{"lines": lines}]})
    for place, hunks in shell.items():
        run(main, "./tend", structured={"bashEditDiff": {"files": [
            {"filePath": f"/work/{place}/bed.py", "hunks": [{"lines": lines} for lines in hunks]}]}})
    bed, = facts.compute(derive(home, out))["files"]
    assert (bed["added"], bed["removed"], bed["exact"]) == (added, 0, exact)


@pytest.mark.parametrize("path, directories, shown", [
    ("/work/garden/bed/a.py", ["/work/garden/bed", "/work/garden"], "bed/a.py"),
    ("/work/garden/bed/a.py", ["/work/garden/.claude/worktrees/north"], "bed/a.py"),
    ("/work/gardens/a.py", ["/work/garden"], "/work/gardens/a.py"), ("/a.py", [], "/a.py")])
def test_how_a_path_is_shortened(path, directories, shown):
    assert facts.short_path(path, directories) == shown


def test_an_output_that_was_cut_is_no_unreadable_row(home, out, monkeypatch):
    monkeypatch.setattr(sources, "KEPT_BYTES", 40_000)
    main = home.session().main
    main.prompt("Go")
    main.persisted(*main.reply(call("Bash", command="./drip")), "drip\n" * 9000)
    main.session.write("notes/seeds.txt", "seed\n" * 9000)  # that no call names
    main.session.write("notes/beds.txt", "bed\n")
    assert facts.compute(derive(home, out))["missing"] == {"files of which only the start was kept": 2}


def test_changes_of_a_command_that_claude_code_could_not_tell(home, out):
    main = home.session().main
    main.prompt("Go")
    run(main, "./rake", structured={"bashEditDiff": {"files": [], "moreFiles": 0, "unavailable": True}})
    run(main, "./dig", structured={"bashEditDiff": {"changedFiles": [None], "files": [
        {"filePath": "/new", "created": True, "hunks": [{"lines": ["+a"]}]}, {"filePath": "/odd"}, None]}})
    found = facts.compute(derive(home, out))
    assert [(one["path"], one["state"], one["added"], one["exact"]) for one in found["files"]] == [
        ("/new", "created", 1, True), ("/odd", "changed", 0, False)]
    assert found["missing"] == {"commands whose changes to files are not known": 1}


def test_lines_that_claude_code_added_to_a_new_file_count(home, out):
    main = home.session().main
    main.prompt("Go")
    made, = main.reply(call("Write", file_path="/notes.md", content="one\ntwo\n"))
    main.result(made, "File created successfully at: /notes.md", structured={
        "type": "create", "filePath": "/notes.md", "content": "---\nkept: yes\n---\none\ntwo\n", "structuredPatch": [],
        "originalFile": None, "memdirStamped": True})
    file, = facts.compute(derive(home, out))["files"]
    assert (file["state"], file["added"], file["removed"], file["exact"]) == ("created", 5, 0, True)


def test_agents_workflows_and_everything_else(home, out):
    sessions.everything(home)
    found = facts.compute(derive(home, out))
    assert found["agents"] == {"count": 10, "in_workflows": 6, "outcomes": {"completed": 8, "killed": 1, "running": 1}}
    assert found["workflows"]["count"] == 3
    assert (found["title"], found["recorded_cost_usd"], found["api_errors"]) == ("Garden work", 0.25, 1)
    assert found["directories"] == ["/work/garden"]
    assert found["requests"] == {"verified": found["steps"]}
    assert found["missing"]["saved outputs that are gone"] == 1


def test_every_title_and_permission_mode_is_told(home, out):
    session = home.session()
    main = session.main
    main.prompt("Go")
    for kind, name, value in (
            ("ai-title", "aiTitle", "Planting"), ("ai-title", "aiTitle", "Planting beans"), ("custom-title", "customTitle", "Beans"),
            ("ai-title", "aiTitle", "Planting beans"), ("custom-title", "customTitle", ""),
            ("permission-mode", "permissionMode", "plan"), ("permission-mode", "permissionMode", "acceptEdits"),
            ("permission-mode", "permissionMode", "plan")):
        main.note(kind, **{name: value})
    session.title("Garden")
    found = facts.compute(derive(home, out))
    assert (found["title"], found["other_titles"]) == ("Garden", ["Planting", "Planting beans", "Beans"])
    assert found["permission_modes"] == ["default", "plan", "acceptEdits"]  # a prompt names its mode too


def test_requests_that_claude_code_made_itself(home, out):
    session = sessions.small(home)
    session.model_calls()
    log = session.dir / "subagents" / "model-calls" / "calls.jsonl.record"
    sessions.Transcript(session, log).linked("attachment", attachment={
        "type": "model_call", "source": "compact", "came": {"isAnswered": True, "usage": tokens(7, 8)}})
    own = facts.compute(derive(home, out))["own_requests"]
    assert (own["count"], own["input_tokens"], own["output_tokens"]) == (1, 7, 8)


# --- Commits, pushes and pull requests ---

def shell(home, out, *runs):
    """Facts of a session in which these (command, output[, what Claude Code noted that git did]) ran."""
    main = home.session().main
    main.prompt("Go")
    for command, output, *noted in runs:
        run(main, command, output, structured={"gitOperation": noted[0]} if noted else None)
    return facts.compute(derive(home, out))


def test_commits_are_those_that_git_or_claude_code_reported(home, out):
    found = shell(
        home, out,
        ("git add . && git commit -m 'Plant beans'", "[main 1a2b3c4] Plant beans\n 1 file changed"),
        ("cd bed; ./ship 'Water peas'", "[main 7a7a7a7] Water peas"),  # not a word about git
        ("git -C bed commit -m x; git commit -m y", "[main (root-commit) 2b3c4d5] First\n[detached HEAD 3c4d5e6] Second [again]"),
        ("git commit -qm 'Rake'", ""), ("git log --oneline -1", "4d5e6f7 Rake"),
        ("git commit -qm 'Dig'", "", {"commit": {"sha": "5e6f7a8", "kind": "committed", "branch": "peas"}}),
        ("git commit --amend --no-edit", "[main 1a2b3c4] Plant beans", {"commit": {"sha": "1a2b3c4d5e", "kind": "amended"}}),
        ("git commit -m z", "nothing to commit, working tree clean"))
    assert [(one["hash"], one["branch"], one["subject"]) for one in found["commits"]] == [
        ("1a2b3c4", "main", "Plant beans"), ("2b3c4d5", "main", "First"), ("3c4d5e6", "detached HEAD", "Second [again]"),
        ("5e6f7a8", "peas", None)]


def test_what_threads_did_beside_each_other_stands_in_the_order_of_time(home, out):
    session = home.session()
    main = session.main

    def work(thread, name, commit):
        made, = thread.reply(call("Write", file_path=f"/work/garden/{name}", content="x\n"))
        thread.result(made, "File created successfully", structured={
            "type": "create", "filePath": f"/work/garden/{name}", "content": "x\n", "structuredPatch": []})
        run(thread, "git commit", f"[main {commit}] {name}")

    main.prompt("Dig")
    agent, = main.reply(call("Agent", prompt="Dig as well"))
    child = session.agent(agent)
    work(main, "north", "1a2b3c4")
    work(child, "east", "2b3c4d5")
    work(main, "south", "3c4d5e6")
    found = facts.compute(derive(home, out))
    assert [one["subject"] for one in found["commits"]] == ["north", "east", "south"]
    assert [one["path"].rpartition("/")[2] for one in found["files"]] == ["north", "east", "south"]


def test_a_folder_without_a_branch_names_none(home, out):
    main = home.session().main
    main.prompt("Look")
    main.reply("I looked.")
    session = main.path.read_text()
    main.path.write_text(session.replace('"gitBranch":"main"', '"gitBranch":"HEAD"', 1))
    assert facts.compute(derive(home, out))["git_branches"] == ["main"]
    main.path.write_text(session.replace('"gitBranch":"main"', '"gitBranch":"HEAD"'))
    assert facts.compute(derive(home, out / "without"))["git_branches"] == []


FETCHED = ("From shed\n * branch            main       -> FETCH_HEAD\n"
           "   1a2b3c4..2b3c4d5  main       -> origin/main\n")
# In a folder that is set to fetch pull requests too, whose names are the longest.
PULLED = "From shed\n   1a2b3c4..2b3c4d5  main               -> origin/main\n"
BROUGHT = ("From shed\n   1a2b3c4..2b3c4d5  main       -> origin/main\n"
           " * [new tag]         v1.2.0-beta -> v1.2.0-beta\n")


@pytest.mark.parametrize("command, output, refs", [
    ("git push", "To shed\n   1a2b3c4..2b3c4d5  main -> main\n * [new branch]      peas -> beans", ["main", "beans"]),
    ("git push --force --tags 2>&1 | tail -2", " + 1a2b3c4...2b3c4d5 peas -> peas (forced update)\n * [new tag]  v2 -> v2", ["peas", "v2"]),
    ("gh repo create garden --source . --push", "Created\n * [new branch]      HEAD -> main", ["main"]),
    ("git push -q origin peas", "", []),
    ("git push 2>&1 | cat", "Everything up-to-date", []),
    ("git push", "To shed\n ! [rejected]        main -> main (fetch first)\n - [deleted]         peas", []),
    ("./send", "To shed\n   1a2b3c4..2b3c4d5  main -> main", []),
    ("git pull", "From shed\n   1a2b3c4..2b3c4d5  main       -> origin/main\n * [new tag]         v2         -> v2\nUpdating 1..2", []),
    ("git fetch | tail -1", "   1a2b3c4..2b3c4d5  bed/peas   -> origin/bed/peas", []),
    ("git fetch origin main:main; git push shed main",
     "From here\n   1a2b3c4..2b3c4d5  main       -> main\nTo shed\n   1a2b3c4..2b3c4d5  main -> peas", ["peas"]),
    ("git push origin peas:kim/peas", "To shed\n * [new branch]      peas -> kim/peas", ["kim/peas"]),
    ("git push shed peas:origin/peas :old", "To shed\n - [deleted]         old\n   1a2b3c4..2b3c4d5  peas -> origin/peas", ["origin/peas"]),
    ("git push origin peas:kim/peas 2>&1 | tail -1", " * [new branch]      peas -> kim/peas", ["kim/peas"]),
    ("git fetch kim 2>&1 | tail -2", " * [new branch]      peas       -> kim/peas\n * [new tag]         v2         -> v2", []),
    ("git fetch -p; git push 2>&1 | tail -1", "From shed\n - [deleted]         (none)     -> origin/old\n"
     " * [new branch]      peas       -> origin/peas\nEverything else\n   1a2b3c4..2b3c4d5  main -> main", ["main"]),
    # A long name fills the column of a fetch, so its line looks like that of a push.
    ("git fetch origin main 2>&1; git push origin HEAD 2>&1 | tail -1",
     f"{FETCHED} * [new branch]      HEAD -> tidy-the-beds", ["tidy-the-beds"]),
    ("git fetch origin main 2>&1; git push origin tidy-the-beds 2>&1 | tail -1",
     f"{FETCHED} * [new branch]      tidy-the-beds -> tidy-the-beds", ["tidy-the-beds"]),
    ("git fetch origin main 2>&1; git push origin v1.2.0-beta 2>&1 | tail -1",
     f"{FETCHED} * [new tag]         v1.2.0-beta -> v1.2.0-beta", []),
    ("git fetch kim 2>&1 | tail -1", " * [new branch]      x/HEAD-of-things -> kim/x/HEAD-of-things", []),
    ("git fetch kim 2>&1 | tail -1; git push origin HEAD 2>&1 | tail -1",
     " * [new branch]      x/HEAD-of-things -> kim/x/HEAD-of-things\n * [new branch]      HEAD -> tidy-the-beds", ["tidy-the-beds"]),
    ("git push origin HEAD 2>&1; git fetch kim 2>&1 | tail -1", "To shed\n * [new branch]      HEAD -> tidy-the-beds\n"
     " * [new branch]      x/HEAD-of-things -> kim/x/HEAD-of-things", ["tidy-the-beds"]),
    ("git commit -qm 'update'; git push origin tidy-the-beds:kim/tidy-the-beds 2>&1 | tail -1",
     " * [new branch]      tidy-the-beds -> kim/tidy-the-beds", ["kim/tidy-the-beds"]),
    ("git push origin tidy-the-beds rake-the-beds:x/rake-the-beds 2>&1",
     "To shed\n * [new branch]      tidy-the-beds -> tidy-the-beds\n * [new branch]      rake-the-beds -> x/rake-the-beds",
     ["tidy-the-beds", "x/rake-the-beds"]),
    ("git push -f origin peas:origin/peas 2>&1 | tail -1", " + 1a2b3c4...2b3c4d5 peas -> origin/peas (forced update)", ["origin/peas"]),
    ("git fetch --tags 2>&1 | tail -1", " * [new tag]         v1.2.0-beta -> v1.2.0-beta", []),
    ("git fetch 2>&1; git push 2>&1", "From shed\n   1a2b3c4..2b3c4d5  main       -> origin/main\n"
     " * [new tag]         v1.2.0-beta -> v1.2.0-beta\nEverything up-to-date", []),
    ("git fetch origin pull/12/head:beans 2>&1 | tail -1; git push 2>&1", " * [new ref]         refs/pull/12/head -> beans\n"
     "Everything up-to-date", []),
    ("git fetch origin main:main tidy-the-beds:tidy-the-beds 2>&1; git push 2>&1", "From shed\n"
     "   1a2b3c4..2b3c4d5  main          -> main\n * [new branch]      tidy-the-beds -> tidy-the-beds\nEverything up-to-date", []),
    ("git fetch origin main --tags 2>&1; git push 2>&1", "From shed\n * branch            main        -> FETCH_HEAD\n"
     " * [new tag]         v1.2.0-beta -> v1.2.0-beta\n * [new tag]         v1.3.0-beta -> v1.3.0-beta\n"
     "   1a2b3c4..2b3c4d5  main        -> origin/main\nEverything up-to-date", []),
    ("git fetch origin main 2>&1; git push origin tidybranch 2>&1 | tail -1",
     f"{FETCHED} * [new branch]      tidybranch -> tidybranch", ["tidybranch"]),
    ("git fetch 2>&1 | tail -1; git push 2>&1", " + 1a2b3c4...2b3c4d5 tidy-the-beds -> tidy-the-beds  (forced update)\n"
     "Everything up-to-date", []),
    ("git fetch 2>&1 | tail -1; git push origin 種 2>&1 | tail -1", "   1a2b3c4..2b3c4d5  種        -> origin/種\n"
     "   1a2b3c4..2b3c4d5  種 -> 種", ["種"]),
    # Nothing cut a line off, so the heading tells, whatever a fetch was set to get.
    ("git pull --rebase; git push origin rake-the-beds",
     f"{PULLED}   1a2b3c4..2b3c4d5  refs/pull/374/head -> origin/pr/374\n * [new ref]         refs/pull/375/head -> origin/pr/375\n"
     "Successfully rebased and updated refs/heads/rake-the-beds.\n"
     "To shed\n * [new branch]      rake-the-beds -> rake-the-beds", ["rake-the-beds"]),
    ("git fetch origin main --tags; git push",
     "From shed\n * branch            main       -> FETCH_HEAD\n * [new tag]         2026.12.24 -> 2026.12.24\n"
     "   1a2b3c4..2b3c4d5  main       -> origin/main\nTo shed\n   1a2b3c4..2b3c4d5  main -> main", ["main"]),
    ("git fetch origin main || exit; git push origin tidy-the-beds:kim/tidy-the-beds",
     "From shed\n * branch            main       -> FETCH_HEAD\n * [new branch]      tidybranch -> tidybranch\n"
     "To shed\n * [new branch]      tidy-the-beds -> kim/tidy-the-beds", ["kim/tidy-the-beds"]),
    ("git -c fetch.output=compact fetch; git push",
     "From shed\n   1a2b3c4..2b3c4d5  main       -> origin/*\n * [new branch]      tidy-the-beds -> origin/*\n"
     "Everything up-to-date", []),
    ("git pull --rebase; git push",
     f"{PULLED}error: cannot lock ref 'refs/remotes/origin/peas/a': 'refs/remotes/origin/peas' exists\n"
     "   1a2b3c4..2b3c4d5  refs/pull/374/head -> origin/pr/374\nEverything up-to-date", []),
    # With a pipe, a push that has its own first line has not lost one.
    ("git pull --rebase 2>&1 | tail -3; git push 2>&1 | tail -3",
     "   1a2b3c4..2b3c4d5  refs/pull/374/head -> origin/pr/374\n * [new tag]         v1.2.0-beta -> v1.2.0-beta\n"
     "Already up to date.\nTo shed\n   1a2b3c4..2b3c4d5  main -> main", ["main"]),
    ("git fetch --tags 2>&1 | tail -1; git push 2>&1 | tail -1",
     " * [new tag]         v1.2.0-beta -> v1.2.0-beta\nEverything up-to-date", []),
    ("git fetch origin main --tags 2>&1; git push origin tidy-the-beds 2>&1 | tail -1",
     "From shed\n * branch            main       -> FETCH_HEAD\n * [new tag]         2026.12.24 -> 2026.12.24\n"
     "   1a2b3c4..2b3c4d5  main       -> origin/main\n * [new branch]      tidy-the-beds -> tidy-the-beds", ["tidy-the-beds"]),
    ("git fetch 2>&1; git push origin tidy-the-beds:kim/tidy-the-beds 2>&1 | tail -1",
     f"{PULLED}   1a2b3c4..2b3c4d5  refs/pull/374/head -> origin/pr/374\n"
     " * [new branch]      tidy-the-beds -> kim/tidy-the-beds", []),
    ("git fetch kim main 2>&1; git push origin tidy-the-beds:kim/tidy-the-beds 2>&1 | tail -1",
     "From kim\n * branch            main       -> FETCH_HEAD\n   1a2b3c4..2b3c4d5  main       -> kim/main\n"
     " * [new branch]      tidy-the-beds -> kim/tidy-the-beds", []),
    # A fetch brings tags that nobody named, and does not make its column wide enough for them.
    ("git pull --rebase && git push 2>&1 | tail -1",
     f"{BROUGHT}Successfully rebased and updated refs/heads/main.\n   2b3c4d5..3c4d5e6  main -> main", ["main"]),
    ("git pull --rebase && git push -q 2>&1 | tail -2", f"{BROUGHT}Successfully rebased and updated refs/heads/main.", []),
    ("git fetch && git push -q 2>&1 | tail -2", BROUGHT, []),
    ("git fetch; git log --oneline --grep push | head", BROUGHT, []),
    ("git fetch --tags 2>&1 | tail -1; git push origin HEAD 2>&1 | tail -1",
     " * [new tag]         v1.2.0-beta -> v1.2.0-beta\n * [new branch]      HEAD -> tidy-the-beds", ["tidy-the-beds"]),
    ("git push origin HEAD; git fetch 2>&1 | tail -1",
     "To shed\n * [new branch]      HEAD -> tidy-the-beds\n * [new tag]         v1.2.0-beta -> v1.2.0-beta", ["tidy-the-beds"]),
    ("git pull --rebase && git push --follow-tags 2>&1 | tail -1",
     f"{BROUGHT}Successfully rebased and updated refs/heads/main.\n * [new tag]         v1.3.0-beta -> v1.3.0-beta", []),
    ("git fetch && git rebase origin/main && git push --follow-tags 2>&1 | tail -1",
     f"{BROUGHT}Successfully rebased and updated refs/heads/main.\n * [new tag]         v1.3.0-beta -> v1.3.0-beta", []),
    ("git fetch 2>&1; git push origin main refs/tags/v1.3.0-beta 2>&1 | tail -1",
     f"{BROUGHT} * [new tag]         v1.3.0-beta -> v1.3.0-beta", []),
    ("git fetch --tags 2>&1; T=v1.3.0-beta; git tag $T; git push origin $T 2>&1 | tail -1",
     "From shed\n   1a2b3c4..2b3c4d5  main        -> origin/main\n * [new tag]         v1.2.0-beta -> v1.2.0-beta\n"
     " * [new tag]         v1.3.0-beta -> v1.3.0-beta", []),
    ("git fetch --tags 2>&1; git push --tags 2>&1 | tail -1",
     "From shed\n   1a2b3c4..2b3c4d5  main        -> origin/main\n * [new tag]         v1.2.0-beta -> v1.2.0-beta\n"
     " * [new tag]         v1.3.0-beta -> v1.3.0-beta", []),
    ("git push origin tidy-the-beds:kim/tidy-the-beds 2>&1 | tail -1; git fetch 2>&1 | tail -1",
     " * [new branch]      tidy-the-beds -> kim/tidy-the-beds\n   1a2b3c4..2b3c4d5  main       -> origin/main", []),
    ("git push origin peas; git fetch origin rake-the-beds:rake-the-beds main:beans 2>&1 | tail -2",
     "To shed\n * [new branch]      peas -> peas\n * [new branch]      rake-the-beds -> rake-the-beds\n"
     " * [new branch]      main          -> beans", ["peas"]),
    ("git fetch origin pull/12/head 2>&1; git push origin rake-the-beds 2>&1 | tail -1",
     "From shed\n * branch            refs/pull/12/head -> FETCH_HEAD\n * [new branch]      rake-the-beds -> rake-the-beds",
     ["rake-the-beds"]),
    # What a fetch may have printed as well is left out.
    ("git fetch 2>&1 | tail -1; git push origin main $TAG 2>&1 | tail -2",
     "   1a2b3c4..2b3c4d5  main -> main\n * [new tag]         v1.3.0-beta -> v1.3.0-beta", ["main"]),
    ("git push --tags 2>&1 | tail -1; git fetch 2>&1 | tail -2",
     " * [new tag]         v3 -> v3\n   1a2b3c4..2b3c4d5  main       -> origin/main\n"
     " * [new tag]         v1.2.0-beta -> v1.2.0-beta", ["v3"]),
    ("git fetch origin main tag v1.2.0-beta 2>&1 | tail -1; git push 2>&1 | tail -1",
     " * [new tag]         v1.2.0-beta -> v1.2.0-beta", []),
    ("git status -s; ./release 2>&1 | tail -1", " * [new tag]         v1.2.0-beta -> v1.2.0-beta", []),
    ("git fetch origin main:main 2>&1; git push 2>&1 | tail -1",
     "From shed\n   1a2b3c4..2b3c4d5  main       -> main\n * [new branch]      tidy-the-beds -> tidy-the-beds", []),
    ("git fetch 2>&1 | tail -1; git switch $B; git push origin $B:kim/$B 2>&1 | tail -1",
     "   1a2b3c4..2b3c4d5  main       -> origin/main\nAlready on 'tidy-the-beds'\n"
     " * [new branch]      tidy-the-beds -> kim/tidy-the-beds", []),
    ("git fetch 2>&1; git push 2>&1 | tail -1",
     f"{FETCHED} * [new branch]      water-the-long-row-of-beans -> origin/water-the-long-row-of-beans\n"
     "   1a2b3c4..2b3c4d5  main -> main", ["main"]),
    ("T=$(cat VERSION); git tag $T && git push origin main $T 2>&1; git fetch -q 2>&1 | tail -1",
     "To shed\n   1a2b3c4..2b3c4d5  main -> main\n * [new tag]         v1.1.0-beta -> v1.1.0-beta", ["main", "v1.1.0-beta"]),
    ("git fetch -q; git tag $T; git push origin $T 2>&1 | tail -1", " * [new tag]         v1.2.0-beta -> v1.2.0-beta", ["v1.2.0-beta"]),
    ("git fetch && git push --follow-tags 2>&1 | tail -2",
     "From shed\n   1a2b3c4..2b3c4d5  main       -> origin/main\n * [new tag]         2026.12.21 -> 2026.12.21\n"
     " * [new tag]         2026.12.23 -> 2026.12.23\nTo shed\n ! [rejected]        main -> main (non-fast-forward)", []),
    ("gh pr checkout 12 2>&1 | tail -2; git push 2>&1 | tail -1",
     " * [new branch]      tidy-the-beds -> origin/tidy-the-beds\nEverything up-to-date", []),
])
def test_pushes_are_those_that_git_reported(home, out, command, output, refs):
    assert [one["ref"] for one in shell(home, out, (command, output))["pushes"]] == refs


def test_pushes_in_what_the_git_of_this_computer_prints(home, out, tmp_path):
    """The rule rests on how git sets its lines, so this fails when a new version of git sets them otherwise."""
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1"}
    env |= {f"GIT_{who}_{what}": "kim@example.com" for who in ("AUTHOR", "COMMITTER") for what in ("NAME", "EMAIL")}

    def git(command, folder="."):
        return subprocess.run(["sh", "-c", command], cwd=tmp_path / folder, env=env, check=True, text=True,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT).stdout

    git("git init --bare -b main shed.git; git init --bare -b main kim.git; git init -b main ours; cd ours;"
        "git remote add origin ../shed.git; git remote add kim ../kim.git; git commit --allow-empty -m Dig;"
        "git push origin main main:rake-the-beds; git push kim main; git fetch --all; git switch -c tidy-the-beds;"
        "git clone -o kim ../kim.git ../theirs; cd ../theirs; git remote add origin ../shed.git; git commit --allow-empty -m Rake;"
        "git tag v1.2.0-beta; git commit --allow-empty -m Sow; git push -f kim main:x/HEAD-of-things;"
        "git push -f origin main main:rake-the-beds v1.2.0-beta main:refs/pull/374/head main:refs/pull/375/head")
    runs = [(command, git(command, "ours"), refs) for command, refs in (
        ("git fetch origin main 2>&1; git push origin HEAD 2>&1 | tail -1", ["tidy-the-beds"]),
        ("git fetch kim 2>&1 | tail -1", []),
        ("git fetch 2>&1; git push origin tidy-the-beds:kim/peas 2>&1 | tail -1", []),
        ("git push origin tidy-the-beds:kim/tidy-the-beds 2>&1 | tail -1", ["kim/tidy-the-beds"]),
        ("git commit -q --allow-empty --amend -m Hoe; git push -f origin HEAD tidy-the-beds:kim/tidy-the-beds 2>&1",
         ["kim/tidy-the-beds", "tidy-the-beds"]),
        ("git fetch origin rake-the-beds:rake-the-beds 2>&1 | tail -1", []),
        ("git config --add remote.origin.fetch '+refs/pull/*/head:refs/remotes/origin/pr/*';"
         "for name in main pr/374 pr/375; do git update-ref refs/remotes/origin/$name main; done;"
         "git fetch; git push origin HEAD:refs/heads/plant-the-peas", ["plant-the-peas"]),
        ("git tag 2026.12.24; git push -q origin 2026.12.24; git tag -d 2026.12.24;"
         "git fetch origin main --tags; git push origin HEAD:plant-the-beans", ["plant-the-beans"]),
        ("cd ../theirs; git fetch -q; git reset -q --hard origin/main; git commit -q --allow-empty -m Prune; git tag v1.3.0-beta;"
         "git commit -q --allow-empty -m Mulch; git push -q origin HEAD:main v1.3.0-beta; cd ../ours; git switch -q -C main origin/main;"
         "git commit -q --allow-empty -m Weed; git pull --rebase && git push 2>&1 | tail -1", ["main"]))]
    assert all("->" in printed for _, printed, _ in runs)
    assert "  refs/pull/374/head -> origin/pr/374\n" in runs[-3][1] and " 2026.12.24 -> 2026.12.24\n" in runs[-2][1]
    assert " v1.3.0-beta -> v1.3.0-beta\n" in runs[-1][1]
    found = shell(home, out, *(run[:2] for run in runs))
    ids = [one["id"] for one in calls(derive(home, out / "again"))]
    assert [[one["ref"] for one in found["pushes"] if one["call"] == name] for name in ids] == [refs for *_, refs in runs]


def test_a_push_that_only_claude_code_noted(home, out):
    found = shell(home, out, ("./send", "", {"push": {"branch": "peas"}}),
                  ("git push", "To shed\n   1a2b3c4..2b3c4d5  main -> main", {"push": {"branch": "main"}}))
    assert [one["ref"] for one in found["pushes"]] == ["peas", "main"]


def test_pull_requests_that_were_linked_or_noted_with_a_call(home, out):
    main = home.session().main
    main.prompt("Go")
    three, five = (f"https://example.test/bed/garden/pull/{number}" for number in (3, 5))
    main.note("pr-link", prNumber=3, prUrl=three, prRepository="bed/garden")
    for number, action, more in ((2, "created", {}), (3, "merged", {}), (5, "created", {"url": five}), (2, "closed", {}),
                                 (3, "commented", {"url": "https://example.test/shed/pull/3"})):
        run(main, "gh pr", structured={"gitOperation": {"pr": {"number": number, "action": action, **more}}})
    session = derive(home, out)
    found = facts.compute(session)["pull_requests"]
    assert [(one["url"], one["repository"], one["action"]) for one in found] == [
        (three, "bed/garden", "merged"), ("#2", None, "closed"), (five, None, "created"),
        ("https://example.test/shed/pull/3", None, "commented")]
    ids = [one["id"] for one in calls(session)]
    assert found[1]["calls"] == [ids[0], ids[3]]


def test_a_commit_is_found_in_an_output_that_was_too_long(home, out):
    main = home.session().main
    main.prompt("Go")
    made, = main.reply(call("Bash", command="git commit -m Plant"))
    main.persisted(made, "checking\n" * 5000 + "[main 1a2b3c4] Plant\n")
    assert [one["hash"] for one in facts.compute(derive(home, out))["commits"]] == ["1a2b3c4"]
