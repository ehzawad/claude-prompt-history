import json
import time

import pytest

from chronicle import sensitive, sources
from chronicle.judge import KEY, MAYBE, PASSWORD, WORD, kind_of, looks_random
from chronicle.redact import Redactor
from tests.support import sessions
from tests.support.sessions import call

# Invented keys: right in form, joined here so that no scanner takes them for real ones.
LETTERS = "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8s9T0"
KEYS = {
    "anthropic-key": "sk-ant-" + "api03-" + LETTERS,
    "api-key": "sk-" + "proj-" + LETTERS,
    "github-token": "ghp" + "_" + LETTERS[:36],
    "gitlab-token": "glpat" + "-" + LETTERS[:20],
    "slack-token": "xoxb" + "-1234567890-" + LETTERS[:24],
    "aws-key": "AKIA" + "ABCDEFGH12345678",
    "google-key": "AIza" + LETTERS[:35],
    "stripe-key": "sk_live" + "_" + LETTERS[:24],
    "hugging-face-token": "hf" + "_" + "abcdefghijKLMNOPQRSTuvwxyz12345678",
    "npm-token": "npm" + "_" + LETTERS[:36],
    "jwt": "eyJ" + "hbGciOiJIUzI1NiJ9.eyJ" + "zdWIiOiIxMjM0In0." + LETTERS,
}
PEM = "-----BEGIN RSA PRIVATE KEY-----\n" + (LETTERS + "\n") * 6 + "-----END RSA PRIVATE KEY-----"


def redact(text, *known):
    redactor = Redactor(known)
    return redactor.text(text), dict(redactor.counts)


@pytest.mark.parametrize("rule", KEYS)
@pytest.mark.parametrize("around", [
    "{}", "key {} here", "({})", "X={};", '"{}"', "line\n{}\nline", "a\\n{}\\nb", "\x1b[32m{}\x1b[0m", "https://h/?k={}&x=1"])
def test_a_key_is_masked_by_its_form(rule, around):
    text, counts = redact(around.replace("{}", KEYS[rule]))
    assert KEYS[rule] not in text and KEYS[rule][:-8] not in text
    assert sum(counts.values()) == 1
    assert text.startswith(around.split("{}")[0]) and text.endswith(around.split("{}")[1])


