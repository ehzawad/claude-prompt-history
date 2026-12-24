"""detail.html as a file: what stands in it without scripts, and the data packed into it."""
import base64
import gzip
import hashlib
import json
import re
from html.parser import HTMLParser

import pytest

from chronicle import facts, page, sources
from chronicle.model import every_call
from tests.support import sessions
from tests.support.models import derive, of, said
from tests.support.sessions import MODEL, PDF, call, image

RECORD = "ab" * 32
HOSTILE = '</script></title><img src=x onerror="alert(1)">\'"><svg/onload=alert(2)><!-- '
TAGS = set("""html head meta title style body a div form nav details summary small ol ul li section main header h1 h2 h3
    h4 p noscript article span time dl dt dd table thead tbody tr th td code br strong img script""".split())


class Static(HTMLParser):
    """The page without its scripts."""

    def __init__(self, text: str):
        super().__init__(convert_charrefs=True)
        self.tags: list[tuple[str, dict]] = []
        self.pieces: list[str] = []
        self.inside: list[str] = []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))
        self.inside.append(tag)

    def handle_endtag(self, tag):
        self.inside.append("")

    def handle_data(self, data):
        if not self.inside or self.inside[-1] not in ("script", "style"):
            self.pieces.append(data)

    @property
    def text(self) -> str:
        return "".join(self.pieces)

    def all(self, tag: str, kind: str | None = None) -> list[dict]:
        return [attrs for name, attrs in self.tags
                if name == tag and (kind is None or kind in (attrs.get("class") or "").split())]


class Apart(HTMLParser):
    """What was said in the conversation, in the boxes that are set apart and outside them."""

    def __init__(self, page: str):
        super().__init__(convert_charrefs=True)
        self.opened, self.inside, self.outside = [], "", ""
        self.feed(re.search(r'<section id="conversation".*?</section>', page, re.S)[0])

    def handle_starttag(self, tag, attrs):
        if tag == "details":
            self.opened.append(dict(attrs).get("class") == "apart")

    def handle_endtag(self, tag):
        if tag == "details":
            self.opened.pop()

    def handle_data(self, data):
        if any(self.opened):
            self.inside += data
        else:
            self.outside += data


@pytest.fixture
def home(tmp_path):
    return sessions.Home(tmp_path)


@pytest.fixture
def out(tmp_path):
    return tmp_path / "out"


def render(session, out) -> str:
    page.write(session, facts.compute(session), RECORD, out / "detail.html")
    return (out / "detail.html").read_text("utf-8")


def packed(text: str) -> list[tuple[dict, list[dict]]]:
    """(attributes, nodes) of each segment."""
    found = []
    for attributes, data in re.findall(r'<script type="application/x-chronicle"([^>]*)>([^<]*)</script>', text):
        lines = gzip.decompress(base64.b64decode(data, validate=True)).split(b"\n")
        found.append((dict(re.findall(r'data-(\w+)="([^"]*)"', attributes)), [json.loads(line) for line in lines]))
    return found


def index(text: str) -> dict:
    data = re.search(r'<script type="application/gzip" id="index">([^<]*)</script>', text)[1]
    return json.loads(gzip.decompress(base64.b64decode(data, validate=True)))


# --- The head ---

def test_policy_comes_first_and_allows_only_this_style_and_script(home, out):
    sessions.small(home)
    text = render(derive(home, out), out)
    policy = re.search(r"<meta [^>]*>", text)[0]
    assert policy.startswith('<meta http-equiv="Content-Security-Policy"')
    assert "default-src 'none'" in policy and "base-uri 'none'" in policy and "form-action 'none'" in policy
    for tag, name in (("script", "script-src"), ("style", "style-src")):
        content = re.search(rf"<{tag}>(.*?)</{tag}>", text, re.S)[1]
        assert f"{name} 'sha256-{base64.b64encode(hashlib.sha256(content.encode()).digest()).decode()}'" in policy
    assert "http" not in policy.replace("http-equiv", "")


