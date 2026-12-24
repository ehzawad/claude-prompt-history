"""detail.html in a real browser, opened from its file."""
import json
import re
from pathlib import Path

import pytest

from chronicle import facts, page, sources
from chronicle.model import every_call
from tests.browser.chrome import drive, needs_chrome
from tests.support import sessions
from tests.support.models import calls, derive, of
from tests.support.sessions import call, image, png, text

OVERLAPS = Path(__file__).with_name("browser").joinpath("overlaps.js").read_text()

pytestmark = needs_chrome

HOSTILE = '</script></title><img src=x onerror="alert(1)">\'"><svg/onload=alert(2)><a href=javascript:alert(3)>'

# Opens everything that can be opened, until nothing closed is left.
OPEN_ALL = """(async () => {
  for (;;) {
    document.querySelectorAll("details").forEach(one => { one.open = true; });
    document.querySelectorAll("button.more").forEach(one => one.click());
    const closed = [...document.querySelectorAll("main button[aria-expanded=false]")];
    closed.forEach(one => one.click());
    do await new Promise(later => setTimeout(later, 10)); while (document.querySelector("[aria-busy]"));
    if (!closed.length) return document.querySelectorAll("*").length;
  }
})()"""
STATUS = 'document.querySelector("[role=status]").textContent'


def search(query, kind=""):
    """Steps that search and wait for the answer, which the last step gives."""
    chip = f"""[...document.querySelectorAll(".kinds button")].find(one => one.textContent === {json.dumps(kind)}).click()"""
    return [
        {"run": f"""(() => {{ document.querySelector("input[type=search]").value = {json.dumps(query)};
          {chip if kind else 'document.querySelector("form").requestSubmit()'} }})()"""},
        {"until": f"/result|Nothing/.test({STATUS})"}, {"run": STATUS}]


def shown(name, inside=""):
    """An expression that tells whether the place with this id is on the screen, marked, and holds a text."""
    return f"""(() => {{ const here = document.querySelector(".here"); if (!here) return false;
      const box = here.getBoundingClientRect(), bar = document.getElementById("tools").offsetHeight;
      return (here.id || here.dataset.id) === {json.dumps(name)} && box.bottom > bar && box.top < innerHeight
        && here.textContent.includes({json.dumps(inside)}) && !document.querySelector("[aria-busy]"); }})()"""


@pytest.fixture
def home(tmp_path):
    return sessions.Home(tmp_path)


@pytest.fixture
def made(home, tmp_path):
    """(session, address of its page) for the session written so far."""
    def make():
        session = derive(home, tmp_path / "out")
        page.write(session, facts.compute(session), "ab" * 32, tmp_path / "out" / "detail.html")
        return session, (tmp_path / "out" / "detail.html").as_uri()
    return make


def test_everything_opens_without_a_complaint(home, made):
    sessions.everything(home)
    session, address = made()
    results, log = drive(
        {"open": address}, {"run": OPEN_ALL}, {"run": "document.querySelector('main').textContent"},
        {"run": """[...document.images].every(one => { one.loading = "eager"; return true; })"""},
        {"until": "[...document.images].every(one => one.complete && one.naturalWidth > 0) && document.images.length"},
        {"run": "document.querySelector('.all').click()"}, {"run": "document.querySelector('.all').click()"},
        {"run": "new Promise(later => setTimeout(later, 100))"},
        {"run": "document.querySelectorAll('#conversation .work:not(.about) > .inside').length"})
    assert log == []
    seen = results[2]
    for node in session.nodes:
        for part in (*node.get("body", ()), *node.get("sent", ()), *node.get("blocks", ())):
            assert part.get("text", "") in seen
    for one in calls(session):
        for part in (one["result"] or {}).get("body", ()):
            assert part.get("text", "") in seen
    assert results[4]["value"] >= 2
    assert results[-1] == 0  # closing gives the elements back


def test_every_id_leads_to_its_place(home, made):
    sessions.everything(home)
    session, address = made()
    names = [node["id"] for node in session.nodes] + [one["id"] for one in calls(session)] + [
        one["id"] for one in session.shapes] + [one.id for one in (*session.agents, *session.workflows)]
    results, log = drive({"open": address}, {"run": f"""(async () => {{
        const wrong = [];
        for (const name of {json.dumps(names)}) {{
          location.hash = name;
          const start = performance.now();
          const there = () => {{ const here = document.querySelector(".here"); return here && (here.id || here.dataset.id) === name; }};
          while (!there() && performance.now() - start < 1000) await new Promise(later => setTimeout(later, 2));
          await new Promise(requestAnimationFrame);
          const box = document.querySelector(".here")?.getBoundingClientRect();
          if (!there() || box.bottom < 0 || box.top > innerHeight || !box.height) wrong.push(name);
        }}
        return wrong;
      }})()"""})
    assert len(names) > 100
    assert (results[1], log) == ([], [])


