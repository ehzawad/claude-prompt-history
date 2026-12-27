"""What the user does while Claude works: delete a session, restore it, turn summaries off, leave a project out."""
import pytest

from chronicle import daemon, db, deletions, gate, insight, library, paths, settings, story
from chronicle.claude_cli import Outcome, Result
from tests.support.sessions import Home

ANSWER = {"title": "Lavender", "outcome": "Lavender it is.", "what_happened": ["Lavender was chosen."], "decisions": [], "open_items": []}


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = Home(tmp_path)
    for name, value in {"HOME": tmp_path / "home", "CHRONICLE_HOME": tmp_path / "chronicle", "CLAUDE_CONFIG_DIR": home.root,
                        "CLAUDE_CODE_TMPDIR": tmp_path / "tmp"}.items():
        monkeypatch.setenv(name, str(value))
    monkeypatch.setattr(gate, "_tried", False)
    return home


@pytest.fixture
def claude(monkeypatch):
    """Answers in this process. `claude.meanwhile` is called during the first call, which is a good time to do something."""
    class Claude:
        answer, prompts = ANSWER, []

        def __call__(self, prompt, schema, **options):
            self.prompts.append(prompt)
            if len(self.prompts) == self.at:
                self.meanwhile()
            return Result(Outcome.OK, answer=self.answer, model="example")

    claude = Claude()
    claude.prompts, claude.at, claude.meanwhile = [], 1, lambda: None
    monkeypatch.setattr(gate, "call_claude", claude)
    return claude


def told(home, text="Plant lavender", **options):
    session = home.session(**options)
    session.main.prompt(text)
    session.main.reply("Done.")
    return session


def directory(session):
    return paths.session_dir(session.id, session.project)


def deletes(session, restore):
    def delete():
        assert library.remove([session.id]) == {}
        if restore:
            session.main.path.write_bytes(b"")
            session.main.prompt("Plant daisies")
            session.main.reply("Done.")
            library.restore(session.id)
    return delete


def left_of(word):
    """Where a word is still kept."""
    with db.connect() as conn:
        found = [row[0] for row in conn.execute("SELECT answer FROM calls WHERE answer IS NOT NULL")]
        found += [row[0] for row in conn.execute("SELECT text FROM entries")]
    found += [file.read_text() for top in (paths.sessions_dir(), paths.stories_dir()) for file in top.rglob("*.md")]
    found += [file.read_text() for top in (paths.sessions_dir(), paths.stories_dir()) for file in top.rglob("*.json")]
    return [text for text in found if word.lower() in text.lower()]


@pytest.mark.parametrize("restore", [False, True], ids=["deleted", "deleted and restored"])
def test_a_late_answer_about_a_deleted_session_leaves_no_trace(home, claude, restore):
    session = told(home)
    library.scan()
    claude.meanwhile = deletes(session, restore)
    outcome = library.summarize(directory(session))
    assert (outcome.state, outcome.calls) == ("deleted", 1) and not left_of("lavender")
    if restore:
        claude.answer = ANSWER | {"title": "Daisies", "outcome": "Daisies.", "what_happened": []}
        assert library.summarize(directory(session)).state == "ok" and "daisies" in claude.prompts[-1] and left_of("daisies")
        assert library.resolve(session.id).summary.state == "ok"


def long(home):
    """A session that is told in several parts, see test_by_hand_a_long_session_goes_on."""
    session = home.session(requests=False)
    for number in range(160):
        session.main.prompt(f"Row {number} " + "plant the lavender " * 300)
        session.main.reply("Done.")
    return session


@pytest.mark.parametrize("restore", [False, True], ids=["deleted", "deleted and restored"])
def test_no_further_part_of_a_deleted_session_is_sent(home, claude, restore):
    session = long(home)
    library.scan()
    claude.meanwhile = deletes(session, restore)
    assert library.summarize(directory(session)).state == "deleted"
    assert len(claude.prompts) == 1 and not left_of("lavender")


