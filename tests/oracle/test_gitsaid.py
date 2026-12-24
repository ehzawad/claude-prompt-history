"""What the oracle takes for a report of git: its own lines behind a command that names it, and Claude Code's notes."""

from __future__ import annotations

import pytest

from gitsaid import said


@pytest.mark.parametrize("command, printed, commits", [
    ("git commit -m a", "[main abc1234] a", [("abc1234", "a")]), ("./ship", "[main abc1234] a", []),
    ("sh -c 'git cherry-pick a b'", "[a/b (root-commit) abc1234] a\n 1 file\n[detached HEAD abc1235]  b  c ",
     [("abc1234", "a"), ("abc1235", "b c")]),
    ("gh pr merge", "[main abc1234] a", []), ("git log", "see [main abc1234] a\n[main abc12] a\n[main] a", []),
    ("digit commit", "[main abc1234] a", [])])
def test_commits(command, printed, commits):
    assert said(command, printed, {}).commits == commits


@pytest.mark.parametrize("command, printed, pushes, perhaps", [
    ("git push", "To x\n   1..2  main -> main", {"main": 1}, set()), ("cat log", "   1..2  main -> main", {}, set()),
    ("gh repo create --push", "To x\n * [new branch]      HEAD -> refs/heads/a/b", {"a/b": 1}, set()),
    ("git push --force | tail -1", " + 1...2 main -> main (forced update)", {"main": 1}, set()),
    ("git push x a:kim/a | tail -1", " * [new branch]      a -> kim/a", {"kim/a": 1}, set()),
    ("git push x a:origin/a", "To x\n - [deleted]         b\n * [new branch]      a -> origin/a", {"origin/a": 1}, {"b"}),
    ("git fetch kim | tail -1", " * [new branch]      a          -> kim/a", {}, set()),
    ("git push --all", "To x\n   1..2  a -> a\nTo y\n   1..2  a -> a\n   1..2  a -> a/a", {"a": 2, "a/a": 1}, set()),
    ("git push", "To x\n ! [rejected]        main -> main (fetch first)\n = [up to date]      a -> a", {}, set()),
    ("git push", "To x\n * [new tag]         v1 -> v1\n - [deleted]         old", {}, {"v1", "old"}),
    ("git pull", "From x\n   1..2  a          -> origin/a\n * branch            b          -> FETCH_HEAD", {}, set()),
    ("git fetch x a:a", "From x\n   1..2  a          -> a", {}, set()),
    ("git pull | tail -1", "   1..2  a          -> upstream/a", {}, set()),
    ("git pull; git push | tail -1", "From x\n   1..2  a          -> origin/a\nAlready up to date.\n   1..2  a -> a",
     {"a": 1}, set()),
    # A line of a push and one of a fetch look the same when the name is long.
    ("git fetch x m 2>&1; git push x HEAD | tail -1",
     "From x\n * branch            m          -> FETCH_HEAD\n * [new branch]      HEAD -> a", {"a": 1}, set()),
    ("git fetch x m 2>&1; git push x a-long-name | tail -1",
     "From x\n * branch            m          -> FETCH_HEAD\n * [new branch]      a-long-name -> a-long-name", {"a-long-name": 1},
     set()),
    ("git fetch kim | tail -1", " * [new branch]      a-long-name -> kim/a-long-name", {}, set()),
    ("git fetch | tail -1", " * [new tag]         a-long-name -> a-long-name", {}, set()),
    ("git push x a-long-name:kim/a-long-name | tail -1", " * [new branch]      a-long-name -> kim/a-long-name",
     {"kim/a-long-name": 1}, set()),
    ("git fetch kim | tail -1; git push | tail -1", " * [new branch]      a-long-name -> kim/a-long-name", {},
     {"kim/a-long-name"}),
    ("git push; git fetch kim | tail -1", "To x\n   1..2  a -> a\n   1..2  a-long-name -> kim/a-long-name", {"a": 1},
     {"kim/a-long-name"}),
    ("git push x a-long-name:kim/a-long-name; git fetch", "To x\n   1..2  a-long-name -> kim/a-long-name",
     {"kim/a-long-name": 1}, set()),
    ("git push; git fetch x a:a a-long-name:a-long-name",
     "From x\n   1..2  a           -> a\n   1..2  a-long-name -> a-long-name", {}, set()),
    ("git push | tail -1; git fetch x a:a a-long-name:a-long-name",
     "From x\n   1..2  a           -> a\n   1..2  a-long-name -> a-long-name", {}, {"a-long-name"}),
    ("git pull; git push", "From x\n   1..2  a           -> x/a\n   1..2  pull/1/head -> x/pr/1\nTo x\n   1..2  a -> a", {"a": 1}, set()),
    ("git pull; git push", "From x\n   1..2  a-long-name-of-a-branch -> x/*\nEverything up-to-date", {}, set()),
    ("git push -f; git fetch | tail -1", " + 1...2 a-long-name -> a-long-name  (forced update)", {}, set()),
    ("git push -f x a-long-name:kim/a-long-name; git fetch", " + 1...2 a-long-name -> kim/a-long-name (forced update)",
     {"kim/a-long-name": 1}, set()),
    ("git fetch x pull/1/head:a | tail -1; git push", " * [new ref]         refs/pull/1/head -> a", {}, set())])
def test_pushes(command, printed, pushes, perhaps):
    found = said(command, printed, {})
    assert (found.pushes, found.perhaps) == (pushes, perhaps)


def test_notes_of_claude_code_count_whatever_the_command_was():
    commit = {"sha": "abc123", "kind": "committed"}
    done = said("git commit", "[main abc1234] a", {"gitOperation": {"commit": commit, "push": {"branch": "main"}}})
    assert (done.commits, done.pushes) == ([("abc1234", "a")], {"main": 1})
    done = said("", "", {"gitOperation": {"commit": commit, "pr": {"number": 3, "action": "created"}}})
    assert (done.commits, done.pull) == ([("abc123", None)], (3, "", "created"))
    assert said("git push", "", {"gitOperation": None}) == said("", "", {})
