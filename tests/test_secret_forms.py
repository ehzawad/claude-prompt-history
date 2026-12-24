"""The table of forms: inputs as people and tools write them, with what is masked in them between « and ».

What stands outside the marks stays word for word, so a row without marks is ordinary text that survives. LONG, HEX and
LINES stand for a long token, a signature and the lines of a private key, JOINED and SLASHED for those with spaces or
backslashes between them. What depends on more than one text, as an agent
whose transcript is gone or an attached file, is in test_capture_sensitive.py and test_capture_record.py.
"""
import json
import re

import pytest

from chronicle import paths, record, sources
from chronicle.redact import Redactor
from tests.support import sessions
from tests.support.sessions import call

LINES = ["a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8s9T0a1B2c3D4e5F6g7H8i9J0k1L2"] * 4
STANDS_FOR = {"LONG": "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8s9T0", "HEX": "0123456789abcdef" * 4, "LINES": "\n".join(LINES), "JOINED": " ".join(LINES),
              "SLASHED": "\\\n".join(LINES), "LINE": LINES[0]}

TEXTS = [
    # --- A name and its value ---
    'password = "«Zebra-Quartz-77»"', "DB_PASSWORD='«Zebra-Quartz-77»'", 'password="«Trail.Mix»"', 'password="«mist/wood/sun»"', 'password="«my-primrose8»"',
    "password\t=\t'«Zebra-Quartz-77»'", '{"password": "«Zebra-Quartz-77»"}', '{"password":"«Zebra-Quartz-77»"}', r'"{\"password\": \"«Zebra-Quartz-77»\"}"',
    r'"{\\\"password\\\": \\\"«Zebra-Quartz-77»\\\"}"', '{\n  "db_password": "«Zebra-Quartz-77»"\n}', "{'password': '«Zebra-Quartz-77»'}",
    '{"passwords": {"dana": "«Zebra-Quartz-77»"}}', '{"aws_secret_access_key": "«LONG»"}', '"env": {"GITHUB_TOKEN": "«q8Zt4Lw9Xv2K»"}',
    # Without quotes
    "spring.datasource.password = «Summer2031!»", "spring.datasource.password = «hunter2»", "password = «hunter2»", "DB_PASSWORD = «hunter2»",
    "java -Ddb.password=«Summer2031!» -jar shop.jar", "password = «2031!Summer»", "DB_PASSWORD=«9!xKq2LmZ4»", "password: «7&roses-Bloom»", "BOT_TOKEN=«123456789:LONG»",
    "password=«Tr0ub4dor&3», user=dana", "db:\n  user: dana\n  password: «marigold»", "[client]\nuser = root\npassword = «marigold»\nhost = db",
    "password = form_data", "password = hash", "password: /^.{8,}$/", "password = 12345678", "PASSWORD=$PW", "password = other_password_2",
    # Other names
    "DB_PASS=«q8Zt4Lw9Xv2K»", "STRIPE_KEY=«q8Zt4Lw9Xv2K»", "TOKEN_2=«q8Zt4Lw9Xv2K»", "SECRET_V2=«q8Zt4Lw9Xv2K»", "MYSQL_PWD=«q8Zt4Lw9Xv2K»", "ENCRYPTION_KEY=«q8Zt4Lw9Xv2K»",
    "SSH_PASSPHRASE=«q8Zt4Lw9Xv2K»", '{"auths": {"registry.example": {"auth": "«q8Zt4Lw9Xv2K»"}}}', "client-key-data: «q8Zt4Lw9Xv2K»", "\x1b[33mTOKEN=«q8Zt4Lw9Xv2K»\x1b[0m",
    "fs.azure.account.key.garden.blob.core.windows.net=«LONGLONGaB3+/xZ==»", 'spark.conf.set("fs.azure.account.key.garden.blob.core.windows.net", "«LONGLONGaB3+/xZ==»")',
    "<name>fs.azure.account.key.garden.blob.core.windows.net</name><value>«LONGLONGaB3+/xZ==»</value>",
    'token="Identifier"', 'password="Sign in"', "the production beds", "input tokens: 1523, output tokens: 88, token_count=15230", "## Secrets:\n\nRotate them each spring.",
    # PASS is a password in settings and a result in tests
    'environment:\n  USER: shop\n  PASS: "«Zebra-Quartz-77»"', "environment:\n  USER: shop\n  PASS: «q8Zt4Lw9Xv2K»",
    "--- PASS: TestBeds/case_1 (0.00s)", "=== RUN   TestBeds/case_1\n    --- PASS: TestBeds/case_1 (0.00s)\nPASS\nok  \texample/beds\t0.2s", "PASS: test_beds2",
    "PASS: t0012-help.sh", "BUILD: ok2\nPASS: x86_64-linux\nFAIL: arm64-darwin", "PASS: check1\nPASS: check2\nTOTAL: 2",
    # Several words
    'PASSWORD="«walk to the Lanternfish barn»"', 'JWT_SECRET="«walk to the Lanternfish barn»"', 'export DB_PASSWORD="«my Lanternfish is at home»"',
    'PASSWORD="«correct horse Lanternfish.»"', 'The password is "«walk to the Lanternfish barn»"', "password: «walk to the Lanternfish barn»",
    "DB_PASSWORD=«walk to the Lanternfish barn»", '"password": "Enter the password for this user"', "The password is required and must have 12 characters.",
    # --- Languages ---
    'API_KEY: str = "«Zebra-Quartz-77»"', 'const password: string = "«Zebra-Quartz-77»"', "password: |\n  «Zebra-Quartz-77»\nuser: dana", 'token := "«Zebra-Quartz-77»"',
    ':password => "«Zebra-Quartz-77»"', 'password := []byte("«Zebra-Quartz-77»")', 'password += "«marigold»"', "DB_PASSWORD ?= «hunter2»",
    'public string Password { get; set; } = "«Zebra-Quartz-77»";', 'API_KEYS: list[str] = ["«q8Zt4Lw9Xv2K»", "«Xv2Kq8Zt4Lw9»"]', 'API_KEYS = {"«q8Zt4Lw9Xv2K»", "«Xv2Kq8Zt4Lw9»"}',
    'String[] API_KEYS = {"«q8Zt4Lw9Xv2K»", "«Xv2Kq8Zt4Lw9»"};', 'API_KEYS = ["first", "«q8Zt4Lw9Xv2K»"]', 'api_key: Annotated[str, Field(min_length=8)] = "«Zebra-Quartz-77»"',
    "password = '''\n«Zebra-Quartz-77»\n'''", "password = %q(«Zebra-Quartz-77»)", 'Password: pointer.To("«Zebra-Quartz-77»"),',
    "password += character", "password: bool", "accessToken: !!options.accessToken,", "def login(user: str, password: str, remember: bool = False) -> Session:",
    "password:\n  minLength: 12\n  type: string",
    # Defaults, pairs and calls
    'SECRET_KEY = os.environ.get("SECRET_KEY", "«q8Zt4Lw9Xv2K»")', 'const token = process.env.API_TOKEN || "«q8Zt4Lw9Xv2K»"', 'SECRET_KEY = env("SECRET_KEY", default="«q8Zt4Lw9Xv2K»")',
    'os.getenv("API_KEY", default="«q8Zt4Lw9Xv2K»")', 'config.get("db", "password", fallback="«Zebra-Quartz-77»")', 'TOKEN=${API_KEY:-"«Zebra-Quartz-77»"}',
    'requests.get(url, auth=("dana", "«Zebra-Quartz-77»"))', 'client.auth = ("dana", "«Zebra-Quartz-77»")', 'client.auth("dana", "«Zebra-Quartz-77»")',
    'api.credentials = ("dana", "«Zebra-Quartz-77»")', 'client.login("dana", "«Zebra-Quartz-77»")', 'api.login("dana", "«hunter2»")',
    'os.environ["DB_PASSWORD"] = "«q8Zt4Lw9Xv2K»"', 'monkeypatch.setenv("API_KEY", "«q8Zt4Lw9Xv2K»")', 'config.set("db", "password", "«Zebra-Quartz-77»")',
    # --- Name and value in fields of their own ---
    "env:\n- name: DB_PASSWORD\n  value: «q8Zt4Lw9Xv2K»\n", "- value: «Zebra-Quartz-77»\n  name: DB_PASSWORD", '{"name": "API_KEY", "value": "«q8Zt4Lw9Xv2K»"}',
    '{"key": "API_KEY", "val": "«Zebra-Quartz-77»"}', '{"key":"API_KEY","val":"«Zebra-Quartz-77»"}', '{"OutputKey":"DbPassword","OutputValue":"«q8Zt4Lw9Xv2K»"}',
    '{"key":"API_KEY","scopes":["builds"],"values":[{"id":"1","value":"«q8Zt4Lw9Xv2K»"}]}', '{"name":"API_KEY","description":"Stripe key for payments","value":"«q8Zt4Lw9Xv2K»"}',
    '{"secret":{"value":"«q8Zt4Lw9Xv2K»"}}', '{"fields":[{"name":"Your password","type":"textbox","ref":"e3","value":"«Zebra-Quartz-77»"}]}',
    '{"fields":[{"name":"API key","type":"textbox","ref":"e3","value":"«q8Zt4Lw9Xv2K»"}]}', "Parameters:\n  DbPassword:\n    Type: String\n    Default: «Zebra-Quartz-77»",
    '{"token":{"type":"Identifier","value":"«gardenBeds2»"}}',  # as {"secret":{"value":...}}, though it may be a tree of code
    '{"label":"Password rules","text":"Use 8 or more"}', '{"name":"password","type":"string","description":"The password of db2"}',
    # Tables, SQL and prose
    "CREATE ROLE app PASSWORD '«q8Zt4Lw9Xv2K»'", "CREATE USER app IDENTIFIED BY '«q8Zt4Lw9Xv2K»'", "create user dana identified by '«walk to the Lanternfish barn»';",
    "SET PASSWORD FOR 'app'@'%' = '«q8Zt4Lw9Xv2K»';", "CREATE LOGIN app WITH PASSWORD = N'«q8Zt4Lw9Xv2K»';", " password \n--------------\n «q8Zt4Lw9Xv2K»\n(1 row)\n",
    "password\n----------\n«q8Zt4Lw9Xv2K»", " name | password \n------+--------------\n dana | «aB3$kL9xZ!q»\n(1 row)\n", "Key         Value\npassword    «q8Zt4Lw9Xv2K»\nusername    dana",
    "password | «q8Zt4Lw9Xv2K»", "The password is «aB3$kL9xZ!q».", "**Password:** `«aB3$kL9xZ!q»`", "ENV API_KEY «q8Zt4Lw9Xv2K»", "aws configure set aws_secret_access_key «q8Zt4Lw9Xv2K»",
    # Elements and .netrc
    "<server><password>«Zebra-Quartz-77»</password></server>", "<apiKey>«q8Zt4Lw9Xv2K»</apiKey>", '<add key="ApiKey" value="«q8Zt4Lw9Xv2K»"/>', '<add key="smtp:Password" value="«Zebra-Quartz-77»"/>',
    '<setting name="ApiKey" serializeAs="String"><value>«q8Zt4Lw9Xv2K»</value></setting>', '<property name="password"><value>«Zebra-Quartz-77»</value></property>',
    '<property name="password">\n  <value><![CDATA[«Zebra-Quartz-77»]]></value>\n</property>', "<property><name>fs.s3a.secret.key</name><value>«q8Zt4Lw9Xv2K»</value></property>",
    "machine git.example login dana password «Zebra-Quartz-77»",
    'cred.get("bucket", "garden-results")', 'credentials.get("region", "north-beds-2")', 'credentials.get("password", "«Zebra-Quartz-77»")',
    "credentials: dana / «Zebra-Quartz-77»", "creds: dana / «aB3$kL9xZ!q»", "requirepass «marigold»\nport 6379", "masterauth «marigold»",
    # --- Commands ---
    "docker login -u ci --password «Zebra-Quartz-77» registry.example", "deploy --token «Zebra-Quartz-77»", "deploy --token\t«Zebra-Quartz-77»", "curl -u admin:«Zebra-Quartz-77» https://api.example",
    "curl -su admin:«Zebra-Quartz-77» https://h.example", "mysql -u root -p«Zebra-Quartz-77» garden", "docker run -e API_KEYS=first,«q8Zt4Lw9Xv2K» img",
    "docker --context shed login -u ci -p «Zebra-Quartz-77»", "oc login https://h.example -u dana -p «Zebra-Quartz-77»", "poetry publish -u dana -p «Zebra-Quartz-77»",
    'sshpass -p "«correct horse Lanternfish staple»" ssh h', 'mysql -p"«walk to the Lanternfish barn»"', 'curl -u "dana:«walk to the Lanternfish barn»" https://h.example',
    'keytool -genkey -alias x -storepass "«walk to the Lanternfish barn»"', 'security unlock-keychain -p "«walk to the Lanternfish barn»" login.keychain',
    'openssl enc -aes-256-cbc -k "«walk to the Lanternfish barn»" -in beds.csv', "docker run -p 8080:80 -u 1000:1000 garden", "mkdir -p beds/north && cp -a a b",
    # Over several lines, behind tabs and in colour
    "\tdocker login -u ci -p «Zebra-Quartz-77»", "\x1b[32mdocker login -u ci -p «Zebra-Quartz-77»\x1b[0m", "deploy:\n\tcurl -u admin:«Zebra-Quartz-77» https://h.example",
    "curl -s \\\n  -u admin:«Zebra-Quartz-77» \\\n  https://api.example", "mysql -h db.example \\\n  -p«Zebra-Quartz-77» \\\n  garden", "docker login \\\n  -p «Zebra-Quartz-77»",
    "curl \\\n\t-u admin:«Zebra-Quartz-77» \\\n\thttps://h.example", "docker login \\\n\t-p «Zebra-Quartz-77»", "curl -s \\\r\n  -u admin:«Zebra-Quartz-77» \\\r\n  https://h.example",
    'sh """\n  curl \\\\\n    -u admin:«Zebra-Quartz-77» \\\\\n    https://h.example\n"""',
    # --- Headers and cookies ---
    "Authorization:\tBearer «Zebra-Quartz-77»", "curl -H Authorization:«LONG» https://api.example/x", "authorization=«q8Zt4Lw9Xv2K» status=200", '{"x-api-key": "«Zebra-Quartz-77»"}',
    '{"Authorization": "Basic «ZGFuYTp0dWxpcHM=»"}', "Authorization: Basic «ZGFuYTpaZWJyYQ==»", '"Authorization": "Bearer " + "«Zebra-Quartz-77»"', '{"Cookie": "session=«LONG»"}',
    "curl -H 'Cookie: session=«LONG»' https://h.example", 'session.cookies.update({"sid": "«LONG»"})', "cookies = dict(sessionid='«LONG»')",
    '{"cookies":[{"name":"sessionid","value":"«LONG»","domain":"h.example","path":"/"}],"origins":[]}', "authorization = base64.b64encode(f\"{user}:{word}\".encode())",
    "authorization = base64.decodebytes(value)", 'const cookies = cookieString.split(";").map(trim);', "cookies: Optional[CookieTypes]", "cookie = http.cookiejar.Cookie(\n    version=0)",
    "Cookie: sidebar=collapsed2", "Cookie: the crumbs stay in the jar", "Authorization: we chose RBAC because roles are stable",
    # --- Addresses ---
    "mongodb://app:«Zebra-Quartz-77»@db.example/garden", "https://app:«Zebra%2DQuartz%2177»@h.example/x", "https://b.s3.example/beds.csv?X-Amz-Expires=600&X-Amz-Signature=«HEX»",
    "https://s.example/beds.csv?X-Goog-Signature=«HEX»", "https://b.blob.example/beds.csv?sv=2031-01-01&sig=«HEX»",
    r'{"url":"https://b.s3.example/x?X-Amz-Expires=600\u0026X-Amz-Signature=«HEX»"}', "https://b.blob.example/x?a=1%26sig=«HEX»", "https://b.s3.example/x?a=1%26X-Amz-Signature%3D«HEX»",
    "GET /x?X-Amz-Expires=600&X-Amz-Signature=«HEX» HTTP/1.1", '{"X-Amz-Signature":"«HEX»"}', r"x\?X-Amz-Expires=600\&X-Amz-Signature=«HEX»", "X-Amz-Signature\n«HEX»",
    "https://h.example/x?idempotency_key=3f786850-e387-550f-dab8-36ed7e6dc881", "https://h.example/x?cache_key=3f786850e387550fdab836ed7e6dc881", "sig=computeSignature2(x)",
    "https://hooks.slack.com/services/T0AAAAAAA/B0AAAAAAA/«a1B2c3D4e5F6g7H8i9J0k1L2»", r'{"url":"https:\/\/hooks.slack.com\/services\/T0AAAAAAA\/B0AAAAAAA\/«a1B2c3D4e5F6g7H8i9J0k1L2»"}',
    "**https://hooks.slack.com/services/T0AAAAAAA/B0AAAAAAA/«a1B2c3D4e5F6g7H8i9J0k1L2»**", "<https://hooks.slack.com/services/T0AAAAAAA/B0AAAAAAA/«a1B2c3D4e5F6g7H8i9J0k1L2»|the hook>",
    "https://hooks.slack.com/services/T0AAAAAAA/B0AAAAAAA/«a1B2c3D4e5F6g7H8i9J0k1L2»\x1b[0m", "https://hooks.slack.com/services/T0AAAAAAA/B0AAAAAAA/«a1B2c3D4e5F6g7H8i9J0k1L2»\u00e9",
    "https://discord.com/api/webhooks/123456789012345678/«LONGa1B2c3D4e5F6g7H8i9J0k1L2»", "https://api.telegram.org/bot123456789:«a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R»/sendMessage",
    "https://maker.ifttt.com/trigger/door/with/key/«a1B2c3D4e5F6g7H8i9J0k1L2»", "https://github.com/acme/react-hooks/blob/3f786850e387550fdab836ed7e6dc881de23001b/src/use.ts",
    "https://github.com/acme/webhook-relay/commit/3f786850e387550fdab836ed7e6dc881de23001b", "https://github.com/acme/git-hooks/commit/3f786850e387550fdab836ed7e6dc881de23001b",
    # --- Private keys ---
    "«-----BEGIN RSA PRIVATE KEY-----\nLINES\n-----END RSA PRIVATE KEY-----»\nplain words follow", "«-----BEGIN PGP PRIVATE KEY BLOCK-----\nVersion: GnuPG v2\n\nLINES»",
    "«-----BEGIN RSA PRIVATE KEY-----\nProc-Type: 4,ENCRYPTED\nDEK-Info: AES-128-CBC,0123456789ABCDEF\n\nLINES»", "«-----BEGIN OPENSSH PRIVATE KEY-----\nLINES\na1B2c3D4e5==»\n\nplain words follow",
    "«-----BEGIN RSA PRIVATE KEY----- JOINED -----END RSA PRIVATE KEY-----»", 'PRIVATE_KEY="«-----BEGIN RSA PRIVATE KEY----- JOINED -----END RSA PRIVATE KEY-----»"',
    "«-----BEGIN RSA PRIVATE KEY-----\\\nSLASHED\\\n-----END RSA PRIVATE KEY-----»", "PuTTY-User-Key-File-3: ssh-ed25519\n«Private-Lines: 4\nLINES»\nPrivate-MAC: HEX",
    "«---- BEGIN SSH2 ENCRYPTED PRIVATE KEY ----\nLINES\n---- END SSH2 ENCRYPTED PRIVATE KEY ----»", "The last lines:\n«LINES\na1B2c3D4e5==\n-----END RSA PRIVATE KEY-----»\nplain words follow",
    "beds/deploy.txt:1:«-----BEGIN RSA PRIVATE KEY-----\nbeds/deploy.txt-2-LINE\nbeds/deploy.txt-3-LINE»", "# «-----BEGIN RSA PRIVATE KEY-----\n# LINE\n# LINE»\nplain words follow",
    'HEAD = "-----BEGIN PRIVATE KEY-----"\nclass PrivateKeyInformationSyntaxDecoderFactory: pass\nTAIL = "-----END PRIVATE KEY-----"\n',
    'BEGIN = "-----BEGIN PRIVATE KEY-----"\nSHA = "HEX"\nEND = "-----END PRIVATE KEY-----"\n', 'grep -rn "-----BEGIN PRIVATE KEY-----" tests/fixtures/certificates/invented/broken']