@pytest.mark.parametrize("name, value", [("summaries", False), ("skip_projects", ["garden"])])
def test_what_is_turned_off_holds_for_the_rest_of_a_long_session(home, claude, name, value):
    """For automatic summaries. It is no failure: turned on again, the parts that were paid for are not bought again."""
    other, session = told(home, "Paint the gate", project="-work-house"), long(home)
    other.main.path.write_text(other.main.path.read_text().replace("/work/garden", "/work/house"))
    settings.save("summaries", True)
    library.scan()
    before = settings.load()[name]
    claude.meanwhile = lambda: settings.save(name, value)
    assert daemon._summarize_one([]) == {"next": 0} and len(claude.prompts) == 1
    state = library.resolve(session.id).summary
    assert (state.state, state.note, state.retry_at) == ("none", "", 0)
    if name == "skip_projects":
        daemon._summarize_one([])
        assert library.resolve(other.id).summary.state == "ok" and len(claude.prompts) == 2, "the others go on"
        assert daemon._summarize_one([]) == {"next": float("inf")}
    settings.save(name, before)
    daemon._summarize_one([])
    assert library.resolve(session.id).summary.state == "ok" and len(claude.prompts) == len(set(claude.prompts))


def test_by_hand_a_long_session_goes_on(home, claude):
    session = long(home)
    library.scan()
    claude.meanwhile = lambda: settings.save("summaries", False)
    assert library.summarize(directory(session)).state == "ok" and len(claude.prompts) > 2


def test_what_was_restored_while_a_scan_waited_stays(home, monkeypatch):
    session = told(home)
    library.scan()
    monkeypatch.setattr(library, "removed", lambda: [session.id])  # as it was when the scan began
    assert library.scan().results == [] and library.resolve(session.id)  # it was not erased and recorded anew


def tells(session):
    """For a story and for the page of insight."""
    return {"observations": [{"title": "Lavender", "text": "Lavender again.", "figures": ["f1"]}],
            "overview": "Lavender everywhere.", "turning_points": [], "still_open": [], "chapters": [
        {"title": "Lavender", "paragraphs": [{"text": "Lavender was planted.", "sessions": [session.id[:8]]}]}]}


@pytest.mark.parametrize("write", [lambda: story.write("-work-garden"), insight.write], ids=["story", "insight"])
@pytest.mark.parametrize("restore", [False, True], ids=["deleted", "deleted and restored"])
def test_a_story_or_page_does_not_bring_back_what_was_deleted_while_it_was_written(home, claude, write, restore):
    session, other = told(home), told(home, "Water the beans")
    library.scan()
    library.summarize(directory(session))
    claude.answer = ANSWER | {"title": "Beans", "outcome": "Beans.", "what_happened": []}
    library.summarize(directory(other))
    claude.answer = tells(session)
    claude.at, claude.meanwhile = 3, deletes(session, restore)
    written = write()
    assert written.outcome is Outcome.TRANSIENT and "deleted" in written.message and len(claude.prompts) == 3
    text = written.path.read_text()
    assert "avender" not in text and (session.id in text) == restore and other.id in text and not left_of("lavender")


@pytest.mark.parametrize("write", [lambda: story.write("-work-garden"), insight.write], ids=["story", "insight"])
def test_a_session_whose_deletion_was_cut_short_is_not_told_of(home, claude, write):
    session, other = told(home), told(home, "Water the beans")
    library.scan()
    for one in (session, other):
        library.summarize(directory(one))
    deletions.mark(session.id)
    claude.answer = tells(other)
    text = write().path.read_text()
    assert session.id not in text and other.id in text


def test_a_long_story_stops_at_the_next_part(home, claude, monkeypatch):
    sessions = [told(home, f"Bed {number}") for number in range(4)]
    library.scan()
    for session in sessions:
        library.summarize(directory(session))
    monkeypatch.setattr(story, "_ROOM", 100)
    claude.answer = tells(sessions[0])
    claude.at, claude.meanwhile = 5, deletes(sessions[3], False)
    assert "deleted" in story.write("-work-garden").message and len(claude.prompts) == 5


def test_a_deletion_is_known_to_work_that_began_before_it(home):
    one, two = ("11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222")
    before = deletions.known()
    assert not deletions.any_since(before, [one, two])
    deletions.mark(one)
    during = deletions.known()
    assert deletions.any_since(before, [one, two]) and not deletions.any_since(before, [two])
    deletions.undo(one)
    after = deletions.known()
    assert deletions.any_since(before, [one]) and deletions.any_since(during, [one]) and not deletions.any_since(after, [one])
    deletions.mark(one)
    deletions.undo(one)
    assert deletions.any_since(after, [one]) and library.removed() == []
