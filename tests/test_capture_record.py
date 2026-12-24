import base64
import gzip
import hashlib
import json
import re

import pytest

from chronicle import paths, record, sources
from tests.support import sessions
from tests.support.sessions import PDF, call, image, png, text


@pytest.fixture
def home(tmp_path):
    return sessions.Home(tmp_path)


@pytest.fixture
def out(tmp_path):
    return tmp_path / "out"


def capture(home, out, **options):
    session, = sources.discover(home.root, home.tasks)
    return record.capture(session, out, **options)


def loaded(out):
    assert record.verify(out) == []
    return record.load(out / paths.RECORD_NAME)


def differences(raw, stored, out, where=""):
    """Where a loaded row is not what the transcript said, checked without the capture code."""
    if isinstance(stored, record.Omitted):
        return [(where.rsplit(".", 1)[-1], stored.reason)]
    if isinstance(stored, record.File):
        data = (out / stored.name).read_bytes()
        same = base64.b64decode(raw) == data and len(data) == stored.bytes
        return [] if same else [(where, "another file")]
    if isinstance(raw, dict) and isinstance(stored, dict) and list(raw) == list(stored):
        return [d for key in raw for d in differences(raw[key], stored[key], out, f"{where}.{key}")]
    if isinstance(raw, list) and isinstance(stored, list) and len(raw) == len(stored):
        return [d for a, b in zip(raw, stored) for d in differences(a, b, out, where)]
    return [] if type(raw) is type(stored) and raw == stored else [(where, raw, stored)]


@pytest.mark.parametrize("requests", [True, False])
def test_every_row_of_every_file_comes_back(home, out, requests):
    sessions.everything(home, requests=requests)
    session, = sources.discover(home.root, home.tasks)
    result = record.capture(session, out)
    stored = loaded(out)
    assert (result.status, result.open, result.old, result.problems) == ("written", False, 0, ())
    assert result.rows == result.events == len(stored.events)
    found = set()
    for index, (file, source) in enumerate(zip(session.files, stored.sources)):
        data = file.path.read_bytes()
        assert (source["path"], source["kind"], source["bytes"], source["sha256"], source["state"], source["bad_rows"]) == (
            file.rel, file.kind, len(data), hashlib.sha256(data).hexdigest(), "present", [])
        events = [event for event in stored.events if event.source == index]
        assert [event.n for event in events] == list(range(1, source["rows"] + 1))
        if file.kind in sources.ROW_KINDS:
            lines = data.splitlines()
            assert [event.h for event in events] == [hashlib.sha256(line).hexdigest()[:32] for line in lines]
            raw = [json.loads(line) for line in lines]
        elif file.kind in sources.JSON_KINDS:
            raw = [json.loads(data)]
        elif file.path.suffix == ".bin":
            assert (out / events[0].row.name).read_bytes() == data
            continue
        else:
            raw = [data.decode()]
        assert len(raw) == len(events)
        for row, event in zip(raw, events):
            found.update(differences(row, event.row, out))
    label = "account label"
    assert found == {
        ("signature", "thinking signature"), ("accountUuid", label), ("organizationUuid", label),
        ("bridgeSessionId", label), ("ownerAccountUuid", label), ("ownerOrganizationUuid", label),
        ("credential", label), ("preCompactOrganizations", label), *([("account", label)] if requests else [])}
    assert set(result.proofs) == ({"verified"} if requests else set())
    assert {proof.result for proof in stored.proofs.values()} == set(result.proofs)


def test_the_header_and_the_result_describe_the_record(home, out):
    made = sessions.small(home)
    result = capture(home, out)
    header = loaded(out).header
    assert header == {
        "k": "header", "schema": 1, "session": made.id, "project": "-work-garden", "capture": 1, "at": header["at"],
        "open": False, "redaction": 1, "fingerprint": sources.fingerprint(sources.discover(home.root, home.tasks)[0])}
    assert result.sha256 == hashlib.sha256((out / paths.RECORD_NAME).read_bytes()).hexdigest()
    first = [item["k"] for item in record.read(out / paths.RECORD_NAME)]
    assert first[:2] == ["header", "source"] and first[-1] == "end"


