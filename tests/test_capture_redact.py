import json

import pytest

from chronicle.judge import KEY, MAYBE, PASSWORD, WORD, kind_of, looks_random
from chronicle.redact import Redactor
from tests.support.speed import assert_linear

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
    "The token bucket refills every 60s", "Basic information about beds",
    'say "API key" or "x-api-key" there', "The api key is required.", "You log in with Google / GitHub here.",
    "| password | the word of a user |\n| address2 | the second line of an address |", "password,\nstep2, step3x",
    "  12\tpassword\n  13\tfrom beds2 import rows\n  14\trows()", "INSERT INTO words (key, token) VALUES (1, 'Identifier')",
    # Addresses and commands that look alike
    "postgres://app_4a0c7538:${PW}@db/x", 'wp-mongo: ["-p", "127.0.0.1:5000:27017"]', "docker run -p 127.0.0.1:80:80 mongo",
    "docker run -e PASSWORD=pw garden/garden-server:25.8 -d", "echo $KEY | gh secret set API_KEY", "gh secret set API_KEY < key.txt",
    'password=${1:-}', "password: Optional[str] = Field(default=None)", 'log.info("token=%s", "missing")',
    "The password on the box is required.", "sqlplus dana@garden", "redis-cli AUTH $PW", "echo $KEY | vercel env add API_KEY",
    "https://h/x?sig=<signature>", "Bearer eyJhbGciOiJIUzI1NiIs...", "htpasswd -b users dana $PW",
    # Types, calls and other values of code
    "password: string = ''", "token += current_char", "token: Token2 | null", "password: z.string().min(8)", "password=password2)",
    "password = getpass.getpass()", "tokens = {'root': [(r'[01]+', Number), (r'(END|IF2)', Name)]}", "'secrets': 'list[V1Object]',",
    "SMART_PASS = 0x4f", '"oauth-token": "1.0.0-beta.3"', 'IETFToken = "ietf-token"', "Token string `json:\"token2,omitempty\"`",
    "PASSWORD=$1", "export PYTHONPATH=$PWD:/work/garden2", "api_key=api_key2,", "secret1=secret1", 'password.encode("latin1")',
    'assert t.startswith("secret:") or t.startswith("beds2:")', "a type identified by full_name2", "--password is needed here",
    'read("client_secret", default=None)', "--set-secrets=A=a2:latest,B=b2:latest", "secretKeyRef:\n  name: beds-2031\n  key: password",
    "UPDATE users SET password = $2 WHERE id = $1", "SET PASSWORD FOR 'app' = :password", "Password\n--------\nHow to choose one2.",
    # Tests that passed, cookies and headers in code
    "PASS    | TestBeds2", "Status: PASS: beds-2031", "PASS\ttests/beds2.py", "cookies = {c.name: c.value for c in jar}",
    'document.cookie = "x=" + y2', "cookie: Cookie2;", "Authorization: required2 for all", "authorization: str | None = Header(default=None)",
    # Addresses
    "https://github.com/acme/webhooks/pull/12/files#diff-3f786850e387550fdab836ed7e6dc881de23001b",
    "https://gitlab.example/acme/hooks/-/commit/3f786850e387550fdab836ed7e6dc881de23001b",
    # Fields and elements around a name
    '{"name":"password","type":"string","description":"The password of db2"}', '[{"key":"password"},{"key":"color","value":"green2x"}]',
    "<th>Token</th><td>Meaning2</td>", '<setting name="Password"><description>The password of db2</description></setting>',
    '{"name":"Reset password","value":"Send a link"}', '{"label":"Forgot password","text":"Send me a new one"}', "<string>password</string><string>username</string>",
    # What only looks like a value
    "password - resets the thing", "Password \u2014 see docs/setup-2.md", "Password\nforgot it?", "pass to shed2. Then go", "first pass is O2-level work",
    "the password is now optional", "the token is in vault2.", "`north-2` for the password field", "ask.password('Password:', shop.password)",
    'LETTERS_PAT = r"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdef0123456789._"', 'r"beds://[^ ]*secret=[A-Z2-7]{16,}"', "bed_key_value: int|str|float|bytes|list|Flower",
    "name: Required. The name of the API key of the shop.\n  value: Garden-specific words", "password = row.password2", "'--auth-token':\n  'garden.bedToken.accountEmail,'\n  'garden.bed'",
    "password varchar(20) NOT NULL", "API_KEYS = {'provider': 'openai-2'}", 'auth: ["basic", "bearer"]', 'config.get("db", "host", fallback="db2.example")',
    "token:\n  description: The token2 of the shop\n  required: true", "PASS: test_beds2\nFAIL: test_rows2",
    "BUILD: ok2\nPASS: x86_64-linux\nFAIL: arm64-darwin", "PASS: check1\nPASS: check2\nTOTAL: 2", "STATUS: ok\nPASS: beds-2031-ok",
    "=== RUN   TestBeds/case_1\n    --- PASS: TestBeds/case_1 (0.00s)\nPASS\nok  \texample/beds\t0.2s", "--- PASS: TestBeds/ipv6+zone_2 (0.00s)",
    "<tr><td>test_beds</td><td>PASS</td><td>took-2x</td></tr>",
    "{ password: value2, user: dana }", "samesite: 'lax2'", "secrets:\n  shop: db-password2\n  inherit: true",
    '{"type":"token","value":"beds2"}', "connect(host, password=password2)", "docker run -p 8080:80 img-2",
    'res.cookie("theme", "dark-2")', "--set auth.enabled=true,image.tag=v2.3.1", "https://h.example/hooks/use-garden-state-2031-v2",
    # Words of a page about a password, also in other languages
    '"password": "At least 8 characters"', '"password": "Mot de passe"', '"token": "Jeton d\'acc\u00e8s"', '"newPassword": "Neues Passwort"',
    'password="Sign in"', '{"label":"Password rules","text":"Use 8 or more"}', '{"name":"Password","type":"button","value":"Reset2"}',
    '<button name="reset-password" value="Send2">Reset</button>',
    # Values of code, patterns and names of secrets
    "projects\nsecrets\n/work/garden-501/3f78-6850/beds2:\n__pycache__", "tokens\nindex-q8Zt4Lw9\n", "password = form_data", "password = hash", "password: hashed", "x = 1\npassword = other\ny = 2", "password: /^.{8,}$/",
    "the password is hashed&salted2", "The password is optional2", "password: PasswordField2,", "password: !Ref DbPassword2",
    "+----------+----------+\n| column   | type     |\n+----------+----------+\n| password | varchar2 |\n+----------+----------+",
    'PASSWORD_FIELDS = ["password1", "password2"]', 'secrets = ["db-password", "api-token2"]', 'getSecret("db-password2", "latest")',
    """expect(box.querySelector('[data-field="password"] input').type).toBe("password");\nfireEvent.change(bed, { target: { value: "oak_sh" } });""",
    """expect(box.querySelector('[data-field="password"]')).toBeNull()\n  fireEvent.change(bed, { target: { value: "oak_sh" } })""",
    """fireEvent.change(bed, { target: { value: "oak_sh" } });\nexpect(box.querySelector('[data-field="password"]')).toBeNull();""",
    """expect(box.querySelector('[data-field="password"] input')).toBeNull();\nfireEvent.change(box.querySelector('input[name="bed"]')!, { target: { value: "oak_sh" } });""",
    """expect(field.matches('[name="password"]')).toBe(true);\nbed.simulate("change", { target: { value: "oak_sh" } });""",
    """const field = box.querySelector('[name="password"]');\nconst bed = box.querySelector('[name="bed"]');\nbed.focus();\nbed.value = "oak_sh";""",
    """const input = box.querySelector('[name="password"]');\nfireEvent.input(beds[0], { target: { value: "oak_sh" } });\nconst row = { value: "oak_sh" };""",
    """await page.focus('input[name="password"]');\nawait page.selectOption('#bed', { value: "oak_sh" });""",
    """code = \"\"\"expect(box.querySelector('[data-field="password"]')).toBeNull();\nfireEvent.change(bed, { target: { value: "oak_sh" } });\"\"\"\nrun(code)""",
    "from beds import token\ns = s.replace('''    token''', '''\n    BusEventSink2,\n    HttpConnectors,\n''')"])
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