@pytest.mark.parametrize("text", [
    "task-runner-for-the-whole-garden-project-2031", "ask-me-anything-about-plants-and-seeds-1234567890123",
    "disk-usage-report-for-the-garden-server-in-march-2031", "sk-container-id-12 sk-toggleable__content",
    "author = 'Ada Example'", "authors: Ada, Ben", "max_tokens = 4096", "tokens: 12345", "tokenizer = load('small')",
    "input_tokens=1200, output_tokens=88", '{"tokens": "12345678901234567890"}', "token = tokens[0]",
    "token = 42", "password = 12345678", "secret_count: 3", "password = os.environ['DB_PASSWORD']",
    "token = self.next_token()", "api_key=config.api_key", "password=${DB_PASSWORD}", "PASSWORD=$PW", "token: <your token>",
    'password = "{password}"', 'token=f"tok-{user.id}"', "api_key = your-api-key", 'secret = ""', "token: string;",
    "def login(user: str, password: str) -> None:", "secret/data/path", 'token = "/run/secrets/token"',
    '"password": "Enter the password for this user"', "if password == other_password_2:", "password != 'abc12345'",
    "the token\nis on the next line A1b2C3d4E5f6G7", "key = value", "publicKey: ssh-ed25519", "keyboard: us-intl-2031",
    "Authorization: Bearer $TOKEN", "Authorization header is required for this", "bearer of good news everywhere",
    "https://garden.example/path@2031", "http://localhost:3000/a@b", "git@github.com:garden/beds.git",
    "postgres://user:${PASSWORD}@db/x", "-----BEGIN PUBLIC KEY-----\nabc\n-----END PUBLIC KEY-----",
    'if "-----BEGIN PRIVATE KEY-----" in text and "-----END PRIVATE KEY-----" in text:',
    "commit 3f786850e387550fdab836ed7e6dc881de23001b", "eyJhbGciOiJIUzI1NiJ9", "AKIA is how AWS keys begin",
    # Code
    "password=settings.READER_PASSWORD)\n    try:", 'header = "authorization=" + base64.b64encode(login)', "cookies: CookieJar;",
    'if h["x-api-key"] == "" and "authorization" not in h:', 'Depends(require_token(["edge", "catalog"]))',
    'SigV4Auth(credentials, "s3", "us-east-1").add_auth(request)', '_login(ask(program, "auth", "status"), missing)',
    'url = `https://h/v1/accounts?key=${encodeURIComponent(config.apiKey)}`', 'mongodb://app:{}@db.example/garden',
    'token = "Identifier"', '{"token": "comma", "next": "string"}', 'password = "login.password"', 'type Token = "word" | "space"',
    'sort_key="created_at"', 'E_SOURCE_AUTH: "infra.connector_error"', "class Password(BaseModel):\n    pass",
    "re.compile(r'password=[^&]+')", "secret|password|token$", 'key: "ArrowLeft"', 'primary_key = "garden_id"', "auth: AuthService",
    "GET /users/{id}?token=<token>", 'getpass("Password: ")', 'placeholder="Password"', "const token = await nextToken();",
    # Commands and their options
    "claude -p 'Plant the beans' --model small", "docker run -p 8080:80 -u 1000:1000 garden", "mkdir -p beds/north && cp -a a b",
    "curl -u $USER:$PASSWORD https://h/x", "psql --no-password -U dana", "echo $TOKEN | docker login -u ci --password-stdin",
    "mysql -p garden < beds.sql", "gh auth login --with-token", "git config credential.helper osxkeychain",
    # Prose and tables
    "The password is required and must have 12 characters.", "Each token is Ed25519-signed.", "| token | meaning |\n| auth | who asks |",
    "Cookie: a small file", "The key is under the mat.", "basic authentication of visitors", "Secrets: none", "a token of 4 KB",
    "The token bucket refills every 60s", "Basic information about beds"])
def test_ordinary_text_survives(text):
    assert redact(text) == (text, {})
    assert redact(json.dumps({"x": text})) == (json.dumps({"x": text}), {})


@pytest.mark.parametrize("text, secret", [
    ('password = "hunter2"', "hunter2"), ("password = 'correct horse battery staple'", "correct horse battery staple"),
    ('DB_PASSWORD="spring-Rain7"', "spring-Rain7"), ("export API_TOKEN=q8Zt4Lw9Xv2K", "q8Zt4Lw9Xv2K"),
    ("PASSWORD=hunter2", "hunter2"), ("mysql --password=hunter2 garden", "hunter2"),
    ("tool --token q8Zt4Lw9Xv2K run", "q8Zt4Lw9Xv2K"), ('apiKey: "q8Zt4Lw9"', "q8Zt4Lw9"),
    ('{"client_secret": "q8Zt-4Lw9"}', "q8Zt-4Lw9"), ('{\\"password\\": \\"hunter2\\"}', "hunter2"),
    ('{"password": "a\\"b7c9"}', 'a\\"b7c9'), ("x-api-key: q8Zt4Lw9Xv2Kq8Zt", "q8Zt4Lw9Xv2Kq8Zt"),
    ('accessToken => "q8Zt4Lw9Xv2K"', "q8Zt4Lw9Xv2K"), ("line\\nDB_PASSWORD=spring-Rain7\\nnext", "spring-Rain7"),
    ("AWS_SECRET_ACCESS_KEY=wJalr/K7MDENG+bPxRfiCYz", "wJalr/K7MDENG+bPxRfiCYz")])
def test_a_value_is_masked_when_a_whole_secret_word_names_it(text, secret):
    assert redact(text) == (text.replace(secret, "[redacted:named-secret]"), {"named-secret": 1})