def test_a_long_text_is_stored_once_and_before_its_use(home, out):
    main = home.session().main
    words = "The same long words. " * 50
    for _ in range(5):
        main.prompt(words)
    capture(home, out)
    seen, values = set(), 0
    for item in record.read(out / paths.RECORD_NAME):
        if item["k"] == "value":
            seen.add(item["id"])
            values += item.get("text") == words
        elif item["k"] == "event":
            assert item["row"]["message"]["content"]["$v"] in seen
    assert values == 1
    assert {event.row["message"]["content"] for event in loaded(out).events} == {words}


def test_images_and_documents_are_named_by_what_they_are(home, out):
    main = home.session().main
    pictures = [(png(), "image/png"), (b"\xff\xd8\xff" + b"j" * 300, "image/jpeg"), (b"GIF89a" + b"g" * 300, "image/gif"),
                (b"RIFF\0\0\0\0WEBP" + b"w" * 300, "image/webp"), (PDF, "application/pdf"),
                (b"<svg onload='alert(1)'>" + b"s" * 300, "application/octet-stream")]
    for data, _ in pictures:
        main.prompt([image(data, "image/svg+xml"), image(data)])
    capture(home, out)
    stored = [event.row["message"]["content"][0]["source"]["data"] for event in loaded(out).events]
    assert [(file.media, (out / file.name).read_bytes()) for file in stored] == [(media, data) for data, media in pictures]
    assert [file.name.rsplit(".")[-1] for file in stored] == ["png", "jpg", "gif", "webp", "pdf", "bin"]
    assert len(list((out / "files").iterdir())) == len(pictures)


def test_an_image_of_a_few_bytes_is_a_file_too(home, out):
    main = home.session().main
    dot = b"GIF89a\x01\0\x01\0\0\0\0;"
    shown, = main.reply(call("mcp__camera__look"))
    main.result(shown, [{"type": "image", "mimeType": "image/gif", "data": base64.b64encode(dot).decode()}])
    main.prompt([image(dot, "image/gif")])
    capture(home, out)
    [answer], [asked] = (event.row["message"]["content"] for event in loaded(out).events if event.row["type"] == "user")
    for file in (answer["content"][0]["data"], asked["source"]["data"]):
        assert (file.media, file.bytes, (out / file.name).read_bytes()) == ("image/gif", len(dot), dot)


def test_text_that_only_looks_like_an_embedded_file_stays_text(home, out):
    main = home.session().main
    rows = [{"type": "x", "base64": "not base64! " * 40}, {"type": "x", "data": "QUJD" * 100},
            {"type": "x", "media_type": "text/plain", "data": "words, and more words. " * 20},
            {"type": "text", "media_type": "text/plain", "data": "word"}, {"type": "base64", "media_type": "image/png", "data": ""},
            {"type": "x", "base64": "true"}, {"type": "image", "data": "not base64!"}]
    for row in rows:
        main.row(row)
    capture(home, out)
    assert [event.row for event in loaded(out).events] == rows


def test_every_bad_line_is_one_event_and_is_reported(home, out):
    main = home.session().main
    lines = sessions.damaged_rows()
    main.prompt("Before")
    for line in lines:
        main.raw(line)
    main.prompt("After")
    result = capture(home, out)
    stored = loaded(out)
    assert result.rows == result.events == len(lines) + 2
    reasons = dict(stored.sources[0]["bad_rows"])
    for number, line in enumerate(lines, 2):
        row = stored.events[number - 1].row
        try:
            expected = json.loads(line.decode())
            json.dumps(expected, allow_nan=False, ensure_ascii=False).encode()
        except (ValueError, RecursionError):
            expected = None
        if b"deep" in line:
            expected = None
        if isinstance(expected, dict):
            assert row == expected and number not in reasons, line[:80]
        else:
            assert number in reasons, line[:80]
            # A row with bad characters is still a row.
            assert isinstance(row, str) or b"\\ud83c" in line or b"caf" in line or line[:1] == b"\xef"
            if isinstance(row, str):
                assert row == line.decode("utf-8", "replace")


def test_a_deeply_nested_row_is_stored_as_text_well_before_a_reader_would_fail(home, out):
    main = home.session().main
    lines = [b'{"type":"x","deep":' + b"[" * depth + b"]" * depth + b"}" for depth in (199, 200, 990)]
    for line in lines:
        main.raw(line)
    capture(home, out)
    stored = loaded(out)
    assert [type(event.row) for event in stored.events] == [dict, str, str]
    assert stored.sources[0]["bad_rows"] == [[2, "nested too deeply"], [3, "nested too deeply"]]