@pytest.mark.parametrize("form", [
    # Between a name and its value
    'password += "{}"', 'var password []byte = []byte("{}")', 'password = new String("{}")', 'password = Some("{}".to_string())',
    'password: str = Field(default="{}")', 'password ??= "{}"', "password: {}\nuser: dana", "password={} # of the garden", "  password: {}",
    "[db]\nuser = dana\npassword = {}", "X-API-Key: {}", "DB_PASSWORD ?= {}", "$env:API_KEY = \"{}\"", "${db.password:{}}", "${DB_PASSWORD:-{}}",
    'getenv("API_KEY") ?: "{}"', 'ENV.fetch("API_KEY") { "{}" }', 'std::env::var("API_KEY").unwrap_or("{}".into())', "API_KEYS={},second make",
    'page.fill("#password", "{}")', 'password = ("{}")', 'viper.SetDefault("api_key", "{}")', 'os.environ["API_KEY"] = "{}"',
    # A name in a field of its own
    '{"ParameterKey":"DbPassword","ParameterValue":"{}"}', '{"value":"{}","name":"API_KEY"}', '{"name":"API_KEY","meta":{"by":"dana"},"value":"{}"}',
    '{"name":"API_KEY","description":"Key of the shop (optional); set it","value":"{}"}',
    """fireEvent.change(\n  box.querySelector('input[name="password"]')!,\n  { target: { value: "{}" } }\n);""",
    # The field that one statement of code finds gets its value in another
    """const field = document.querySelector('input[name="password"]');\nfield.value = "{}";\nfield.form.submit();""",
    """const input = box.querySelector('input[name="password"]')\nfireEvent.change(input, { target: { value: "{}" } })""",
    """wrapper.find('input[name="password"]')\n  .simulate("change", { target: { value: "{}" } });""",
    """const box = document.querySelector('input[type="password"]');\nbox.focus();\nbox.value = "{}";\nbox.dispatchEvent(new Event("input"));""",
    """const row = box.querySelector('[data-field="password"]');\nconst input = row.querySelector("input");\nfireEvent.change(input, { target: { value: "{}" } });""",
    """this.field = this.box.querySelector(\n  '[name="password"]'\n);\nthis.field.value = "{}";""",
    """document.querySelector('input[type="password"]').focus();\ndocument.activeElement.value = "{}";""",
    """expect(input.matches('[type="password"]')).toBe(true);\nfireEvent.change(input, { target: { value: "{}" } });""",
    """field = driver.find_element(By.CSS_SELECTOR, 'input[name="password"]')\ndriver.execute_script("arguments[0].value = '{}'", field)""",
    'param.name = "API_KEY";\nparam.check();\nparam.value = "{}";',
    "- name: API_KEY\n  description: of the shop\n  value: {}", 'name = "API_KEY"\nvalue = "{}"', '{"password": {"default": "{}"}}',
    'variable "db_password" {\n  type = string\n  default = "{}"\n}', "password:\n  value: {}",
    # Elements
    '<entry key="password">{}</entry>', "<param><name>password</name><value>{}</value></param>", '<Setting Name="ApiKey" Value="{}"/>',
    # SQL and tables
    "SET PASSWORD = PASSWORD('{}')", "UPDATE users SET password='{}' WHERE id=1", "alter user app identified by '{}'", "name|password\ndana|{}",
    "ALTER ROLE app WITH ENCRYPTED PASSWORD '{}'", "+----------+\n| password |\n+----------+\n| {} |\n+----------+",
    # Commands over several lines
    "curl -s \\\r\n  -u admin:{} \\\r\n  https://h", "curl -s ^\n  -u admin:{} ^\n  https://h", "sshpass \\\n  -p {} ssh h",
    # What people write
    "**Password:** `{}`", "The password is {}.", "password for dana: {}", "credentials: dana / {}"])