# A command and what it prints. A row with marks loses what is marked, and may lose what stands around it.
CALLS = [
    # What shows a file of secrets
    ("cat .env", "x=«123»"), ("cat .env; ls", "PIN=«marigold»\nbeds.md"), ("cat .env", "PIN=«marigold»\n# the file does not exist yet"), ("ssh h 'cat /srv/app/.env'", "«marigold»"),
    ("bash -c 'cat .env'", "«marigold»"), ("(cd app; cat .env)", "«marigold»"), ("source .env; printenv PIN", "«marigold»"), ("cat app/{.env,.env.local}", "«marigold»"),
    ("perl -ne 'print if /PIN/' .env", "«marigold»"), ("python3 -c \"print(open(os.path.join('app', '.env')).read())\"", "PIN=«marigold»"), ("sops -d secrets.yaml", "«marigold»"),
    ("cat .env > /dev/stderr", "«marigold»"), ("python3 -m json.tool credentials.json", '{\n    "pin": "«marigold»"\n}'), ('cat ".env.$STAGE"', "PIN=«marigold»"),
    ("eval $(cat .env); echo $PIN", "«marigold»"), ("docker compose --env-file .env config", "services:\n  shop:\n    environment:\n      PIN: «marigold»"),
    # What shows none
    ("cat .env", "Exit code 1\ncat: .env: No such file or directory"), ("dd if=/dev/zero of=.env count=1", "1+0 records in\n512 bytes copied"),
    ("for name in Credential Token; do grep -n $name count.py; done", "12:    seen: Counter[str] = Counter()\n13:    seen.update(words)"),
    # What writes to one
    ("echo STRIPE_KEY=«marigold» >> .env", ""), ("echo '«PIN=marigold»' >> .env", ""), ("echo PIN=«marigold» | tee -a .env", ""), ("sed -i 's/^PIN=.*/PIN=«marigold»/' .env", ""),
    ("sed -i 's/crocus/«marigold»/' .env", ""), ('ssh h "cat > /srv/.env" <<EOF\nPIN=«marigold»\nEOF', ""), ("F=.env; echo PIN=«marigold» >> $F", ""), ("echo PIN=«marigold» >| .env", ""),
    ("python3 - <<'EOF'\nenv = {'PIN': '«marigold»'}\nwith open('.env', 'w') as f:\n    for name, value in env.items():\n        f.write(f'{name}={value}\\n')\nEOF", ""),
    ("python3 - <<'EOF'\npath = os.path.join(os.getcwd(), \".env\")\nwith open(path, \"a\") as f: f.write(\"\\nPIN=«marigold»\\n\")\nEOF", ""), ('X=«marigold»; echo "PIN=$X" > .env', ""),
    ('ENV_FILE="${ENV_FILE:-.env}"; echo PIN=«marigold» >> "$ENV_FILE"', ""), ("yq -i '.pin = \"«marigold»\"' secrets.yaml", ""), ("echo PIN=marigold >> notes.md", "")]


