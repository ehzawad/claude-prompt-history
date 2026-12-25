"""What a person does on detail.html in a real browser: follow links, search, read and print."""
import json
import re

import pytest

from chronicle import page
from tests.browser.chrome import drive, needs_chrome
from tests.browser.steps import STATUS, search, shown, write_page
from tests.support import sessions
from tests.support.models import calls, of
from tests.support.sessions import call

pytestmark = needs_chrome

# What the search marked first, as far as it is really on the screen.
MARKED = """(() => { const [range] = CSS.highlights.get("found") ?? []; if (!range) return "nothing is marked";
  const box = range.getBoundingClientRect(), there = document.elementFromPoint(box.left + 2, box.top + 4);
  return range.startContainer.parentElement.contains(there) ? String(range) : "out of sight"; })()"""
DRAWN = {"run": "new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))"}


def marked(words):
    return {"until": f"{MARKED} === {json.dumps(words)}", "within": 3000}


@pytest.fixture
def home(tmp_path):
    return sessions.Home(tmp_path)


@pytest.fixture
def made(home, tmp_path):
    return lambda: write_page(home, tmp_path / "out")


def test_a_link_works_each_time_it_is_clicked(home, made):
    main = home.session().main
    main.prompt("Water")
    main.reply("A line.\n" * 100)
    main.prompt("Again")
    main.result(*main.reply(call("Edit", file_path="/work/garden/beds.txt", old_string="dry", new_string="wet")), "ok")
    main.reply("Done.")
    session, address = made()
    edit, = calls(session)
    results, log = drive(
        {"open": address}, {"run": "document.querySelectorAll('header details').forEach(one => { one.open = true; })"},
        {"click": "td a"}, {"until": shown(edit["id"])}, {"until": f"scrollTo(0, 0), !{shown(edit['id'])}"},
        {"click": "td a"}, {"until": shown(edit["id"]), "within": 3000})
    assert log == []


def test_a_search_gets_no_results_of_the_one_before_it(home, made, monkeypatch):
    monkeypatch.setattr(page, "SEGMENT_BYTES", 3000)
    main = home.session(requests=False).main
    for number in range(120):
        main.prompt(f"Sow row {number}" + (" with a zinnia" if number % 10 == 0 else ""))
        main.reply("A bean here. " * 30)
    _, address = made()
    results, log = drive({"open": address}, {"run": f"""(async () => {{
        const wait = () => new Promise(later => setTimeout(later));
        const ask = words => {{ document.querySelector("input[type=search]").value = words; document.querySelector("form").requestSubmit(); }};
        ask("bean");
        while (!document.querySelector("progress").value) await wait();
        ask("zinnia");
        while (!/result|Nothing/.test({STATUS})) await wait();
        return [{STATUS}, [...document.querySelectorAll("#found li")].filter(one => !one.textContent.includes("zinnia")).length];
      }})()"""})
    assert results[1] == ["12 results", 0]
    assert log == []


def test_a_result_in_the_folded_part_of_a_prompt_is_unfolded(home, made):
    main = home.session().main
    main.prompt("\n".join(f"{number}. line of the plan number {number}" for number in range(1, 60)))
    main.reply("A line.\n" * 100)
    _, address = made()
    results, log = drive({"open": address}, {"run": "document.querySelectorAll('.tall').length"}, *search("plan number 55"),
                         {"click": "#found a"}, marked("plan number 55"), {"run": "document.querySelectorAll('.tall, .said .more').length"})
    assert results[1] == 1 and results[4] == "1 result" and results[-1] == 0
    assert log == []


def test_a_result_in_the_thinking_opens_nothing_else(home, made):
    main = home.session().main
    main.prompt("Turn it")
    main.result(*main.reply(main.thinking("The compost heap is hot."), call("Bash", command="dig")), "dug")
    main.reply(main.thinking("The shed is cold."), "Done.")
    session, address = made()
    results, log = drive({"view": {"width": 1400}}, {"open": address}, *search("compost heap"), {"click": "#found a"}, marked("compost heap"),
                         {"run": "document.querySelectorAll('.panel').length"}, *search("shed is"), {"click": "#found a"}, marked("shed is"))
    assert results[4] == results[10] == "1 result" and results[7] == 0
    assert log == []