@pytest.mark.parametrize("secret", ["q8Zt4Lw9Xv2K", "Zebra-Quartz-77"])
def test_a_value_is_found_wherever_it_stands(form, secret):
    text = form.replace("{}", secret)
    for text in (text, json.dumps({"x": text}), json.dumps(json.dumps({"x": text})), f"see\n{text}\nabove"):
        assert redact(text) == (text.replace(secret, "[redacted:named-secret]"), {"named-secret": 1})
        assert Redactor().suspicious(json.dumps({"x": text}))


def test_a_cut_off_key_with_line_numbers_is_masked_and_the_text_after_it_stays():
    lines = PEM.splitlines()[:5]
    shown = "\n".join(f"{n:6}\t{line}" for n, line in enumerate(lines, 1)) + "\nplain words follow"
    text, counts = redact(shown)
    assert LETTERS not in text and text.endswith("plain words follow") and counts == {"private-key": 1}


@pytest.mark.parametrize("last", ["Qz7Rt5vW2xYk", "Qz7Rt5=="])
@pytest.mark.parametrize("breaks", ["\n", " ", "\\\n", "<br>"], ids=["lines", "spaces", "backslashes", "html"])
@pytest.mark.parametrize("around", ["{}", 'PRIVATE_KEY="{}"', "The beds were dug.\n{}"])
def test_a_key_is_masked_to_its_last_line_whatever_parts_its_lines(around, breaks, last):
    begin, *lines, end = PEM.splitlines()
    for key in (breaks.join([begin, *lines, last, end]), breaks.join([begin, *lines, last]) + "\n\nThe beds follow."):
        text = around.replace("{}", key)
        for text in (text, json.dumps({"x": text})):
            masked, _ = redact(text)
            assert LETTERS not in masked and last not in masked and ("beds follow." in masked) == ("beds follow." in text)
            assert Redactor().suspicious(json.dumps({"x": text}))


