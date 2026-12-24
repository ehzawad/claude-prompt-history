"""Files that hold secrets: what a call reads from them or writes to them is masked there, and words stay words elsewhere."""
import gzip
import json
import re

import pytest

from chronicle import paths, record, redact, sensitive, sources
from tests.support import sessions
from tests.support.sessions import call, text
from tests.support.speed import assert_linear

MASK = sensitive.MASK
ENV = "GARDEN=north\nPIN=tulip\nDB_PASSWORD=spring-Rain7\nPORT=8080\nSIGNING=q8Zt4Lw9Xv2K\n"


@pytest.fixture
def main(tmp_path):
    return sessions.Home(tmp_path / "computer").session().main


@pytest.fixture
def stored(main, tmp_path):
    """The rows of the record as the main transcript has them, after a look at the whole record for words."""
    def stored(*gone: str) -> list[dict]:
        out, home = tmp_path / "out", main.session.home
        session, = sources.discover(home.root, home.tasks)
        assert record.capture(session, out).status == "written"
        assert record.verify(out) == []
        whole = re.sub("[0-9a-f]{32,}", "", gzip.decompress((out / paths.RECORD_NAME).read_bytes()).decode())  # no hashes
        assert [word for word in gone if word in whole] == []
        return [event.row for event in record.load(out / paths.RECORD_NAME).events if event.source == 0]
    return stored


def of(rows: list[dict], kind: str) -> list[dict]:
    return [block for row in rows if row.get("type") in ("user", "assistant") and isinstance(row["message"]["content"], list)
            for block in row["message"]["content"] if block["type"] == kind]


@pytest.mark.parametrize("path, expected", [
    (".env", True), ("/app/.env.local", True), ("prod.env", True), (".envrc", True), ("server.pem", True),
    ("a/b.key", True), ("~/.ssh/id_ed25519", True), ("id_rsa_work", True), ("credentials", True),
    ("/h/.aws/credentials", True), ("credentials.json", True), (".credentials.json", True), (".netrc", True),
    (".npmrc", True), ("cookies.txt", True), ("cookie-jar", True), ("secrets.yaml", True), ("/h/.ssh/deploy", True), ("service-account-prod.json", True),
    (".env.example", False), (".env.sample", False), ("id_rsa.pub", False), ("env.py", False), ("environment.md", False),
    ("/usr/bin/env", False), ("credentials.py", False), ("credentials_test.go", False), ("id_mapping.json", False),
    ("keys.md", False), ("cookies.md", False), ("/h/.ssh/config", False), ("secrets.py", False), ("vite-env.d.ts", False)])
def test_sensitive_paths(path, expected):
    assert sensitive.is_sensitive_path(path) is expected