def parts(row: str) -> tuple[str, list[str], str]:
    """A text without its marks, what stood between them, and a pattern of the text with that masked."""
    for name, text in STANDS_FOR.items():
        row = row.replace(name, text)
    pieces = re.split("«([^»]*)»", row)
    return "".join(pieces), pieces[1::2], r"\[redacted:[\w-]+\]".join(map(re.escape, pieces[::2]))


@pytest.mark.parametrize("row", TEXTS)
def test_what_is_marked_is_masked_and_nothing_else(row):
    text, secrets, expected = parts(row)
    assert re.fullmatch(expected, Redactor().text(text))
    for written in (json.dumps({"text": text}), json.dumps({"text": json.dumps({"text": text})})):
        assert Redactor().suspicious(written) or not secrets
        masked = Redactor().text(written)
        assert masked == written if not secrets else not any(json.dumps(secret)[1:-1] in masked for secret in secrets)


MORE = " The beds were dug." * 20


@pytest.fixture(scope="module")
def told(tmp_path_factory) -> tuple[list[str], list[str], list[str]]:
    """What the record of a session with the whole table holds: what was typed, what the calls were given, and their results.

    Each text is typed, written into a file and printed, short and long, and each command is run.
    """
    folder = tmp_path_factory.mktemp("forms")
    main = sessions.Home(folder / "computer").session().main
    texts = [text for row in TEXTS for text in (parts(row)[0], parts(row)[0] + "\n" + MORE)]
    for text in texts:
        main.prompt(text)
    written = [call("Write", file_path="/work/garden/notes.md", content=text) for text in texts]
    run = [call("Bash", command=parts(command)[0]) for command, _ in CALLS]
    main.reply(*written, *run)
    for made, output in zip([*written, *run], [*texts, *(parts(output)[0] for _, output in CALLS)], strict=True):
        main.result(made, output)
    main.reply("Done.")
    session, = sources.discover(main.session.home.root, main.session.home.tasks)
    record.capture(session, folder)
    rows = [event.row for event in record.load(folder / paths.RECORD_NAME).events]
    said = [row["message"]["content"] for row in rows if row["type"] in ("user", "assistant")]
    blocks = [block for content in said if isinstance(content, list) for block in content]
    return ([content for content in said if isinstance(content, str)],
            [block["input"].get("content", block["input"].get("command")) for block in blocks if block["type"] == "tool_use"],
            [block["content"] for block in blocks if block["type"] == "tool_result"])


@pytest.mark.parametrize("at", range(len(TEXTS)), ids=TEXTS)
def test_a_whole_session_masks_the_same(told, at):
    _, _, expected = parts(TEXTS[at])
    for held in told:
        assert re.fullmatch(expected, held[2 * at]) and re.fullmatch(expected + re.escape("\n" + MORE), held[2 * at + 1])


@pytest.mark.parametrize("at", range(len(CALLS)), ids=[command for command, _ in CALLS])
def test_what_a_command_shows_of_a_file_or_writes_to_it_is_masked_and_nothing_else(told, at):
    for row, held in zip(CALLS[at], told[1:], strict=True):
        whole, secrets, _ = parts(row)
        text = held[2 * len(TEXTS) + at]
        assert not any(secret in text for secret in secrets) if secrets else text == whole