def test_a_link_from_outside_opens_a_call_inside_an_agent(home, made):
    sessions.everything(home)
    session, address = made()
    wanted = next(one for one in calls(session) if one["input"] == {"command": "ls pots | wc -l"})
    results, log = drive({"open": f"{address}#{wanted['id']}"}, {"until": shown(wanted["id"], "ls pots | wc -l")},
                         {"run": "document.activeElement.dataset.id"}, {"open": f"{address}#c-nothere"},
                         {"until": f"{STATUS}.includes('c-nothere')"}, {"open": f"{address}#%E0%A4%A"}, {"until": STATUS})
    assert results[2] == wanted["id"]
    assert log == []


def test_text_from_the_session_stays_text(home, made):
    names = iter(range(1000))
    said = []

    def bad(place=""):
        said.append(f"{HOSTILE}{place}{next(names)}")
        return said[-1]

    session = home.session()
    main = session.main
    main.prompt(bad("prompt"))
    main.command("/" + bad("command"), bad("arguments"), bad("output"))
    first, second, third, helper = main.reply(
        main.thinking(bad("note")), bad("text"), call(bad("tool"), **{bad("key"): bad("value"), "command": bad("run")}),
        call("mcp__" + bad("server") + "__" + bad("tool"), nested={"deep": [bad("deep")]}, wire={"wire": bad("wire")}),
        call("Edit", file_path=bad("path"), old_string=bad("old"), new_string=bad("new")),
        call("Agent", prompt=bad("task"), description=bad("description"), subagent_type=bad("type")))
    main.result(first, bad("result"), error=True, decision={"decision": bad("decision"), bad("reason"): bad("source")})
    main.result(second, [text(bad("part")), image()])
    main.persisted(third, bad("saved") + "\n" + "x" * 5000)
    agent = session.agent(helper)
    agent.reply(bad("answer"), effort=bad("effort"))
    main.notification(agent.agent_id, status=bad("status"), result=bad("report"))
    main.reminder(bad("reminder"), kind=bad("kind"))
    main.linked("system", subtype=bad("subtype"), content=bad("system"))
    main.row({"type": bad("unknown"), "more": bad("more")})
    main.raw(bad("line").encode())
    main.reply(f"# {bad('heading')}\n\n- **{bad('bold')}**\n- `{bad('code')}`\n\n"
               f"| a | {bad('cell')} |\n|---|---|\n| {bad('cell')} | b |\n\n"
               f"```\n{bad('fence')}\n```\n> {bad('quote')} [x](javascript:alert(4)) [y](https://example.invalid/{bad('link')})")
    flow = session.workflow("sow", [bad("label")])
    session.write(f"workflows/{flow.run_id}.json", {
        "runId": flow.run_id, "status": "completed", "workflowName": bad("flow"), "summary": bad("summary"),
        "phases": [{"title": bad("phase")}],
        "logs": [bad("log")], "result": {bad("name"): bad("returned")}, "args": bad("argument"), "error": bad("error")})
    main.note("custom-title", customTitle=bad("title"))
    _, address = made()
    results, log = drive(
        {"open": address}, {"run": OPEN_ALL}, {"run": "document.body.textContent"},
        {"run": "[...new Set([...document.body.querySelectorAll('*')].map(one => one.localName))]"},
        {"run": "[...document.querySelectorAll('*')].flatMap(one => [...one.attributes])"
                ".filter(one => /^on|^style$/.test(one.name)).map(one => one.name)"},
        {"run": "[...document.querySelectorAll('a')].map(one => one.getAttribute('href'))"},
        {"run": "[...document.images].map(one => one.getAttribute('src'))"},
        *search(HOSTILE), {"run": "document.querySelectorAll('#found svg, #found img').length"})
    seen = results[2]
    # A tag that Claude Code itself writes around a text is what splits these.
    missing = [one for one in said if one not in seen and one.replace('"', '\\"') not in seen]
    assert missing == []
    assert not {"svg", "iframe", "object", "embed"} & set(results[3])
    assert set(results[4]) <= {"style"}  # indentation of list items, set by the page's own script
    assert all(re.match(r"#|https?://|files/|summary\.md$", href) for href in results[5])
    assert results[6] and all(src.startswith("files/") for src in results[6])
    assert results[-2].endswith(" results") and results[-1] == 0
    assert log == []