@pytest.mark.parametrize("command, expected", [
    ("cat .env", "whole"), ("cd app && cat .env.local | head -5", "whole"), ("sudo cat /etc/app/server.key", "whole"),
    ("grep URL .env", "whole"), ("base64 < id_rsa", "whole"), ("cat .env; ls", "pairs"), ("cat .env README.md", "pairs"),
    ("ls; cat credentials.json", "lines"), ("git diff .env", "pairs"), ("git show HEAD:config/.env", "pairs"),
    ("diff .env .env.example", "pairs"), ("ls -la .env", ""), ("git add .env", ""), ("ls | grep .env", "told"), ("cat .env.example", ""),
    ("cp .env.example .env", ""), ("source .env && make", ""), ("echo cats", ""), ("git diff src", "told"),
    ("python3 - <<'EOF'\nrun('x')\ncat .env\nEOF", ""), ("ssh host bash <<EOF\ncat .env\nEOF", "pairs"),
    ("sudo -u app cat .env", "whole"), ("kubectl exec p -- cat .env", "whole"), ("ssh dana@h \"cd /srv && cat .env; ls\"", "pairs"),
    ("bash -lc \"docker compose exec web cat /app/.env\"", "whole"), ("for d in a b; do cat $d/.env; done", "whole"), ("ls; base64 .env", "whole"),
    ("ls; jq -r .pin credentials.json", "whole"), ("X=$(cat .env); echo $X", "whole"), ("source .env && echo $PIN", "whole"),
    ("export $(grep -v '^#' .env | xargs) && env", "pairs"), ("export $(cat .env | xargs); make", ""), ("find . -name .env -exec cat {} \\;", "pairs"),
    ("python3 - <<'EOF'\nprint(open('.env').read())\nEOF", "pairs"), ("cat > x.py <<'EOF'\nprint(open('.env').read())\nEOF", ""),
    ("grep 5432 .env", "whole"), ("awk 1 .env", "whole"), ("grep 5432", "told"), ("tr ';' ' ' < .env", "whole"), ("ssh h <<EOF\ncat .env\nEOF", "pairs"),
    ("cat $(find . -name .env)", "pairs"), ("find . -name '.env*' | sort | while IFS= read -r f; do cat $f; done", "pairs"),
    ("find . -name '*.md' | while read f; do cat $f; done", ""), ("printf '%s' \"$(<.env)\"", "whole"), ("find . | xargs grep -n PIN", "told"),
    ("python3 -c \"p='.env'; print(open(p).read())\"", "pairs"), ("python3 - <<'EOF'\np = root / 'app/.env'\nprint(p.read_text())\nEOF", "pairs"),
    ("python3 - <<'EOF'\np = '.env'\nq = 'beds.md'\nprint(p, open(q).read())\nEOF", ""),
    ("source .env; printenv PIN", "whole"), ("set -a; . ./.env; env | grep PIN", "pairs"), ("source .env; declare -p PIN", "pairs"), ("source .env; make", ""),
    ("env $(cat .env | xargs) printenv PIN", "whole"), ("env $(cat .env | xargs) make", ""), ("docker run --env-file .env img env", "pairs"),
    ("docker run --env-file .env img", ""), ("source .env; node -p process.env.PIN", "whole"), ("read X < .env; echo $X", "whole"),
    ("cat app/{.env,.env.local}", "whole"), ("cat .env{,.local}", "whole"), ("head -5 {a,b}/.env", "whole"), ("ls app/{.env,b}", ""), ("cat .en*", "whole"),
    ("for f in $(find . -name '.env*'); do cat $f; done", "pairs"), ("perl -ne 'print if /PIN/' .env", "whole"), ("perl -pi -e 's/a/b/' .env", ""),
    ("ruby -ne 'print' .env", "whole"), ("column -t .env", "whole"), ("dd if=.env", "whole"), ("sops -d secrets.yaml", "whole"), ("sops -d -i secrets.yaml", ""),
    ("sops -e secrets.yaml", ""), ("sops --decrypt deploy/prod.enc.yaml", "whole"), ("ansible-vault view shop.yml", "whole"), ("ansible-vault view", ""),
    ("dotenv get PIN", "whole"), ("dotenv list", "whole"), ("dotenv set COLOR red", ""), ("gpg -d .env.gpg", "whole"), ("gpg -o .env -d .env.gpg", ""), ("ansible-vault view secrets.yml", "whole"),
    ("openssl rsa -in server.key", "whole"), ("cat .env > /dev/stderr", "whole"), ("cat .env > /dev/null", ""), ("cat .env | tee /dev/tty > x", "whole"),
    ("python3 -c \"print(open(os.path.join('app', '.env')).read())\"", "pairs"), ("python3 -c \"print((Path('app') / '.env').read_text())\"", "pairs"),
    ("python3 -c \"p = os.path.join('app', '.env'); print(open(p).read())\"", "pairs"), ("ruby -e \"puts File.read('.env')\"", "pairs"),
    ("ssh h 'cat > notes.md' <<EOF\ncat .env\nEOF", ""),
    ("cat .env 2>/dev/null | head -3", "whole"), ("test -f .env && echo yes", ""), ("wc -l < .env", ""), ("cat notes # and .env", ""),
    ("make 2>&1 | tail; echo credentials", ""), ("grep -v '^#' .env | cut -d= -f1 | sort", "lines"), ("cut -d= -f1,2 .env", "whole"),
    ("awk -F= '{print $1}' .env", "lines"), ("awk -F= '{print $2}' .env", "whole"), ("sed 's/=.*/=***/' .env", "lines")])
def test_commands_that_show_a_sensitive_file(command, expected):
    assert sensitive.shows({"command": command}) == expected


@pytest.mark.parametrize("tool_input", [None, 3, [], {}, {"command": 5}, {"file_path": None}, {"file_path": ".env", "edits": 1}, {"path": [3]}])
def test_odd_inputs_do_not_fail(tool_input):
    sensitive.shows(tool_input)
    assert sensitive.Sensitive().mask({"input": tool_input}, []) == {"input": tool_input}


