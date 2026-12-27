"""The packed program and the source code read the same sessions: they must write and print the same."""
import gzip
import os
import re
import subprocess
import sys

import pytest

from tests.scenarios.checks import unpacked
from tests.scenarios.person import RELEASE
from tests.support import sessions
from tests.support.computer import REPO
from tests.support.sessions import call

pytestmark = pytest.mark.skipif(not RELEASE, reason="needs a packed release in CHRONICLE_TEST_RELEASE")

COMMANDS = [("process", "--all"), ("process",), ("list", "--all"), ("show", "1"), ("show", "2", "--path"), ("search", "beans"),
            ("config",), ("config", "nonsense", "1"), ("show", "no such thing"), ("delete", "3", "--yes"), ("restore",), ("process", "--dry-run"),
            ("doctor", "--verify"), ("-h",), ("process", "-h"), ("nonsense",), ("story", "one"), ("insight",)]
_CHANGING = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z|\b[0-9a-f]{64}\b|[\d.]+ [GM]B free"
                       r"|(?<=, on )\d{4}-\d\d-\d\d \d\d:\d\d UTC"  # when a summary was written
                       r"|(?<= data-full>)[^<]+")  # and when a session was captured


@pytest.fixture
def garden(person):
    """Sessions of every shape, one with strange letters, and one that will be deleted."""
    for name in ("one", "two"):
        session = sessions.everything(person.home, project=f"-work-{name}")
        person.settle(session, f"/work/{name}", hours=30)
    strange = person.home.session(40)
    strange.main.prompt("Ağaç 木 \U0001f331 e\u0301 \u202e abc \x1b[31m beans")
    made, = strange.main.reply(call("Edit", file_path="/work/garden/Çiçek.txt", old_string="a\n", new_string="b\nc\n"))
    strange.main.result(made, "Done \0 \r\n")
    strange.main.reply("Ready, naïvely.")
    person.settle(strange, "/work/garden", hours=40)
    person.works("Plant beans", hours=50)
    return person


def source_program(person, home):
    """The same person with the program from the source code and another CHRONICLE_HOME."""
    env = person.env | {"CHRONICLE_HOME": str(home), "PYTHONPATH": str(REPO), "PYTHONDONTWRITEBYTECODE": "1"}

    def run(*words: str):
        return subprocess.run([sys.executable, "-W", "ignore", "-m", "chronicle", *words], env=env, cwd=person.root, input="",
                              capture_output=True, text=True)
    return run


def content(path, home) -> object:
    """A file without the times and hashes that every run makes anew."""
    if path.parent == home / "deleted":
        return None  # no two deletions write the same
    data = gzip.decompress(path.read_bytes()) if path.suffix == ".gz" else path.read_bytes()
    if path.suffix in (".gz", ".json", ".md", ".html"):
        return _CHANGING.sub("*", data.decode().replace(str(home), "HOME"))
    return data


def files(home) -> dict[str, object]:
    return {str(path.relative_to(home)): content(path, home) for top in ("sessions", "stories", "deleted", "config.json")
            for path in ([home / top] if (home / top).is_file() else sorted((home / top).rglob("*"))) if path.is_file()}


def test_both_programs_write_and_print_the_same(garden, tmp_path):
    person, home = garden, tmp_path / "from-source"
    run = source_program(person, home)
    for words in COMMANDS:
        if words[0] == "story":
            person.claude_tells("Beans and peas.", next(person.home.projects.glob("-work-one/*.jsonl")).stem)
        elif words[0] == "insight":
            person.claude_observes("Beans came first.")
        packed, source = person(*words), run(*words)
        shown = [sorted(_CHANGING.sub("*", text.replace(os.path.realpath(place), "HOME").replace(str(place), "HOME")).splitlines())
                 for text, place in ((packed.out + packed.err, person.chronicle), (source.stdout + source.stderr, home))]
        assert (shown[0], packed.code) == (shown[1], source.returncode), words
    packed, source = files(person.chronicle), files(home)
    assert set(packed) == set(source) and len([name for name in packed if name.endswith("record.jsonl.gz")]) == 3
    assert "Beans and peas." in packed["stories/-work-one/story.md"] and "Beans came first." in packed["stories/insight.html"]
    for name in packed:
        one, other = packed[name], source[name]
        if name.endswith("detail.html"):
            one, other = (_CHANGING.sub("*", unpacked(page)) for page in (one, other))  # two zlibs may pack differently
        assert one == other, name


def test_a_home_can_change_between_both_programs(garden, tmp_path):
    """What one wrote the other one takes as it is: nothing is captured or paid for again."""
    person = garden
    assert person("process", "--all").code == 0
    calls, before = len(person.claude.calls), files(person.chronicle)
    done = source_program(person, person.chronicle)("process", "--all")
    assert done.returncode == 0 and "Nothing new" in done.stdout and len(person.claude.calls) == calls
    assert files(person.chronicle) == before
    for session in person.home.projects.glob("*/*.jsonl"):
        assert (person.stored(session.stem) / "detail.html").exists()


def test_folders_and_words_are_utf_8_in_every_locale(person, tmp_path):
    env, folder = {"LC_ALL": "en_US.ISO8859-1"}, tmp_path / "сад"
    if sys.platform != "darwin":  # where few computers have this one
        if not os.path.exists("/usr/share/i18n/charmaps/ISO-8859-1.gz") and not os.environ.get("CI"):
            pytest.skip("needs the package `locales`")
        subprocess.run(["localedef", "-i", "en_US", "-f", "ISO-8859-1", tmp_path / env["LC_ALL"]], check=True)
        env["LOCPATH"] = str(tmp_path)
    folder.mkdir()
    person.works("Посади бобы", folder=str(folder))
    assert person("process", "--no-summaries", env=env).code == 0
    for words in (["list", "--project"], ["list", "--project", folder], ["search", "бобы"]):
        assert "Посади бобы" in person(*words, cwd=folder, env=env).out, words