@pytest.mark.parametrize("text, secret, rule", [
    ("postgres://app:s3cr3t@db.example/x", "s3cr3t", "url-password"), ("redis://:pw@h:1", "pw", "url-password"),
    ("https://bot:a@b@git.example/x", "a@b", "url-password"),
    ("Authorization: Bearer q8Zt4Lw9Xv2Kq8Zt", "q8Zt4Lw9Xv2Kq8Zt", "authorization"),
    ("curl -H 'authorization: Basic YWRhOmh1bnRlcjI='", "YWRhOmh1bnRlcjI=", "authorization"),
    ('{"Authorization": "Bearer q8Zt4Lw9Xv2Kq8Zt"}', "q8Zt4Lw9Xv2Kq8Zt", "authorization"),
    ("uses Bearer q8Zt4Lw9Xv2Kq8Zt today", "q8Zt4Lw9Xv2Kq8Zt", "authorization"),
    (f"a\n{PEM}\nb", PEM, "private-key"), (json.dumps(PEM), json.dumps(PEM)[1:-1], "private-key"),
    (PEM[:200], PEM[:200], "private-key")])
def test_a_secret_is_masked_by_its_place(text, secret, rule):
    assert redact(text) == (text.replace(secret, f"[redacted:{rule}]"), {rule: 1})


def test_a_cut_off_key_with_line_numbers_is_masked_and_the_text_after_it_stays():
    lines = PEM.splitlines()[:5]
    shown = "\n".join(f"{n:6}\t{line}" for n, line in enumerate(lines, 1)) + "\nplain words follow"
    text, counts = redact(shown)
    assert LETTERS not in text and text.endswith("plain words follow") and counts == {"private-key": 1}


def test_json_stays_json_and_masking_twice_changes_nothing():
    value = {"a": "x " + KEYS["jwt"], "env": {"password": 'pa"ss\\w0rd', "note": "PASSWORD=hunter2"}}
    text, _ = redact(json.dumps(value))
    assert set(json.loads(text)["env"]) == {"password", "note"} and "hunter2" not in text
    assert redact(text) == (text, {})


def test_names():
    kinds = {
        PASSWORD: "password DB_PASSWORD dbPassword passwords DB_PASS PGPASSWORD MYSQL_PWD SSHPASS requirepass passwordProd --pass",
        KEY: "authToken TOKEN api_key apiKey x-api-key APIKEY secretAccessKey client-key-data TOKEN_2 SECRET_V2 API_KEYS REDISCLI_AUTH",
        WORD: "token secret credential pass", MAYBE: "auth stripe_key STRIPE_KEY tokens secrets",
        None: "tokenizer author keyword primaryKey PRIMARY_KEY mytoken secretary compass bypass passing next_token cache_key"
              " idempotency-key tokenCount password_hint key monkey authority cookiecutter"}
    for kind, names in kinds.items():
        assert {name: kind_of(name) for name in names.split()} == dict.fromkeys(names.split(), kind)
    assert looks_random("q8Zt4Lw9Xv2K") and not looks_random("garden-beds-only") and not looks_random("202020202020")


def test_the_quick_check_never_misses_what_a_rule_masks():
    texts = [f"x {key} y" for key in KEYS.values()] + [PEM, "PASSWORD=hunter2", "redis://:pw@h:1", "known piece"]
    redactor = Redactor(["known piece"])
    for text in texts:
        assert redactor.text(text) != text
        assert redactor.suspicious(json.dumps({"x": text}, ensure_ascii=False))
    assert not redactor.suspicious('{"input_tokens":12,"task-id":"a","author":"Ada"}')


def test_letters_that_grow_in_lower_case_do_not_shift_the_mask():
    text = "İ" * 30 + ' password = "hunter2" end'
    assert redact(text)[0] == "İ" * 30 + ' password = "[redacted:named-secret]" end'