@pytest.mark.parametrize("made, structured", [
    (call("Read", file_path="/work/garden/.env"), {"type": "text", "file": {"filePath": "/work/garden/.env", "content": ENV}}),
    (call("Bash", command="cat .env"), {"stdout": ENV, "stderr": "", "interrupted": False}),
    (call("Grep", pattern="PIN", path=".env"), {"mode": "content", "filenames": [], "content": ENV}),
    (call("mcp__files__read_files", paths=["a.md", ".env"]), [text(ENV)])])
def test_what_a_call_reads_is_masked_as_a_whole_there(main, stored, made, structured):
    main.reply(made)
    main.result(made, [text(ENV)] if isinstance(structured, list) else ENV, structured=structured)
    main.reply("Read.")
    rows = stored("tulip", "north", "8080")
    result, = of(rows, "tool_result")
    assert MASK in str(result["content"]) and of(rows, "tool_use")[0]["input"] == made.input
    assert MASK in str(next(row["toolUseResult"] for row in rows if "toolUseResult" in row))


@pytest.mark.parametrize("made, written", [
    (call("Write", file_path="a/.env", content=ENV), {"file_path": "a/.env", "content": MASK}),
    (call("Edit", file_path="k.pem", old_string="old tulip", new_string="new tulip"), {"file_path": "k.pem", "old_string": MASK, "new_string": MASK}),
    (call("mcp__files__edit", path=".env", edits=[{"oldText": "A=1", "newText": "PIN=tulip"}]), {"path": ".env", "edits": [{"oldText": MASK, "newText": MASK}]}),
    (call("mcp__files__write", files=[{"path": ".env", "text": "PIN=tulip"}, {"path": "a.md", "text": "Beds"}]),
     {"files": [{"path": ".env", "text": MASK}, {"path": "a.md", "text": "Beds"}]}),
    (call("Bash", command="cat > .env <<'EOF'\nPIN=tulip\nEOF\necho done"), {"command": f"cat > .env <<'EOF'\n{MASK}\nEOF\necho done"}),
    (call("Bash", command='echo "PIN=tulip and more" >> app/.env && ls'), {"command": f"echo {MASK} >> app/.env && ls"}),
    (call("Bash", command="echo PIN=tulip >> .env"), {"command": f"echo {MASK} >> .env"}),
    (call("Bash", command="printf '%s' tulip | sudo tee .vault-token"), {"command": f"printf {MASK} | sudo tee .vault-token"}),
    (call("Bash", command="sed -i '' 's/^PIN=.*/PIN=tulip/' .env"), {"command": f"sed -i '' 's/^PIN={MASK}' .env"}),
    (call("Bash", command="{ echo PIN=tulip; echo A=\"$B\"; } > .env"), {"command": f"{{ echo PIN={MASK}; echo A=\"$B\"; }} > .env"}),
    (call("Bash", command='echo "A=$A\nPIN=tulip" > .env; make BED=north'), {"command": f"echo {MASK} > .env; make BED=north"}),
    (call("Bash", command="python3 - <<EOF\nPath('.env').write_text('PIN=tulip')\nEOF"), {"command": f"python3 - <<EOF\nPath('.env').write_text('PIN={MASK}')\nEOF"}),
    (call("Bash", command="ssh h bash <<EOF\necho PIN=tulip > .env\nls\nEOF"), {"command": f"ssh h bash <<EOF\necho {MASK} > .env\nls\nEOF"}),
    (call("Bash", command="sed -i 's/rose/tulip/' .env && ls"), {"command": f"sed -i 's/{MASK}' .env && ls"}),
    (call("Bash", command="sed -i 's/rose/tulip/; s/PIN=a/PIN=tulip/g' .env"), {"command": f"sed -i 's/{MASK}; s/PIN={MASK}' .env"}),
    (call("Bash", command="sed -i '$a tulip' .vault-token"), {"command": f"sed -i '$a {MASK}' .vault-token"}),
    (call("Bash", command="tee .vault-token <<< tulip"), {"command": f"tee .vault-token <<< {MASK}"}),
    (call("Bash", command="node -e \"fs.writeFileSync('.vault-token', 'tulip')\""), {"command": f"node -e \"fs.writeFileSync('.vault-token', '{MASK}')\""}),
    (call("Bash", command="python3 - <<EOF\nd = json.load(open('credentials.json'))\nd['pin'] = 'tulip'\njson.dump(d, open('credentials.json', 'w'))\nEOF"),
     {"command": f"python3 - <<EOF\nd = json.load(open('credentials.json'))\nd['pin'] = '{MASK}'\njson.dump(d, open('credentials.json', 'w'))\nEOF"}),
    (call("Bash", command="python3 - <<EOF\np = root / '.env'\npin = 'tulip'\nnote = 'beds in rows'\nwith open(p, 'w') as f:\n    print(f'PIN={pin}', file=f)\nEOF"),
     {"command": f"python3 - <<EOF\np = root / '.env'\npin = '{MASK}'\nnote = 'beds in rows'\nwith open(p, 'w') as f:\n    print(f'PIN={MASK}', file=f)\nEOF"}),
    (call("mcp__shell__run", script="echo PIN=tulip > .env"), {"script": f"echo {MASK} > .env"}),
    (call("Bash", command="python3 -c \"open('.env', 'w').write('PIN=tulip')\""), {"command": f"python3 -c \"open('.env', 'w').write('PIN={MASK}')\""})])
