"""`chronicle doctor`: one line for everything that can be wrong, and exit code 1 only when something is."""
import json
import os
import re
import shutil
import sqlite3
import time

import pytest

from chronicle import __version__, db, library, locks
from tests.support.sessions import call, image, png
from tests.support.shell import Shell, from_source


@pytest.fixture
def shell(tmp_path):
    shell = Shell(tmp_path)
    shell.session("/work/garden")
    shell.session("/work/api", "Fix the uploader")
    shell("process", "--no-summaries")
    yield shell
    shell.shut_down()


def doctor(shell, *words, problems=(), **options):
    """What the checks said, by their names. `problems` are those that must have found one."""
    done = shell("doctor", "--json", *words, **options)
    found = json.loads(done.out)
    assert {one["name"] for one in found["checks"] if one["state"] == "problem"} == set(problems), found
    assert done.code == (1 if problems else 0) and found["ok"] == (not problems) and done.err == ""
    checks = {}
    for one in found["checks"]:
        checks[one["name"]] = f"{checks.get(one['name'], '')}{one['state']}: {one['text']}\n"
    return checks


def test_a_session_that_is_being_recorded_is_no_problem(shell, monkeypatch):
    monkeypatch.setenv("CHRONICLE_HOME", str(shell.chronicle))
    session_id = next(iter(library.index(db.list_sessions))).id
    library.index(db.set_aside, session_id, db.Aside(library.UNDERWAY, 1, 0))
    with locks.work_lock():
        doctor(shell)
    assert library.UNDERWAY in doctor(shell, problems=["index"])["index"]


def test_nothing_wrong(shell):
    done = shell("doctor")
    assert done.code == 0 and done.out.startswith(f"Chronicle {__version__}, data in {shell.chronicle}\n\n")
    assert done.out.endswith("\nNo problem found.\n") and "PROBLEM" not in done.out
    assert re.search(r"^ok +index +2 sessions recorded, 0 with an up-to-date summary$", done.out, re.M)
    assert max(len(line) for line in done.lines if "/" not in line) <= 80
    found = json.loads(shell("doctor", "--json").out)
    assert (found["schema_version"], found["ok"], found["version"], found["home"]) == (2, True, __version__, str(shell.chronicle))
    assert [one["name"] for one in found["checks"]] == ["settings", "index", "sessions", "disk", "service", "hooks", "claude", "login"]


def test_before_anything_was_recorded(tmp_path):
    checks = doctor(Shell(tmp_path))
    assert checks["index"].startswith("ok: 0 sessions recorded") and "Claude Code" in checks["sessions"]


@pytest.mark.skipif(os.getuid() == 0, reason="root may write everywhere")
def test_a_home_that_cannot_be_made(shell):
    closed = shell.root / "closed"
    closed.mkdir(mode=0o500)
    checks = doctor(shell, env={"CHRONICLE_HOME": str(closed / "chronicle")}, problems=["index"])
    assert "Permission denied" in checks["index"] and "GB free" in checks["disk"]


def test_what_skip_projects_leaves_out_is_said(shell):
    said = " ".join(shell("config", "skip_projects", "gradn, API").out.split())
    assert said == ("skip_projects = gradn, API Left out by skip_projects: 1 of 2 projects (api). Nothing is left out for gradn in "
                    "skip_projects: no project fits.")
    assert "note: Nothing is left out for gradn in skip_projects" in doctor(shell)["settings"]
    assert shell("config", "skip_projects", "garden").out.endswith("Left out by skip_projects: 1 of 2 projects (garden).\n")
    assert "note: " not in doctor(shell)["settings"] and "1 of 2 projects (garden)" in doctor(shell)["settings"]


def test_claude_is_a_problem_only_for_automatic_summaries(shell):
    shell.claude.signed_in(False)
    assert checks_login(doctor(shell))
    shell("config", "summaries", "on")
    assert checks_login(doctor(shell, problems=["login"]))
    shell.without_claude()
    assert "command was not found" in doctor(shell, problems=["claude"])["claude"]
    shell("config", "summaries", "off")
    assert doctor(shell)["claude"].startswith("note: ")


def checks_login(checks) -> bool:
    return "Claude Code is not signed in" in checks["login"] and "`claude auth login`" in checks["login"]


@pytest.mark.parametrize("body, check, says", [
    ("echo '2.1.100 (Claude Code)'", "claude", "is version 2.1.100. Summaries need 2.1.205 or newer: run `claude update`."),
    ("echo broken >&2; exit 1", "claude", "does not work: broken"),
    ("[ \"$1\" = --version ] && echo 2.1.357 || echo what", "login", "`claude auth status` gave no answer: what"),
])
def test_a_claude_that_cannot_be_used(shell, body, check, says):
    shell.claude.command.write_text(f"#!/bin/sh\n{body}\n")
    assert says in doctor(shell)[check]


