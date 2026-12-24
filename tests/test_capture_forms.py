"""Ways of writing a secret under its name, in an address, a header or a command.

In a form, {} is a password or a token, {R} random characters only, {L} a long token, {H} a signature in hex, {W} a
password that somebody chose, {C} one with special characters, {O} an ordinary word and {P} a passphrase;
\\n, \\t, \\x1b and \\xa0 are the characters that they stand for in Python.
"""
import json

import pytest

from chronicle.redact import Redactor

VALUES = {"{}": ("Zebra-Quartz-77", "q8Zt4Lw9Xv2K"), "{R}": ("q8Zt4Lw9Xv2K",),
          "{L}": ("a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8s9T0",), "{H}": ("0123456789abcdef" * 4,),
          "{W}": ("hunter2", "Summer2031!", "aB3$kL9xZ!q"), "{C}": ("aB3$kL9xZ!q", "x9!Kq(2)Lm"), "{O}": ("marigold",),
          "{P}": ("walk to the Lanternfish barn",)}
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
"Authorization": "AWS4-HMAC-SHA256 Credential=" + key + "/20310101/us-east-1/s3/aws4_request, SignedHeaders=host, Signature={H}",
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
os.Setenv("API_KEY", "{}")
props.put("password", "{}")
{"Password", "{}"}
define('DB_PASSWORD', '{}');
cmd.env("API_KEY", "{}")
password = "{}".toCharArray()
dict(password="{}")
password = """{}"""
- DB_PASSWORD={}
      - API_KEY={}