def test_what_a_call_writes_is_masked_there(main, stored, made, written):
    main.prompt("Write it")
    main.reply(made)
    main.result(made, "The file .env has been updated successfully.")
    main.reply("Written.")
    rows = stored("tulip")
    assert of(rows, "tool_use")[0]["input"] == written
    assert of(rows, "tool_result")[0]["content"] == "The file .env has been updated successfully."


@pytest.mark.parametrize("command", [
    'echo "API_KEY=$API_KEY" >> .env', "touch .env", "cp a .env", "PORT=80 make > out.log", "echo 'PIN=tulip' > notes.txt",
    "python3 - <<'EOF'\nprint('PIN=tulip')\nEOF\ntouch .env", "node -e 'beds.map(b => b.key)'; A=beds make", "make 2>&1 > out.log",
    "python3 - <<'EOF'\nif len(beds) > one.key:\n    text = 'BED=north'\nEOF", "export PATH=/beds:$PATH; cp a .env",
    "cat > .env <<EOF\nEOF", "sed -i '/^PIN=/d' .env", "sed -i 's/rose/tulip/' notes.md; touch .env", "python3 - <<'EOF'\nopen('beds.md', 'w').write('tulip')\nEOF",
    "python3 - <<'EOF'\nkeys = ['/w/.env', 'tulip']\nseen = run('tulip', env=keys)\nprint('tulip', seen)\nout = Path('beds.md')\nout.write_text('tulip')\nEOF", "python3 - <<'EOF'\nprint('echo PIN=tulip > .env')\nEOF",
    'A="beds and rows"; echo "PIN=$PIN" >> .env; make BED=north'])
def test_commands_that_write_no_secret_are_kept(main, stored, command):
    made, = main.reply(call("Bash", command=command))
    main.result(made, "ok")
    main.reply("Done.")
    assert of(stored(), "tool_use")[0]["input"] == {"command": command}


def test_beside_other_output_only_the_lines_of_the_file_are_masked(main, stored):
    made, = main.reply(call("Bash", command="git log -1; cat load.py .env"))
    main.result(made, "commit 3f78685 Plant\ntoken = self.next_token()\n" + ENV)
    main.reply("Read.")
    result, = of(stored("tulip", "north", "8080"), "tool_result")
    assert result["content"] == ("commit 3f78685 Plant\ntoken = self.next_token()\n" + "".join(
        f"{line.split('=')[0]}={MASK}\n" for line in ENV.splitlines()))