def only_with(shell, name):
    """A `claude` that is signed in only where this variable is set."""
    command = shell.claude.command
    command.rename(command.with_name("signed-in"))
    script = f'[ -z "${name}" ] && [ "$1" = auth ] && echo \'{{"loggedIn": false}}\' && exit 1\nexec "$0/../signed-in" "$@"\n'
    command.write_text("#!/bin/sh\n" + script.replace("$0/..", str(command.parent)))
    command.chmod(0o755)


@pytest.mark.parametrize("name, billing", [("CLAUDE_CODE_OAUTH_TOKEN", "off"), ("ANTHROPIC_API_KEY", "on")])
def test_a_login_that_only_this_shell_has_does_not_help_the_service(shell, name, billing):
    only_with(shell, name)
    shell("config", "api_key_billing", billing)
    shell("service", "on")
    shell.env[name] = "invented"
    advice = f"The background service is not signed in: it does not get the {name} of this shell. Sign in with `claude auth login`, or put"
    assert advice not in " ".join(shell("service").out.split())
    for words in (("config", "summaries", "on"), ("service",), ("service", "on")):
        assert advice in " ".join(shell(*words).out.split())
    done = json.loads(shell("doctor", "--json").out)
    assert advice in " ".join(one["text"] for one in done["checks"] if one["name"] == "service" and one["state"] == "problem")
    (shell.home.root / "settings.json").write_text(json.dumps({"env": {name: "invented"}}))
    assert advice not in " ".join(shell("service").out.split()) and advice not in json.dumps(json.loads(shell("doctor", "--json").out))


def test_a_login_that_ends_soon(shell):
    ends = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 86400))
    shell.claude.signed_in(loginExpiresAt=ends)
    assert re.search("note: signed in, but only until .+ `claude auth login` renews it.", doctor(shell)["login"])


def test_cloud_providers_are_not_supported(shell):
    checks = doctor(shell, env={"CLAUDE_CODE_USE_BEDROCK": "1"})
    assert "note: CLAUDE_CODE_USE_BEDROCK is set. Summaries cannot use a cloud provider" in checks["claude"]


def test_settings(shell):
    shell("config", "effort", "high")
    assert "effort changed, the others as they come" in doctor(shell)["settings"]
    file = shell.chronicle / "config.json"
    file.write_text("{oops")
    assert f"cannot read {file}" in doctor(shell, problems=["settings"])["settings"]
    file.write_text('{"effort": "huge"}')
    assert f"The wrong value is in {file}." in doctor(shell, problems=["settings"])["settings"]


def test_index(shell):
    file = shell.chronicle / "chronicle.db"
    file.write_bytes(b"not a database at all " * 500)
    assert "note: was lost and is built again; 2 sessions recorded" in doctor(shell)["index"]
    with sqlite3.connect(file) as conn:
        conn.execute("PRAGMA user_version = 99999")
    checks = doctor(shell, problems=["index"])
    assert "was made by a newer Chronicle. Update Chronicle" in checks["index"] and "calls" not in checks


def test_a_session_that_was_not_recorded(shell):
    broken = shell.session("/work/broken")
    broken.main.path.chmod(0)
    shell("process", "--no-summaries")
    checks = doctor(shell, problems=["index"])
    broken.main.path.chmod(0o600)
    assert f"session {broken.id} is not recorded completely" in checks["index"]


def test_sessions_that_cannot_be_read(shell):
    shell.home.projects.chmod(0)
    checks = doctor(shell, problems=["sessions"])
    shell.home.projects.chmod(0o700)
    assert "cannot be read" in checks["sessions"]


@from_source
def test_service(shell):
    assert doctor(shell)["service"].startswith("note: off")
    shell("service", "on")
    assert re.match(r"ok: on, process \d+", doctor(shell)["service"])
    shell.shut_down()
    (shell.manager / "job.json").unlink()
    assert "`chronicle service on`" in doctor(shell, problems=["service"])["service"]


def test_hooks(shell):
    shell("config", "session_titles", "on")
    checks = doctor(shell, problems=["hooks"])  # from source there is no installed command
    assert ".local/bin/chronicle is missing" in checks["hooks"]
    (shell.home.root / "settings.json").write_text("{oops")
    assert "cannot read" in doctor(shell, problems=["hooks"])["hooks"]


def test_pauses_of_claude(shell):
    shell.claude.plan("limit")
    shell("process")
    assert re.search("note: calls to Claude wait until .+: You've hit your session limit", doctor(shell)["calls"])
    shell("config", "summaries", "on")
    assert "0 of at most 40 automatic Claude calls made today" in doctor(shell)["calls"]
    shell("config", "daily_cap", "1")
    assert "0 of at most 1 automatic Claude call made today" in doctor(shell)["calls"]
    shell.claude.plan("login_expired")
    shell("process")
    assert "wait until Claude accepts your login again (`chronicle process` tries at once): " in doctor(shell, problems=["calls"])["calls"]