@pytest.mark.parametrize("fence, says", [
    ('```sh title="water.sh"', 'sh title="water.sh"'), ("```12:14:src/app.ts", "12:14:src/app.ts"), ("~~~ sh `x`", "sh `x`"), ("```c++", ""), ("````", "")])
def test_a_code_block_ends_where_its_fence_does(home, made, fence, says):
    words = f"Run this:\n{fence}\necho **dry**\n{fence[:3] * 2}\nThen *rest*, not ``` or ```this```.\n\n- north\n\n| Bed |\n|---|\n| south |"
    main = home.session().main
    main.prompt("Water")
    main.reply(words)
    _, address = made()
    results, log = drive({"open": address}, {"run": "document.querySelector('.reply .text').textContent"}, *(
        {"run": f"[...document.querySelectorAll('.reply .text {kind}')].map(one => one.innerText.trim())"} for kind in (".code > code", ".code", ":is(em, .item, tr:not(.sign) > td, strong)")))
    assert results[1] == words
    assert results[2] == ["echo **dry**"] and results[3][0].split() == [*says.split(), "echo", "**dry**"]
    assert results[4] == ["rest", "- north", "south"]
    assert log == []


def test_a_pipe_in_a_table_cell_is_only_a_pipe(home, made):
    words = "| Say | Mean |\n|---|---|\n| a \\| b | `cat x \\| wc \\| nl` |"
    main = home.session().main
    main.prompt("Explain")
    main.reply(words)
    _, address = made()
    results, log = drive({"open": address}, {"run": "[...document.querySelectorAll('.reply tr:not(.sign) > td')].map(one => one.innerText.trim())"},
                         {"run": "document.querySelector('.reply .text').textContent"})
    assert results[1] == ["a | b", "cat x | wc | nl"] and results[2] == words
    assert log == []


def test_search_finds_the_words_as_they_read(home, made):
    main = home.session().main
    main.prompt("Plan it")
    main.result(*main.reply(main.thinking("The **compost** heap is `hot`"), "First the **north**ern bed", call("Bash", command="dig")), "dug")
    helper, = main.reply(call("Agent", prompt="Weed", description="Weed beds"))
    child = main.session.agent(helper)
    child.reply("Weeded.")
    main.notification(child.agent_id, result="No **thistle** is left", tool_use_id=helper.id)
    main.reply("Some **bold** text, *slanted* text, `code` and a [link](https://example.invalid/x)\n\n"
               "|Bed|Rows|\n|:--|--:|\n|north|3 \\| 4|\n\n> Plant the\n> **bean**s-and-peas")
    _, address = made()
    wanted = ["Some bold text", "slanted text, code", "and a link", "link(https://example.invalid/x)", "bed rows north 3 | 4", "Plant the beans-and-peas",
              "some **bold** text", "north|3 \\|", "the compost heap is hot", "northern bed", "no thistle is left"]
    steps = []
    for words in wanted:
        steps += [*search(words), {"click": "#found a"}, {"until": f"!/nothing|out of/.test({MARKED})", "within": 3000}, {"run": MARKED},
                  {"press": "Escape"}]
    results, log = drive({"view": {"width": 1400}}, {"open": address}, *steps, *search("bold slanted"), *search("text code"))
    assert [results[place] for place in range(4, len(results) - 6, 7)] == ["1 result"] * len(wanted)
    bare = lambda words: re.sub(r"[\s*`|>\[\]:\\-]+", "", words).lower()
    assert [bare(results[place]) for place in range(7, len(results) - 6, 7)] == [bare(words) for words in wanted]
    assert (results[-4], results[-1]) == ("Nothing found", "Nothing found")
    assert log == []