@pytest.mark.parametrize("made, shown, kept", [
    (call("Grep", pattern="PIN", path="."), ".env:2:PIN=tulip\nbeds.py:7:pin = PIN\n./deploy/prod.env-3-SIGNING=q8Zt4Lw9Xv2K",
     f".env:2:{MASK}\nbeds.py:7:pin = PIN\n./deploy/prod.env-3-{MASK}"),
    (call("Bash", command="grep -rn PIN . | head"), "./.env:PIN=tulip\nbeds.md:PIN=rose", f"./.env:{MASK}\nbeds.md:PIN=rose"),
    (call("Bash", command="git show HEAD"), "commit 1\n\ndiff --git a/.env b/.env\n--- a/.env\n+++ b/.env\n@@ -1 +1 @@\n-PIN=rose\n"
     "+PIN=tulip\ndiff --git a/beds.md b/beds.md\n+PIN=rose", "commit 1\n\ndiff --git a/.env b/.env\n"
     f"{MASK}\ndiff --git a/beds.md b/beds.md\n+PIN=rose"),
    (call("Bash", command="set -a; source .env; env | sort"), "HOME=/home/dana\nPIN=tulip", f"HOME={MASK}\nPIN={MASK}"),
    (call("Bash", command="find . -name .env | xargs cat"), "PIN=tulip\nplain", f"PIN={MASK}\nplain"),
    (call("Bash", command="for f in .env prod.env; do echo $f; cat $f; done"), ".env\nPIN=tulip", f".env\nPIN={MASK}"),
    (call("Bash", command="python3 -c \"print(open('.env').read())\""), "of PIN=tulip\nBED=tulip", f"of PIN=tulip\nBED={MASK}"),
    (call("Bash", command="diff .env .env.example"), "2c2\n< PIN=tulip\n---\n> PIN=", f"2c2\n< PIN={MASK}\n---\n> PIN="),
    (call("Bash", command="cat .env* run.sh"), 'PIN=tulip\nBEDS="$(ls beds)"', f'PIN={MASK}\nBEDS="$(ls beds)"'),
    (call("mcp__files__read", uri="file:///garden/.env"), "PIN=tulip", MASK)])
def test_what_shows_a_sensitive_file_without_naming_it_is_masked_there(main, stored, made, shown, kept):
    use, = main.reply(made)
    main.result(use, shown)
    main.reply("Read.")
    result, = of(stored(), "tool_result")
    assert result["content"] == kept


def test_beside_other_output_a_file_of_other_form_is_masked_by_its_lines(main, stored):
    made, = main.reply(call("Bash", command="ls beds; cat secrets.yaml .vault-token"))
    main.result(made, "north\nsouth\npin: tulip\nbeds:\n  - north\nq8Zt4Lw9Xv2K\n")
    main.reply("Read.")
    result, = of(stored("tulip", "q8Zt4Lw9Xv2K"), "tool_result")
    assert result["content"] == f"north\nsouth\npin: {MASK}\nbeds:\n  - north\n{MASK}\n"


@pytest.mark.parametrize("text", [
    "a/" * 200_000, "a:" * 200_000, "a-1-" * 100_000, "diff --git a/b b/b\n" * 20_000, "a=" * 200_000, "a\n" * 200_000,
    "$(" * 200_000, "+-" * 200_000])
def test_no_result_is_slow(text):
    for how in (sensitive.WHOLE, sensitive.PAIRS, sensitive.LINES, sensitive.TOLD):
        assert_linear(lambda text: sensitive.masked_text(text, how, []), text)


@pytest.mark.parametrize("command", [
    "cat <<EOF > .env\n" * 5_000, "sed " * 30_000, "sed -i " * 20_000, "echo > .env '" * 10_000, "open('.env','w')" * 10_000,
    "echo a > .env;" * 10_000, "for .env " * 20_000, "sed -i s/a/" * 10_000, "sed -i " + "s/a" * 30_000, "'.env' write" + '\\"a' * 30_000,
    "a='b" * 50_000, "read f|" * 50_000, "a=" * 100_000, "open(a" * 50_000, "for f in " + "a " * 200 + "; do echo " + "$f\\x" * 5_000 + "; done", "X=$(a);X=$(b $X $X);" * 10_000, "$(" * 50_000, "{a,b}" * 50_000, "{a," * 50_000, "tee " * 50_000, "perl -n " * 30_000,
    "ssh h 'cat' <<E\nx\nE\n" * 5_000, "F=.env; echo a > $F;" * 5_000, "x = open('a', 'w')\nfor a in b:\n" * 3_000, "'" * 50_001, "\\" * 50_001])
def test_no_command_is_slow(command):
    assert_linear(lambda command: (sensitive.shows({"command": command}), sensitive.Sensitive().mask({"command": "x > .env; " + command}, [])), command)