def test_a_page_is_current_only_for_its_record_and_its_version(home, out, monkeypatch):
    sessions.small(home)
    detail = out / "detail.html"
    assert not page.is_current(detail, RECORD)
    session = derive(home, out)
    render(session, out)
    assert page.is_current(detail, RECORD)
    assert not page.is_current(detail, "cd" * 32)
    monkeypatch.setattr(page, "__version__", "9.9.9")
    assert not page.is_current(detail, RECORD)
    monkeypatch.undo()
    asset = page._asset
    monkeypatch.setattr(page, "_asset", lambda name: asset(name) + "\n")
    assert not page.is_current(detail, RECORD)


def test_the_same_session_gives_the_same_bytes(home, out):
    sessions.everything(home)
    session = derive(home, out)
    assert render(session, out) == render(session, out)


# --- Without scripts ---

def test_the_outline_holds_every_prompt_reply_agent_and_total(home, out):
    sessions.everything(home)
    session = derive(home, out)
    found = facts.compute(session)
    static = Static(render(session, out))
    said = [part["text"] for node in of(session, "turn") if node["origin"] in facts.PROMPTS
            for part in node["body"] if "text" in part]
    said += [block["text"] for step in of(session, "step", stop="end_turn") for block in step["blocks"]
             if block["t"] == "text"]
    assert len(said) > 10
    assert [text for text in said if text not in static.text] == []
    ids = {attrs.get("id") for _, attrs in static.tags}
    assert {one.id for one in (*session.agents, *session.workflows)} <= ids
    assert {node["id"] for node in of(session, "turn")} <= ids
    for value in (*[found["usage"][name] for name in facts.TOKENS], found["steps"], found["calls"]):
        assert f"{value:,}" in static.text
    assert "Garden work" in static.text and "1 failed" in static.text and "1 denied" in static.text
    assert "running when captured" in static.text


def test_every_node_of_every_thread_can_be_opened(home, out):
    sessions.everything(home)
    session = derive(home, out)
    static = Static(render(session, out))
    opened: dict[str, list[int]] = {}
    for one in static.all("div", "work"):
        opened.setdefault(one["data-thread"], []).extend(range(int(one["data-from"]), int(one["data-to"]) + 1))
    for thread in session.threads:
        shown = [place for place, node in enumerate(thread.nodes)
                 if thread.id == "main" and node["t"] == "turn" and node["origin"] in facts.PROMPTS]
        assert sorted(opened[thread.id] + shown) == list(range(len(thread.nodes)))
    assert opened[page.SHAPES] == list(range(len(session.shapes)))


def test_agents_stand_below_what_started_them(home, out):
    sessions.everything(home)
    session = derive(home, out)
    text = render(session, out)
    parent = next(agent for agent in session.agents if agent.description == "Weed beds")
    child = next(agent for agent in session.agents if agent.parent == parent.id)
    entry = text[text.index(f'<li id="{parent.id}"'):]
    assert child.id in entry[:entry.index("</li>\n</ul>")]
    for flow in session.workflows:
        entry = text[text.index(f'<li id="{flow.id}"'):]
        assert all(name in entry[:entry.index("</ul>")] for name in flow.agents)


def test_a_command_reads_as_typed_and_keeps_what_was_recorded(home, out):
    main = home.session().main
    main.command("/review", "beds & rows")
    main.prompt("<bash-input>ls beds</bash-input>")
    text = render(derive(home, out), out)
    assert '<div class="text typed">/review beds &amp; rows</div>' in text
    assert "&lt;command-name&gt;/review&lt;/command-name&gt;" in text
    assert '<div class="text typed">! ls beds</div>' in text


def test_a_prompt_shows_what_claude_was_sent_around_it(home, out):
    main = home.session().main
    main.prompt("Plant peas")
    main.midturn("In <short> rows")
    text = render(derive(home, out), out)
    assert '<div class="text">In &lt;short&gt; rows</div>' in text
    assert "The user sent a message while you were working:\nIn &lt;short&gt; rows\n" in text


def test_a_notification_is_told_without_its_escapes(home, out):
    main = home.session().main
    main.prompt("Go")
    main.prompt("<task-notification>\n<summary>\"plan -&gt; draft &amp; &amp;lt;b&amp;gt;\" completed</summary>\n</task-notification>",
                origin="task-notification", source="system")
    main.prompt("Write &gt; as &amp;gt;")
    text = Static(render(derive(home, out), out)).text
    assert '"plan -> draft & &lt;b&gt;" completed' in text and "Write &gt; as &amp;gt;" in text