def test_search_reaches_the_last_segment_and_goes_there(home, made, monkeypatch):
    monkeypatch.setattr(page, "SEGMENT_BYTES", 3000)
    session = home.session()
    main = session.main
    main.prompt("Look at all beds")
    for number in range(170):
        looked, = main.reply(call("Bash", command=f"cat bed-{number}"))
        main.result(looked, "weeds\n" * 60 + ('Found the "blue\\kettle"\tunder ÉTÉ 100% (really?)' if number == 168 else ""),
                    error=number == 77)
    main.reply("All looked at.")
    session, address = made()
    wanted = next(one for one in calls(session) if one["input"]["command"] == "cat bed-168")
    failed = next(one for one in calls(session) if one["result"]["error"])
    results, log = drive(
        {"view": {"width": 1400}}, {"open": address}, *search('THE "blue\\KETTLE" under été 100% (REALLY?)'),
        {"click": "#found a"}, {"until": shown(wanted["id"], "blue\\kettle")},
        {"run": "[...CSS.highlights.get('found')].map(String)"},
        {"run": "(() => { const box = [...CSS.highlights.get('found')][0].getBoundingClientRect();"
                " return box.top > 50 && box.bottom < innerHeight; })()"},
        {"press": "Escape"}, *search("", "Errors"), {"run": "document.querySelector('#found li').textContent"},
        {"click": "#found a"}, {"until": shown(failed["id"])}, {"run": "location.hash"},
        {"press": "Escape"}, *search("-not there?"), {"run": "document.querySelectorAll('#found li').length"})
    assert results[4] == "1 result"
    assert results[7] == ['the "blue\\kettle"\tunder ÉTÉ 100% (really?)'] and results[8]
    assert results[12] == "1 result" and "cat bed-77" in results[13]
    assert results[16] == f"#{failed['id']}"
    assert results[-2:] == ["Nothing found", 0]
    assert log == []


def test_search_finds_what_claude_was_sent_around_a_message(home, made):
    session = home.session()
    main = session.main
    main.prompt("Plant peas")
    main.midturn("In short rows")
    made_by, = main.reply(call("Agent", prompt="Weed", description="Weed"))
    child = session.agent(made_by)
    told = child.linked("attachment", attachment={"type": "queued_command", "prompt": "Hurry", "origin": {"kind": "peer"}},
                        rendered=[{"content": "Your neighbour in the garden wrote: Hurry"}])
    child.reply("Weeded.")
    session, address = made()
    midturn, = of(session, "turn", origin="midturn")
    peer, = of(session, "turn", f"a-{child.agent_id}", origin="peer")
    assert told and midturn["sent"] and peer["sent"]
    results, log = drive(
        {"view": {"width": 1400}}, {"open": address}, *search("sent a message while you were working"),
        {"click": "#found a"}, {"until": shown(midturn["id"], "while you were working")},
        {"run": "[...CSS.highlights.get('found')].map(String)"},
        {"press": "Escape"}, *search("neighbour in the garden"),
        {"click": "#found a"}, {"until": shown(peer["id"], "Your neighbour in the garden wrote: Hurry")},
        {"press": "Escape"}, *search("In short rows"))
    assert results[4] == results[11] == "1 result"
    assert results[7] == ["sent a message while you were working"]
    assert results[-1] == "1 result"  # the words of the prompt itself count once
    assert log == []


def test_search_finds_a_note_by_the_name_it_has_on_the_page(home, made):
    session = home.session()
    session.main.prompt("Plant peas")
    session.main.linked("attachment", attachment={"type": "edited_text_file", "filename": "/work/garden/beds.txt", "snippet": "1\tpeas"})
    session.main.reply("Done.")
    session, address = made()
    note, = (node for node in of(session, "notice") if node["kind"] == "edited_text_file")
    results, log = drive({"open": address}, *search("Edited text file"), {"click": "#found a"}, {"until": shown(note["id"], "edited text file")},
                         {"run": "[...CSS.highlights.get('found')].map(String)"}, {"press": "Escape"}, *search("text fil"))
    assert results[3] == results[-1] == "1 result" and results[6] == ["edited text file"]
    assert log == []