def test_a_last_line_without_its_newline(home, out):
    main = home.session().main
    main.prompt("Whole")
    main.raw(b'{"type":"user","message":{"role":"us', newline=False)
    result = capture(home, out)
    stored = loaded(out)
    assert result.rows == 2 and [n for n, _ in stored.sources[0]["bad_rows"]] == [2]
    assert stored.events[1].row == '{"type":"user","message":{"role":"us'


def test_an_empty_file_is_a_source_without_events(home, out):
    home.session()
    result = capture(home, out)
    assert (result.status, result.rows, len(loaded(out).sources)) == ("written", 0, 1)


@pytest.mark.parametrize("content", [b"", b"{", b"[]", b"\xff\xfe", b"null", b'{"$v":"x"}'])
def test_a_side_file_with_any_content_is_kept(home, out, content):
    made = sessions.small(home)
    made.write("custom-title.json", content)
    made.write("subagents/agent-a1.meta.json", content)
    made.write("tool-results/out.txt", content)
    result = capture(home, out)
    stored = loaded(out)
    assert result.rows == result.events
    kinds = {source["i"]: source["kind"] for source in stored.sources}
    for event in stored.events:
        if kinds[event.source] == "tool-result":
            assert event.row == content.decode("utf-8", "replace")
        elif kinds[event.source] in ("title", "agent-meta"):
            assert event.row == ({"$v": "x"} if b"$v" in content else content.decode("utf-8", "replace"))


def test_text_with_nul_characters_is_still_text(home, out):
    made = sessions.small(home)
    secret = "spring" + "-Rain7"
    listed = "".join(f"beds/{number}/beans.txt\0" for number in range(2000)) + f"DB_PASSWORD={secret}\0BED=/north\0"
    made.write("tool-results/names.txt", listed)
    made.task_output("b1", "").write_bytes(b"a drop\0 of caf\xe9 au lait\n" * 50)
    capture(home, out)
    stored = loaded(out)
    names, drops = (next(event.row for event in stored.events if stored.sources[event.source]["kind"] == kind)
                    for kind in ("tool-result", "task-output"))
    assert names == listed.replace(secret, "[redacted:named-secret]")
    assert drops == "a drop\0 of caf\ufffd au lait\n" * 50
    assert next(one["bad_rows"] for one in stored.sources if one["kind"] == "task-output") == [[1, "invalid UTF-8"]]


@pytest.mark.parametrize("content", [
    b"\0\1\2" * 100, bytes(range(256)) * 40, "beans".encode("utf-16"), b"\0" * 50, b"\x7fELF\2\1\1" + b"\0" * 90 + b"text " * 60])
def test_a_binary_file_is_kept_as_it_is(home, out, content):
    sessions.small(home).write("tool-results/out.dat", content)
    capture(home, out)
    stored = loaded(out)
    file = next(event.row for event in stored.events if stored.sources[event.source]["kind"] == "tool-result")
    assert file.media == "application/octet-stream" and (out / file.name).read_bytes() == content


def test_a_huge_text_file_is_cut_and_says_so(home, out, monkeypatch):
    monkeypatch.setattr(sources, "KEPT_BYTES", 1 << 20)
    made = sessions.small(home)
    made.write("tool-results/out.txt", b"line\n" * (1 << 20))
    result = capture(home, out)
    source = next(source for source in loaded(out).sources if source["kind"] == "tool-result")
    assert source["bytes"] == 5 << 20
    assert source["bad_rows"] == [[1, f"only the first {1 << 20} of {5 << 20} bytes are kept"]]
    assert result.status == "written"


def test_secrets_are_masked_in_rows_values_and_files_and_counted(home, out):
    main = home.session().main
    secret = "spring" + "-Rain7"
    main.prompt(f"DB_PASSWORD={secret} is short")
    main.prompt("long words " * 40 + f"DB_PASSWORD={secret}")
    made, other = main.reply(call("Bash", command="env", env={"password": secret}),
                             call("Read", file_path="/work/garden/.env"))
    main.persisted(made, f"DB_PASSWORD={secret}\n" * 100)
    main.result(other, "1\tSIGNING=q8Zt4Lw9Xv2K\n")
    main.reply("The signing value is q8Zt4Lw9Xv2K.")
    result = capture(home, out)
    data = gzip.decompress((out / paths.RECORD_NAME).read_bytes())
    assert secret.encode() not in data and b"q8Zt4Lw9Xv2K" not in data
    assert set(result.redactions) == {"named-secret", "sensitive-file"}
    assert loaded(out).redactions == result.redactions
    assert result.rows == result.events