def test_a_result_opens_the_closed_part_that_holds_the_words(home, made, monkeypatch):
    monkeypatch.setattr(sessions, "TOOLS", [
        *sessions.TOOLS,
        {"name": "Feed", "description": "Feed the animals of the garden. " * 4 + "Never feed the wombat.\n" + "Close the gate. " * 200, "input_schema": {
            "type": "object", "properties": {name: {"type": "string", "description": f"What the {name} eats"} for name in "abcdefghijkl"}
            | {"last": {"type": "string", "description": 'Not "for"\nthe numbat'}}}},
        {"name": "Rake", "description": "Rake the beds"}])
    main = home.session().main
    main.prompt("Go")
    main.result(*main.reply(call("Bash", command="echo tidy", wire={"command": "echo   tidy # quokka"})), "tidy")
    main.reply("Done.")
    _, address = made()
    steps = []
    for words in ("quokka", "wombat", "numbat", '"for" the numbat'):
        steps += [*search(words), {"click": "#found a"}, {"until": f"!/nothing|out of/.test({MARKED})", "within": 3000}, {"run": MARKED},
                  {"run": "[...document.querySelectorAll('.plain')].filter(one => one.querySelector('.inside')).map(one => one.querySelector('.opener').textContent.slice(0, 9))"},
                  {"press": "Escape"}, {"run": "document.querySelectorAll('.opener[aria-expanded=true]').forEach(one => one.click())"}]
    results, log = drive({"view": {"width": 1400}}, {"open": address}, *steps)
    found = [results[place + 2:place + 7] for place in range(2, len(results), 9)]
    assert [(one[0], one[3], one[4]) for one in found] == [
        ("1 result", "quokka", ["The input"]), ("1 result", "wombat", ["FeedFeed "]), ("1 result", "numbat", ["FeedFeed "]),
        ("1 result", '\\"for\\"\\nthe numbat', ["FeedFeed "])]
    assert log == []


def test_right_to_left_text_begins_at_the_right(home, made):
    main = home.session().main
    main.prompt("השקיתי את הגינה.")
    main.reply("השקיתי את הגינה. הקובץ `plan.md` עודכן (3 שורות).\n\n1. ערוגה ראשונה.\n2. ערוגה שנייה.\n\n"
               "| ערוגה | שורות |\n|---|---|\n| צפון | 3 |\n\nWatered the garden.\n\n- north bed.")
    _, address = made()
    # From left to right: where the first and the last letter of a line are.
    order = """(selector, number = 0) => { const line = document.querySelectorAll(selector)[number], box = line.getBoundingClientRect();
        const texts = document.createTreeWalker(line, NodeFilter.SHOW_TEXT), letters = [];
        while (texts.nextNode()) [...texts.currentNode.data].forEach((letter, at) => {
          const range = new Range(); range.setStart(texts.currentNode, at); range.setEnd(texts.currentNode, at + 1);
          const [place] = range.getClientRects(); if (letter.trim() && place?.width) letters.push(place.left); });
        return [letters[0] < letters.at(-1) ? "to the right" : "to the left", box.right - Math.max(...letters) < 60 ? "at the right" : "at the left"]; }"""
    lines = ".reply .text > div:not(.gap, .wide)"
    results, log = drive({"view": {"width": 1280}}, {"open": address}, *({"run": f"({order})({json.dumps(selector)}, {number})"} for selector, number in [
        (".said .text", 0), (lines, 0), (lines, 1), (lines, 2), ("nav li a", 0), (".reply .text th", 0), (lines, 3), (lines, 4)]),
        {"run": "[...document.querySelectorAll('.reply .text th')].map(one => one.getBoundingClientRect().left)"},
        # The number stands under its heading.
        {"run": """["th", "tr:not(.sign) > td"].map(cells => { const range = new Range();
            range.selectNodeContents(document.querySelectorAll(`.reply .text ${cells}`)[1].childNodes[1]); return Math.round(range.getClientRects()[0].right); })"""})
    assert results[2:8] == [["to the left", "at the right"]] * 6
    assert results[8:10] == [["to the right", "at the left"]] * 2
    assert results[10][0] > results[10][1] and abs(results[11][0] - results[11][1]) < 6
    assert log == []


# The words at the top of an area, unless something lies over them.
TOP = """(selector => { const one = document.querySelector(selector), box = one.getBoundingClientRect();
  return one.contains(document.elementFromPoint(box.left + 12, box.top + 12)) && one.contains(document.elementFromPoint(box.left + 12, box.bottom - 4)); })"""