def test_search_reaches_everything_an_agent_or_workflow_holds(home, made):
    session = home.session()
    main = session.main
    main.prompt("Go")
    helper, = main.reply(call("Agent", prompt="Weed", description="Weed beds"))
    child = session.agent(helper)
    child.reply("All is weeded.")
    main.notification(child.agent_id, result="No thistle is left.", tool_use_id=helper.id)
    flow = session.workflow("sow", ["beans"])
    file = session.dir / "workflows" / f"{flow.run_id}.json"
    file.write_text(json.dumps({**json.loads(file.read_text()), "logs": ["The first row", 'A mole ate the "second" row'],
                                "error": "Out of seeds", "args": {"bed": "north wall"}, "summary": "Sows in rows",
                                "phases": [{"title": "Dig", "detail": "Loosen the clay"}], "result": {"rows": ["carrots only, for the mole"]}}))
    session.task_output(flow.task_id, "mole alarm")
    model, address = made()
    agent, workflow = f"a-{child.agent_id}", f"w-{flow.run_id}"
    wanted = [(agent, "thistle"), (workflow, 'the "second" row'), (workflow, "out of seeds"), (workflow, "north wall"),
              (workflow, "sows in rows"), (workflow, "loosen the clay"), (workflow, "carrots only")]
    steps = []
    for name, words in wanted:
        steps += [*search(words, "Agents"), {"click": "#found a"}, {"until": shown(name)},
                  {"until": "CSS.highlights.get('found')?.size"},
                  {"run": "[...CSS.highlights.get('found')].map(String)[0].toLowerCase()"}, {"press": "Escape"}]
    results, log = drive({"view": {"width": 1400}}, {"open": address}, *steps, *search("mole", "Agents"),
                         {"open": f"{address}#{model.workflows[0].output}"},
                         {"until": shown(model.workflows[0].output, "mole alarm")})
    assert [results[place] for place in range(4, len(results) - 5, 8)] == ["1 result"] * len(wanted)
    assert [results[place] for place in range(8, len(results) - 5, 8)] == [words for _, words in wanted]
    assert results[-3] == "2 results"  # in what it returned and in its log
    assert log == []


def test_a_result_that_was_sent_in_another_form_says_so(home, made):
    main = home.session().main
    main.prompt("Look")
    page, listed = main.reply(call("Browse", url="garden.invalid"), call("Bash", command="ls"))
    main.result(page, [text("The page"), text("A hint")], error=True)
    main.result(listed, "peas")
    first, second = main.context[-1]["content"]
    del first["content"][1]
    second["content"] = []
    main.reply("Seen.")
    session, address = made()
    name = of(session, "step")[1]["id"]
    results, log = drive({"open": address}, {"run": OPEN_ALL}, {"run": f"""[...document.querySelectorAll(
        '[id="{name}"] .added li')].map(one => one.innerText.replace(/\\s+/g, " "))"""})
    assert results[2][1:] == [
        "Result of Browse: garden.invalid, sent in another form, as an error: The page Copy", "Result of Bash: ls, sent in another form: (empty)"]
    assert log == []


def test_what_claude_code_noted_beside_a_result_is_shown_and_found(home, made):
    main = home.session().main
    main.prompt("Rake")
    main.reminder("Skills:\n- rake: Rake…", "skill_listing", contentWithoutServedSkills="- rake: Rake slowly")
    raked, = main.reply(call("Bash", command="./rake"))
    main.result(raked, "", structured={"exitMeaning": "no_match", "hiddenRunFailure": "tests", "userModified": True, "bashEditDiff": {
        "changedFiles": ["/bed", "/far"], "files": [{"filePath": "/bed", "hunks": [
            {"oldStart": 1, "oldLines": 1, "newStart": 1, "newLines": 1, "lines": [f"-dry {HOSTILE}", "+wet row"]}]}]}})
    session, address = made()
    done, = calls(session)
    skills, = of(session, "notice", kind="skill_listing")
    results, log = drive(
        {"view": {"width": 1400}}, {"open": address}, *search("wet row"), {"click": "#found a"},
        {"until": shown(done["id"], "wet row")}, {"run": "[...CSS.highlights.get('found')].map(String)"},
        {"run": "document.querySelector('.here').textContent"},
        {"run": "[...document.querySelectorAll('.here .difference > *')].map(one => one.className || one.tagName)"},
        {"press": "Escape"}, *search("Rake slowly"), {"click": "#found a"}, {"until": shown(skills["id"], "Rake slowly")})
    assert results[4] == "1 result" and results[7] == ["wet row"]
    assert all(said in results[8] for said in (
        "Claude Code noted: no_match; a run failed although the exit code does not say so (tests); the user changed this before accepting it", "File changed: /bed",
        "File changed: /far, without its lines", "@@ -1,1 +1,1 @@", f"dry {HOSTILE}"))
    assert results[9] == ["place", "DEL", "INS"]
    assert log == []