@pytest.mark.parametrize("header", [[], ["Proc-Type: 4,ENCRYPTED", "DEK-Info: AES-128-CBC,0123456789ABCDEF0123456789ABCDEF", ""]], ids=["key", "encrypted_key"])
@pytest.mark.parametrize("dress", ["{}", "web-1  | {}", "2031-03-14T09:00:00Z {}", "[pod/web-7f/app] {}", "deploy.txt-12-{}", "some/long/folder/" * 12 + "deploy.txt-{}", '    "{}\\n"',
                                   "'{}',", "+{}", "\t{}", "{} ", "{}\\n", "{}\n"])
def test_a_key_is_masked_to_its_last_line_whatever_stands_before_each(dress, header):
    begin, *lines, end = PEM.splitlines()
    for shown in ([begin, *header, *lines, "Qz7Rt5vW2xYk", end], [begin, *header, *lines, "Qz7Rt5vW2xYk"]):
        text = "\n".join(dress.replace("{}", line) for line in shown) + "\nThe beds follow.\nSo do rows2."
        for text in (text, json.dumps({"x": text})):
            masked, _ = redact(text)
            assert LETTERS not in masked and "Qz7Rt5" not in masked and "beds follow." in masked and "rows2" in masked


def test_a_key_in_one_line_that_is_cut_off_in_a_page_is_masked():
    assert redact(f"<pre>-----BEGIN PRIVATE KEY-----<br>{LETTERS * 2}</pre>\nThe beds follow.")[0].endswith("\nThe beds follow.")
    assert LETTERS not in redact(f"<pre>-----BEGIN PRIVATE KEY-----<br>{LETTERS * 2}</pre>\nThe beds follow.")[0]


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
    "identified with " * 30_000, "token = a || " * 30_000, "\\n" * 200_000, "%26" * 100_000, "\x1b[3" * 100_000, "https%3A%2F%2F" * 30_000,
    "PASS: a\n" * 50_000, "password = a\n" * 30_000, "echo a | docker login --password-stdin " * 10_000, " -uuuuuuuu" * 40_000, 'set_password("a","b",' * 20_000,
    "-Dpassword=a " * 30_000, "password:\n  a: b\n" * 20_000, '{"value":"a","httpOnly":true}' * 10_000, '{"value":"' + "a" * 400 + '","name":"password"}' * 8_000,
    "docker login " + "-p " * 16_000, "docker login " + "-p abcde " * 8_000, "password: " + "a b " * 100_000, 'password = """' * 30_000,
    'password = ' + '"a" + ' * 50_000, "- value: a\n" * 30_000 + "name: password", 'cookies = dict(a="b",' * 20_000, "password\xa0" * 40_000,
    "password=a&" * 40_000, "[a]\npassword = b\n" * 20_000, "vault login " * 30_000, "<password " * 15_000, "password: A[B[" * 30_000,
    "-----BEGIN PRIVATE KEY----- " + "abcd " * 60_000,
    # Short, but there are more ways to read them than time to try each
    "insert into a (password) values (" + "f(a)," * 40 + "x", "insert into a (password) values (" + "a" * 60 + ";"])
def test_no_input_is_slow(text):
    assert_linear(redact, text)