@pytest.mark.parametrize("width", [320, 390, 1000, 1090, 1280])
def test_the_bar_covers_no_result(home, made, width):
    main = home.session().main
    for number in range(40):
        main.prompt(f"Plan number {number}")
        main.reply("The plan stands.\n" * 5)
    _, address = made()
    lists = {"run": "document.querySelector('#found').hidden && document.querySelector('#tools .list').click()"}
    results, log = drive({"view": {"width": width, "height": 800, "touch": width < 500}}, {"open": address}, *search("plan"), {"click": "#found li:nth-child(20) a"},
                         {"until": f"/^Result 20/.test({STATUS}) && scrollY > 1000"}, lists, DRAWN, {"run": "document.querySelector('.side').scrollTop = document.querySelector('#found').scrollTop = 0"},
                         {"run": f"{TOP}('#found a')"}, {"run": "document.querySelector('.side').getBoundingClientRect().bottom <= innerHeight"})
    assert results[-2:] == [True, True]
    assert log == []


def test_the_bar_covers_no_list_of_prompts(home, made):
    main = home.session().main
    for number in range(9):
        main.prompt(f"Plan number {number}")
        main.reply("The plan stands.\n" * 30)
    _, address = made()
    results, log = drive({"view": {"width": 1200, "height": 800}}, {"open": f"{address}#c-{'gone' * 20}"}, {"until": STATUS},
                         {"run": "document.getElementById('tools').offsetHeight > 70"}, {"run": "scrollTo(0, 1500)"}, DRAWN, {"run": f"{TOP}('nav summary')"},
                         {"press": "j"}, DRAWN, {"run": f"{TOP}('.turn:focus h3')"})
    assert results[3] and results[6] and results[9]
    assert log == []


@pytest.mark.parametrize("width", [320, 390])
def test_a_stopped_search_fits_a_phone(home, made, monkeypatch, width):
    monkeypatch.setattr(page, "SEGMENT_BYTES", 3000)
    main = home.session(requests=False).main
    for number in range(120):
        main.prompt(f"Prompt {number}")
        main.reply("A word. " * 50)
    _, address = made()
    results, log = drive({"view": {"width": width, "height": 800, "touch": True}}, {"open": address}, {"run": f"""(async () => {{
        document.querySelector("input[type=search]").value = "word";
        document.querySelector("form").requestSubmit();
        while (document.querySelector("progress").value < 5) await new Promise(later => setTimeout(later));
        [...document.querySelectorAll("#tools button")].find(one => one.textContent === "Stop").click();
        while (!/stopped/.test({STATUS})) await new Promise(later => setTimeout(later));
        const buttons = [...document.querySelectorAll("#tools .steps button, #tools [role=status]")].map(one => one.getBoundingClientRect());
        return [{STATUS}.replace(/\\d+/, "N"), document.documentElement.scrollWidth, buttons.every(box => box.width && box.left >= 0 && box.right <= innerWidth)];
      }})()"""})
    assert results[2] == ["N results so far; the search was stopped", width, True]
    assert log == []


def test_what_is_closed_from_below_stays_in_sight(home, made):
    main = home.session().main
    main.prompt("Dig")
    for number in range(60):
        main.result(*main.reply(call("Bash", command=f"dig {number}")), "dug")
    main.reply("The bed is dug.\n" * 80)
    _, address = made()
    opener = "document.querySelector('.work > .opener')"
    results, log = drive({"open": address}, {"run": f"{opener}.click()"}, {"until": "document.querySelectorAll('.call').length === 60"},
                         {"run": f"scrollTo(0, 1500); {opener}.focus({{preventScroll: true}})"}, {"press": "Enter"},
                         {"until": f"{opener}.getAttribute('aria-expanded') === 'false'"},
                         {"run": f"(() => {{ const box = {opener}.getBoundingClientRect(); return {opener}.contains(document.elementFromPoint(box.left + 5, box.top + 5)); }})()"})
    assert results[-1] is True
    assert log == []


def test_a_long_text_says_how_many_lines_and_bytes_it_has(home, made):
    main = home.session().main
    main.prompt("Look")
    wrote, cat, said = main.reply(call("Write", file_path="/work/garden/beds.txt", content="bed\n" * 40),
                                  call("Bash", command="cat log"), call("Bash", command="cat שיר"))
    main.result(wrote, "File created")
    main.result(cat, "dry\n" * 8999 + "wet\n")
    main.result(said, "\n".join(["שורה של שיר על הגינה הירוקה"] * 60))
    main.reply("Done.")
    session, address = made()
    more = lambda name: [{"open": f"{address}#{name}"}, {"until": shown(name)}, {"run": "document.querySelector('.here .more').textContent"}]
    results, log = drive(*(step for one in calls(session) for step in more(one["id"])))
    assert results[2::3] == ["Show all 40 lines, 160 bytes", "Show all 9,000 lines, 36 kB", "Show all 60 lines, 3 kB"]
    assert log == []