def test_a_search_can_be_stopped_and_lists_a_kind(home, made, monkeypatch):
    monkeypatch.setattr(page, "SEGMENT_BYTES", 2000)
    main = home.session(requests=False).main
    for number in range(120):
        main.prompt(f"Prompt {number}")
        main.reply(f"Reply {number} " + "word " * 100)
    _, address = made()
    results, log = drive(
        {"open": address}, *search("", "Prompts"), {"run": "document.querySelectorAll('#found li').length"},
        {"run": "document.querySelector('#found .more').click()"}, {"run": "document.querySelectorAll('#found li').length"},
        {"run": f"""(async () => {{ document.querySelector("input[type=search]").value = "word";
          document.querySelector("form").requestSubmit();
          [...document.querySelectorAll("#tools button")].find(one => one.textContent === "Stop").click();
          while (!/stopped|Nothing/.test({STATUS})) await new Promise(later => setTimeout(later, 5)); return {STATUS}; }})()"""})
    assert results[3:7] == ["120 results", 100, None, 120]
    assert "the search was stopped" in results[7]
    assert log == []


def test_the_outline_reads_without_scripts(home, made):
    sessions.everything(home)
    session, address = made()
    results, log = drive({"view": {"scripts": False}}, {"open": address}, {"run": "document.body.innerText"},
                         {"run": "getComputedStyle(document.getElementById('tools')).display"},
                         {"run": "[...document.images].filter(one => one.getBoundingClientRect().height).length"})
    assert "Scripts are off" in results[2]
    for wanted in ("Garden work", "Paint the fence green", "Painting it green.", "Weed beds", "harvest", "1 denied"):
        assert wanted in results[2]
    assert results[3] == "none" and results[4] >= 1
    assert log == []


def test_keys_and_buttons_work_without_a_mouse(home, made):
    sessions.everything(home)
    session, address = made()
    prompts = [node["id"] for node in of(session, "turn", branch="live") if node["origin"] in facts.PROMPTS]
    focus = {"run": "document.activeElement.id || document.activeElement.type"}
    opener = "document.querySelector('#conversation .prompt .work:not(.about) > .opener')"
    results, log = drive(
        {"open": address}, {"press": "j"}, focus, {"press": "j"}, focus, {"press": "k"}, focus, {"press": "/"}, focus,
        {"type": "j/k"}, {"run": "document.querySelector('input[type=search]').value"},
        {"run": f"{opener}.focus()"}, {"press": "Enter"}, {"until": f"{opener}.getAttribute('aria-expanded') === 'true'"},
        {"until": f"{opener}.parentElement.querySelector('.inside').childElementCount"}, {"press": " "},
        {"run": f"[{opener}.getAttribute('aria-expanded'), document.activeElement === {opener}]"},
        {"run": "document.querySelector('.keys input').click()"}, {"run": "document.activeElement.blur()"}, {"press": "/"}, focus)
    assert [results[place] for place in (2, 4, 6, 8)] == [prompts[0], prompts[1], prompts[0], "search"]
    assert results[10] == "j/k"
    assert results[16] == ["false", True]
    assert results[-1] != "search"
    assert log == []


@pytest.mark.parametrize("width", [390, 1440])
def test_every_step_offers_its_prompt(home, made, width):
    main = home.session().main
    main.prompt("Plant")
    main.result(*main.reply("Digging.", call("Bash", command="dig")), "dug")
    main.result(*main.reply(call("Bash", command="rake"), usage={
        "input_tokens": 9, "output_tokens": 1200, "cache_read_input_tokens": 18420,
        "output_tokens_details": {"thinking_tokens": 1000}}), "raked")
    main.reply("Planted.")
    _, address = made()
    opener = "document.querySelector('.work > .opener')"
    button = "document.querySelectorAll('.step > .when')[1]"
    results, log = drive(
        {"view": {"width": width, "height": 900, "touch": width == 390}}, {"open": address}, {"run": f"{opener}.click()"},
        {"until": button}, {"run": f"""[...document.querySelectorAll('.step > .when')].map(one => [
            one.querySelector('.word').textContent, getComputedStyle(one.querySelector('.word')).textDecorationLine,
            one.getBoundingClientRect().height >= 24])"""},
        {"run": f"{button}.focus()"}, {"press": "Enter"}, {"until": f"{button}.parentElement.querySelector('.panel')"},
        {"run": f"[{button}.getAttribute('aria-expanded'), {button}.nextElementSibling.textContent, "
                f"{button}.parentElement.lastElementChild.className]"},
        {"press": " "}, {"run": f"{button}.nextElementSibling.className"},
        {"run": "document.querySelector('.reply .opener').textContent"})
    assert results[4] == [["prompt", "underline", True]] * 2
    expanded, said, last = results[8]
    assert expanded == "true" and last == "blocks"  # what was sent opens under the word, above what came back
    assert "Input tokens18,429: 18,420 from the cache, 9 not cached" in said
    assert "Output tokens1,200, 1,000 of them thinking" in said and "Added to the prompt since the request before" in said
    assert results[10:] == ["blocks", "prompt and tokens"]
    assert log == []