def test_elsewhere_a_word_from_a_sensitive_file_stays_and_a_secret_is_masked(main, stored):
    main.prompt("Use spring-Rain7 in the north, not tulip")
    made, = main.reply(call("Read", file_path=".env"))
    main.result(made, "".join(f"{n:6}\t{line}\n" for n, line in enumerate(ENV.splitlines(), 1)))
    main.reply("It is q8Zt4Lw9Xv2K, for the tulip on port 8080.")
    rows = stored("spring-Rain7", "q8Zt4Lw9Xv2K")
    assert rows[-1]["message"]["content"] == [text(f"It is {MASK}, for the tulip on port 8080.")]
    assert f"Use {MASK} in the north, not tulip" in [row["message"]["content"] for row in rows if row["type"] == "user"]


@pytest.mark.parametrize("mark, written", [(">", "&gt;"), ("<", "&lt;"), ("&", "&amp;"), ("'", "&apos;"), ('"', "&quot;"), ("'", "&#39;")])
def test_a_secret_is_masked_where_html_writes_it_in_another_way(main, stored, mark, written):
    secret, told = f"q8Zt4{mark}Lw9Xv2K", f"q8Zt4{written}Lw9Xv2K"
    main.result(main.reply(call("Read", file_path="/app/.env"))[0], f"SIGNING={secret}")
    main.notification("b1", result=f"It is {told}.")
    rows = str(stored(told, "Lw9Xv2K"))
    assert f"It is {MASK}." in rows


def test_an_edit_of_a_sensitive_file_with_the_names_of_fields_changes_no_row(main, stored):
    main.prompt("Keep the text")
    made, = main.reply(call("Edit", file_path=".env", old_string="message", new_string="uuid"))
    main.result(made, "Updated")
    main.reply("Kept.")
    for row, kept in zip(main.rows, stored(), strict=True):
        assert row.keys() == kept.keys() and all(row.get(key) == kept.get(key) for key in ("uuid", "parentUuid", "type", "sessionId"))


def test_the_ids_of_rows_stay_when_a_file_of_secrets_holds_one_of_them(main, stored):
    first = main.prompt("Use the release token")
    made, = main.reply(call("Read", file_path=".env"))
    main.result(made, f"RELEASE_TOKEN={first['uuid']}\nSIGNING=q8Zt4Lw9Xv2K")
    main.reply(f"It is {first['uuid']}.", call("mcp__garden__grant", rights={"q8Zt4Lw9Xv2K": "dana"}))
    rows = stored("q8Zt4Lw9Xv2K")
    for row, kept in zip(main.rows, rows, strict=True):
        assert row.keys() == kept.keys() and all(row.get(key) == kept.get(key) for key in ("uuid", "parentUuid", "type", "sessionId"))
    assert text(f"It is {MASK}.") in of(rows, "text") and {"rights": {MASK: "dana"}} in [use["input"] for use in of(rows, "tool_use")]


@pytest.mark.parametrize("said", ["cat: .env: No such file or directory", "Exit code 1\ncat: .env: No such file or directory", "<tool_use_error>File does not exist.</tool_use_error>", "(No content)", ""])
def test_what_a_tool_says_about_the_file_stays(main, stored, said):
    made, = main.reply(call("Bash", command="cat .env"))
    main.result(made, said, error=True)
    main.reply("Nothing.")
    assert of(stored(), "tool_result")[0]["content"] == said


def test_a_file_that_speaks_of_missing_files_is_masked(main, stored):
    made, = main.reply(call("Bash", command="cat .env"))
    main.result(made, "PIN=tulip\n# the file does not exist yet")
    main.reply("Read.")
    stored("tulip")


def test_saved_and_background_output_is_masked_to_its_end(main, stored):
    made, = main.reply(call("Bash", command="cat server.key"))
    main.persisted(made, "plain words in a key file\n" * 200_000 + "tulip")
    late, = main.reply(call("Bash", command="cat .env", run_in_background=True))
    main.result(late, "Command running in background with ID: b123", structured={"stdout": "", "backgroundTaskId": "b123"})
    main.session.task_output("b123", ENV)
    again, = main.reply(call("TaskOutput", task_id="b123"))
    main.result(again, ENV)
    main.reply("Read.")
    rows = stored("tulip", "plain words", "north")
    first, second, _ = of(rows, "tool_result")
    assert "Full output saved to: " in first["content"] and second["content"] == "Command running in background with ID: b123"