def test_a_prompt_from_a_program_is_a_prompt(home, out):
    home.session().main.linked("user", message={"role": "user", "content": "Count the pots"}, promptSource="sdk")
    session = derive(home, out)
    assert facts.compute(session)["prompts"] == 1
    static = Static(render(session, out))
    assert "Prompt from a program" in static.text and "Count the pots" in static.text
    assert "You " not in static.text


def test_images_and_files_of_a_prompt(home, out):
    main = home.session().main
    main.prompt([image()])
    main.prompt([{"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                                 "data": base64.b64encode(PDF).decode()}}])
    static = Static(render(derive(home, out), out))
    shown, = static.all("img")
    assert (out / shown["src"]).is_file() and shown["alt"] and shown["loading"] == "lazy"
    linked = [attrs["href"] for attrs in static.all("a") if attrs["href"].startswith("files/")]
    assert [(out / name).read_bytes() for name in linked] == [PDF]
    assert "1 image" in static.text and "1 file" in static.text


def test_only_stored_files_are_loaded_or_linked():
    for name in ("../secret.png", "files/../x.png", "https://example.invalid/x.png", "files/" + "0" * 64, None, 3):
        assert page._file({"file": name, "media": "image/png", "bytes": 1}) == ""


def test_rewound_and_lost_parts_are_set_apart(home, out):
    main = home.session().main
    dead = main.prompt("Paint it red")
    main.reply("It is red.")
    main.rewind(dead)
    main.prompt("Paint it green")
    main.reply("It is green.")
    text = render(derive(home, out), out)
    apart = re.search(r'<details class="apart">.*?</details>', text, re.S)[0]
    assert "Rewound" in apart and "Paint it red" in apart and "It is red." in apart and "green" not in apart


def test_a_reply_that_was_made_again_is_set_apart_with_its_work(home, out):
    main = home.session(requests=False).main
    asked = main.prompt("Which colour?")
    main.result(main.reply(call("Bash", command="ls paint"))[0], "red green")
    main.reply("It is red.")
    main.parent = asked["uuid"]
    main.reply("It is green.")
    text = render(derive(home, out), out)
    before, apart, after = re.split(r'(<details class="apart">.*?</details>)', text, flags=re.S)
    assert "Which colour?" in before and 'class="work' not in before.partition('id="conversation"')[2]
    assert "Rewound" in apart and "1 tool call" in apart and "It is red." in apart and "green" not in apart
    assert "It is green." in after and "red" not in after.partition("</article>")[0]


@pytest.mark.parametrize("came", [
    lambda main: main.prompt("<command-name>/cost</command-name>\n<command-message>cost</command-message>\n<command-args></command-args>"),
    lambda main: main.midturn("Or a pale one"),
    lambda main: main.notification("b1"),
    lambda main: main.prompt("Hello from next door", origin="peer"),
], ids=["a command", "a message while Claude worked", "a notification", "a message of another session"])
def test_a_reply_that_was_made_again_after_something_else_came_is_not_set_apart(home, out, came):
    main = home.session(requests=False).main
    asked = main.prompt("Which colour?")
    main.reply("It is red.")
    came(main)
    main.reply("Red, still.")
    main.parent = asked["uuid"]
    main.result(main.reply(call("Bash", command="ls paint"))[0], "pale")
    main.reply("It is green.")
    main.prompt("Good")
    main.reply("Painted.")
    session = derive(home, out)
    shown = Apart(render(session, out))
    assert re.findall("Which|red|still|tool call|green|Good|Painted", shown.outside) == [
        "Which", "Which", "tool call", "green", "Good", "Painted"]
    assert re.findall("Which|red|still|tool call|green|Good|Painted", shown.inside) == ["red", "still"]
    # It answers the prompt that it was made from.
    first, *_, green, painted = [node for node in session.threads[0].nodes if node["t"] == "step" or said(node) == "Which colour?"]
    assert (said(green), green["branch"], green["turn"]) == ("It is green.", "live", first["id"]) and said(painted) == "Painted."


def test_a_reply_that_was_made_again_twice_stands_under_no_other_prompt(home, out):
    main = home.session(requests=False).main
    asked = main.prompt("Which colour?")
    main.reply("It is red.")
    shape = main.prompt("Which shape?")
    main.reply("It is round.")
    for colour in ("green", "blue"):
        main.parent = asked["uuid"]
        if colour == "blue":
            main.linked("system", subtype="informational", content="Another model answers", level="info")
        main.result(main.reply(call("Bash", command="ls paint"))[0], "paint")
        main.reply(f"It is {colour}.")
    text = render(derive(home, out), out)
    shown = Apart(text)
    words = "Which \\w+|red|round|tool call|green|blue|note"
    assert re.findall(words, shown.outside) == ["Which colour", "Which colour", "tool call", "blue"]
    assert re.findall(words, shown.inside) == ["red", "Which shape", "round", "Which colour", "tool call", "green"]
    under = re.search(rf'<article class="turn prompt" id="t-{shape["uuid"][:4]}.*?</article>', text, re.S)[0]
    assert "It is round." in under and "green" not in under
    # What was said again stands in one piece each time, and names what it answers.
    named = f'<div class="turn start">\n<p class="back">Back to <a href="#t-{asked["uuid"][:8]}">Which colour?</a></p>'
    assert text.count(named) == text.count('<div class="turn start">') == 2


def test_the_tokens_of_replies_that_were_all_taken_back_are_named(home, out):
    main = home.session(requests=False).main
    dead = main.prompt("Paint it red")
    main.reply("It is red.")
    main.rewind(dead)
    main.prompt("Paint it green")
    text = Static(render(derive(home, out), out)).text
    assert "Models and tokens" in text and "Not counted: rewound" in text


def test_a_cut_reply_is_shown_and_says_why(home, out):
    main = home.session().main
    main.prompt("Tell me everything")
    main.reply("Everything starts", stop="max_tokens")
    text = render(derive(home, out), out)
    assert "Everything starts" in Static(text).text and "stopped: max_tokens" in text


def test_facts_that_are_lists_link_to_their_calls(home, out):
    main = home.session().main
    main.prompt("Plant and commit")
    made, committed, sent = main.reply(
        call("Write", file_path="/work/garden/a & b.txt", content="one\ntwo\n"), call("Bash", command="git commit -m 'Plant'"),
        call("Bash", command="git push"))
    main.result(made, "File created successfully at: /work/garden/a & b.txt", structured={
        "type": "create", "filePath": "/work/garden/a & b.txt", "structuredPatch": []})
    main.result(committed, "[main 1234567] Plant <beans>\n")
    main.result(sent, "To shed\n   1a2b3c4..2b3c4d5  main -> peas")
    session = derive(home, out)
    text = render(session, out)
    ids = [block["id"] for step in of(session, "step") for block in every_call(step)]
    at = of(session, "step")[0]["at"]
    for name in ids:  # said by its time: an id means nothing to a reader
        assert f'<a href="#{name}"><time datetime="{at}">{at[:10]} {at[11:16]}</time></a>' in text
        assert name not in Static(text).text
    assert "/work/garden/a &amp; b.txt" in text and "+2 −0" in text and "Plant &lt;beans&gt;" in text
    assert "<td>peas</td>" in text


def test_a_file_that_was_changed_in_a_worktree_shows_both_places(home, out):
    main = home.session().main
    main.prompt("Plant")
    copy = "/work/garden/.claude/worktrees/north/bed.py"
    made, = main.reply(call("Write", file_path=copy, content="wet"))
    main.result(made, f"File created successfully at: {copy}", structured={"type": "create", "filePath": copy})
    text = Static(render(derive(home, out), out)).text
    assert "/work/garden/bed.py (created)" in text and f"in a worktree: {copy}" in " ".join(text.split())


def test_facts_say_what_is_not_known(home, out):
    main = home.session().main
    main.prompt("Plant and send")
    made, lost, sent, merged = main.reply(*(call("Bash", command=command) for command in (
        "./plant", "./dig", "git commit -q -m Plant", "gh pr merge 7")))
    main.result(made, "", structured={"bashEditDiff": {"files": [{"filePath": "/bed", "hunks": [{"lines": ["+wet"]}]}]}})
    main.result(lost, "", structured={"bashEditDiff": {"files": [], "unavailable": True}})
    main.result(sent, "", structured={"gitOperation": {"commit": {"sha": "1a2b3c4", "kind": "committed"}}})
    main.result(merged, "", structured={"gitOperation": {"pr": {"number": 7, "action": "merged"}}})
    text = Static(render(derive(home, out), out)).text
    assert "Files may be missing here: Claude Code could not tell what 1 command changed." in text
    assert "1 command whose changes to files are not known" in text
    assert all(said in text for said in ("1a2b3c4", "not reported", "#7 (merged)"))


@pytest.mark.parametrize("times", [1, 2])
def test_what_is_not_there_is_counted_in_words(home, out, monkeypatch, times):
    monkeypatch.setattr(sources, "KEPT_BYTES", 40_000)
    session = home.session(requests=False)
    main = session.main
    main.prompt("Plant")
    for number in range(times - 1):
        session.write(f"notes/seeds{number}.txt", "seed\n" * 9000)  # that no call names
    for number in range(times):
        gone, cut, unlisted, helper = main.reply(*(call("Bash", command=f"./{name}") for name in ("gone", "cut", "dig")), call("Agent", prompt="Dig"))
        main.persisted(gone, "drop\n", keep=False)
        main.persisted(cut, "drip\n" * 9000)
        main.result(unlisted, "", structured={"bashEditDiff": {"files": [], "unavailable": True}})
        main.result(helper, "Dug", structured={"agentId": f"a{number}", "status": "completed"})
        main.reply(call("Read", file_path="/bed"))
        main.queued(f"And water {number}")
        main.raw(b"{broken")
    model = derive(home, out)
    found = facts.compute(model)["missing"]
    assert found.keys() == page._ONE.keys()
    shown = re.search("Not there(.*?)</div>", render(model, out), re.S)[1]
    for many, one in page._ONE.items():
        assert f"{found[many]} {one if found[many] == 1 else many}<" in shown
    assert (found["files of which only the start was kept"], found["unreadable rows"]) == (2 * times - 1, times)


def test_facts_say_which_commits_and_pushes_are_listed(home, out):
    main = home.session().main
    main.prompt("Try")
    for command, said in (("pytest -q", "1 passed in 0.1s"), ("git commit -m Plant", "[main 1a2b3c4] Plant"), ("git commit -qm Dig", ""),
                          ("git push", "To shed\n   1a2b3c4..2b3c4d5  main -> main")):
        made, = main.reply(call("Bash", command=command))
        main.result(made, said)
    text = Static(render(derive(home, out), out)).text
    assert "A quiet commit reports nothing, so it is only in the calls." in text
    assert "A quiet push, or one whose report was cut short and may be that of a fetch, is only in the calls." in text
    assert "Test runs" not in text


def test_figures_explain_themselves(home, out):
    main = home.session().main
    main.prompt("Plant")
    main.reply("Planted.", usage={"input_tokens": 48, "output_tokens": 1892, "cache_creation_input_tokens": 10345,
                                  "cache_read_input_tokens": 194075})
    main.note("cost-state", totalCostUSD=1234.5)
    figures = Static(render(derive(home, out), out)).text.partition("Input tokens")[2]
    assert figures.startswith("204,468 194,075 from the cache, 10,345 written to the cache, 48 not cached")
    assert "Output tokens1,892" in figures and "Cost$1,234.50 Claude Code's own estimate" in figures
    assert "Input from the cacheInput written to the cacheInput not cachedOutputof which thinking" in figures
    assert figures.count("Cost") == 1  # it stands with the figures only


def test_figures_that_nobody_recorded_are_left_out(home, out):
    main = home.session().main
    main.prompt("Plant")
    text = Static(render(derive(home, out), out)).text
    assert not [name for name in ("Input tokens", "Output tokens", "Cost", "Files changed", "Commits", "+0") if name in text]


def test_text_from_the_session_never_becomes_markup(home, out):
    session = home.session()
    main = session.main
    main.prompt(HOSTILE + "prompt")
    main.command("/" + HOSTILE, HOSTILE + "args")
    first, helper = main.reply(HOSTILE + "text", call("Bash", command="git commit -m x"),
                               call("Agent", prompt="x", description=HOSTILE + "agent", subagent_type=HOSTILE))
    main.result(first, f"[{HOSTILE}branch 1234567] {HOSTILE}subject\n")
    session.agent(helper).reply("Done")
    main.notification("t1" + HOSTILE)
    run = session.workflow(HOSTILE.replace("/", "") + "flow", ["one"])
    main.reply(HOSTILE + "reply", stop=HOSTILE)
    main.note("pr-link", prUrl="javascript:alert(3)", prNumber=1, prRepository=HOSTILE)
    main.note("custom-title", customTitle=HOSTILE + "title")
    main.linked("user", message={"role": "user", "content": "x"}, cwd=HOSTILE)
    static = Static(render(derive(home, out), out))
    assert run.agents
    assert {tag for tag, _ in static.tags} <= TAGS
    assert not [name for _, attrs in static.tags for name in attrs if name.startswith("on")]
    assert all(re.match(r"#|https?://|files/|summary\.md$", attrs["href"]) for attrs in static.all("a"))
    assert not static.all("img")
    for name in ("prompt", "args", "agent", "subject", "reply", "title"):
        assert HOSTILE + name in static.text
    assert "javascript:alert(3)" in static.text


@pytest.mark.parametrize("rows", [[], sessions.damaged_rows()], ids=["empty", "damaged"])
def test_a_session_without_a_conversation_still_has_a_page(home, out, rows):
    main = home.session(requests=False).main
    main.note("mode", mode="default")
    for line in rows:
        main.raw(line)
    session = derive(home, out)
    text = render(session, out)
    assert "<h1>" in text and "About this record" in text
    assert sum(len(nodes) for _, nodes in packed(text)) == sum(len(thread.nodes) for thread in session.threads) + len(session.shapes)


# --- The data ---

def test_the_data_is_the_model_in_order(home, out):
    sessions.everything(home)
    session = derive(home, out)
    text = render(session, out)
    threads: dict[str, list] = {}
    for number, (attributes, nodes) in enumerate(packed(text)):
        assert attributes["seg"] == str(number)
        assert int(attributes["first"]) == len(threads.setdefault(attributes["thread"], []))
        threads[attributes["thread"]] += nodes
    expected = {thread.id: thread.nodes for thread in session.threads} | {page.SHAPES: session.shapes}
    assert threads == expected == json.loads(json.dumps(expected))


def test_long_threads_are_split_between_nodes(home, out, monkeypatch):
    monkeypatch.setattr(page, "SEGMENT_BYTES", 5000)
    main = home.session(requests=False).main
    main.prompt("Start")
    for number in range(20):
        main.reply(f"Reply {number} " + "x" * (30_000 if number == 7 else 400))
    session = derive(home, out)
    segments = [(attributes, nodes) for attributes, nodes in packed(render(session, out)) if attributes["thread"] == "main"]
    assert [node for _, nodes in segments for node in nodes] == session.threads[0].nodes
    sizes = [sum(len(json.dumps(node, separators=(",", ":"))) for node in nodes) for _, nodes in segments]
    assert len(segments) > 3 and sorted(sizes)[-2] <= 5000 < sizes[sizes.index(max(sizes))]
    assert len(segments[sizes.index(max(sizes))][1]) == 1


def test_the_index_knows_every_id(home, out):
    sessions.everything(home)
    session = derive(home, out)
    known = index(render(session, out))
    for thread in session.threads:
        assert [line.split(" ") for line in known["places"][thread.id]] == \
            [[node["id"], *(one["id"] for one in every_call(node))] for node in thread.nodes]
    assert known["about"].keys() == {one.id for one in (*session.agents, *session.workflows)}
    twice = next(agent for agent in session.agents if len(agent.runs) == 2)
    assert [run["report"][0]["text"] for run in known["about"][twice.id]["runs"]] == ["Beds are weeded.", "Path weeded."]


def test_replaced_titles_and_permission_modes_stand_in_the_record(home, out):
    session = home.session()
    session.main.prompt("Go")
    session.main.note("ai-title", aiTitle="Planting <beans>")
    session.main.note("permission-mode", permissionMode="acceptEdits")
    session.title("Garden")
    text = render(derive(home, out), out)
    assert "<dt>Other titles</dt><dd>Planting &lt;beans&gt;</dd>" in text
    assert "<dt>Permission modes</dt><dd>default, acceptEdits</dd>" in text


def test_models_are_named_in_the_facts(home, out):
    sessions.small(home)
    assert MODEL in Static(render(derive(home, out), out)).text