def test_markdown_is_styled_and_keeps_every_character(home, made):
    words = ("# Plan\n\nPlant **beans** and *peas* near `the_fence`, see [the map](https://example.invalid/a_(b)) "
             "or https://example.invalid/x.\n"
             "- one\n  - two **bold `code`**\n1. first\n\n| Bed | Rows |\n|:--|--:|\n| north | `3|4` |\n| south |\n\n> Quoted\n\n---\n"
             "```python\nif x < 3:\n    **not bold**\n```\nsnake_case and 2 * 3 * 4 and **open\n\ttab `` a`b `` end\n\n```\nnever closed")
    main = home.session().main
    main.prompt("Plan it")
    main.reply(words)
    _, address = made()
    pick = lambda kind: {"run": f"[...document.querySelectorAll('.reply .text {kind}')].map(one => one.innerText.trim())"}
    results, log = drive({"open": address}, {"run": "document.querySelector('.reply .text').textContent"}, pick("strong"), pick("em"),
                         pick(".code"), pick("th, .reply .text td"), pick("[role=heading]"),
                         {"run": "[...document.querySelectorAll('.reply .text a')].map(one => one.href)"})
    assert results[1] == words
    assert results[2] == ["beans", "bold code"] and results[3] == ["peas"]
    assert results[4] == ["if x < 3:\n    **not bold**", "never closed"]
    assert results[5][:2] == ["Bed", "Rows"] and "north" in results[5]
    assert results[6] == ["Plan"]
    assert results[7] == ["https://example.invalid/a_(b)", "https://example.invalid/x"]
    assert log == []


def ran_by_code(main, made, *inside):
    """Give a REPL call the calls that its code made."""
    for number, one in enumerate(inside):
        one.id = f"repl_{made.id[-4:]}{number:04}"
        main.reply(one, usage={"input_tokens": 0, "output_tokens": 0})
        main.result(one, f"inner result {number}")
    main.result(made, "outer result")


def test_everything_opens_and_closes_with_one_button(home, made):
    main = sessions.everything(home).main
    main.prompt("Run it")
    ran_by_code(main, *main.reply(call("REPL", code="await sow()")), *(call("Bash", command=f"ls {number}") for number in range(3)))
    main.reply("Ran.")
    session, address = made()
    assert max(len(one.get("calls", ())) for one in calls(session)) == 3
    button = "document.querySelector('.all')"
    closed = """[...document.querySelectorAll('.call > .opener, #agents > ul > li > .work > .opener')]
        .filter(one => one.getAttribute('aria-expanded') === 'false').length"""
    count = "document.querySelectorAll('.call').length"
    results, log = drive(
        {"open": address}, {"run": f"{button}.textContent"}, {"run": f"{button}.click()"}, {"run": """(async () => {
            for (let before = -1, now = 0; before !== now || document.querySelector('[aria-busy]');) {
              await new Promise(later => setTimeout(later, 300));
              [before, now] = [now, document.querySelectorAll('*').length];
            } })()"""},
        {"run": f"[{button}.textContent, {closed}, {count} > 20, document.querySelectorAll('#agents .call').length > 5, "
                "document.querySelectorAll('.nested > .call > .inside').length]"},
        {"run": f"{button}.click()"}, {"run": f"[{button}.textContent, {count}]"})
    assert results[1] == "Open all steps and calls"
    assert results[4] == ["Close all", 0, True, True, 3]
    assert results[6] == ["Open all steps and calls", 0]
    assert log == []


def test_a_page_that_is_too_long_opens_as_far_as_it_stays_quick(home, made):
    main = home.session().main
    for number in range(6):
        main.prompt(f"Bed {number}")
        main.result(*main.reply(call("Bash", command="dig")), "dug")
        main.reply("Done.")
    _, address = made()
    results, log = drive(
        {"open": address}, {"run": """{ const all = document.getElementsByTagName("*"); let asked = 0;
            document.getElementsByTagName = () => ({get length() { return all.length + 40000 * asked++; }}); }"""},
        {"run": "document.querySelector('.all').click()"}, {"until": STATUS}, {"run": STATUS},
        {"run": "document.querySelectorAll('#conversation .inside').length"})
    assert results[4] == "This is as much as the page can hold open; the rest opens one at a time."
    assert 0 < results[5] < 6
    assert log == []