@pytest.mark.parametrize("mode, says", [
    ("signed_out", "Not logged in · Please run /login. Sign in with `claude auth login`"),
    ("bad_model", "There's an issue with the selected model"), ("crash", "the last 4 questions to Claude failed")])
def test_what_made_the_last_command_fail_is_told_without_automatic_summaries(shell, mode, says):
    for number in range(2):
        shell.session(f"/work/shed-{number}")
    shell.claude.plan(*[mode] * 4)
    assert shell("process").code and shell.claude.calls
    told = doctor(shell, problems=["calls"])["calls"]
    assert f"problem: Claude could not be used the last time: {says}" in told and told.endswith(". `chronicle process` tries again.\n")
    shell.claude.plan("ok")
    assert shell("process").code == 0 and "calls" not in doctor(shell)


@pytest.mark.parametrize("words", [("story", "garden"), ("insight",)])
@pytest.mark.parametrize("sessions", ["summarized", "deleted"])
def test_what_doctor_advises_ends_the_problem_also_when_no_summary_is_missing(shell, words, sessions):
    shell("process")
    shell.claude.plan("signed_out")
    assert shell(*words).code == 3
    assert "`chronicle process` tries again." in doctor(shell, problems=["calls"])["calls"]
    if sessions == "deleted":
        found = [path.stem for path in shell.home.projects.glob("*/*.jsonl")]
        assert shell("delete", *found, "--yes").code == 0
    calls, tries = len(shell.claude.calls), "One short question finds out whether Claude can be used again."
    assert tries in " ".join(shell("process", "--dry-run").out.split())
    assert tries not in " ".join((shell("process", "--no-summaries").out + shell("process", "--no-summaries", "--dry-run").out).split())
    assert len(shell.claude.calls) == calls
    done = shell("process")
    assert done.code == 3 and len(shell.claude.calls) == calls + 1 and "beans" not in str(shell.claude.calls[-1]).lower()
    said = " ".join(done.out.split())
    assert f"Claude could not be used the last time: Not logged in · Please run /login. {tries}" in said
    assert said.endswith("Claude Code's sign-in does not work (Not logged in · Please run /login). Sign in with `claude auth login` "
                         "(or renew CLAUDE_CODE_OAUTH_TOKEN if you use one).")
    doctor(shell, problems=["calls"])
    shell.claude.plan("ok")
    done = shell("process")
    assert done.code == 0 and done.out.endswith("\nClaude can be used again.\n") and "calls" not in doctor(shell)
    assert "Claude" not in shell("process").out.replace("Claude Code", "") and len(shell.claude.calls) == calls + 2


def test_a_model_that_was_corrected_is_no_problem_any_more(shell):
    for key, value in (("model", "nope"), ("summaries", "on")):
        shell("config", key, value)
    shell.claude.plan("bad_model")
    shell("process")
    assert "There's an issue with the selected model" in doctor(shell, problems=["calls"])["calls"]
    assert "They wait until " in shell("service").out
    shell("config", "model", "sonnet")
    assert doctor(shell)["calls"] == "ok: 0 of at most 40 automatic Claude calls made today\n" and "wait" not in shell("service").out