docker run -e DB_PASSWORD={} img
docker run --env API_KEY={} img
docker build --build-arg TOKEN={} .
db.password: {}
git -c http.extraheader="AUTHORIZATION: bearer {}" clone x
curl --oauth2-bearer {} https://h
"set-cookie": ["session={L}; Path=/"]
localStorage.setItem("token", "{}")
$env:TOKEN='{}'
set -x API_KEY {}
set -gx API_KEY {}
set -Ux API_KEY "{}"
heroku config:set API_KEY={}
wrangler secret put API_KEY <<< {}
echo {} | gh secret set API_KEY
echo "{}" | npx wrangler secret put API_KEY
aws ssm put-parameter --name /db/password --type SecureString --value {}
aws ssm put-parameter --name "/db/password" --value "{}" --type SecureString
aws secretsmanager create-secret --name db --secret-string {}
aws secretsmanager put-secret-value --secret-id db --secret-string '{}'
security add-generic-password -a x -s y -w {}
psql "host=h password={}"
mongosh -u a -p {}
mysqladmin -u root password {}
sqlcmd -S h -U sa -P {}
smbclient -U user%{} //h/s
htpasswd -b file user {}
htpasswd -bc .htpasswd dana '{}'
echo "dana:{}" | chpasswd
useradd -p {} dana
sudo -S <<< {}
SharedAccessSignature sr=x&sig={L}&se=1
/files/a?sv=1&sig={L}
"bearer": "{}"
data:\n  password: {}
session_secret: {}
COOKIE_SECRET={}
webhook_secret = "{}"
WEBHOOK_SIGNING_SECRET={}
encryptionKey: '{}'
JWT_SECRET="{}"
jwtSecret: "{}"
NEXTAUTH_SECRET={}
SECRET_KEY='{}'
"secretKey": "{}"
"accessKeyId": "x", "secretAccessKey": "{}"
aws_session_token = {}
AWS_SESSION_TOKEN={}
"client_id": "x", "client_secret": "{}"
clientSecret={}
auth_token = "{}"
authToken: {}
"bearerToken": "{}"
bearer_token={}
Bearer {}
bearer {L}
"Bearer {}"
password={}&user=dana
passwd: {}
root_password: "{}"
ROOT_PASSWORD={}
MYSQL_ROOT_PASSWORD: {}
MYSQL_ROOT_PASSWORD: "{}"
POSTGRES_PASSWORD={} docker compose up
the api key is {}
my api key: {}
API key: {}
API token: {}
Secret: {}
Token: {}
Your password: {}
New password: {}
temporary password is {}
Password for dana: {}
password for dana is {}
use password {} for dana
log in with dana / {}
login dana/{}
username=dana password={}
user: dana, password: {}
(user: dana, password: {})
[password: {}]
"password={}"
'password={}'
`password={}`
`PASSWORD={}`
**password**: {}
- password: {}
* Password: {}
1. Password: {}
> password: {}
//password: {}
# password: {}
password : {}
password:{}
password:"{}"
password='{}'
password=r"{}"
password=b"{}"
password=f"{}"
password=u'{}'
{password:'{}'}
{'password':'{}'}
<input name="password" type="password" value="{}"/>
<Secret>{}</Secret>
<secretKey>{}</secretKey>
<entry key="password">{}</entry>
<property name="hibernate.connection.password">{}</property>
<Parameter name="password" value="{}"/>
<param name="token">{}</param>
<variable name="DB_PASSWORD" value='{}' />
<add key="Password" value="{}"></add>
<password>\n  {}\n</password>
{"name":"password","in":"query","value":"{}"}
{ name: 'API_KEY', value: '{}' }
{name: "API_KEY", value: "{}"}
{"key": "API_KEY", "value": "{}", "type": "text", "enabled": true}
- name: API_KEY\n  value: {}
- name: API_KEY\n  valueFrom: x\n- name: DB_PASSWORD\n  value: {}
name: password\nvalue: {}
[[env]]\nname = "API_KEY"\nvalue = "{}"
env = { API_KEY = "{}" }
[env]\nAPI_KEY = "{}"
environment = { "API_KEY": "{}" }
env: {API_KEY: {}}
ALTER USER 'app'@'%' IDENTIFIED BY '{}';
GRANT ALL ON g.* TO 'a'@'%' IDENTIFIED BY '{}';
CREATE LOGIN app WITH PASSWORD = '{}';
create user app password "{}";
\password {}
SELECT set_config('app.jwt_secret', '{}', true);
INSERT INTO users (name, password) VALUES ('dana', '{}');
expect(login("dana", "{}")).toBe(true)
await page.fill("#password", "{}")
await page.fill('input[name="password"]', '{}')
page.getByLabel("Password").fill("{}")
cy.get('#password').type('{}')
driver.find_element(By.ID, "password").send_keys("{}")
client = Client(api_key="{}")
openai.api_key = '{}'
stripe.api_key = "{}"
boto3.client("s3", aws_access_key_id="x", aws_secret_access_key="{}")
axios.defaults.headers.common['Authorization'] = 'Bearer {}'
headers['X-Api-Key'] = '{}'
-H 'Authorization: token {}'
-H "Authorization: Bearer {}"
-H Authorization:"Bearer {}"
--header="PRIVATE-TOKEN: {}"
http h/x "Authorization: Bearer {}"
http h/x X-Api-Key:{}
Authorization=Bearer {}
"authorization": "Bearer {}"
"Authorization":["Bearer {}"]
authorization: `Bearer {}`
curl -u '{R}:' https://h
curl -u {R}: https://h
curl https://{R}:x@h/x
https://x-access-token:{}@github.com/a/b
https://oauth2:{}@gitlab.com/a/b
ftp://dana:{}@h/
smtp://dana%40garden.example:{}@smtp.example:587
mongodb://dana:{}@a:1,b:2/x?y=z
postgresql+asyncpg://dana:{}@h/x
amqps://dana:{}@h//
DATABASE_URL="postgres://dana:{}@h/x"
sqlserver://h:1433;user=sa;password={}
Data Source=h;User ID=sa;Pwd={};
Server=h;Uid=sa;Pwd={}
INSERT INTO users (name, password, age) VALUES ('dana', '{}', 3), ('lee', '{}', 4);
INSERT INTO `users` (`name`, `password`)\n  VALUES (lower('Dana, L.'), '{}');
 name | password \n------+----------\n dana | {}\n lee  | {}\n(2 rows)