def test_a_file_that_was_too_long_says_there_that_only_its_start_was_kept(home, made, monkeypatch):
    monkeypatch.setattr(sources, "KEPT_BYTES", 40_000)
    main = home.session().main
    main.prompt("Drip")
    dripped, = main.reply(call("Bash", command="./drip"))
    main.persisted(dripped, "drip\n" * 9000)
    main.session.write("notes/seeds.txt", "seed\n" * 9000)
    main.session.write("notes/beds.txt", "bed\n" * 90)
    session, address = made()
    name = next(calls(session))["id"]
    said = "Of this file only the first 40,000 of 45,000 bytes are kept."
    click = lambda place: [{"run": f"document.querySelectorAll('{place}').forEach(one => one.click())"},
                           {"until": "!document.querySelector('[aria-busy]')"}]
    results, log = drive(
        {"open": f"{address}#{name}"}, {"until": shown(name)}, *click(f"[data-id={name}] .plain > .opener"),
        {"run": f"document.querySelector('[data-id={name}]').innerText"}, *click("[data-thread=files] > .opener"), *click("[data-thread=files] .note > .opener"),
        {"run": """[...document.querySelectorAll('[data-thread=files] .note')].map(one => [one.querySelector('.gist').textContent.slice(0, 4),
            one.querySelector('.state')?.textContent, one.querySelector('.more').textContent])"""},
        {"run": f"document.querySelector('#more').textContent.split({json.dumps(said)}).length - 1"})
    assert "The start of the output, which was cut, 45 kB" in results[4] and said in results[4]
    assert results[9:] == [[["bed ", None, "Show all 91 lines, 360 bytes"], ["seed", "not complete", "Show the first 8,001 lines, 40 kB"]], 1]
    assert log == []


def test_copy_gives_the_whole_text(home, made):
    main = home.session().main
    main.prompt("Look")
    looked, = main.reply(call("Bash", command="cat log"))
    main.result(looked, "".join(f"line {number}\n" for number in range(500)))
    session, address = made()
    name = next(calls(session))["id"]
    results, log = drive(
        {"open": f"{address}#{name}"}, {"until": shown(name)},
        {"run": """(async () => { let copied; navigator.clipboard.writeText = async text => { copied = text; };
          const box = [...document.querySelectorAll(".here .block")].find(one => one.textContent.includes("line 0"));
          const before = box.querySelector("pre").textContent.split("\\n").length;
          box.querySelector(".copy").click(); await 0; box.querySelector(".more").click();
          return [before, copied, box.querySelector("pre").textContent]; })()"""})
    whole = "".join(f"line {number}\n" for number in range(500))
    assert results[2][0] < 40 and results[2][1:] == [whole, whole]
    assert log == []


@pytest.mark.parametrize("width", [320, 400, 768, 1600])
@pytest.mark.parametrize("dark", [False, True])
def test_nothing_sticks_out_and_all_text_has_contrast(home, made, width, dark):
    session = home.session()
    main = session.main
    main.prompt("W" * 400 + " a long word")
    wide, bad = main.reply("See `" + "x" * 300 + "`\n\n| " + " | ".join(["column"] * 30) + " |\n|" + "---|" * 30,
                           call("Bash", command="y" * 500), call("mcp__some_very_long_server_name__and_a_very_long_tool_name_too", **{"k" * 80: "v" * 90}))
    main.result(wide, "z" * 3000)
    main.result(bad, "It broke: " + "e" * 300, error=True)
    main.reply("Done with https://example.invalid/" + "p" * 300)
    session, address = made()
    results, log = drive({"view": {"width": width, "height": 900, "dark": dark, "touch": width < 500}},
                         {"open": address}, {"run": OPEN_ALL}, {"run": "[document.documentElement.scrollWidth, innerWidth]"}, {"run": CONTRAST})
    assert results[3][0] <= width
    assert results[4] == []
    assert log == []


@pytest.mark.parametrize("width", [320, 400, 768, 1024, 1600])
def test_no_text_is_drawn_over_other_text(home, made, width):
    sessions.everything(home)
    session, address = made()
    results, log = drive({"view": {"width": width, "height": 900, "touch": width < 500}}, {"open": address},
                         {"run": f"({OVERLAPS})()"}, {"run": OPEN_ALL}, {"run": f"({OVERLAPS})()"})
    closed, opened = results[2], results[4]
    assert opened["lines"] > closed["lines"] > 100
    for seen in closed, opened:
        assert (seen["found"], seen["sideways"]) == ([], 0)
    assert log == []