def test_print_says_where_a_text_goes_on(home, made):
    main = home.session().main
    main.prompt("Look")
    main.result(*main.reply(call("Bash", command="cat log")), "".join(f"line {number}\n" for number in range(199)))
    session, address = made()
    looked, = calls(session)
    ends = {"run": "[...document.querySelectorAll('.here .block pre')].map(one => getComputedStyle(one, '::after').content)"}
    results, log = drive({"open": f"{address}#{looked['id']}"}, {"until": shown(looked["id"], "line 0")}, ends,
                         {"view": {"print": True}}, ends, {"run": "document.querySelector('.here .more').click()"}, ends)
    assert results[2] == results[6] == ["none", "none"]
    assert results[4] == ["none", '"This is only the start of 199 lines, 2 kB."']
    assert log == []


def test_an_edit_shows_only_the_lines_that_changed(home, made):
    main = home.session().main
    main.prompt("Change it")
    many = "".join(f"row {number}\n" for number in range(4000))
    for before, after in (("one\ntwo\nthree\nfour\nfive", "ONE\ntwo\nthree\nfour\nFIVE"), ("bed\npath\nbed\n", "path\nbed\nbed\nshed\n"),
                          ("", "new\nbed\n"), ("old\n", ""), ("end\n", "end"), (many, "first\n" + many.replace("row 3000\n", "") + "last\n")):
        main.result(*main.reply(call("Edit", file_path="/work/garden/beds.txt", old_string=before, new_string=after)), "ok")
    main.reply("Done.")
    session, address = made()
    drawn = {"run": """[...document.querySelectorAll(".here .difference > *")].filter(one => one.localName !== "span" || one.parentElement.childElementCount < 9)
        .map(one => ({del: "-", ins: "+", span: " "})[one.localName] + one.textContent.trimEnd())"""}
    results, log = drive(*(step for one in calls(session) for step in ({"open": f"{address}#{one['id']}"}, {"until": shown(one["id"])}, drawn)))
    assert results[2::3] == [
        ["-one", "+ONE", " two", " three", " four", "-five", "+FIVE"], ["-bed", " path", " bed", "+bed", "+shed"],
        ["+new", "+bed"], ["-old"], [" end", "-"], ["+first", "-row 3000", "+last"]]
    assert log == []


def test_a_step_names_its_rows(home, made):
    main = home.session().main
    main.prompt("Plant")
    main.reply("I dig.", *(call("Bash", command=f"dig {number}") for number in range(30)))
    main.reply("Done.")
    session, address = made()
    step = of(session, "step")[0]
    rows = {}
    for path, row in step["src"]:
        rows.setdefault(path.rsplit("/")[-1], []).append(row)
    (name, numbers), = rows.items()
    results, log = drive({"open": f"{address}#{step['id']}"}, {"until": shown(step["id"])}, {"run": "document.querySelector('.here > .when').click()"},
                         {"until": "document.querySelector('.here .foot')"}, {"run": "document.querySelector('.here > .inside > .panel > .foot > span').innerText"})
    assert len(numbers) > 30
    assert results[4] == f"from {name}:{', '.join(map(str, numbers[:20]))} and {len(numbers) - 20} more rows"
    assert log == []


def test_a_link_that_works_ends_the_word_of_one_that_did_not(home, made):
    main = home.session().main
    main.prompt("Plant")
    main.reply("Planted.")
    session, address = made()
    prompt, = of(session, "turn")
    results, log = drive({"view": {"width": 1400}}, {"open": f"{address}#c-gone"}, {"until": STATUS}, {"run": STATUS}, {"run": "document.querySelector('nav li a').click()"}, {"until": shown(prompt["id"])}, {"run": STATUS},
                         *search("plant"), {"run": "location.hash = 'c-gone'"}, {"until": f"/gone/.test({STATUS})"}, {"run": "document.querySelector('#found a').click()"},
                         {"until": shown(prompt["id"])}, {"run": STATUS})
    assert results[3] == "Nothing on this page has the id c-gone." and results[6] == ""
    assert results[9] == "2 results" and results[-1] == "Result 1 of 2"
    assert log == []