def test_what_is_left_out_is_nowhere_in_the_record(home, out):
    main = home.session().main
    label = "signed in as " + "somebody " * 30
    signed = main.thinking("Beans first")
    main.reply(signed, "Beans it is.")
    main.note("api-request-route", provider="p", credential=label)
    main.linked("attachment", attachment={"type": "credential_org", "accountUuid": label, "organizationUuid": label})
    main.linked("system", subtype="compact_boundary", compactMetadata={"preCompactOrganizations": [label], "trigger": "auto"})
    main.linked("user", message={"role": "user", "content": [{"type": "x", "encrypted_content": label}]})
    result = capture(home, out)
    data = gzip.decompress((out / paths.RECORD_NAME).read_bytes()).decode()
    assert label not in data and signed["signature"] not in data
    assert result.values == len({value for value in re.findall(r'"\$v":"(\w+)"', data)})


@pytest.mark.parametrize("long", ["", "a1B2c3D4" * 30], ids=["short", "long"])
def test_a_secret_is_masked_when_its_name_is_in_a_field_or_an_argument_beside_it(home, out, long):
    secret = "q8Zt4Lw9Xv2K" + long
    main = home.session().main
    given = {"env": [{"name": "API_KEY", "value": secret}, {"value": secret, "key": "DB_PASSWORD"}, {"key": "API_KEY", "val": secret}, {"name": "BED", "value": "north"}],
             "args": ["deploy", "--token", secret, "--bed", "north"], "password": secret,
             "output": {"OutputKey": "DbPassword", "OutputValue": secret}, "vault": {"secret": {"value": secret, "label": "of the shop"}},
             "variable": {"key": "API_KEY", "scopes": ["builds"], "values": [{"id": "1", "value": secret}]}, "api_keys": ["first", secret],
             "stripe": {"name": "API_KEY", "description": "Stripe key for payments", "value": secret}, "cookies": {"sid": secret, "theme": "dark2"},
             "db_password": {"data": {"value": secret}, "rules": [{"name": "minLength", "value": "12letters"}]}, "token": {"kind": "word", "value": "bed"}}
    main.reply(call("mcp__garden__deploy", **given))
    capture(home, out)
    assert secret not in gzip.decompress((out / paths.RECORD_NAME).read_bytes()).decode()
    masked = json.dumps(given).replace(secret, "[redacted:named-secret]")
    stored = next(event.row for event in loaded(out).events if event.row["type"] == "assistant")
    assert stored["message"]["content"][0]["input"] == json.loads(masked)


@pytest.mark.parametrize("given", [
    {"fields": [{"name": "Your password", "type": "textbox", "ref": "e3", "value": "{}"}]}, {"fields": [{"name": "API key", "value": "{}"}]},
    {"element": "Password textbox", "ref": "e3", "text": "{}"}, {"selector": 'input[type="password"]', "value": "{}"}, {"name": "smtp:Password", "value": "{}"}, {"type": "password", "value": "{}"},
    {"command": ["docker", "login", "-u", "ci", "-p", "{}"]}, {"command": ["curl", "-su", "admin:{}", "https://h.example"]},
    {"command": "sshpass", "args": ["-p", "{}", "ssh", "h"]}, {"args": ["-p{}", "garden"], "command": "mysql"}, {"passwords": {"dana": "{}"}}, {"auth": ["dana", "{}"]}, {"env": ["USER=dana", "PASS={}"]},
    {"Parameters": {"DbPassword": {"Type": "String", "Default": "{}"}}}, {"text": "\tdocker login -p {}"}, {"text": "\x1b[32msshpass\x1b[0m -p {} ssh h"}])