# Texts whose contrast with what is behind them is below 4.5 to 1.
CONTRAST = """(() => {
  const paint = document.createElement("canvas").getContext("2d", {willReadFrequently: true});
  const rgb = color => { paint.clearRect(0, 0, 1, 1); paint.fillStyle = color; paint.fillRect(0, 0, 1, 1);
    return [...paint.getImageData(0, 0, 1, 1).data]; };
  const light = ([r, g, b]) => [r, g, b].map(v => v / 255).map(v => v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4)
    .reduce((sum, v, i) => sum + v * [.2126, .7152, .0722][i], 0);
  const behind = one => { for (; one; one = one.parentElement) {
    const color = rgb(getComputedStyle(one).backgroundColor); if (color[3] === 255) return color; } };
  const low = new Set();
  for (const one of document.body.querySelectorAll("*")) {
    if (![...one.childNodes].some(node => node.nodeType === 3 && node.data.trim()) || !one.getClientRects().length) continue;
    const pair = [light(rgb(getComputedStyle(one).color)), light(behind(one))].sort((a, b) => b - a);
    if ((pair[0] + .05) / (pair[1] + .05) < 4.5) low.add(`${one.localName}.${one.className}`);
  }
  return [...low];
})()"""


def test_links_in_a_row_say_the_day_once(home, made):
    main = home.session().main
    main.prompt("Plant")
    for content in ("one", "two"):
        main.result(*main.reply(call("Edit", file_path="/bed", old_string="", new_string=content)), "ok")
    _, address = made()
    results, _ = drive({"open": address}, {"run": "[...document.querySelectorAll('td time')].map(one => one.textContent)"})
    first, second = results[1]
    assert first.endswith(second) and re.search("[A-Z][a-z]{2}", first) and not re.search("[A-Z][a-z]{2}", second)


def test_a_damaged_segment_costs_only_itself(home, made, tmp_path):
    sessions.everything(home)
    _, address = made()
    detail = tmp_path / "out" / "detail.html"
    whole = detail.read_text()
    broken = re.sub(r'(data-thread="files" data-first="0">).{60}', r"\1" + "A" * 60, whole, count=1)
    assert broken != whole
    detail.write_text(broken)
    results, log = drive({"open": address}, {"click": '#more .work[data-thread="files"] > .opener'},
                         {"until": "document.querySelector('#more').textContent.includes('damaged')"}, *search("pots"))
    assert results[-1].endswith("; a damaged part was left out") and log == []


def test_a_session_made_of_odd_rows_opens(home, made):
    main = home.session(requests=False).main
    for line in sessions.damaged_rows():
        main.raw(line)
    main.reply("Still here.")
    _, address = made()
    results, log = drive({"open": address}, {"run": OPEN_ALL},
                         {"run": "document.body.textContent.includes('Still here.')"}, *search("half"))
    assert results[2] and log == []


def test_calls_that_code_made_are_inside_the_call_that_ran_it(home, made):
    main = home.session().main
    main.prompt("Run it")
    outer, = main.reply(call("REPL", code="await Bash({command: 'ls'})"))
    inner = call("Bash", command="ls inner")
    inner.id = "repl_000001"
    main.reply(inner, usage={"input_tokens": 0, "output_tokens": 0})
    main.result(inner, "inner result")
    main.result(outer, "outer result")
    main.reply("Ran.")
    session, address = made()
    name = next(one["id"] for step in of(session, "step") for one in every_call(step) if one["tool"] == "Bash")
    results, log = drive({"open": f"{address}#{name}"}, {"until": shown(name, "inner result")},
                         {"run": "document.querySelector('.here').parentElement.closest('.call').textContent.includes('outer result')"},
                         *search("inner result"), {"click": "#found a"}, {"until": shown(name, "inner result")})
    assert results[2] and results[5] == "1 result" and log == []


def test_the_browser_loads_nothing_but_stored_files(home, made):
    main = home.session().main
    main.prompt([image(png(3)), text("https://example.invalid/pixel.png")])
    main.reply("![x](https://example.invalid/pixel.png)")
    _, address = made()
    results, log = drive({"open": address}, {"run": OPEN_ALL}, {"run": "performance.getEntriesByType('resource').map(one => one.name)"},
                         {"run": "fetch('https://example.invalid/').then(() => 'sent', () => 'refused')"})
    assert all("/files/" in name and name.startswith("file:") for name in results[2])
    assert results[3] == "refused"
    assert any("Content Security Policy" in line for line in log)