@pytest.mark.parametrize("text", [
    "password" * 60_000, "a:" * 200_000, "://" * 150_000, "sk-" * 150_000, "-----BEGIN PRIVATE KEY-----" * 15_000,
    "token=" + "'" * 300_000, 'secret="' + "\\" * 300_000, "://a:" + "b" * 400_000, "0123456789" * 40_000 + "PRIVATE KEY",
    "-----BEGIN PRIVATE KEY-----" + "1234567890" * 40_000, "authorization:" * 30_000, "A_" * 200_000 + "KEY=1",
    'password="' * 40_000, "name=password " * 30_000, '"token",' * 50_000, "token or " * 50_000, "token:" + " " * 400_000,
    "token = (" * 40_000, "token = {" * 40_000, 'token = ["a","b",' * 20_000, "api_keys:" + "\n - a" * 60_000,
    "cookie: a=b;" * 30_000, "cookie: " + "a=b;" * 100_000, "curl -u a:b " * 30_000, "curl " + " -u" * 100_000,
    "https://hook/" + "/a1" * 100_000, "https://a?sig=" * 30_000, 'auth=("a",' * 40_000, "eyJ" + "aB3." * 100_000,
    "-----BEGIN PRIVATE KEY-----\n" + "A: b\n" * 50_000, "${PASSWORD:-" * 30_000, "password" + "\\t" * 150_000,
    "identified with " * 30_000, "token = a || " * 30_000, '{"value":"' + "a" * 400 + '","name":"password"}' * 8_000])
def test_no_input_is_slow(text):
    started = time.process_time()
    redact(text)
    assert time.process_time() - started < 3


# --- Sensitive files ---

@pytest.mark.parametrize("path, expected", [
    (".env", True), ("/app/.env.local", True), ("prod.env", True), (".envrc", True), ("server.pem", True),
    ("a/b.key", True), ("~/.ssh/id_ed25519", True), ("id_rsa_work", True), ("credentials", True),
    ("/h/.aws/credentials", True), ("credentials.json", True), (".credentials.json", True), (".netrc", True),
    (".npmrc", True), ("secrets.yaml", True), ("/h/.ssh/deploy", True), ("service-account-prod.json", True),
    (".env.example", False), (".env.sample", False), ("id_rsa.pub", False), ("env.py", False), ("environment.md", False),
    ("/usr/bin/env", False), ("credentials.py", False), ("credentials_test.go", False), ("id_mapping.json", False),
    ("keys.md", False), ("/h/.ssh/config", False), ("secrets.py", False), ("vite-env.d.ts", False)])
def test_sensitive_paths(path, expected):
    assert sensitive.is_sensitive_path(path) is expected


@pytest.mark.parametrize("command, expected", [
    ("cat .env", "whole"), ("cd app && cat .env.local | head -5", "whole"), ("sudo cat /etc/app/server.key", "whole"),
    ("grep URL .env", "whole"), ("base64 < id_rsa", "whole"), ("cat .env; ls", "mixed"), ("cat .env README.md", "mixed"),
    ("ls -la .env", None), ("git add .env", None), ("ls | grep .env", None), ("cat .env.example", None),
    ("cp .env.example .env", None), ("source .env && make", None), ("echo cats", None),
    ("python3 - <<'EOF'\nrun('x')\ncat .env\nEOF", None), ("ssh host bash <<EOF\ncat .env\nEOF", "mixed")])
def test_commands_that_show_a_sensitive_file(command, expected):
    assert sensitive.sensitive_call({"command": command}) == expected


@pytest.mark.parametrize("tool_input", [None, 3, [], {}, {"command": 5}, {"file_path": None}, {"file_path": ".env", "edits": 1}])
def test_odd_inputs_are_not_sensitive_and_do_not_fail(tool_input):
    assert sensitive.written_texts(tool_input) == []
    sensitive.sensitive_call(tool_input)


def collected(session):
    found, = sources.discover(session.home.root, session.home.tasks)
    return Redactor(sensitive.collect(found.files))


