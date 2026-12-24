"""Ways of writing a secret under its name, in an address, a header or a command.

In a form, {} is a password or a token, {R} random characters only, {L} a long token and {H} a signature in hex;
\\n, \\t and \\x1b are the characters that they stand for in Python.
"""
import json

import pytest

from chronicle.redact import Redactor

VALUES = {"{}": ("Zebra-Quartz-77", "q8Zt4Lw9Xv2K"), "{R}": ("q8Zt4Lw9Xv2K",),
          "{L}": ("a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8s9T0",), "{H}": ("0123456789abcdef" * 4,)}
FORMS = r'''
password = "{}"
password: "{}"
password: {}
password={}
PASSWORD={}
export PASSWORD={}
export DB_PASSWORD='{}'
set DB_PASSWORD={}
$env:DB_PASSWORD = "{}"
$password = ConvertTo-SecureString "{}" -AsPlainText -Force
DB_PASS: {}
PGPASSWORD={} psql -h db
MYSQL_PWD={} mysql
REDISCLI_AUTH={} redis-cli
SSHPASS={} sshpass -e ssh h
sshpass -p {} ssh dana@h
sshpass -p '{}' ssh dana@h
mysql -u root -p'{}' garden
mysqldump --password={} garden
redis-cli -a {} ping
curl -u "admin:{}" https://h/x
curl --user admin:{} https://h/x
curl -sSL -u admin:{} https://h/x
["curl", "-u", "admin:{}", "https://h/x"]
wget --user=dana --password={} https://h/x
wget --http-password {} https://h/x
docker login -u ci -p {} registry.example
echo {} | docker login -u ci --password-stdin
helm registry login -u ci -p {} registry.example
["--password", "{}"]
["deploy", "--token", "{}", "--now"]
args: ["--api-key", "{}"]
deploy --token={}
deploy --api-key "{}"
deploy --api-key={}
gh secret set API_KEY --body "{}"
fly secrets set API_KEY={}
kubectl create secret generic db --from-literal=password={}
kubectl create secret generic db --from-literal=api-key={}
vault kv put secret/db password={}
ansible-vault view --vault-password={} x
npm config set //registry.npmjs.org/:_authToken {}
//registry.npmjs.org/:_authToken={}
_auth={R}
machine h login dana password {}
machine h\n  login dana\n  password {}
default login dana password {}
CREATE USER app WITH PASSWORD '{}';
ALTER ROLE app WITH ENCRYPTED PASSWORD '{}' LOGIN;
alter user app password '{}'
CREATE USER app IDENTIFIED BY '{}';
CREATE USER app IDENTIFIED WITH mysql_native_password BY '{}';
SET PASSWORD FOR app = PASSWORD('{}');
CREATE SECRET s (TYPE s3, KEY_ID 'x', SECRET '{}');
INSERT INTO settings (name, value) VALUES ('api_key', '{}');
UPDATE users SET password = '{}' WHERE id = 1
SELECT * FROM u WHERE password='{}'
os.environ["API_KEY"] = "{}"
os.environ['API_KEY'] = '{}'
os.environ.setdefault("API_KEY", "{}")
os.getenv("API_KEY", "{}")
os.getenv("API_KEY") or "{}"
config['password'] = '{}'
config["db"]["password"] = "{}"
config.set("password", "{}")
settings.password = "{}"
self.api_key = "{}"
process.env.API_KEY = "{}"
process.env.API_KEY ?? "{}"
process.env["API_KEY"] || '{}'
vi.stubEnv("API_KEY", "{}")
monkeypatch.setenv('API_KEY', '{}')
System.setProperty("db.password", "{}")
env::set_var("API_KEY", "{}");
Setenv("API_KEY", "{}")
putenv("API_KEY={}")
headers.set("X-Api-Key", "{}")
headers.append('Authorization', 'Bearer {}')
.header("Authorization", "Bearer {}")
.setHeader("X-Auth-Token", "{}")
req.Header.Set("Authorization", "Bearer {}")
headers = {"Authorization": f"Bearer {}"}
Authorization: Bearer {}
Authorization: Token {}
Authorization: token {}
Authorization: ApiKey {}
Authorization: {R}
Proxy-Authorization: Bearer {}
X-Api-Key: {}
x-goog-api-key: {}
X-Auth-Token: {}
Private-Token: {}
PRIVATE-TOKEN: {}
X-Vault-Token: {}
api-key: {}
Cookie: session={L}; theme=dark
Cookie: theme=dark; sid={L}
Set-Cookie: session={L}; Path=/; HttpOnly
curl --cookie "session={L}" https://h
curl -b "session={L}" https://h
cookies={"session": "{L}"}
document.cookie = "session={L}"
<password>{}</password>
<Password>{}</Password>
<db:password>{}</db:password>
<password type="plain">{}</password>
<password><![CDATA[{}]]></password>
<property name="password" value="{}"/>
<property name="password">{}</property>
<add key="DbPassword" value="{}" />
<add name="x" connectionString="Server=h;User Id=sa;Password={};Database=g"/>
<string name="api_key">{}</string>
<key>API_KEY</key>\n\t<string>{}</string>
<name>password</name>\n<value>{}</value>
<input type="password" name="password" value="{}">
<tr><td>Password</td><td>{}</td></tr>
{"name": "API_KEY", "value": "{}"}
{"name":"API_KEY","type":"secret","value":"{}"}
{"value": "{}", "name": "API_KEY"}
{"value":"{}","type":"encrypted","key":"API_KEY"}
{"key":"password","value":"{}"}
{"Name":"DB_PASSWORD","Value":"{}"}
{"ParameterKey": "DbPassword", "ParameterValue": "{}"}
ParameterKey=DbPassword,ParameterValue={}
Name=DB_PASSWORD,Value={}
- name: API_KEY\n  value: "{}"
- name: API_KEY\n  value: {}\n- name: PORT\n  value: "80"
  - name: DB_PASSWORD\n    value: '{}'
- key: API_KEY\n  scope: all\n  value: {}
name = "API_KEY"\nvalue = "{}"
{"password": {"value": "{}"}}
API_KEY: str = "{}"
api_key: Optional[str] = "{}"
password: str | None = "{}"
const password: string = "{}"
let token: String = "{}"
const TOKEN: &'static str = "{}";
const TOKEN: &str = "{}";
private readonly apiKey: string = '{}';
private static final String PASSWORD = "{}";
String password = "{}";
char password[] = "{}";
char *password = "{}";
const char* kApiKey = "{}";
var password string = "{}"
password := "{}"
password string = "{}"
val apiKey: String = "{}"
def connect(password="{}"):
def connect(password: str = "{}"):
connect(host="h", password="{}")
connect(host='h', password='{}', port=1)
api_key = SecretStr("{}")
password = Secret("{}")
password = os.environ.get("GARDEN") or "{}"
const token = args.token || "{}"
const token = args.token ?? '{}'
token = args.token if args.token else "{}"
password = (\n    "{}"\n)
password = \\n    "{}"
"password":\n    "{}"
password: >-\n  {}
password: |-\n    {}
"password" => "{}",
:password => '{}'
password: '{}',
'password' : '{}'
{'password': '{}'}
{password: "{}"}
{ pass: "{}" }
auth: { user: "dana", pass: "{}" }
auth=("dana", "{}")
auth=("dana","{}")
auth = ('dana', '{}')
HTTPBasicAuth("dana", "{}")
HTTPBasicAuth('dana', '{}')
aiohttp.BasicAuth("dana", "{}")
smtp.login("dana", "{}")
server.login("dana@garden.example", "{}")
.auth("dana", "{}")
.basicAuth("dana", "{}")
credentials=("dana", "{}")
API_KEYS = ["{}"]
API_KEYS = ["first", "{}", "third"]
API_KEYS=first,{}
api_keys:\n  - first\n  - {}
passwords = ["{}"]
tokens = ["{R}"]
ENV API_KEY {}
ENV API_KEY={}
ARG API_KEY={}
setenv API_KEY {}
aws configure set aws_secret_access_key {}
aws_secret_access_key = {}
aws_secret_access_key={}
password    {}
password\t{}
| password | {} |
| Password | `{}` |
│ password │ {} │
password | {}
Password: {}
Password: **{}**
**Password:** {}
**Password**: `{}`
password `{}`
The password is {}
The password is `{}`.
the password is "{}"
my password is: {}
Username: dana\nPassword: {}
login: dana / password: {}
DB_PASSWORD={}
DB_PASSWORD="{}"
DB_PASSWORD ={}
DB_PASSWORD = {}
TOKEN_2={}
TOKEN_PROD={}
STRIPE_KEY={R}
stripeKey: "{R}"
SECRET_KEY_BASE={}
RAILS_MASTER_KEY={}
APP_KEY=base64:{R}
AccountKey={L};EndpointSuffix=core.windows.net
DefaultEndpointsProtocol=https;AccountName=g;AccountKey={L}==;EndpointSuffix=core
Endpoint=sb://g.example/;SharedAccessKeyName=Root;SharedAccessKey={L}=
host=db dbname=g user=u password={}
jdbc:postgresql://h/g?user=u&password={}
https://h/x?token={}
https://h/x?a=1&access_token={}&b=2
https://h/x?api_key={}
https://h/x?key={R}
https://{R}@git.example/x.git
https://hooks.zapier.com/hooks/catch/1234567/{L}/
https://garden.webhook.office.com/webhookb2/abc@def/IncomingWebhook/{L}/x
https://discordapp.com/api/v10/webhooks/123456789012345678/{L}
https://api.telegram.org/file/bot123456789:{L}/x
https://chat.googleapis.com/v1/spaces/AAA/messages?key=abc&token={L}
https://h/x?X-Amz-Security-Token={L}
https://h/x?X-Amz-Signature={H}
https://h/x?Signature={L}&Expires=12
\x1b[33mTOKEN\x1b[0m={}
\x1b[1mpassword\x1b[0m: {}
\x1b[36mpassword\x1b[0m=\x1b[32m{}\x1b[0m
password\x1b[0m    {}
{\"password\": \"{}\"}
"{\\"password\\": \\"{}\\"}"
curl -d '{"password":"{}"}' https://h
curl -d "{\"password\":\"{}\"}" https://h
curl -d 'user=dana&password={}' https://h
curl -F password={} https://h
curl -H "X-Api-Key: {}" https://h
http POST h/login password={}
if password == "{}":
if (token === '{}')
assert password == '{}'
password="{}"; echo
.password("{}")
.withPassword("{}")
setPassword("{}")
{"access_token":"{}","token_type":"bearer"}
{"token": "{}"}
{"secret": "{}"}
"secret": "{}"
secret: {}
token: {}
"auth_token": "{}"
refresh_token={}
id_token: "{}"
client_secret={}&grant_type=x
grant_type=password&username=dana&password={}
--from-literal=token={}
password={} user=dana
spring.datasource.password={}
db.password = {}
requirepass {}
ldapsearch -x -D cn=a -w {} -b dc=x
openssl enc -aes-256-cbc -pass pass:{} -in x
gpg --batch --passphrase {} -c x
zip -P {} a.zip b
Authorization: AWS4-HMAC-SHA256 Credential=X/20310101/us-east-1/s3/aws4_request, SignedHeaders=host, Signature={H}
identified by "{}"
password="{}"
passwort: "{}"
DB_PASSWORD?={}
DB_PASSWORD:={}
TOKEN+="{}"
password->"{}"
('password', '{}')
[("password", "{}")]
Map.of("password", "{}")
["password", "{}"]
${DB_PASSWORD:-{}}
${DB_PASSWORD:={}}
variable "db_password" {\n  default = "{}"\n}
{"db_password": {"type": "string", "default": "{}"}}
Authorization: Digest username="dana", realm="g", nonce="x", response="{H}"
printf '%s' {} | docker login -u ci --password-stdin
'''.strip().splitlines()


@pytest.mark.parametrize("form", FORMS)
def test_a_secret_is_masked_however_it_is_written(form):
    form = form.replace("\\n", "\n").replace("\\t", "\t").replace("\\x1b", "\x1b")
    kind = next(kind for kind in VALUES if kind in form)
    for value in VALUES[kind]:
        text = form.replace(kind, value)
        around = "The beds were dug.\n" + text + "\nplain words follow"
        for written in (text, around, json.dumps({"a": around}), json.dumps(json.dumps({"a": around}))):
            masked = Redactor().text(written)
            assert value not in masked
            assert "plain words follow" in masked or written is text
        assert Redactor().suspicious(json.dumps({"a": text}))
