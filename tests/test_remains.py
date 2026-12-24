"""Deleting: which sessions are empty, and what the user reads first about what cannot come back."""
import re
from pathlib import Path

import pytest

from chronicle import legacy, library, paths, removing
from tests.support import notes
from tests.support.library import age, home, rows, stored  # noqa: F401
from tests.support.sessions import Home, Session, call, small

DAY = 86400


def noted(home: Home) -> Session:
    """A session that was opened and left again."""
    session = home.session()
    session.main.note("mode", mode="default")
    session.main.linked("user", isMeta=True, message={"role": "user", "content": "Caveat: these come from local commands."})
    session.main.linked("user", message={"role": "user", "content": "<command-name>/exit</command-name><command-args></command-args>"})
    session.main.linked("user", message={"role": "user", "content": "<local-command-stdout>Bye!</local-command-stdout>"})
    session.main.linked("attachment", attachment={"type": "hook_success", "hookName": "SessionStart", "content": "The hook ran."})
    session.main.note("last-prompt", leafUuid=session.main.parent)
    return session


def prune(home: Home, capsys, long_ago: float = DAY) -> str:
    """Everything that `delete --prune --empty --yes` prints."""
    if long_ago:
        age(home, long_ago)
        library.scan()
    capsys.readouterr()
    assert removing.delete([], all_empty=True, sure=True) == 0
    return " ".join(capsys.readouterr().out.split())


def test_a_session_that_was_only_opened_is_empty(home, capsys):
    session = noted(home)
    said = prune(home, capsys)
    assert "Deleted 1 session." in said and session.id in library.removed()
    assert "No recorded session is empty." in prune(home, capsys)


@pytest.mark.parametrize("content", [
    "<command-name>/fix-gate</command-name><command-args>before Monday</command-args>", "<bash-input>make water</bash-input>"])
def test_a_command_that_says_what_to_do_is_something(home, capsys, content):
    noted(home).main.linked("user", message={"role": "user", "content": content})
    said = prune(home, capsys)
    assert "something was said or done in it" in said and "Deleted" not in said and len(rows()) == 1


def test_what_was_typed_and_perhaps_never_sent_is_something(home, capsys):
    noted(home).main.row({"type": "queue-operation", "operation": "enqueue", "content": "Also water the beans",
                          "timestamp": home.session().now()})
    assert "something was said or done in it" in prune(home, capsys) and len(rows()) == 1


def test_a_prompt_of_which_only_the_note_is_left_is_something(home, capsys):
    noted(home).main.note("last-prompt", lastPrompt="Water the beans", leafUuid=None)
    assert "something was said or done in it" in prune(home, capsys) and len(rows()) == 1


def test_a_session_that_goes_on_is_not_empty(home, capsys):
    session = noted(home)
    prompted = noted(home)
    age(home, DAY)
    library.scan()
    prompted.main.prompt("Remember the primroses")
    age(home, DAY, prompted)
    said = prune(home, capsys, long_ago=0)
    assert f"Kept {prompted.id[:8]}, although it looks empty: its files changed" in said and "`chronicle process --no-summaries`" in said
    assert "Deleted 1 session." in said and library.removed() == [session.id]


def test_a_session_of_the_last_hour_may_go_on(home, capsys):
    session = noted(home)
    said = prune(home, capsys, long_ago=600)
    assert f"Kept {session.id[:8]}" in said and "in use in the last hour" in said and not library.removed()


def test_the_record_counts_and_not_the_index(home, capsys, monkeypatch):
    """As after a crash between the two, with the transcript gone since."""
    session = noted(home)
    age(home, DAY)
    library.scan()
    session.main.prompt("Archive the amaryllis")
    age(home, DAY)
    with monkeypatch.context() as crash:
        crash.setattr(library, "_index_capture", lambda *_: 1 / 0)
        library.scan()
    session.main.path.unlink()
    said = prune(home, capsys, long_ago=0)
    assert "something was said or done in it" in said and stored(session.id).exists()


def test_what_only_the_history_of_the_record_holds_counts(home, capsys):
    session = small(home)
    age(home, DAY)
    library.scan()
    session.main.path.write_bytes(b'{"type":"mode","mode":"default"}\n')
    said = prune(home, capsys)
    assert "Deleted" not in said and "Which seeds" in str(library.index(library.db.search, "seeds"))