def test_attached_files_and_commands_of_the_user_are_masked(main, stored):
    main.prompt("Look at @.env")
    told = f"Result of calling the Read tool:\n{ENV}"
    main.linked("attachment", rendered=[{"content": f"<system-reminder>\n{told}\n</system-reminder>"}], attachment={
        "type": "file", "filename": "/work/.env", "content": {"type": "text", "file": {"filePath": "/work/.env", "content": ENV}}})
    main.context.append({"role": "system", "content": [text(told)]})
    main.prompt("<bash-input>cat .env</bash-input>")
    main.prompt(f"<bash-stdout>{ENV}</bash-stdout><bash-stderr></bash-stderr>")
    main.prompt("<bash-input>ls</bash-input>")
    main.prompt("<bash-stdout>beds of tulips</bash-stdout><bash-stderr></bash-stderr>")
    main.reply("Seen.")
    rows = stored("PIN=tulip", "north", "8080")
    assert any(row["type"] == "api-request-blob" and row["message"]["content"][0]["text"].strip() == MASK for row in rows)
    said = [row["message"]["content"] for row in rows if row["type"] == "user"]
    assert said[2:] == [f"<bash-stdout>{MASK}</bash-stdout><bash-stderr></bash-stderr>", "<bash-input>ls</bash-input>",
                        "<bash-stdout>beds of tulips</bash-stdout><bash-stderr></bash-stderr>"]


def test_the_input_as_the_model_wrote_it_is_masked_too(main, stored):
    made, = main.reply(call("Write", file_path=".env", content="PIN=one", wire={"file_path": ".env", "content": "PIN=tulip"}))
    main.result(made, "File created")
    main.reply("Written.")
    stored("tulip", "PIN=one")


def test_json_with_spaces_and_a_torn_row_are_masked_too(main, stored):
    made, = main.reply(call("Bash", command="cat .env"))
    row = main.result(made, ENV)
    main.reply("Read.")
    lines = [json.dumps(row) for row in main.rows] + [json.dumps(row)[:-9]]
    main.path.write_text("\n".join(lines))
    assert stored("tulip", "north")[-1] == MASK


def test_what_was_masked_stays_masked_when_the_reason_is_gone(main, stored):
    main.prompt("Ask an agent")
    run, = main.reply(call("Agent", prompt="Read it"))
    agent = main.session.agent(run)
    read, = agent.reply(call("Bash", command="cat .env"))
    agent.result(read, ENV)
    agent.reply("SIGNING is q8Zt4Lw9Xv2K")
    main.result(run, "SIGNING is q8Zt4Lw9Xv2K")
    main.reply("It is q8Zt4Lw9Xv2K. " + "The beds are dug. " * 20)
    before = stored("q8Zt4Lw9Xv2K")
    agent.path.unlink()
    assert stored("q8Zt4Lw9Xv2K") == before
    main.reply("Good.")
    assert stored("q8Zt4Lw9Xv2K")[:len(before)] == before


@pytest.mark.parametrize("version", [redact.VERSION, redact.VERSION + 1], ids=["same_rules", "new_rules"])
@pytest.mark.parametrize("secret", ["q8Zt4Lw9Xv2K", 'q8Zt"4Lw9"Xv2K', r"q8Zt\4Lw9Xv2K", "q8Zt'4Lw9'Xv2K"], ids=["plain", "quotes", "backslash", "single_quotes"])
def test_a_secret_in_json_is_masked_also_when_the_transcript_that_told_of_it_is_gone(main, stored, monkeypatch, secret, version):
    more = {"note": "The beds are dug. " * 30}
    forms = [json.dumps({"pin": secret}), json.dumps({"pin": secret} | more), json.dumps({"said": json.dumps({"pin": secret})}), repr({"pin": secret})]
    main.prompt("Ask an agent")
    run, = main.reply(call("Agent", prompt="Read it"))
    agent = main.session.agent(run)
    read, = agent.reply(call("Bash", command="cat .env"))
    agent.result(read, f"BED=north\nSIGNING={secret}\n")
    agent.reply("Read.")
    main.result(run, "Read.")
    for transcript_is_gone in (False, True):
        if transcript_is_gone:
            agent.path.unlink()
            monkeypatch.setattr(redact, "VERSION", version)
        for said in forms:
            made, = main.reply(call("Bash", command="make check"))
            main.result(made, said)
        main.reply("Good.")
        stored("4Lw9")