ENV = "GARDEN=north\nDB_PASSWORD=spring-Rain7\nPORT=8080\nSIGNING=q8Zt4Lw9Xv2K\n"


def test_what_is_read_from_a_sensitive_file_is_masked_wherever_it_occurs(tmp_path):
    session = sessions.Home(tmp_path).session()
    made = session.main.reply(call("Read", file_path="/work/garden/.env"))[0]
    numbered = "".join(f"{n:6}\t{line}\n" for n, line in enumerate(ENV.splitlines(), 1))
    session.main.result(made, numbered, structured={"type": "text", "file": {"filePath": "/work/garden/.env", "content": ENV}})
    redactor = collected(session)
    mask = "[redacted:sensitive-file]"
    assert redactor.text(numbered.strip()) == redactor.text(ENV.strip()) == mask
    assert redactor.text("the agent said " + json.dumps(ENV.strip())) == f'the agent said "{mask}"'
    assert redactor.text("use spring-Rain7 and q8Zt4Lw9Xv2K") == f"use {mask} and {mask}"
    assert redactor.text("north of the garden on port 8080") == "north of the garden on port 8080"


@pytest.mark.parametrize("tool, tool_input, secret", [
    ("Write", {"file_path": "a/.env", "content": "PLAIN=words only\n"}, "PLAIN=words only"),
    ("Edit", {"file_path": "k.pem", "old_string": "old words", "new_string": "new words"}, "new words"),
    ("Bash", {"command": "cat > .env <<'EOF'\nPLAIN=words only\nEOF\necho done"}, "PLAIN=words only"),
    ("Bash", {"command": 'echo "PLAIN=words only" >> app/.env && ls'}, "PLAIN=words only")])
def test_what_is_written_to_a_sensitive_file_is_masked(tmp_path, tool, tool_input, secret):
    session = sessions.Home(tmp_path).session()
    session.main.reply(call(tool, **tool_input))
    assert collected(session).text(f"now {secret} here") == "now [redacted:sensitive-file] here"


def test_mixed_output_masks_only_secret_values(tmp_path):
    session = sessions.Home(tmp_path).session()
    made = session.main.reply(call("Bash", command="git log -1; cat .env"))[0]
    session.main.result(made, "commit 3f78685 Plant\n" + ENV)
    redactor = collected(session)
    assert redactor.text("commit 3f78685 Plant") == "commit 3f78685 Plant"
    assert "spring" not in redactor.text("it is spring-Rain7")


def test_code_beside_a_sensitive_file_is_not_masked(tmp_path):
    session = sessions.Home(tmp_path).session()
    made = session.main.reply(call("Bash", command="cat load.py .env"))[0]
    session.main.result(made, 'token = self.next_token()\nPEM = "-----BEGIN"\nkey = settings.api.key\n' + ENV)
    known = sensitive.collect(sources.discover(session.home.root, session.home.tasks)[0].files)
    assert known == {"spring-Rain7", "q8Zt4Lw9Xv2K"}


def test_a_failed_read_and_a_heredoc_beside_it_mask_nothing(tmp_path):
    session = sessions.Home(tmp_path).session()
    made = session.main.reply(call("Bash", command="cat .env"))[0]
    session.main.result(made, "cat: .env: No such file or directory", error=True)
    session.main.reply(call("Bash", command="python3 - <<'EOF'\nprint('plain words')\nEOF\ntouch .env"))
    assert sensitive.collect(sources.discover(session.home.root, session.home.tasks)[0].files) == set()


def test_the_saved_output_of_a_sensitive_command_is_masked(tmp_path):
    session = sessions.Home(tmp_path).session()
    made = session.main.reply(call("Bash", command="cat server.key"))[0]
    session.main.persisted(made, "plain words in a key file\n" * 300)
    assert collected(session).text("plain words in a key file\n" * 300) == "[redacted:sensitive-file]\n"