def test_a_session_with_words_of_the_user_is_not_empty(home, capsys):
    session = noted(home)
    age(home, DAY)
    library.scan()
    with open(stored(session.id) / paths.SUMMARY_NAME, "a") as file:
        file.write("\nHere I chose the beans.\n")
    assert "you wrote something below its summary" in prune(home, capsys, long_ago=0) and stored(session.id).exists()


def test_a_damaged_record_is_not_empty(home, capsys):
    session = noted(home)
    age(home, DAY)
    library.scan()
    record = stored(session.id) / paths.RECORD_NAME
    record.write_bytes(record.read_bytes()[:-20])
    assert "its record cannot be read" in prune(home, capsys, long_ago=0) and record.exists()


def test_what_changes_while_the_user_is_asked_is_seen(home, capsys, monkeypatch):
    session = noted(home)
    age(home, DAY)
    library.scan()

    def ask(_: str) -> bool:
        session.main.prompt("Water the beans")
        return True

    monkeypatch.setattr(removing, "ask", ask)
    assert removing.delete([], all_empty=True) == 0
    said = capsys.readouterr().out
    assert "This deletes what Chronicle keeps of 1 session" in said and f"Kept {session.id[:8]}" in said and "Deleted" not in said
    assert stored(session.id).exists() and not library.removed()


# --- What cannot come back ---

def told(capsys, *sessions: Session) -> str:
    capsys.readouterr()
    assert removing.delete([session.id for session in sessions], sure=True) == 0
    return " ".join(capsys.readouterr().out.split())


def test_nothing_is_lost_while_the_transcript_is_whole(home, capsys):
    session = small(home)
    library.scan()
    session.main.prompt("And the peas?")
    said = told(capsys, session)
    assert "for good" not in said and "cannot be undone" not in said
    library.restore(session.id)
    assert "And the peas?" in (stored(session.id) / paths.DETAIL_NAME).read_text()


def test_nothing_is_called_lost_while_the_folder_of_the_transcripts_is_away(home, capsys):
    session = small(home)
    library.scan()
    away = home.projects.rename(home.projects.with_name("unmounted"))
    assert (f"Deleting {session.id[:8]} cannot be undone, unless {home.projects}, which cannot be read, still holds its transcripts."
            in told(capsys, session))
    assert removing.restore(None) == 0 and f"cannot come back: {home.projects} cannot be read" in " ".join(capsys.readouterr().out.split())
    away.rename(home.projects)
    library.restore(session.id)


def test_a_transcript_that_lost_its_beginning_is_named(home, capsys):
    kept, replaced = small(home), small(home)
    library.scan()
    replaced.main.path.write_bytes(b"")
    replaced.main.prompt("New work")
    library.scan()
    said = told(capsys, kept, replaced)
    assert f"Claude Code no longer has everything of {replaced.id[:8]}: what only Chronicle still holds is lost for good." in said


def test_a_transcript_that_was_replaced_since_the_last_recording_is_named(home, capsys):
    session = small(home)
    library.scan()
    session.main.path.write_bytes(b'{"type":"mode","mode":"default"}\n')
    assert "is lost for good" in told(capsys, session)


def test_saved_output_of_a_command_that_vanished_is_named(home, capsys):
    session = small(home)
    made, = session.main.reply(call("Bash", command="water --all", run_in_background=True))
    session.main.result(made, "started", structured={"backgroundTaskId": "b1"})
    output = session.task_output("b1", "All is watered\n")
    library.scan()
    output.unlink()
    assert "is lost for good" in told(capsys, session)


def test_no_transcript_at_all_is_named(home, capsys):
    session, other = small(home), small(home)
    library.scan()
    session.main.path.unlink()
    said = told(capsys, session, other)
    assert f"No transcript is left of {session.id[:8]}: deleting it cannot be undone." in said and "for good" not in said


def test_a_session_of_which_only_0_12_has_a_summary_is_kept(home, capsys):
    session = noted(home)
    old = paths.make_dir(paths.legacy_projects_dir() / "work-garden/sessions") / f"2031-01-01_1000_{session.id[:8]}_dig.md"
    old.write_text(notes.old_file(session.id, "Dig a bed", notes.START, "/work/garden", notes.WRITTEN))
    said = prune(home, capsys)
    assert "Chronicle 0.12 wrote a summary of it" in said and "Deleted" not in said
    assert "Dig a bed" in legacy.text(legacy.by_id()[session.id])