@pytest.mark.parametrize("said", ["\x1b[32mq8Zt4Lw9Xv2K\x1b[0m done", "\x1b[1mq8Zt\x1b[32m4Lw9Xv2K\x1b[0m", "a\tq8Zt4Lw9Xv2K", '{"a": "\\nq8Zt4Lw9Xv2K"}'])
def test_a_secret_that_was_masked_is_found_again_in_colour_and_in_json(main, stored, said):
    main.prompt("Ask an agent")
    run, = main.reply(call("Agent", prompt="Read it"))
    agent = main.session.agent(run)
    read, = agent.reply(call("Bash", command="cat .env"))
    agent.result(read, ENV)
    agent.reply("Read.")
    main.result(run, "Read.")
    main.reply("It is read.")
    stored("q8Zt4Lw9Xv2K")
    agent.path.unlink()
    made, = main.reply(call("Bash", command="make check"))
    main.result(made, said)
    main.reply("Good.")
    stored("q8Zt4Lw9Xv2K", "4Lw9Xv2K")


@pytest.mark.parametrize("command", [
    "ssh -p 22 dana@h 'cat >> .env' <<EOF\nPIN=marigold\nEOF", "sudo bash -c 'cat > .env' <<EOF\nPIN=marigold\nEOF",
    "docker exec -i web sh -c 'cat > /app/.env' <<EOF\nPIN=marigold\nEOF", "ssh h bash -s <<EOF\necho PIN=marigold >> .env\nEOF",
    "cat <<EOF | ssh h 'cat > .env'\nPIN=marigold\nEOF", 'F=app/.env\necho PIN=marigold >> "$F"', "F=.env && printf 'PIN=marigold' > ${F}",
    "for f in notes.md .env; do echo PIN=marigold >> $f; done", "F=.env; cat > $F <<EOF\nPIN=marigold\nEOF", "F=.env; sed -i 's/PIN=.*/PIN=marigold/' $F",
    "echo PIN=marigold | tee app/{.env,.env.local}", "install -m 600 /dev/stdin .env <<EOF\nPIN=marigold\nEOF", "cat <<EOF >| .env\nPIN=marigold\nEOF",
    "node -e \"const env = {PIN: 'marigold'}; let s = ''; for (const [k, v] of Object.entries(env)) s += k + '=' + v; fs.writeFileSync('.env', s)\""])
def test_what_a_command_writes_to_a_sensitive_file_is_masked_wherever_its_path_stands(command):
    removed = []
    assert "marigold" not in sensitive.Sensitive().mask({"command": command}, removed)["command"] and "marigold" in str(removed)


@pytest.mark.parametrize("command", ["F=notes.md; echo marigold >> $F", "F=.env; echo marigold > notes.md", "ssh h 'cat > notes.md' <<EOF\nmarigold\nEOF",
                                     "for f in a.md b.md; do echo marigold >> $f; done"])
def test_what_a_command_writes_to_other_files_is_kept(command):
    assert sensitive.Sensitive().mask({"command": command}, []) == {"command": command}


@pytest.mark.parametrize("value", ["q8Zt4Lw9Xv2K", 'q8Zt\\4Lw9"Xv2K', "q8Zt4Lw9'Xv2K", "q8Zt4,Lw9Xv2K", "q8Zt4Lw9;Xv2K", "q8Zt4Lw$9Xv2K!"])
def test_the_secrets_in_a_file_are_found_however_it_writes_them(value):
    said = json.dumps(value)
    for held in (f"A=b\nexport SIGNING={value}\n", f"SIGNING={value},", f"     3\tSIGNING={said}", f'{{"bed":"north","signing":{said},"b":1}}', f"signing: {said}  \n", f"A=\nSIGNING={value}",
                 f"{{bed: north, signing: {said}}}"):
        assert value in sensitive.secrets_in(held), held


@pytest.mark.parametrize("held", ["BEDS=north", "note: the beds were dug, and the rows too", '{"bed":"north","rows":12}', "PATH=/usr/bin:/bin", "A=,\nB=\n", "SIGNING=true", "URL=https://shop.example/a,b"])
def test_other_values_in_a_file_of_secrets_are_words(held):
    assert sensitive.secrets_in(held) == set()