def test_a_notification_reads_as_it_was_meant_and_is_found_so(home, made):
    main = home.session().main
    news = '<task-notification>\n<summary>Workflow "read plan -&gt; draft &amp; check {} &lt;= 5" completed</summary>\n</task-notification>'
    main.prompt("Go")
    main.queued(news.format("pots"))
    main.queued("Write &gt; as &amp;gt;")
    main.prompt(news.format("beds"), origin="task-notification", source="system")
    main.reply("Done.")
    session, address = made()
    notes = [node["id"] for node in of(session, "notice") if "queue" in node["kind"]]
    results, log = drive(
        {"view": {"width": 1400}}, {"open": f"{address}#{notes[0]}"}, {"until": shown(notes[0])},
        {"run": f"{json.dumps(notes)}.map(id => document.querySelector(`[data-id=\"${{id}}\"] .gist`).textContent)"},
        {"run": "document.querySelector('.told').textContent"},
        *search("read plan -> draft & check beds <= 5"), {"click": "#found a"}, marked("read plan -> draft & check beds <= 5"),
        *search("draft & check pots <= 5"), {"click": "#found a"}, {"until": shown(notes[0])}, marked("draft & check pots <= 5"))
    assert results[3] == ['Workflow "read plan -> draft & check pots <= 5" completed', "Write &gt; as &amp;gt;"]
    assert results[4] == 'Workflow "read plan -> draft & check beds <= 5" completed'
    assert results[7] == results[12] == "1 result"
    assert log == []


def test_a_result_in_a_message_that_is_folded_opens_it(home, made):
    main = home.session().main
    main.prompt("Plant")
    main.reply("Planted.")
    main.compact("The north bed has peas now.\n" + "All is well. " * 30 + "Mind the hedgehog.")
    main.notification("b1", result="The kettle boils.")
    main.reply("Going on.")
    main.linked("attachment", attachment={"type": "queued_command", "prompt": "Hurry", "origin": {"kind": "peer"}},
                rendered=[{"content": "Your neighbour in the garden wrote: Hurry"}])
    main.reply("Hurrying.")
    _, address = made()
    results, log = drive({"view": {"width": 1400}}, {"open": address}, *search("mind the hedgehog"), {"click": "#found a"}, marked("Mind the hedgehog"),
                         *search("kettle"), {"click": "#found a"}, marked("kettle"), *search("your neighbour"), {"click": "#found a"}, marked("Your neighbour"))
    assert results[4] == results[9] == results[14] == "1 result"
    assert log == []


def test_a_result_in_one_of_many_folded_notes_opens_its_part(home, made):
    main = home.session().main
    main.prompt("Plant")
    main.reply("Planted.")
    main.compact("The north bed has peas now.\n" + "All is well. " * 30 + "Mind the hedgehog.")
    for number in range(160):
        main.reminder(f"Kettle {number} boils.")
    main.reply("Going on.")
    _, address = made()
    results, log = drive({"view": {"width": 1400}}, {"open": address}, *search("mind the hedgehog"), {"click": "#found a"}, marked("Mind the hedgehog"),
                         *search("kettle 155 boils"), {"click": "#found a"}, marked("Kettle 155 boils"))
    assert results[4] == results[9] == "1 result"
    assert log == []


def test_a_very_long_text_can_be_looked_for(home, made):
    text = "Search me " * 400
    main = home.session().main
    main.prompt(f"Look: {text}")
    main.reply("Looked.")
    _, address = made()
    results, log = drive({"view": {"width": 340}}, {"open": address}, *search(text), {"run": "document.querySelector('.kinds .label').getClientRects().length"},
                         {"run": "document.querySelector('.kinds .label').offsetHeight < 30"})
    assert results[4].startswith("1 result") and "damaged" not in results[4] and results[-1]
    assert log == []


def test_a_result_in_a_prompt_as_it_was_sent_opens_that(home, made):
    main = home.session().main
    main.prompt("Plant peas")
    main.midturn("In short rows")
    main.command("/plant", "beans")
    main.reply("Planted.")
    _, address = made()
    results, log = drive({"view": {"width": 1400}}, {"open": address}, *search("while you were working"), {"click": "#found a"}, marked("while you were working"),
                         *search("<command-message>plant"), {"click": "#found a"}, marked("<command-message>plant"))
    assert results[4] == results[9] == "1 result"
    assert log == []