def test_verify_reads_every_record(shell):
    assert "ok: 2 of 2 records complete and undamaged" in doctor(shell, "--verify")["records"]
    record = next((shell.chronicle / "sessions/-work-api").glob("*/record.jsonl.gz"))
    content = bytearray(record.read_bytes())
    content[len(content) // 2] ^= 0xFF
    record.chmod(0o600)
    record.write_bytes(content)
    checks = doctor(shell, "--verify", problems=["records"])
    assert f"problem: -work-api/{record.parent.name}: " in checks["records"] and "1 of 2 records" in checks["records"]
    assert "`chronicle process --force --no-summaries` repairs it." in checks["records"]
    assert "records" not in doctor(shell)

    transcript, = shell.home.projects.glob(f"*/{record.parent.name}.jsonl")
    transcript.rename(transcript.with_suffix(".away"))
    checks = doctor(shell, "--verify", problems=["records"])
    assert "cannot be recorded again" in checks["records"] and "--force" not in checks["records"]
    transcript.with_suffix(".away").rename(transcript)
    told = shell("process", "--force", "--no-summaries")
    assert told.code == 0 and f"updated: -work-api/{record.parent.name}\n" in told.out  # the transcript has all that was damaged
    assert shell("process", "--no-summaries").code == 0
    assert "2 of 2 records" in doctor(shell, "--verify")["records"]


def test_verify_takes_a_second_folder_of_a_session_for_no_damage(shell):
    """As a copy that the user made. Nothing repairs it, and deleting the session would delete both."""
    folder = shell.chronicle / "sessions/-work-api"
    shutil.copytree(folder, folder.with_name("-work-api copy"))
    (session,), said = [one.name for one in folder.iterdir()], doctor(shell, "--verify")["records"]
    assert said.startswith(f"note: -work-api copy/{session} is a second folder of a session that is kept in -work-api. ")
    assert "ok: 2 of 2 records complete and undamaged" in said


def test_verify_finds_a_page_that_lacks_what_the_record_has(shell):
    page = next((shell.chronicle / "sessions/-work-api").glob("*/detail.html"))
    before = page.read_bytes()
    transcript = next(shell.home.projects.glob(f"*/{page.parent.name}.jsonl"))
    with transcript.open("a") as file:
        file.write(json.dumps({"type": "user", "uuid": "u-1", "message": {"role": "user", "content": "Archive the amaryllis"}}) + "\n")
    shell("process", "--no-summaries")
    transcript.unlink()
    page.write_bytes(before)  # as if Chronicle had been killed before it wrote the page
    checks = doctor(shell, "--verify", problems=["records"])
    assert "a capture was cut off" in checks["records"] and "`chronicle process --force --no-summaries` repairs it." in checks["records"]
    shell("process", "--force", "--no-summaries")
    assert "2 of 2 records" in doctor(shell, "--verify")["records"] and "amaryllis" in page.read_text()


def test_verify_promises_no_repair_that_will_not_happen(shell):
    repair = "`chronicle process --force --no-summaries`"
    session = shell.home.session(project="-work-shed")
    session.main.prompt("Paint the door")
    helper = session.agent(session.main.reply(call("Agent", prompt="Look"))[0])
    helper.prompt([image(png(5))], origin="coordinator")
    session.main.prompt([image()])
    shell("process", "--no-summaries")
    directory, = shell.chronicle.glob(f"sessions/*/{session.id}")
    helper.path.unlink()
    shell("process", "--no-summaries")

    def verified(*damaged, problems=("records",)):
        for file in damaged:
            file.write_bytes(file.read_bytes()[:-9])
        said = doctor(shell, "--verify", problems=problems)["records"].partition(f"{session.id}: ")[2].partition(". ")[2]
        return said.partition("\n")[0]

    folder = shell.home.projects
    pictures = {file.read_bytes(): file for file in (directory / "files").iterdir()}
    assert verified(pictures[png()]) == f"{repair} repairs it."
    assert verified(pictures[png(5)]) == f"No transcript in {folder} holds files/{pictures[png(5)].name}, so {repair} repairs only the rest."
    done = shell("process", "--force", "--no-summaries")
    assert done.code == 1 and f"files/{pictures[png(5)].name} is damaged, and no transcript in reach holds it" in done.out
    assert verified(problems=("records", "index")) == f"No transcript in {folder} holds files/{pictures[png(5)].name}."

    lost = f"It cannot be recorded again, because {folder} does not hold all of -work-shed/{session.id}/subagents/{helper.path.name}."
    shell("process", "--no-summaries")
    assert verified(directory / "record.jsonl.gz") == f"{lost} detail.html still shows everything."
    assert "Paint the door" in (directory / "detail.html").read_text()
    done = shell("process", "--force", "--no-summaries")
    assert done.code == 1 and "cannot be made again" in done.out and "Paint the door" in (directory / "detail.html").read_text()
    detail = directory / "detail.html"
    detail.write_bytes(detail.read_bytes().partition(b'id="index"')[0])
    (directory / "record.jsonl.gz").unlink()
    told = doctor(shell, "--verify", problems=("records", "index"))["records"]
    assert f"{session.id}: record.jsonl.gz is missing; detail.html is damaged or missing. " in told
    assert verified(problems=("records", "index")) == (
        f"Nothing says any more what the record held. {repair} records what Claude Code's files hold and keeps what is left beside it.")
    shell("config", "skip_projects", "shed")
    assert verified(problems=("records", "index")) == "The setting skip_projects leaves this session out, so it is not repaired."


@pytest.mark.parametrize("gone", [False, True])
def test_verify_reads_every_page(shell, gone):
    page = next((shell.chronicle / "sessions/-work-api").glob("*/detail.html"))
    whole = page.read_bytes()
    page.write_bytes(whole[:-500] + b"?" + whole[-499:])
    if gone:
        next(shell.home.projects.glob(f"*/{page.parent.name}.jsonl")).unlink()
    checks = doctor(shell, "--verify", problems=["records"])
    assert "detail.html is damaged or missing. `chronicle process --force --no-summaries` repairs it." in checks["records"]
    shell("process", "--force", "--no-summaries")
    assert page.read_bytes() == whole and "2 of 2 records" in doctor(shell, "--verify")["records"]