+------+----------+\n| name | password |\n+------+----------+\n| dana | {} |\n+------+----------+
| User | Password |\n|---|---|\n| dana | `{}` |
name,password,age\ndana,{},3\nlee,"{}",4
name\tpassword\ndana\t{}
https://{R}:x-oauth-basic@h/x
"name","password"\n"dana","{}"
sign in as dana@garden.example / {}
credentials: dana / {}
htpasswd -nbB dana {}
password => '{}'
:password => "{}"
password := `{}`
password: Optional[str] = Field(default="{}")
password = os.getenv("DB_PASSWORD", "{}")
password = os.environ.get('DB_PASSWORD') or '{}'
const { password = "{}" } = opts
let password: String = "{}".to_string();
let password = String::from("{}");
public const string Password = "{}";
static let apiKey = "{}"
val password = "{}"
var password = "{}"
#define DB_PASSWORD "{}"
DB_PASSWORD ?= {}
password=${1:-{}}
echo "password: {}"
echo "Password is {}"
print("password:", "{}")
console.log("token", "{}")
logger.info("token=%s", "{}")
curl "https://h/x?api_key={}"
curl "https://h/x?token={}&y=1"
curl https://h/x -d '{"password":"{}"}'
curl https://h/x -d "password={}"
curl https://h/x -F password={}
curl https://h/x --data-urlencode 'password={}'
curl -H "X-Auth-Token: {}" https://h
curl -H "Api-Key: {}" https://h
curl -H "X-API-Key:{}" https://h
curl --cookie "sessionid={L}" https://h
Set-Cookie: session={L}; HttpOnly
Cookie: a=1; auth_token={}; b=2
gcloud sql users set-password dana --password={}
az sql server create --admin-password {}
kubectl create secret generic x --from-literal=password={}
kubectl create secret generic x --from-literal password='{}'
helm install x --set db.password={}
helm install x --set-string auth.password={}
terraform apply -var="db_password={}"
terraform apply -var 'db_password={}'
ansible-playbook x.yml -e "ansible_password={}"
npm login --auth-token {}
git remote add o https://dana:{}@github.com/a/b.git
export GH_TOKEN={}
$env:GH_TOKEN="{}"
set GH_TOKEN={}
setx GH_TOKEN {}
flyctl secrets set API_KEY={}
vercel env add API_KEY production <<< "{}"
printf '{}' | vercel env add API_KEY production
consul kv put db/password {}
redis-cli -h h -a '{}' ping
redis-cli --pass {} ping
redis-cli AUTH {}
psql postgresql://dana:{}@h/db
PGPASSWORD='{}' pg_dump
pg_restore --dbname=postgres://dana:{}@h/x
sqlplus dana/{}@h
mysql --user=dana --password='{}'
mysql -udana -p{} x
mariadb -p{} x
ftp: user dana password {}
"auth": {"user": "dana", "pass": "{}"}
"username": "dana", "password": "{}"
username: dana\npassword: {}
smtp_pass = "{}"
SMTP_PASS={}
email_password: {}
admin_password = "{}"
"adminPassword": "{}"
default_password="{}"
"x-amz-security-token": "{L}"
DefaultEndpointsProtocol=https;AccountName=g;AccountKey={L}==;EndpointSuffix=x
"connectionString": "Server=h;Password={};"
Password={};Server=h
"apikey":"{}"
apikey: {}
API-KEY: {}
X-Token: {}
x_api_key={}
pin_code_token: {}
webhook: https://outlook.office.com/webhook/{L}/IncomingWebhook/{L}/x
https://discord.com/api/webhooks/123456789/{L}
https://api.telegram.org/bot123456:{L}/sendMessage
https://hooks.slack.com/services/T000/B000/{L}
https://hooks.zapier.com/hooks/catch/123/{L}
otpauth://totp/x?secret={L}
wifi password is {}
the root password on the box is {}
pw: {}
PW={}
pwd = '{}'
pass: {}
pass = "{}"
passphrase: "{}"
Passcode: {}
Passwort: {}
password: "${DB_PW:-{}}"
password: SecretStr = Field(default="{}")
hvs.{L}
pplx-{L}
dckr_pat_{L}
\tdocker login -u ci -p {}
\tcurl -u admin:{} https://h.example
\tsshpass -p {} ssh h
\tmysql -u root -p{} garden
\n\tdocker login -u ci -p {}
\techo {} | docker login -u ci --password-stdin
\x1b[32mdocker login -u ci -p {}\x1b[0m
\x1b[32mcurl\x1b[0m -u admin:{} https://h
spring.datasource.password = {W}
password = {W}
DB_PASSWORD = {W}
java -Ddb.password={W} -jar shop.jar
spring.datasource.password = {O}
password = {O}
DB_PASSWORD = {O}
java -Ddb.password={O} -jar shop.jar
db.password: {O}
create user dana identified by '{P}';
sshpass -p "{P}" ssh h
mysql -p"{P}"
mysql -u root -p'{P}' garden
curl -u "dana:{P}" https://h
curl -u 'dana:{P}' https://h
curl --user "dana:{P}" https://h
docker login -u ci -p "{P}"
redis-cli -a "{P}" ping
echo "{P}" | docker login -u ci --password-stdin
echo "dana:{P}" | chpasswd
htpasswd -b file dana "{P}"
docker login --password-stdin <<< "{P}"
zip -P "{P}" a.zip b
grant all on x.* to dana identified by "{P}"
["sshpass","-p","{P}","ssh","h"]
security add-generic-password -a x -w "{P}"
7z x -p"{P}" a.7z
7z x "-p{P}" a.7z
curl "-udana:{P}" https://h
smbclient -U "dana%{P}" //h/s
public string Password { get; set; } = "{}";
public string Password { get; } = "{}";
public string Password { get; init; } = "{}";
public string? Password { get; private set; } = "{}";
API_KEYS: list[str] = ["{}", "Xv2Kq8Zt4Lw9"]
API_KEYS: list[str] = ["Xv2Kq8Zt4Lw9", "{}"]
const apiKeys: string[] = ["{}", "Xv2Kq8Zt4Lw9"];
API_KEYS: tuple[str, ...] = ("{}", "x")
String[] API_KEYS = {"{}", "Xv2Kq8Zt4Lw9"};
apiKeys := []string{"{}", "Xv2Kq8Zt4Lw9"}
var apiKeys = []string{"{}"}
private static readonly string[] ApiKeys = { "{}", "x" };
ApiKeys = new[] { "{}" };
ApiKeys = new string[] { "{}" };
List<String> apiKeys = List.of("{}", "x");
let api_keys = vec!["{}", "x"];
const apiKeys = new Set(["{}", "x"]);
API_KEYS = frozenset({"{}", "x"})
API_KEYS = set(["{}"])
password += "{O}"
DB_PASSWORD ?= {O}
DB_PASSWORD := {O}
public string Password { get; set; } = "{O}";
{"cookies":[{"name":"sessionid","value":"{L}","domain":"h.example","path":"/"}],"origins":[]}
{"cookies": [{"name": "sessionid", "value": "{L}", "domain": "h.example", "path": "/"}]}
{"name":"sessionid","value":"{L}","domain":"h.example","path":"/","httpOnly":true}
[{"domain":"h.example","httpOnly":true,"name":"sid","path":"/","value":"{L}"}]
await context.addCookies([{name: 'sid', value: '{L}', url: 'https://h'}])
{\n  "cookies": [\n    {\n      "name": "sessionid",\n      "value": "{L}",\n      "domain": "h.example"\n    }\n  ]\n}
.h.example\tTRUE\t/\tTRUE\t0\tsessionid\t{L}
cookies = [{'name': 'sessionid', 'value': '{L}'}]
sessionid={L}; Path=/; HttpOnly
driver.add_cookie({"name": "sid", "value": "{L}"})
session.cookies.set("sessionid", "{L}")
environment:\n  USER: shop\n  PASS: "{}"
environment:\n  USER: shop\n  PASS: {}
environment:\n  PASS: {}\n  USER: shop
  PASS: "{}"
PASS: '{}'
services:\n  db:\n    environment:\n      USER: shop\n      PASS: {}\n    ports: []
USER: shop\nPASS: {}
<property><name>fs.s3a.secret.key</name><value>{}</value></property>
<property>\n  <name>fs.s3a.access.key</name>\n  <value>{}</value>\n</property>
<add key="smtp:Password" value="{}"/>
<add key="Smtp:ApiKey" value="{}" />
fs.s3a.secret.key={}
fs.s3a.secret.key = {}
fs.s3a.secret.key: {}
fs.s3a.secret.key {}
--conf spark.hadoop.fs.s3a.secret.key={}
spark.conf.set("fs.s3a.secret.key", "{}")
<entry key="api.key">{}</entry>
api.key={}
stripe.api.key={}
<property name="smtp:password">{}</property>
https://b.blob.example/x?a=1%26sig={H}
https://x.example/r?u=https%3A%2F%2Fb.s3.example%2Fx%3FX-Amz-Expires%3D600%26X-Amz-Signature%3D{H}
GET /x?X-Amz-Expires=600&X-Amz-Signature={H} HTTP/1.1
{"X-Amz-Signature":"{H}"}
x\?X-Amz-Expires=600\&X-Amz-Signature={H}
X-Amz-Signature={H}
X-Amz-Signature: {H}
'X-Goog-Signature': '{H}'
https://b.s3.example/x?X-Amz-Expires=600%2526X-Amz-Signature%253D{H}
/x?Expires=1&Signature={H}
X-Amz-Signature = {H}
{"fields":[{"name":"Your password","type":"textbox","ref":"e3","value":"{}"}]}
Parameters:\n  DbPassword:\n    Type: String\n    Default: {}
DbPassword:\n  Type: String\n  NoEcho: true\n  Default: {}\n
DbPassword:\n  Type: String\n  Default: "{}"\n
password:\n  description: of the shop\n  value: {}
{"element":"Password field","ref":"e3","text":"{}"}
{"name":"Password for dana","value":"{}"}
{"name":"New password","value":"{}"}
{"placeholder":"Password","value":"{}"}
{"selector":"#password","value":"{}"}
{"selector":"input[name=password]","text":"{}"}
- name: Your password\n  value: {}
config.set("db", "password", "{}")
config.set('db', 'password', '{}')
The password is {C}.
**Password:** `{C}`
 name | password \n------+--------------\n dana | {C}\n(1 row)\n
 password \n--------------\n {C}\n(1 row)\n
password | {C}
| password | {C} |
Password: {C}
Password: `{C}`
the password is `{C}`
The password is {C}
password for dana: {C}
my password is: {C}
Key         Value\npassword    {C}\nusername    dana
password\t{C}
name,password\ndana,{C}
credentials: dana / {C}
log in with dana / {C}
git config --global user.password "{C}"
git config user.password {C}
keyring.set_password("shop", "dana", "{}")
echo "password: {C}"
DB_PASSWORD={C}
password: {C}
password={C}
* Password: {C}
PASSWORD {}
config.get("db", "password", fallback="{}")
config.get("db", "password", "{}")
config.get("password", fallback="{}")
config.getstr("db","password",fallback='{}')
API_KEYS = {"{}", "Xv2Kq8Zt4Lw9"}
API_KEYS = {"Xv2Kq8Zt4Lw9", "{}"}
String[] API_KEYS = {"Xv2Kq8Zt4Lw9", "{}"};
int_password = getattr(settings, "PASSWORD", "{}")
**https://hooks.slack.com/services/T0AAAAAAA/B0AAAAAAA/{L}**
<https://hooks.slack.com/services/T0AAAAAAA/B0AAAAAAA/{L}|the hook>
https://hooks.slack.com/services/T0AAAAAAA/B0AAAAAAA/{L}\x1b[0m
\x1b[32mhttps://hooks.slack.com/services/T0AAAAAAA/B0AAAAAAA/{L}\x1b[0m
https://maker.ifttt.com/trigger/door/with/key/{L}
https://maker.ifttt.com/trigger/door/json/with/key/{L}
https://maker.ifttt.com/use/{L}
[https://hooks.slack.com/services/T0AAAAAAA/B0AAAAAAA/{L}]
{https://hooks.slack.com/services/T0AAAAAAA/B0AAAAAAA/{L}}
https://hooks.slack.com/services/T0AAAAAAA/B0AAAAAAA/{L}]
https://hooks.slack.com/services/T0AAAAAAA/B0AAAAAAA/{L}}
https://hooks.slack.com/services/T0AAAAAAA/B0AAAAAAA/{L}…
https://hooks.slack.com/services/T0AAAAAAA/B0AAAAAAA/{L}。
https://hooks.slack.com/services/T0AAAAAAA/B0AAAAAAA/{L}%20
https%3A%2F%2Fhooks.slack.com%2Fservices%2FT0AAAAAAA%2FB0AAAAAAA%2F{L}
~~https://hooks.slack.com/services/T0AAAAAAA/B0AAAAAAA/{L}~~
https://discord.com/api/webhooks/123456789012345678/{L}*
https://hook.eu1.make.com/{L}*
\t\tcurl -s -u admin:{} https://h
if true; then\n\tcurl -u admin:{} https://h\nfi
deploy:\n\tdocker login -u ci -p {}\n
RUN\tcurl -u admin:{} https://h
a\tb\n\tmysql -p{} x
server.ssl.key-store-password = {W}
spring.mail.password = {W}
jdbc.password = {W}
hibernate.connection.password = {W}
db_password = {W}
  password = {W}
password\t= {W}
[client]\nuser = root\npassword = {W}\nhost = db
user = dana\npassword = {W}\nhost = db.example
java -Dspring.datasource.password={W} -jar app.jar
java -jar app.jar --spring.datasource.password={W}
mvn -Dgpg.passphrase={W} deploy
./gradlew publish -Psigning.password={W}
java -Djavax.net.ssl.keyStorePassword={W} Main
helm install x --set auth.password={W},auth.user=dana
helm upgrade x . --set-string auth.password={W}
ansible-playbook -e ansible_become_pass={W} x.yml
passwd = {W}
PASSWORD = {W}
DB.PASSWORD = {W}
password = {W} # do not share
    password: {W}
- password: {W}
db:\n  user: dana\n  password: {W}\n  port: 5432
[client]\nuser = root\npassword = {O}\nhost = db
user = dana\npassword = {O}\nhost = db.example
db:\n  user: dana\n  password: {O}\n  port: 5432
    password: {O}
sshpass -p '{P}' ssh h
sshpass -p"{P}" ssh h
mysql -udana -p"{P}" shop
mysqldump -p'{P}' shop
mariadb -p"{P}"
curl -su "dana:{P}" https://h
curl -u dana:"{P}" https://h
curl -u 'dana':'{P}' https://h
curl --user='dana:{P}' https://h
podman login -p '{P}' h
unzip -P '{P}' a.zip
sqlcmd -S h -U sa -P "{P}"
ldapwhoami -x -D cn=a -w "{P}"
mongosh -u a -p "{P}"
create user 'dana'@'localhost' identified by '{P}';
SET PASSWORD FOR dana@localhost = PASSWORD('{P}');
grant all privileges on *.* to 'dana'@'%' identified by '{P}' with grant option;
printf '%s' '{P}' | docker login --password-stdin
echo '{P}' | sudo -S ls
htpasswd -nb dana '{P}'
redis-cli AUTH '{P}'
openssl rsa -passin 'pass:{P}' -in k
kubectl create secret generic x --from-literal="password={P}"
ssh-keygen -N '{P}' -f k
ssh-keygen -t ed25519 -N "{P}" -f k
zip -P '{P}' x.zip y
rar a -p'{P}' x.rar y
unrar x -p"{P}" x.rar
public string Password\n{\n    get; set;\n} = "{}";
public string Password { get => _p; set => _p = value; } = "{}";
protected override string Password { get; } = "{}";
public static string ApiKey { get; set; } = "{}";
tokens: List[str] = ["{R}"]
TOKENS: Final[list[str]] = ["{R}", "x"]
API_KEYS: Sequence[str] = ("{}", "x")
API_KEYS: set[str] = {"{}", "x"}
API_KEYS: dict[str, str] = {"dana": "{}"}
const API_KEYS: readonly string[] = ["{}"]
const API_KEYS: Array<string> = ["{}", "x"]
const API_KEYS: Record<string, string> = { dana: "{}" }
final List<String> API_KEYS = Arrays.asList("{}", "x");
val apiKeys = listOf("{}", "x")
let apiKeys: [String] = ["{}", "x"]
let api_keys: Vec<&str> = vec!["{}", "x"];
const API_KEYS: [&str; 2] = ["{}", "x"];
static API_KEYS: &[&str] = &["{}", "x"];
var apiKeys = map[string]string{"dana": "{}"}
apiKeys := map[string]string{\n\t"dana": "{}",\n}
API_KEYS=({} x)
$apiKeys = array("{}", "x");
$apiKeys = @("{}", "x")
api_keys: [{}, x]
DB_PASSWORD+={}
DB_PASSWORD += {}
password .= "{}"
password = password + "{}"
DECLARE @password varchar(20) = '{}'
curl \\n\t\t--user admin:{} \\n\t\thttps://h
curl \\n\t--user "admin:{}" https://h
mysql \\n\t-u root \\n\t-p{} \\n\tshop
curl -sSu admin:{} https://h
curl -fsSLu admin:{} https://h
curl -ksu admin:{} https://h
curl -vuadmin:{} https://h
curl -su'admin:{}' https://h
curl -skuadmin:{} https://h
curl 'https://h/x?a=1&b=2' -u admin:{}
curl "https://h/x?a=1&b=2" -u admin:{}
curl -H 'A: b; c' -u admin:{} https://h
sshpass -vp {} ssh h
zip -rP {} a b
zip -erP {} a b
http --auth admin:{} h/x
curl --proxy-user admin:{} https://h
curl -U admin:{} -x p https://h
["curl","-su","admin:{}"]
[\n  "docker",\n  "login",\n  "-p",\n  "{}"\n]
$(curl -su admin:{} https://h)
`curl -su admin:{} https://h`
lftp -u dana,{} h
ncftpget -u dana -p {} h
psexec \\h -u dana -p {} cmd
wpa_passphrase x {}
"cookies":[{"name":"JSESSIONID","value":"{L}"}]
{"cookies":[{"domain":".h","name":"_h_session","value":"{L}"}]}
{"value":"{L}","httpOnly":true,"name":"x"}
cookies: [{ name: 'sid', value: '{L}' }]
res.cookie('sid', '{L}', { httpOnly: true })
Cookies.set('sid', '{L}')
client.cookies.set('sid', '{L}')
jar.set_cookie('sid', '{L}')
cookies['sid'] = '{L}'
curl -sb 'sid={L}' https://h
sid={L}; Path=/; HttpOnly; Secure
"request":{"cookies":[{"name":"sid","value":"{L}","path":"/","domain":"h","expires":"x","httpOnly":true,"secure":true}]}
"storageState":{"cookies":[{"name":"sid","value":"{L}"}]}
#HttpOnly_.h.example\tFALSE\t/\tTRUE\t1893456000\tsid\t{L}
http.Cookie{Name: "session", Value: "{L}"}
new Cookie("sid", "{L}")
cookie_jar.add(Cookie::new("sid", "{L}"))
env:\n  PASS: {}\n  USER: dana
environment:\n      DB_USER: shop\n      PASS: '{}'\n
ENV PASS {}
PASS: "{}",
PASS : {}\nUSER : dana
PASS:{}\nUSER:dana
GITHUB_PAT={}
<property><name>fs.s3a.session.token</name><value>{}</value></property>
<property><value>{}</value><name>password</name></property>
<property>\n<name>javax.jdo.option.ConnectionPassword</name>\n<value>{}</value>\n<description>x</description>\n</property>
<add key="Mail:Smtp:Password" value="{}"/>
<setting name="smtp:Password">{}</setting>
<entry><string>password</string><string>{}</string></entry>
<systemPropertyVariables><db.password>{}</db.password></systemPropertyVariables>
https://b/x?a=1%26Signature%3D{H}
https%3A%2F%2Fb.example%2Fx%3Fsig%3D{H}
u=https%3A%2F%2Fb%2Fx%3FX-Goog-Signature%3D{H}%26a%3D1
"GET /b/x?X-Amz-Signature={H} HTTP/1.1" 200
PUT /b/x?X-Amz-Signature={H}
curl https://b/x?X-Amz-Expires=6\&X-Amz-Signature={H}
'X-Amz-Signature': "{H}"
"x-amz-signature":"{H}"
x-amz-signature={H}
https://b/x?hmac={H}
X-Amz-Signature%3D{H}
?X-Amz-Signature={H}
fields["X-Amz-Signature"] = "{H}"
<input name="X-Amz-Signature" value="{H}">
-F X-Amz-Signature={H}
{"name":"X-Amz-Signature","value":"{H}"}
{"name":"Enter your password","value":"{}"}
{"name":"Confirm password","value":"{}"}
{"name":"Secret access key","value":"{}"}
{"element":"Password textbox","ref":"e3","text":"{}"}
{"element":"the API key field","ref":"e3","text":"{}"}
{"name":"API_KEY","data":"{}"}
DbPassword:\n    Description: The password\n    Type: String\n    Default: {}\nOther:\n    Type: String
  ApiKey:\n    Type: String\n    NoEcho: true\n    Default: "{}"
password:\n  required: true\n  default: {}
inputs:\n  token:\n    description: The token\n    default: {}
{"label":"Your password","text":"{}"}
browser_type(element="Password", text="{}")
{"selector":"input[type=\"password\"]","value":"{}"}
{"action":"type","target":"Password","text":"{}"}
{"label":"API key","input":"{}"}
config.set("db", "api_key", "{}")
conf.set("spark.hadoop.fs.s3a.secret.key", "{}")
input_password.send_keys("{}")
user;password\ndana;{}\n
*Password*: {}
Password - {}
Password — {}
Password → {}
Password\n{}
password was changed to {}
Password is now {}.
pass is {}
use `{}` as the password
password=“{}”
password “{}”
config.get("db", "password", raw=True, fallback="{}")
os.environ["API_KEY"] if "API_KEY" in os.environ else "{}"
std::env::var("API_KEY").unwrap_or_else(|_| "{}".to_string())
${API_KEY-{}}
API_KEYS = {"a": "{}"}
API_KEYS = {"{}"}
API_KEYS = set(("{}",))
String[] API_KEYS = new String[] {"{}", "x"};
char *api_keys[] = {"{}", "x"};
const char *passwords[] = { "{}", "x" };
auth: ["dana", "{}"]
UsernamePasswordCredentials("dana", "{}")
basicAuth: "dana:{}"
<https://hooks.slack.com/services/T0AAAAAAA/B0AAAAAAA/{L}|x>
https://hooks.slack.com/services/T0AAAAAAA/B0AAAAAAA/{L}&x=1
password={} \n
**Password**: {C}
Your password: {C}
__Password:__ `{C}`
| user | password |\n|---|---|\n| dana | {C} |
 password |  user \n----------+-------\n {C} | dana\n
env:\n  - name: PASS\n    value: {}
{"name":"Repeat password:","type":"textbox","value":"{}"}
config.get("db", "password", fallback=\n    "{}")
create user dana identified by values '{P}'
{"name":"connect.sid","value":"{L}","domain":"h.example","path":"/","sameSite":"Lax"}
sid={L}; Path=/; SameSite=Lax
api_keys:\n  dana: {R}\n  lena: 3
passwords:\n  dana: {}
api_keys = %w[{R} Xv2Kq8Zt4Lw9]
vault kv put secret/shop password={W}
twine upload -u dana -p {W} dist/*
<input type="password" value="{}">
{"type":"password","ref":"e3","value":"{}"}
sh """\n  curl \\\n    -u admin:{} \\\n    https://h.example\n"""
sh """\n  docker login \\\n    -u ci \\\n    -p {}\n"""
^[[32mTOKEN^[[0m={}
API_KEY\xa0=\xa0"{}"
password:\xa0{}
password = 2031!{}
password = 12!{}
password: 7&{}
Password: 7!{}
DB_PASSWORD=9!{}
DB_PASSWORD=7:{}
DB_PASSWORD=7%{}
DB_PASSWORD=7~{}
BOT_TOKEN=123456789:{L}
--token=123456789:{L}
API_KEY=12345|{L}
rabbitmq.default_pass = {W}
bind_password = {O}
[client]\nuser = root\npassword = {O}\nhost = db
user = root\npassword = {O}
psk={W}
masterauth {W}
The password is "{P}"
The password is "{P}".
password: {P}
DB_PASSWORD={P}
passphrase: {P}\nuser: dana
keytool -genkey -storepass "{P}" -alias x
keytool -genkey -keypass '{P}' -alias x
security unlock-keychain -p "{P}" login.keychain
security unlock-keychain -p {} login.keychain
security create-keychain -p "{P}" build.keychain
security import x.p12 -P "{P}"
openssl enc -aes-256-cbc -k "{P}" -in x
openssl enc -aes-256-cbc -in x -k {}
openssl passwd -6 {}
echo -n "{P}" | gpg --batch --passphrase-fd 0 -d x.gpg
echo '{P}' | cryptsetup luksOpen /dev/x y
echo {} | passwd --stdin dana
echo {} | gh auth login --with-token
gh auth login --with-token <<< {}
nmcli dev wifi connect Garden password "{P}"
ansible-vault encrypt_string "{P}" --name db
password: Annotated[str, Field(min_length=8)] = "{}"
api_key: Annotated[str, Field(min_length=8)] = "{}"
password = """\n  {}\n  """
password = %q({})
password = r#"{}"#
Password: pointer.To("{}"),
const password = <string>"{}"
password: !!str {}
password: !!str "{}"
password ← {}
password.equals("{}")
expect(password).toBe("{}")
docker --context shed login -u ci -p {}
oc login https://h.example -u dana -p {}
buildah login -u ci -p {} h.example
poetry publish -u dana -p {}
poetry config http-basic.shop dana {}
poetry config pypi-token.pypi {}
skopeo copy --dest-creds dana:{} a b
xfreerdp /u:dana /p:{} /v:h
net use \\\\h\\s {} /user:dana
vault login {}
cargo login {}
snyk auth {}
ngrok authtoken {}
doctl auth init -t {}
session.cookies.update({"sid": "{L}"})
session.cookies.set("sid", "{L}")
cookies = dict(sessionid='{L}')
"Authorization": "Bearer " + "{}"
Authorization: 'Bearer ' + '{}',
headers["Authorization"] = "Bearer " + "{}"
"Ocp-Apim-Subscription-Key": "{}"
fs.azure.account.key.garden.blob.core.windows.net={L}{L}==
<name>fs.azure.account.key.garden.blob.core.windows.net</name>\n<value>{L}{L}==</value>
spark.conf.set("fs.azure.account.key.garden.blob.core.windows.net", "{L}{L}==")
<password value="{}"/>
{"key": "API_KEY", "val": "{}"}
{"k": "API_KEY", "v": "{}"}
- value: {}\n  name: DB_PASSWORD
env:\n- value: {}\n  name: DB_PASSWORD\n- name: BEDS\n  value: "3"
{"element":"The \"Password\" text box","ref":"e1","text":"{}"}
{"element":"'Password' field","ref":"e1","text":"{}"}
{"uid":"3","description":"password","value":"{}"}
client.login("dana", "{}")
api.login("dana", "{W}")
client.login("{L}")
client.auth = ("dana", "{}")
client.auth("dana", "{}")
api.credentials = ("dana", "{}")
password={C}, user=dana
password: {C}, user: dana
id|password\n1|{C}
TOKEN=${API_KEY:-"{}"}
export TOKEN=${API_KEY:-'{}'}
export TOKEN="${API_KEY:-"{}"}"
'''.strip().splitlines() + ["password = '''\\n{}\\n'''", "password = %q{{}}"]


@pytest.mark.parametrize("form", FORMS)
def test_a_secret_is_masked_however_it_is_written(form):
    form = form.replace("\\n", "\n").replace("\\t", "\t").replace("\\x1b", "\x1b").replace("\\xa0", "\xa0")
    kind = next(kind for kind in VALUES if kind in form)
    for value in VALUES[kind]:
        text = form.replace(kind, value)
        around = "The beds were dug.\n" + text + "\nplain words follow"
        for written in (text, around, json.dumps({"a": around}), json.dumps(json.dumps({"a": around}))):
            masked = Redactor().text(written)
            assert value not in masked and "Lanternfish" not in masked
            assert "plain words follow" in masked or written is text
        assert Redactor().suspicious(json.dumps({"a": text}))