@pytest.mark.parametrize("secret", ["q8Zt4Lw9Xv2K", "Zebra-Quartz-77"])
def test_a_secret_in_the_fields_of_a_call_is_masked_and_nothing_else(home, out, given, secret):
    main = home.session().main
    main.reply(call("mcp__garden__do", given=json.loads(json.dumps(given).replace("{}", secret))))
    capture(home, out)
    stored = next(event.row for event in loaded(out).events if event.row["type"] == "assistant")
    assert stored["message"]["content"][0]["input"]["given"] == json.loads(json.dumps(given).replace("{}", "[redacted:named-secret]"))


@pytest.mark.parametrize("given", [
    {"name": "Reset password", "value": "Send a link"}, {"label": "Change password", "text": "After the harvest"}, {"cookies": [{"name": "theme", "value": "dark"}]},
    {"name": "create_token", "input": {"command": "ls -la", "description": "List the files"}}, {"header": "Auth", "text": "How the beds sign in"},
    {"listed": ["msg_01Aa2Bb3Cc4Dd5Ee6Ff7GgPw", "msg_01Aa2Bb3Cc4Dd5Ee6Ff7Gg8H"]}, {"question": "Which token?", "answer": "The one of the shed"}])
def test_the_fields_of_a_call_that_only_speak_of_a_secret_are_kept(home, out, given):
    main = home.session().main
    main.reply(call("mcp__garden__do", given=given))
    capture(home, out)
    stored = next(event.row for event in loaded(out).events if event.row["type"] == "assistant")
    assert stored["message"]["content"][0]["input"]["given"] == given


def test_everything_written_is_private(home, out):
    sessions.everything(home)
    capture(home, out)
    modes = {path.stat().st_mode & 0o777 for path in out.rglob("*") if path.is_file()}
    assert modes == {0o600}
    assert {path.stat().st_mode & 0o777 for path in (out, out / "files")} == {0o700}
    assert not [path for path in out.rglob("*") if path.name.endswith(".tmp")]


def test_no_files_and_no_record_is_empty(home, out):
    made = sessions.small(home)
    session, = sources.discover(home.root, home.tasks)
    made.main.path.unlink()
    assert record.capture(sources.refresh(session), out).status == "empty"
    assert not out.exists()


def test_transcripts_of_old_summary_calls_are_recognised(home, out):
    main = home.session().main
    main.linked("user", message={"role": "user", "content": record._OLD_CALL + " for the turn below."})
    main.rows[-1]["entrypoint"] = "sdk-cli"
    main.path.write_text(json.dumps(main.rows[-1]) + "\n")
    assert capture(home, out).status == "own"
    main.rows[-1]["entrypoint"] = "cli"
    main.path.write_text(json.dumps(main.rows[-1]) + "\n")
    assert capture(home, out).status == "written"


@pytest.mark.parametrize("damage", [
    lambda data: data[:-1], lambda data: data[: len(data) // 2], lambda data: b"", lambda data: b"text",
    lambda data: data[:200] + b"\0\0\0\0" + data[204:], lambda data: gzip.compress(b"{}\n"),
    lambda data: gzip.compress(b'{"k":"header"}\n{"k":"end"}\n'), lambda data: gzip.compress(b"[]\n"),
    lambda data: gzip.compress(b"\n".join(gzip.decompress(data).splitlines()[:-1]))])
def test_a_damaged_record_is_never_loaded_as_whole(home, out, damage):
    sessions.small(home)
    capture(home, out)
    path = out / paths.RECORD_NAME
    path.write_bytes(damage(path.read_bytes()))
    with pytest.raises(record.Damaged):
        record.load(path)
    assert record.verify(out)


def test_verify_counts_the_rows_that_are_gone(home, out):
    home.session().main.raw(b"[1, 2]")
    capture(home, out)
    path = out / paths.RECORD_NAME
    lines = gzip.decompress(path.read_bytes()).splitlines()
    path.write_bytes(gzip.compress(b"\n".join(line for line in lines if b'"k":"event"' not in line)))
    assert "source 0 has 0 of 1 row" in record.verify(out)


def test_verify_reports_damaged_and_missing_files(home, out):
    home.session().main.prompt([image(), image(png(3)), text("two")])
    capture(home, out)
    one, two = sorted((out / "files").iterdir())
    one.write_bytes(b"x")
    two.unlink()
    assert sorted(problem.split()[-1] for problem in record.verify(out)) == ["damaged", "missing"]


def test_a_missing_record_is_not_a_damaged_one(out):
    with pytest.raises(FileNotFoundError):
        record.load(out / paths.RECORD_NAME)
