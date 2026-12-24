"""Sessions that Chronicle once read wrongly: secrets that stayed, text that was lost, and words put into the wrong mouth.

Each test makes a whole session, captures it, and looks at what the user keeps (the record and the page) and at what
Claude is told of it for a summary.
"""
import gzip
import json
import re
import shutil
from dataclasses import dataclass
from uuid import UUID

import pytest

from chronicle import db, digest, facts, library, model, page, paths, record
from tests.scenarios.checks import unpacked
from tests.support import sessions
from tests.support.library import home, rows, stored  # noqa: F401
from tests.support.models import calls, derive, of, said
from tests.support.sessions import MODEL, branched, call, image, text
from tests.support.shell import Shell

SECRET = "q8Zt4Lw9Xv2K"
NAMELIKE = "Zebra-Quartz-77"  # a password as people choose them
LETTERS = "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8s9T0"
HEX = "0123456789abcdef" * 4
KEY = (LETTERS + LETTERS[:24] + "\n") * 5
PADDING = "\n" + "The beds were dug and the rows were counted. " * 20


@dataclass
class Told:
    """A captured session: its model, the text of its record and page, and what Claude is told."""
    session: model.Session
    facts: dict
    record: str
    page: str
    digest: str


@pytest.fixture
def tell(home, tmp_path):  # noqa: F811
    def tell() -> Told:
        out = tmp_path / "out"
        session = derive(home, out)
        counted = facts.compute(session)
        page.write(session, counted, "ab" * 32, out / paths.DETAIL_NAME)
        kept = gzip.decompress((out / paths.RECORD_NAME).read_bytes()).decode()
        return Told(session, counted, kept, unpacked((out / paths.DETAIL_NAME).read_text()),
                    digest.build(session, counted).text)
    return tell


@pytest.fixture
def main(home):  # noqa: F811
    return home.session().main


@pytest.fixture
def shell(tmp_path):
    (tmp_path / "computer").mkdir()
    return Shell(tmp_path / "computer")


def everywhere(main, *texts: str) -> None:
    """The user pastes the text, Claude writes it into a file and runs it, and a command prints it."""
    for one in texts:
        main.prompt(one)
        write, run = main.reply(one, call("Write", file_path="/work/garden/notes.md", content=one), call("Bash", command=one))
        main.result(write, "File created")
        main.result(run, one)
    main.reply("Done.")


@pytest.fixture
def leaks(main, tell):
    """Where a secret is still to be read after a session held it in short and in long texts."""
    def leaks(form: str, secret: str = SECRET) -> list[str]:
        one = form.replace("{}", secret)
        everywhere(main, one, one + PADDING, PADDING + "\n" + one)
        told = tell()
        return [place for place in ("record", "page", "digest") if secret in getattr(told, place)]
    return leaks


def forms(**named: str):
    return pytest.mark.parametrize("form", [pytest.param(form, id=name) for name, form in named.items()])


# --- Secrets that were kept and sent in clear ---

@forms(json='{"password": "{}"}', json_in_a_command="""curl -d '{"client_secret":"{}"}' https://api.example/login""",
       json_with_a_prefix='{"db_password": "{}"}', aws='{"aws_secret_access_key": "{}"}',
       settings_of_a_server='"env": {"GITHUB_TOKEN": "{}"}', python="{'password': '{}'}", escaped=r'"{\"password\": \"{}\"}"')
def test_a_secret_under_a_quoted_name_is_masked(leaks, form):
    assert leaks(form, NAMELIKE) == []


@forms(assignment="password\t=\t'{}'", option="deploy --token\t{}", header="Authorization:\tBearer {}",
       command_behind_a_tab="\tdocker login -u ci -p {}", coloured_command="\x1b[32mdocker login -u ci -p {}\x1b[0m",
       command_in_a_makefile="deploy:\n\tcurl -u admin:{} https://h.example")
def test_a_secret_beside_a_tab_is_masked_in_short_texts_too(leaks, form):
    assert leaks(form, NAMELIKE) == []


@pytest.mark.parametrize("form, secret", [
    pytest.param("curl -H Authorization:{} https://api.example/x", LETTERS, id="address"),
    pytest.param("authorization={} status=200", SECRET, id="field"), pytest.param("Authorization: {}\nHost: h.example", NAMELIKE, id="header"),
    pytest.param('{"Authorization": "{}"}', NAMELIKE, id="quoted")])
def test_a_token_without_a_scheme_is_masked_whatever_follows_it(leaks, form, secret):
    assert leaks(form, secret) == []


@forms(names='PASSWORD="Violet harbor {}"', words_of_a_sentence='PASSWORD="walk to the {} barn"', another_name='JWT_SECRET="walk to the {} barn"',
       everyday_words='export DB_PASSWORD="my {} is at home"', full_stop='PASSWORD="correct horse {}."',
       sentence='The password is "walk to the {} barn"', settings="user: dana\npassword: walk to the {} barn", variable="DB_PASSWORD=walk to the {} barn")
def test_a_passphrase_with_spaces_is_masked_to_its_end(leaks, form):
    assert leaks(form, "Lanternfish") == []


@forms(sql="create user dana identified by '{}';", sshpass='sshpass -p "{}" ssh h', mysql='mysql -p"{}"', curl='curl -u "dana:{}" https://h.example',
       input_of_a_command='echo "{}" | docker login -u ci --password-stdin', keytool='keytool -genkey -alias shop -storepass "{}"',
       keychain='security unlock-keychain -p "{}" login.keychain', openssl='openssl enc -aes-256-cbc -k "{}" -in beds.csv')
def test_a_passphrase_given_to_a_command_is_masked_to_its_end(leaks, form):
    assert leaks(form.replace("{}", "walk to the {} barn"), "Lanternfish") == []


@pytest.mark.parametrize("secret", ["Summer2031!", "hunter2", "marigold"])
@forms(spring="spring.datasource.password = {}", mysql="[client]\nuser = root\npassword = {}\nhost = db", environment="DB_PASSWORD = {}",
       yaml="db:\n  user: dana\n  password: {}", java="java -Ddb.password={} -jar shop.jar")
def test_a_password_without_quotes_is_masked_in_settings(leaks, form, secret):
    assert leaks(form, secret) == []


@pytest.mark.parametrize("form, secret", [("password = {}", "2031!Summer"), ("DB_PASSWORD={}", "9!xKq2LmZ4"), ("password: {}", "7&roses-Bloom"),
                                          ("BOT_TOKEN=123456789:{}", LETTERS)])
def test_a_password_that_begins_with_digits_is_masked(leaks, form, secret):
    assert leaks(form, secret) == []


@forms(set='config.set("db", "password", "{}")', prose="The password is {}.", markdown="**Password:** `{}`",
       psql=" name | password \n------+--------------\n dana | {}\n(1 row)\n", another_setting_behind_it="password={}, user=dana",
       another_field_behind_it="{password: {}, user: dana}", sqlite="id|password\n1|{}")
def test_a_password_of_special_characters_is_masked(leaks, form):
    assert leaks(form, "aB3$kL9xZ!q") == []


@forms(mongodb="mongodb://app:{}@db.example/garden", rediss="rediss://:{}@cache.example:6380",
       git="git clone https://deploy:{}@git.example/garden.git")
def test_a_password_in_an_address_is_masked_whatever_the_scheme(leaks, form):
    assert leaks(form, NAMELIKE) == []


@pytest.mark.parametrize("prefix, rest", [("ghs_", LETTERS[:36]), ("ghu_", LETTERS[:36]), ("ASIA", "ABCDEFGH12345678"),
                                          ("glpat-", LETTERS[:20])])
def test_a_token_without_a_name_is_masked_by_its_form(leaks, prefix, rest):
    assert leaks("use {} for this", prefix + rest) == []


@forms(pgp="-----BEGIN PGP PRIVATE KEY BLOCK-----\n\n{}=ab1C\n-----END PGP PRIVATE KEY BLOCK-----",
       cut_pgp="-----BEGIN PGP PRIVATE KEY BLOCK-----\n\n{}",
       cut_pgp_with_a_version="-----BEGIN PGP PRIVATE KEY BLOCK-----\nVersion: GnuPG v2\n\n{}",
       cut_openssh="-----BEGIN OPENSSH PRIVATE KEY-----\n{}",
       key_in_one_line='PRIVATE_KEY="-----BEGIN RSA PRIVATE KEY----- {} -----END RSA PRIVATE KEY-----"',
       cut_with_a_passphrase="-----BEGIN RSA PRIVATE KEY-----\nProc-Type: 4,ENCRYPTED\nDEK-Info: AES-128-CBC,0123456789ABCDEF\n\n{}")
def test_a_private_key_is_masked_also_when_it_is_cut_off(main, tell, form):
    key = KEY.replace("\n", " ") if form.endswith('-----"') else KEY
    everywhere(main, form.replace("{}", key), form.replace("{}", key) + "\nplain words follow")
    told = tell()
    assert [place for place in ("record", "page", "digest") if LETTERS in getattr(told, place)] == []


@forms(go='token := "{}"', ruby=':password => "{}"', python='API_KEY: str = "{}"', typescript='const password: string = "{}"',
       yaml="password: |\n  {}\nuser: dana", go_bytes='password := []byte("{}")', rust='let password = String::from("{}");',
       node='password: Buffer.from("{}"),', python_type='password = SecretStr("{}")', go_pointer='Password: pointer.To("{}"),',
       annotated='api_key: Annotated[str, Field(min_length=8)] = "{}"', lines_of_python="password = '''\n{}\n'''", quoted_by_ruby="password = %q({})")
def test_a_secret_is_masked_whatever_stands_between_it_and_its_name(leaks, form):
    assert leaks(form, NAMELIKE) == []


@forms(password="docker login -u ci --password {} registry.example", token="deploy --token {}", user="curl -u admin:{} https://api.example",
       mysql="mysql -u root -p{} garden", user_in_the_next_line="curl -s \\\n  -u admin:{} \\\n  https://api.example",
       mysql_in_the_next_line="mysql -h db.example \\\n  -p{} \\\n  garden", docker_in_the_next_line="docker login \\\n  -u ci \\\n  -p {}",
       powershell="curl -s `\n  -u admin:{} `\n  https://api.example", tabs="curl \\\n\t-u admin:{} \\\n\thttps://api.example",
       option_behind_a_tab="docker login \\\n\t-p {}", joined_options="curl -su admin:{} https://api.example",
       in_a_step_of_a_build='sh """\n  curl \\\\\n    -u admin:{} \\\\\n    https://h.example\n"""', option_before_the_word="docker --context shed login -u ci -p {}",
       openshift="oc login https://h.example -u dana -p {}", poetry="poetry publish -u dana -p {}")
def test_a_secret_given_as_an_option_is_masked(leaks, form):
    assert leaks(form, NAMELIKE) == []


@forms(camel_case='apiKey: "{}"', access_key='accessKey: "{}"', in_one_word="apikey={}", header='curl -H "api-key: {}" https://api.example')
def test_a_secret_under_a_name_in_camel_case_or_with_a_hyphen_is_masked(leaks, form):
    assert leaks(form) == []


@pytest.mark.parametrize("form, secret", [
    pytest.param('{"x-api-key": "{}"}', NAMELIKE, id="key"), pytest.param('{"Authorization": "Basic {}"}', "ZGFuYTp0dWxpcHM=", id="basic"),
    pytest.param("Authorization: Basic {}", "ZGFuYTpaZWJyYQ==", id="basic_without_a_digit"),
    pytest.param('"Authorization": "Bearer " + "{}"', NAMELIKE, id="joined"), pytest.param('session.cookies.update({"sid": "{}"})', LETTERS, id="requests"),
    pytest.param("cookies = dict(sessionid='{}')", LETTERS, id="dict"),
    pytest.param('{"Cookie": "session={}"}', LETTERS, id="cookie"), pytest.param("curl -H 'Cookie: session={}'", LETTERS, id="cookie_of_curl")])
def test_a_header_that_signs_in_is_masked(leaks, form, secret):
    assert leaks(form, secret) == []


@forms(mysql="MYSQL_PWD={}", encryption="ENCRYPTION_KEY={}", passphrase="SSH_PASSPHRASE={}", database="DB_PASS={}", stripe="STRIPE_KEY={}",
       digit="TOKEN_2={}", version="SECRET_V2={}", docker='{"auths": {"registry.example": {"auth": "{}"}}}',
       kubernetes="client-key-data: {}", coloured="\x1b[33mTOKEN={}\x1b[0m")
def test_a_secret_under_another_common_name_is_masked(leaks, form):
    assert leaks(form) == []


@forms(maven="<server><password>{}</password></server>", element="<apiKey>{}</apiKey>", attribute='<add key="ApiKey" value="{}"/>',
       netrc="machine git.example login dana password {}",
       net='<setting name="ApiKey" serializeAs="String"><value>{}</value></setting>', spring='<property name="password"><value>{}</value></property>',
       over_lines='<property name="password">\n  <value><![CDATA[{}]]></value>\n</property>', plist="<key>ApiKey</key>\n<string>{}</string>")
def test_a_secret_in_xml_or_netrc_is_masked(leaks, form):
    assert leaks(form) == []


@forms(spark="fs.azure.account.key.garden.blob.core.windows.net={}", hadoop="<name>fs.azure.account.key.garden.blob.core.windows.net</name><value>{}</value>",
       python='spark.conf.set("fs.azure.account.key.garden.blob.core.windows.net", "{}")')
def test_the_key_of_a_store_is_masked_under_its_long_name(leaks, form):
    assert leaks(form, LETTERS + LETTERS[:38] + "aBcD12==") == []


@forms(aws="https://b.s3.example/beds.csv?X-Amz-Expires=600&X-Amz-Signature={}", google="https://s.example/beds.csv?X-Goog-Signature={}",
       azure="https://b.blob.example/beds.csv?sv=2031-01-01&sig={}", encoded="https://b.blob.example/x?a=1%26sig={}",
       encoded_name="https://b.s3.example/x?a=1%26X-Amz-Signature%3D{}", log="GET /x?X-Amz-Expires=600&X-Amz-Signature={} HTTP/1.1",
       field='{"X-Amz-Signature":"{}"}', shell=r"x\?X-Amz-Expires=600\&X-Amz-Signature={}",
       json=r'{"url":"https://b.s3.example/x?X-Amz-Expires=600\u0026X-Amz-Signature={}"}', html="https://b.s3.example/x?X-Amz-Expires=600&amp;X-Amz-Signature={}")
def test_the_signature_of_an_address_is_masked(leaks, form):
    assert leaks(form, HEX) == []


@forms(kubernetes="env:\n- name: DB_PASSWORD\n  value: {}\n", ecs='{"name": "API_KEY", "value": "{}"}',
       cloudformation='{"OutputKey":"DbPassword","OutputValue":"{}"}', a_list_of_values='{"key":"API_KEY","scopes":["builds"],"values":[{"id":"1","value":"{}"}]}',
       words_about_it='{"name":"API_KEY","description":"Stripe key for payments","value":"{}"}', inside='{"secret":{"value":"{}"}}',
       form='{"fields":[{"name":"Your password","type":"textbox","ref":"e3","value":"{}"}]}', form_of_a_key='{"name":"API key","type":"textbox","value":"{}"}',
       default="Parameters:\n  DbPassword:\n    Type: String\n    Default: {}", hadoop="<property><name>fs.s3a.secret.key</name><value>{}</value></property>",
       in_short='{"key": "API_KEY", "val": "{}"}', value_first="env:\n- value: {}\n  name: DB_PASSWORD\n- name: BEDS\n  value: 12",
       net='<add key="smtp:Password" value="{}"/>', compose='environment:\n  USER: shop\n  PASS: "{}"', compose_without_quotes="environment:\n  USER: shop\n  PASS: {}")
def test_a_secret_whose_name_stands_in_a_field_of_its_own_is_masked(leaks, form):
    assert leaks(form) == []


@forms(sql="CREATE ROLE app PASSWORD '{}'", mysql="CREATE USER app IDENTIFIED BY '{}'", python='os.environ["DB_PASSWORD"] = "{}"',
       pytest='monkeypatch.setenv("API_KEY", "{}")', docker="ENV API_KEY {}", aws="aws configure set aws_secret_access_key {}",
       table="Key         Value\npassword    {}\nusername    dana", psql="password | {}",
       set_password="SET PASSWORD FOR 'app'@'%' = '{}';", login="CREATE LOGIN app WITH PASSWORD = N'{}';",
       one_column=" password \n--------------\n {}\n(1 row)\n", narrow_column="password\n----------\n{}",
       columns=" name | password \n------+--------------\n dana | {}\n(1 row)\n")
def test_a_secret_is_masked_without_an_equals_sign_after_its_name(leaks, form):
    assert leaks(form) == []


@forms(python='SECRET_KEY = os.environ.get("SECRET_KEY", "{}")', javascript='const token = process.env.API_TOKEN || "{}"',
       list='API_KEYS = ["first", "{}"]', pair='requests.get(url, auth=("dana", "{}"))',
       default_of_django='SECRET_KEY = env("SECRET_KEY", default="{}")', default_of_python='os.getenv("API_KEY", default="{}")',
       default_after_a_type='config("SECRET_KEY", cast=str, default="{}")', fallback='config.get("db", "password", fallback="{}")',
       set='API_KEYS = {"{}", "Xv2Kq8Zt4Lw9"}', java='String[] API_KEYS = {"Xv2Kq8Zt4Lw9", "{}"};', typed_list='API_KEYS: list[str] = ["{}", "Xv2Kq8Zt4Lw9"]',
       property_of_net='public string Password { get; set; } = "{}";', added_to_a_makefile="DB_PASSWORD ?= {}", keys_of_a_container="docker run -e API_KEYS=first,{} img",
       keys_of_an_option="serve --api-keys first,{}", mail='client.login("dana", "{}")', method='client.auth("dana", "{}")',
       attribute='api.credentials = ("dana", "{}")', shell='TOKEN=${API_KEY:-"{}"}')
def test_a_secret_is_masked_where_it_is_not_the_first_word(leaks, form):
    assert leaks(form) == []


@pytest.mark.parametrize("form, secret", [
    pytest.param("https://hooks.slack.com/services/T0AAAAAAA/B0AAAAAAA/{}", LETTERS[:24], id="slack"),
    pytest.param(r'{"url":"https:\/\/hooks.slack.com\/services\/T0AAAAAAA\/B0AAAAAAA\/{}"}', LETTERS[:24], id="slack_in_json"),
    pytest.param("**https://hooks.slack.com/services/T0AAAAAAA/B0AAAAAAA/{}**", LETTERS[:24], id="bold"),
    pytest.param("<https://hooks.slack.com/services/T0AAAAAAA/B0AAAAAAA/{}|the hook>", LETTERS[:24], id="link_of_slack"),
    pytest.param("https://hooks.slack.com/services/T0AAAAAAA/B0AAAAAAA/{}\x1b[0m", LETTERS[:24], id="coloured"),
    pytest.param("https://maker.ifttt.com/trigger/door/with/key/{}", LETTERS[:24], id="ifttt"),
    pytest.param("https://discord.com/api/webhooks/123456789012345678/{}", LETTERS + LETTERS[:28], id="discord"),
    pytest.param("https://api.telegram.org/bot123456789:{}/sendMessage", LETTERS[:35], id="telegram")])
def test_an_address_that_is_a_secret_itself_is_masked(leaks, form, secret):
    assert leaks(form, secret) == []


@pytest.mark.parametrize("cookies", [
    pytest.param({"cookies": [{"name": "sessionid", "value": LETTERS, "domain": "h.example", "path": "/"}], "origins": []}, id="saved_by_a_browser"),
    pytest.param([{"name": "x", "value": LETTERS, "httpOnly": True}], id="without_a_telling_name")])
def test_the_cookies_of_a_browser_are_masked(main, tell, cookies):
    main.prompt("Who is signed in?")
    made, = main.reply(call("mcp__browser__state", state=cookies))
    main.result(made, json.dumps(cookies))
    main.reply("Dana is.")
    told = tell()
    assert LETTERS not in told.record + told.page + told.digest


@pytest.mark.parametrize("folder", ["work", "a/folder/of/the/garden/whose/path/is/quite/long/", "a/folder/of/the/garden/" * 4])
@pytest.mark.parametrize("kind, line", [("RSA", LETTERS + LETTERS[:24]), ("EC", LETTERS + LETTERS[:24]), ("OPENSSH", LETTERS + LETTERS[:30])])
def test_a_private_key_that_grep_shows_is_masked(main, tell, folder, kind, line):
    shown = [f"-----BEGIN {kind} PRIVATE KEY-----", *[line] * 6, LETTERS[:20] + "==", f"-----END {kind} PRIVATE KEY-----"]
    main.prompt("Where are the keys?")
    made, cut_off = main.reply(call("Bash", command="grep -rA 30 BEGIN services"), call("Bash", command="grep -rA 3 BEGIN services"))
    main.result(made, "\n".join(f"{folder}/deploy.txt-{one}" for one in shown) + "\nThe beds were dug.")
    main.result(cut_off, "\n".join(f"{folder}/deploy.txt-{one}" for one in shown[:4]))
    main.reply("There.")
    told = tell()
    assert LETTERS[:20] not in told.record + told.page + told.digest and "The beds were dug." in told.record


ENV = "DB_PASS=tulips\nSTRIPE_KEY=marigold\nSMTP_PWD=crocus\n"


@pytest.mark.parametrize("made", [
    pytest.param(call("Read", file_path="/work/garden/.env"), id="read"), pytest.param(call("Bash", command="cat .env"), id="cat")])
def test_what_claude_reads_from_a_file_of_secrets_is_masked(main, tell, made):
    main.prompt("Which settings are there?")
    main.reply(made)
    main.result(made, ENV)
    main.reply("The password of the database is tulips.")
    told = tell()
    assert [word for word in ("marigold", "crocus") if word in told.record + told.page + told.digest] == []


@pytest.mark.parametrize("made", [
    pytest.param(call("Bash", command=f"cat > .env <<'EOF'\n{ENV}EOF\nmake"), id="here_document"),
    pytest.param(call("Bash", command=f"tee deploy/.env <<EOF\n{ENV}EOF"), id="tee"),
    pytest.param(call("Bash", command="echo 'STRIPE_KEY=marigold' >> .env"), id="quoted_echo"),
    pytest.param(call("Bash", command="echo STRIPE_KEY=marigold >> .env"), id="echo"),
    pytest.param(call("Bash", command="sed -i 's/^STRIPE_KEY=.*/STRIPE_KEY=marigold/' .env"), id="sed"),
    pytest.param(call("Bash", command="sed -i 's/crocus/marigold/' .env"), id="sed_without_a_name"),
    pytest.param(call("Bash", command="sed -i s/crocus/marigold/ .env"), id="sed_without_quotes"),
    pytest.param(call("Bash", command="ssh h 'echo STRIPE_KEY=marigold >> /srv/.env'"), id="on_another_computer"),
    pytest.param(call("Bash", command=f'ssh h "cat > /srv/.env" <<EOF\n{ENV}EOF'), id="here_document_for_another_computer"),
    pytest.param(call("Bash", command="F=.env; echo STRIPE_KEY=marigold >> $F"), id="path_in_a_variable"),
    pytest.param(call("Bash", command="echo STRIPE_KEY=marigold >| .env"), id="overwritten"),
    pytest.param(call("Bash", command="python3 - <<'EOF'\nenv = {'STRIPE_KEY': 'marigold'}\nwith open('.env', 'w') as f:\n    for name, value in env.items():\n"
                                      "        f.write(f'{name}={value}\\n')\nEOF"), id="loop_of_a_program"),
    pytest.param(call("Bash", command="python3 - <<'EOF'\np = Path('.env')\np.write_text(p.read_text().replace('crocus', 'marigold'))\nEOF"), id="program"),
    pytest.param(call("Bash", command=["bash", "-c", "echo STRIPE_KEY=marigold >> .env"]), id="words_of_a_command"),
    pytest.param(call("mcp__files__write_file", path="/work/garden/.env", content=ENV), id="tool_of_a_server"),
    pytest.param(call("mcp__files__edit_file", path="/work/garden/.env", edits=[{"oldText": "A=1", "newText": ENV}]), id="edits_of_a_server")])
def test_what_claude_writes_into_a_file_of_secrets_is_masked(main, tell, made):
    main.prompt("Add the keys")
    main.reply(made)
    main.result(made, "ok")
    main.reply("Added.")
    told = tell()
    assert "marigold" not in told.record + told.page + told.digest


@pytest.mark.parametrize("command", ["echo PIN=marigold >> .env", "echo 'A=1' | tee -a .env", "cp /srv/shop.env .env", "./configure --now", "sed -i 's/crocus/marigold/' .env"])
@pytest.mark.parametrize("changed", [{"lines": ["-PIN=crocus", "+PIN=marigold"]},
                                     {"hunks": [{"oldStart": 1, "oldLines": 1, "newStart": 1, "newLines": 1, "lines": ["-PIN=crocus", "+PIN=marigold"]}]}],
                         ids=["lines", "hunks"])
def test_what_claude_code_tells_of_a_changed_file_of_secrets_is_masked(main, tell, command, changed):
    main.prompt("Set the pin")
    made, = main.reply(call("Bash", command=command))
    main.result(made, "", structured={"stdout": "", "stderr": "", "bashEditDiff": {"files": [
        {"filePath": "/work/.env", **changed}, {"filePath": "/work/beds.md", "hunks": [{**changed.get("hunks", [{}])[0], "lines": ["+Rose beds"]}]}]}})
    main.reply("Set.")
    told = tell()
    assert [word for word in ("marigold", "crocus") if word in told.record + told.page + told.digest] == []
    assert "Rose beds" in told.record


@pytest.mark.parametrize("command", ["ssh h 'cat /srv/app/.env'", "bash -c 'cat .env'", "(cd app; cat .env)", "docker exec shop sh -c 'cat .env'", "F=.env; cat $F",
                                     "ls; grep PIN .env | cut -d= -f2", "while read -r line; do echo ${line#*=}; done < .env", 'echo "It is $(grep PIN .env | cut -d= -f2)"',
                                     "cat \\\n  .env", "source .env; printenv PIN", "cat app/{.env,.env.local}", "perl -ne 'print if /PIN/' .env",
                                     "sops -d secrets.yaml", "cat .env > /dev/stderr", "python3 -m json.tool credentials.json", 'cat ".env.$STAGE"',
                                     "eval $(cat .env); echo $PIN", "docker compose --env-file .env config"])
def test_what_a_command_shows_of_a_file_of_secrets_is_masked_however_it_is_run(main, tell, command):
    main.prompt("Which pin is it?")
    made, = main.reply(call("Bash", command=command))
    main.result(made, "crocus\nmarigold")
    main.reply("I know it now.")
    told = tell()
    assert [word for word in ("marigold", "crocus") if word in told.record + told.page + told.digest] == []


@pytest.mark.parametrize("command, shown", [
    ("cat .env", "Exit code 1\ncat: .env: No such file or directory"),
    ("for name in Credential Token; do grep -n $name count.py | cut -c1-80; done", "12:    seen: Counter[str] = Counter()\n13:    seen.update(words)"),
    ("sed -i 's/a/b/' .env; ls beds", "north\nBED=south"), ("cat .env > copy; ls beds", "north\nBED=south"),
    ("dd if=/dev/zero of=.env count=1; ls beds", "north\nBED=south"),
    ("ssh -i ~/.ssh/id_rsa dana@h 'cat beds.md'", "north\nBED=south"), ("curl -H \"X-Pin: $(cat .vault-token)\" https://h.example", "north\nBED=south")])
def test_what_a_command_shows_of_other_files_is_kept(main, tell, command, shown):
    main.prompt("Look")
    made, = main.reply(call("Bash", command=command))
    main.result(made, shown)
    main.reply("Seen.")
    one, = calls(tell().session)
    assert said(one) == shown


def test_a_long_output_that_was_sent_beside_a_file_of_secrets_is_kept(main, tell):
    main.prompt("Read both")
    secret, notes = main.reply(call("Read", file_path="/work/garden/.env"), call("Bash", command="cat notes.md"))
    main.result(secret, ENV + "# see notes.md")
    main.persisted(notes, "The beds were dug. " * 5000)
    main.reply("Read.")
    told = tell()
    assert "tulips" not in told.record and "The beds were dug. The beds were dug." in told.record


# --- Ordinary text that was taken for a secret ---

def is_kept(main, tell, content: str) -> None:
    """Word for word, in a short text and in a long one."""
    everywhere(main, content, content + PADDING)
    told = tell()
    assert [said(turn) for turn in of(told.session, "turn")] == [content, content + PADDING]
    for one in calls(told.session):
        assert one["input"] in ({"file_path": "/work/garden/notes.md", "content": content}, {"command": content},
                                {"file_path": "/work/garden/notes.md", "content": content + PADDING}, {"command": content + PADDING})
    assert "[redacted" not in told.record + told.digest


@forms(words_with_sk="git mv src/task-queue/worker.py src/task-queue/runner.py # disk-usage, risk-based, ask-the-team-2031-04-first",
       author="commit 3f2a91c\nAuthor: Jane Doe <jane@garden.example>\nDate: today", tokens="input tokens: 1523, output tokens: 88, token_count=15230",
       types="def login(user: str, password: str, remember: bool = False) -> Session:", heading_of_tokens="## Tokens:\n\nEach reply costs some.",
       access_rules="Authorization: we chose RBAC because roles are stable", cookies="Cookie: the crumbs stay in the jar",
       bearer="We dropped cookies and use Bearer tokens because mobile clients cannot share a jar.", ticket="the bearer of the ticket",
       empty_values="API_TOKEN=\nDEBUG=true\nLOG_LEVEL=warn\nPORT=8080", schema="password:\n  minLength: 12\n  type: string",
       heading_of_secrets="## Secrets:\n\nRotate them each spring.", npm="process.env.npm_package_version, $npm_config_registry",
       akia="Slovakian and Slovakia, VAT 23%",
       addresses="postgres://localhost:5432/shop, redis://cache:6379/2 and amqp://broker:5672/jobs, not postgres://app@db.example:5433/shop")
def test_ordinary_text_is_kept_word_for_word(main, tell, form):
    is_kept(main, tell, form)


@forms(added="password += character", python_type="password: bool", typescript_type="const auth: Auth2Options | null = null",
       negated="accessToken: !!options.accessToken,", argument="connect(user, password=password2)",
       hash="password = hash", form="password = form_data", pattern="password: /^.{8,}$/", rules='{"label":"Password rules","text":"Use 8 or more"}',
       parts_of_a_build="BUILD: ok2\nPASS: x86_64-linux\nFAIL: arm64-darwin", checks="PASS: check1\nPASS: check2\nTOTAL: 2", name_of_a_type='token="Identifier"',
       button='password="Sign in"',
       tests_of_go="--- PASS: TestBeds/case_1 (0.00s)", tests_of_python="PASS: test_beds2", tests_of_git="PASS: t0012-help.sh",
       other_parts_of_an_address="https://h.example/x?idempotency_key=3f786850-e387-550f-dab8-36ed7e6dc881&cache_key=3f786850e387550fdab836ed7e6dc881",
       signing="sig=computeSignature2(x)", commit=f"https://github.com/acme/react-hooks/blob/{HEX[:40]}/src/use.ts",
       other_commits=f"https://github.com/acme/webhook-relay/commit/{HEX[:40]} https://github.com/acme/git-hooks/commit/{HEX[:40]}",
       split_cookies='const cookies = cookieString.split(";").map(trim);', type_of_cookies="cookies: Optional[CookieTypes]",
       cookie_class="cookie = http.cookiejar.Cookie(\n    version=0)", harmless_cookie="Cookie: sidebar=collapsed2",
       search_for_keys='grep -rn "-----BEGIN PRIVATE KEY-----" tests/fixtures/certificates/invented/broken',
       authorization="authorization = auth2.header(user)")
def test_code_and_addresses_that_look_like_a_secret_are_kept(main, tell, form):
    is_kept(main, tell, form)


@forms(bytes_of_a_header='authorization = base64.b64encode(f"{user}:{word}".encode())', decoded="authorization = base64.decodebytes(value)")
def test_code_that_makes_a_header_is_kept(main, tell, form):
    is_kept(main, tell, form)


CODE = "\n".join(f"def step_{number}(row):\n    return row[{number}]\n" for number in range(150))


@forms(nothing_long="", divider="# " + "=" * 60, checksum=f'SHA = "{HEX}"', long_path='BROKEN = "tests/fixtures/certificates/invented/broken"',
       long_name="class PrivateKeyInformationSyntaxDecoderFactory: pass")
@pytest.mark.parametrize("code", ["", CODE], ids=["short", "long"])
def test_code_between_the_marks_of_a_private_key_is_kept(main, tell, form, code):
    source = f'BEGIN = "-----BEGIN PRIVATE KEY-----"\n{code}{form}\n{code}END = "-----END PRIVATE KEY-----"\n'
    main.prompt("Read the parser")
    read, = main.reply(call("Bash", command="cat pem.py"))
    main.result(read, source)
    main.reply("Read.")
    shown, = calls(tell().session)
    assert said(shown) == source


@pytest.mark.parametrize("path", ["/work/secret-santa/src/draw.py", "/work/credentials-page/index.ts", "/work/garden/app.keymap.ts",
                                  "/work/garden/src/.environment/beds.py"])
def test_code_in_a_file_that_is_only_named_like_a_secret_is_kept(main, tell, path):
    main.prompt("Draw the names")
    made, = main.reply(call("Write", file_path=path, content="def draw(names):\n    return shuffle(names)\n"))
    main.result(made, "File created")
    main.reply("Drawn.")
    told = tell()
    written, = calls(told.session)
    assert written["input"]["content"] == "def draw(names):\n    return shuffle(names)\n" and "def draw(names):" in told.digest


@pytest.mark.parametrize("form, secret, rest", [
    pytest.param('curl -H "Authorization: Bearer {}" https://api.example/x && terraform destroy -auto-approve', LETTERS,
                 "https://api.example/x && terraform destroy -auto-approve", id="command_after_a_header"),
    pytest.param('curl -H "X-Vault-Token: {}" https://api.example/x && terraform destroy', SECRET, "terraform destroy", id="command_after_a_token"),
    pytest.param("cat > app.txt <<EOF\nAPI_TOKEN={}\nDEBUG=true\nEOF\nrestart-billing --now", SECRET, "\nDEBUG=true\nEOF\nrestart-billing --now",
                 id="lines_after_a_setting"),
    pytest.param('{"key":"sk-proj-{}","error":{"code":"quota_exceeded","message":"none left"}}', LETTERS,
                 '"error":{"code":"quota_exceeded","message":"none left"}}', id="fields_after_a_key"),
    pytest.param('{"url":"postgres://app:{}@db.example/shop","code":"refused","port":5432}', SECRET,
                 '@db.example/shop","code":"refused","port":5432}', id="fields_after_an_address"),
    pytest.param('{"token":"{}","code":"refused"}', SECRET, '"code":"refused"}', id="fields_after_a_named_secret")])
def test_what_follows_a_secret_is_kept(main, tell, form, secret, rest):
    everywhere(main, form.replace("{}", secret))
    told = tell()
    assert secret not in told.record + told.page + told.digest
    assert said(of(told.session, "turn")[0]).endswith(rest)
    write, run = calls(told.session)
    assert write["input"]["content"].endswith(rest) and run["input"]["command"].endswith(rest) and said(run).endswith(rest)
    assert rest.split("\n")[-1] in told.digest


# --- Who said what, and once ---

def test_what_claude_code_logs_of_its_requests_is_not_told_as_conversation(main, tell):
    main.prompt("Rename the bed")
    made, = main.reply("On it.", call("Bash", command="mv north south"))
    main.result(made, "moved")
    main.reminder("The beds changed on disk")
    main.reply("The bed is called south now.")
    assert [row["type"] for row in main.rows].count("api-request-blob") > 0
    told = tell()
    assert (told.facts["prompts"], len(of(told.session, "turn")), len(of(told.session, "step"))) == (1, 1, 2)
    assert told.digest.count("The bed is called south now.") == told.digest.count("Rename the bed") == 1
    assert sessions.SYSTEM[0] not in told.digest and len(told.digest) < 500


INTERRUPTED = {"rowSource": "harness", "interruptedMessageId": "msg_1"}  # an older Claude Code does not say so


@pytest.mark.parametrize("content, fields", [
    pytest.param("This session continues an earlier one.", {"isCompactSummary": True}, id="compaction"),
    pytest.param("<bash-stdout>north south</bash-stdout><bash-stderr></bash-stderr>", {"rowSource": "local"}, id="output_of_a_command"),
    pytest.param([text("[Request interrupted by user for tool use]")], INTERRUPTED, id="interrupted_call"),
    pytest.param([text("[Request interrupted by user for tool use]")], {}, id="interrupted_call_of_an_older_claude_code"),
    pytest.param([text("[Request interrupted by user]")], {}, id="interrupted_reply_of_an_older_claude_code")])
def test_only_what_the_user_wrote_is_a_prompt(main, tell, content, fields):
    main.prompt("Dig the north bed")
    main.reply("Digging.")
    main.linked("user", message={"role": "user", "content": content}, **fields)
    main.reply("Dug.")
    told = tell()
    assert told.facts["prompts"] == 1 and len(re.findall(r"USER, 2031", told.digest)) == 1


@pytest.mark.parametrize("words", [
    "Why does <system-reminder> show up in the page?", "What is an unclosed <system-reminder good for? 3 > 2",
    "<system-reminder>\nis how these begin</system-reminder> and I want them gone", "[Request interrupted by user] is what I see. Why?",
    "<task-notification> is a tag as well", "<command-name> tags stay in the text", "<local-command-stdout>beans</local-command-stdout> came out"])
def test_a_prompt_that_names_the_tags_of_claude_code_is_kept_word_for_word(main, tell, words):
    main.prompt(words)
    main.reply("I see.")
    told = tell()
    assert told.facts["prompts"] == 1 and said(of(told.session, "turn")[0]) == words
    assert all(f"| {line}" in told.digest for line in words.splitlines())


def test_what_is_written_again_after_a_compaction_happened_once(main, tell):
    main.prompt("Count the beds")
    main.reply("Counting.")
    main.prompt("And water them")
    made, = main.reply(call("Bash", command="water --all"))
    main.result(made, "seven beds watered")
    main.reply("All seven are wet.")
    main.compact("The beds were counted.", preserve=4)
    main.reply("What next?")
    told = tell()
    assert told.facts["calls"] == 1 and len(list(calls(told.session))) == 1
    for words in ("water --all", "seven beds watered", "All seven are wet.", "And water them"):
        assert told.digest.count(words) == 1, words


@pytest.mark.parametrize("known", [True, False], ids=["an_agent_of_this_session", "a_task_of_which_only_the_report_is_here"])
def test_the_report_of_work_in_the_background_is_told(main, tell, known):
    main.prompt("Audit the uploader")
    if known:
        made, = main.reply(call("Agent", description="Audit", prompt="Audit the retry loop"))
        child = main.session.agent(made)
        child.reply("The loop charges twice after a 504.")
        main.notification(child.agent_id, result="The loop charges twice after a 504.", tool_use_id=made.id)
    else:  # it was started before /clear, and Claude Code reports to the session that is open
        main.reply("Nothing is running here.")
        main.notification("a1b2c3", result="The loop charges twice after a 504.")
    main.reply("Noted.")
    told = tell()
    assert "charges twice" in told.page and "charges twice" in told.digest


def test_what_an_agent_changed_and_decided_is_part_of_the_session(main, tell):
    main.prompt("Fix the rounding")
    made, = main.reply(call("Agent", description="Fix the rounding", prompt="Fix it"))
    child = main.session.agent(made)
    edit, = child.reply("I rejected Decimal because it is slow.",
                        call("Edit", file_path="/work/garden/round.py", old_string="int(x)", new_string="round(x)"))
    child.result(edit, "The file has been updated")
    child.reply("Rounded.")
    main.notification(child.agent_id, result="Rounded.", tool_use_id=made.id)
    main.reply("Fixed.")
    told = tell()
    assert [file["path"] for file in told.facts["files"]] == ["/work/garden/round.py"] and "round.py" in told.digest
    assert "I rejected Decimal because it is slow." in told.page and "round(x)" in told.page


def test_why_claude_went_on_is_told(main, tell):
    """A report handed back, feedback of a Stop hook and the text behind a command of the user: all are rows with isMeta."""
    def meta(content, **fields):
        main.linked("user", message={"role": "user", "content": content}, isMeta=True, **fields)

    main.prompt("Audit the uploader")
    main.reply("Started.")
    meta("[Subagent hand-back] The cause is a double charge", origin={"kind": "peer", "from": "a1", "senderTaskId": "a1"})
    main.reply("Noted.")
    meta("Stop hook feedback:\n[make lint]: undefined name retry_budget")
    main.reply("Fixed.")
    main.command("/review", "the diff")
    meta("Review the staged diff for lock ordering mistakes")
    main.reply("No mistakes.")
    told = tell()
    causes = ("a double charge", "undefined name retry_budget", "lock ordering mistakes")
    assert [cause for cause in causes if cause not in told.page] == []
    assert [cause for cause in causes if cause not in told.digest] == []


def test_attached_files_and_changes_by_the_user_are_told(main, tell):
    path = "/work/garden/config/limits.yaml"
    main.prompt("Check @config/limits.yaml")
    main.linked("attachment", attachment={"type": "file", "filename": path, "displayPath": "config/limits.yaml", "content": {
        "type": "text", "file": {"filePath": path, "content": "pool_size: 7\n", "numLines": 1, "startLine": 1, "totalLines": 1}}})
    main.reply("Seven is too small.")
    main.linked("attachment", attachment={"type": "edited_text_file", "filename": path, "snippet": "1\tpool_size: 64"})
    main.prompt("Better now?")
    main.reply("Yes.")
    told = tell()
    assert "pool_size: 7" in told.page and "pool_size: 64" in told.page
    assert "pool_size: 7" in told.digest and "pool_size: 64" in told.digest


# --- What tools gave back ---

def test_the_end_of_an_output_that_was_saved_to_a_file_is_told(main, tell):
    main.prompt("Migrate the tables")
    made, = main.reply(call("Bash", command="make migrate"))
    main.persisted(made, "".join(f"step {number} of the migration\n" for number in range(3000)) + "FATAL: table orders is locked\n")
    main.reply("It failed.")
    told = tell()
    assert "FATAL: table orders is locked" in told.page
    assert "FATAL: table orders is locked" in told.digest


def test_an_image_without_text_leaves_a_trace(main, tell):
    main.prompt([image()])
    made, = main.reply(call("mcp__browser__screenshot", target="page"))
    main.result(made, [image(sessions.png(3))])
    main.reply("A red button.")
    told = tell()
    prompt, = of(told.session, "turn")
    shot, = calls(told.session)
    assert told.facts["prompts"] == 1 and "file" in prompt["body"][0] and "file" in shot["result"]["body"][0]
    assert re.search(r"USER, .*:\n\| .*image", told.digest)
    assert re.search(r"screenshot.*image", told.digest)


@pytest.mark.parametrize("kind, answer, words", [
    pytest.param("advisor", {"type": "advisor_result", "text": "Use flock, because process ids are used again."}, "process ids are used again",
                 id="advice"),
    pytest.param("web_search", {"type": "web_search_tool_result_error", "error_code": "max_uses_exceeded"}, "max_uses_exceeded", id="failed_search"),
    pytest.param("web_search", [{"type": "web_search_result", "title": "Locks explained", "url": "https://locks.example"}], "Locks explained",
                 id="search")])
def test_the_answer_of_a_tool_that_runs_at_the_server_is_kept(main, tell, kind, answer, words):
    main.prompt("Which lock?")
    main.reply({"type": "server_tool_use", "id": "srvtoolu_01", "name": kind, "input": {"query": "locks"}},
               {"type": f"{kind}_tool_result", "tool_use_id": "srvtoolu_01", "content": answer}, "I will use flock.")
    told = tell()
    assert words in told.page
    assert words in told.digest and "advisor_result" not in told.digest


@pytest.mark.parametrize("proposed", ["RETRIES = 10", "RETRIES = 5\nWAIT = 10"], ids=["another_value", "a_line_taken_out"])
def test_a_change_that_the_user_corrected_shows_what_was_written(main, tell, proposed):
    path = "/work/garden/retry.py"
    main.prompt("Raise the retries")
    made, = main.reply(call("Edit", file_path=path, old_string="RETRIES = 3", new_string=proposed))
    main.result(made, "The user modified your proposed changes before accepting them.", structured={
        "filePath": path, "oldString": "RETRIES = 3", "newString": "RETRIES = 5", "originalFile": "RETRIES = 3\n", "replaceAll": False,
        "userModified": True, "structuredPatch": [{"oldStart": 1, "oldLines": 1, "newStart": 1, "newLines": 1,
                                                   "lines": ["-RETRIES = 3", "+RETRIES = 5"]}]})
    main.reply("Raised.")
    told = tell()
    edit, = calls(told.session)
    assert edit["result"]["changes"][0]["text"].endswith("-RETRIES = 3\n+RETRIES = 5")
    assert "+RETRIES = 5" in told.page
    assert re.search(r"USER CHANGED this .*retry\.py.*:\n\| @@.*\n\| -RETRIES = 3\n\| \+RETRIES = 5\n\[", told.digest)


def test_the_first_line_keeps_its_indentation(main, tell):
    code = "    if wet:\n        stop()"
    main.prompt(code)
    made, = main.reply(code, call("Bash", command="sed -n 40,41p water.py"))
    main.result(made, code)
    main.reply("Seen.")
    told = tell()
    shown, = calls(told.session)
    assert said(of(told.session, "turn")[0]) == said(of(told.session, "step")[0]["blocks"][:1]) == said(shown) == code
    assert told.digest.count("|     if wet:\n|         stop()") == 2


# --- Where the work was done ---

def test_every_git_branch_of_the_work_is_named(main, tell):
    main.prompt("Start the ledger")
    main.reply("On main.")
    for role, words in (("user", "Go on"), ("assistant", "On the branch.")):
        main.row({"parentUuid": main.parent, "isSidechain": False, "type": role, "uuid": main.session.uuid(), "timestamp": main.session.now(),
                  "cwd": "/work/garden", "sessionId": main.session.id, "version": main.session.version, "gitBranch": "feature/ledger",
                  **({"origin": {"kind": "human"}, "message": {"role": role, "content": words}} if role == "user" else {
                      "message": {"model": MODEL, "id": "msg_branch", "type": "message", "role": role, "content": [text(words)],
                                  "stop_reason": "end_turn", "usage": {"input_tokens": 1, "output_tokens": 1}}})})
    told = tell()
    assert told.facts["git_branches"] == ["main", "feature/ledger"] and "Git branches: main, feature/ledger" in told.digest
    assert "feature/ledger" in told.page.partition("application/x-chronicle")[0]


def test_a_session_is_not_named_after_a_prompt_that_was_taken_back(main, home):
    dead = main.prompt("Paint it red")
    main.reply("Red.")
    main.rewind(dead)
    library.scan()
    assert library.index(db.get_session, main.session.id).title == "Paint it red"  # as long as nothing took its place
    main.prompt("Paint it green")
    main.reply("Green.")
    library.scan()
    stored_as = library.index(db.get_session, main.session.id)
    assert (stored_as.title, stored_as.prompts) == ("Paint it green", 1)
    assert "<title>Paint it green</title>" in (stored(main.session.id) / paths.DETAIL_NAME).read_text()


def recorded(session):
    """The model of a session once it is captured, its facts, and the lines that Claude is told of it."""
    library.scan()
    made = model.derive(record.load(stored(session.id) / paths.RECORD_NAME))
    counted = facts.compute(made)
    return made, counted, digest.build(made, counted).text.splitlines()


def test_a_branch_of_a_conversation_is_not_told_as_other_work(home):  # noqa: F811
    parent = home.session(requests=False)
    parent.main.prompt("Move the queue to the database")
    parent.main.reply("Moved.")
    parent.main.prompt("Add a limit")
    parent.main.reply("Five attempts.")
    branch = branched(parent)
    branch.main.prompt("Try streams instead")
    branch.main.reply("Streams work too.")
    _, _, lines = recorded(branch)
    first, row = (library.index(db.get_session, one.id) for one in (parent, branch))
    assert (first.prompts, first.replies, first.facts["origins"]) == (2, 2, {})
    assert (row.prompts, row.replies, row.title, row.facts["origins"]) == (1, 1, "Try streams instead", {parent.id: "branch"})
    assert row.started_at > first.ended_at and row.facts["steps"] == 1
    told = (stored(branch.id) / paths.DETAIL_NAME).read_text()
    assert f"A branch of session <code>{parent.id}</code>" in told and "Move the queue to the database" in told
    assert "| Move the queue to the database" not in lines and {"| Add a limit", "| Five attempts."} <= set(lines)
    assert sum(line.startswith("[t-") for line in lines) == 1
    # What was copied may be all that is left of the session it came from.
    assert {hit.session_id for hit in library.index(db.search, "Move the queue")} == {parent.id, branch.id}


@pytest.fixture
def farm(home):  # noqa: F811
    """A session with an agent that ran twice, one that Claude waited for, and a workflow, all of them completed."""
    session = home.session(requests=False)
    main = session.main
    main.prompt("Plant beans")
    dug, looked = main.reply(call("Agent", prompt="Dig the bed", description="Dig"), call("Agent", prompt="Look up", description="Look"))
    session.digger = session.agent(dug)
    session.digger.reply("Dug.")
    watcher = session.agent(looked, background=False)
    watcher.reply("It is dry.")
    session.finish_agent(looked, watcher, "It is dry.")
    main.notification(session.digger.agent_id, result="Dug.", tool_use_id=dug.id)
    session.resume(session.digger, "Dig deeper")
    session.digger.reply("Dug deeper.")
    main.notification(session.digger.agent_id, result="Dug deeper.")
    session.flow = session.workflow("harvest", ["pick", "wash"])
    main.reply("All done.")
    return session


@pytest.mark.parametrize("files", ["stay", "copied", "marked"])
def test_agents_and_workflows_from_before_a_branch_are_no_work_of_it(farm, files):
    branch = branched(farm)
    if files != "stay":  # whether Claude Code copies them too was never seen
        shutil.copytree(farm.dir, branch.dir)
    for transcript in branch.dir.rglob("agent-*.jsonl") if files == "marked" else ():
        lines = [json.loads(line) for line in transcript.read_text().splitlines()]
        transcript.write_text("".join(json.dumps({**line, "sessionId": branch.id, "forkedFrom": {
            "sessionId": farm.id, "messageUuid": line["uuid"]}}) + "\n" for line in lines))
    branch.main.prompt("Try peas instead")
    branch.main.reply("Peas grow too.")
    session, counted, lines = recorded(branch)
    assert (counted["agents"]["count"], counted["workflows"]["count"], counted["prompts"], counted["steps"]) == (0, 0, 1, 1)
    assert counted["started"] > recorded(farm)[1]["ended"]
    assert "agents without a transcript" not in counted["missing"]
    assert not [line for line in lines if "AGENT" in line or "WORKFLOW" in line or "running" in line]
    # The page shows them where they were started, and how they ended.
    agents = {agent.description: agent for agent in session.agents if not agent.workflow}
    assert [(run.outcome, said(run.report)) for run in agents["Dig"].runs] == [("completed", "Dug."), ("completed", "Dug deeper.")]
    assert [(run.outcome, said(run.report)) for run in agents["Look"].runs] == [("completed", "It is dry.")]
    flow, = session.workflows
    assert flow.status == "completed" and flow.result and flow.calls and all(agent.call for agent in agents.values())
    told = (stored(branch.id) / paths.DETAIL_NAME).read_text()
    assert told.count("<span>started before the branch</span>") == len(session.agents) + 1 and "running" not in told.partition('id="index"')[0]


def test_what_stands_between_the_rows_from_before_a_branch_is_none_of_it(home):  # noqa: F811
    """Requests and the queue have no mark of their own that they were copied."""
    parent = home.session()
    parent.main.prompt("Plant beans")
    parent.main.queued("And beets")
    parent.main.prompt("Plant peas")
    parent.main.reply(answered=False)
    branch = branched(parent)
    branch.main.prompt("Try corn instead")
    branch.main.queued("And kale")
    branch.main.reply("Corn grows too.")
    _, counted, lines = recorded(branch)
    assert (counted["steps"], counted["unanswered"], counted["missing"]["queued texts of unknown fate"]) == (1, 0, 1)
    assert "| And beets" not in lines and "| And kale" in lines
    before = recorded(parent)[1]
    assert (before["unanswered"], before["missing"]["queued texts of unknown fate"]) == (1, 1)
    assert counted["started"] > before["ended"]


@pytest.mark.parametrize("place", ["between", "behind"])
def test_a_pull_request_and_the_cost_from_before_a_branch_are_none_of_it(home, place):  # noqa: F811
    parent = home.session(requests=False)
    parent.main.prompt("Plant beans")
    parent.main.reply("Planted.")
    parent.main.note("pr-link", prNumber=7, prUrl="https://example.com/pull/7", prRepository="bed/garden")
    parent.main.note("cost-state", totalCostUSD=0.25)
    if place == "between":
        parent.main.reply("Watered too.")
    branch = branched(parent)
    branch.main.prompt("Try peas instead")
    branch.main.reply("Peas grow too.")
    session, counted, lines = recorded(branch)
    first = recorded(parent)[1]
    assert (first["recorded_cost_usd"], [pull["number"] for pull in first["pull_requests"]]) == (0.25, [7])
    assert (counted["recorded_cost_usd"], counted["pull_requests"]) == (None, []) and counted["started"] > first["ended"]
    told = (stored(branch.id) / paths.SUMMARY_NAME).read_text()
    assert "Cost" not in told and "pull/7" not in told and "pull/7" not in "".join(lines)
    note, = [node for node in of(session, "notice") if node["kind"] == "pr-link"]  # the page still has it, among what was copied
    assert note["branch"] == "inherited" and "https://example.com/pull/7" in said(note)

    branch.main.note("pr-link", prNumber=8, prUrl="https://example.com/pull/8", prRepository="bed/garden")
    branch.main.note("cost-state", totalCostUSD=0.5)
    counted = recorded(branch)[1]
    assert (counted["recorded_cost_usd"], [pull["number"] for pull in counted["pull_requests"]]) == (0.5, [8])


def write_anew(transcript, wanted=lambda row: True, mark="anew"):
    """Change bytes, but no words, of rows that were written already."""
    rows = [json.loads(line) for line in transcript.path.read_text().splitlines()]
    transcript.path.write_text("".join(json.dumps({**row, "touched": mark} if wanted(row) else row) + "\n" for row in rows))


@pytest.mark.parametrize("anew", [False, True])
@pytest.mark.parametrize("preserve", [0, 1, 4, 9])
def test_compaction_brings_nothing_from_before_a_branch_into_it(home, preserve, anew):  # noqa: F811
    """It writes the last rows again, with the uuids they have, and those may be from before the branch."""
    parent = home.session()
    for words in ("Plant beans", "Plant peas"):
        parent.main.prompt(words)
        parent.main.reply("Planted.")
        parent.main.note("cost-state", totalCostUSD=0.25)
    branch = branched(parent, requests=True)
    branch.main.prompt("Try corn instead")
    branch.main.reply("Corn grows too.")
    branch.main.compact("Before: beans and peas, then corn", preserve=preserve)
    branch.main.reply(answered=False)
    branch.main.note("cost-state", totalCostUSD=0.5)
    first, (session, counted, lines) = recorded(parent)[1], recorded(branch)
    if anew:
        write_anew(branch.main)
        session, counted, lines = recorded(branch)
    assert counted["started"] > first["ended"]
    assert (counted["prompts"], counted["steps"], counted["unanswered"], counted["recorded_cost_usd"]) == (1, 2, 1, 0.5)
    assert {said(node): node["branch"] for node in of(session, "turn") if node["branch"] != "old"} == {
        "Plant beans": "inherited", "Plant peas": "inherited", "Try corn instead": "live",
        "Before: beans and peas, then corn": "live"}
    assert "Plant peas" in "".join(lines) and "What came before it there, 2 prompts, is not told here" in "".join(lines)


@pytest.mark.parametrize("wanted", [
    pytest.param(lambda row: True, id="every row"),
    pytest.param(lambda row: "forkedFrom" not in row, id="only its own rows, and those without a mark"),
    pytest.param(lambda row: "forkedFrom" in row, id="only what was copied"),
    pytest.param(lambda row: "totalCostUSD" in row, id="only the costs"),
])
@pytest.mark.parametrize("times", [1, 2])
def test_a_branch_that_was_written_anew_still_begins_where_it_was_made(farm, wanted, times):
    farm.main.note("pr-link", prNumber=7, prUrl="https://example.com/pull/7", prRepository="bed/garden", timestamp=farm.now())
    farm.main.note("cost-state", totalCostUSD=0.25)
    branch = branched(farm)
    branch.main.prompt("Try peas instead")
    branch.main.reply("Peas grow too.")
    before = recorded(branch)
    for time in range(times):
        write_anew(branch.main, wanted, f"time {time}")
        after = recorded(branch)
    assert before[1]["started"] > recorded(farm)[1]["ended"] and before[1]["pull_requests"] == []
    names = ("started", "ended", "prompts", "steps", "agents", "workflows", "pull_requests", "recorded_cost_usd", "models")
    assert {name: after[1][name] for name in names} == {name: before[1][name] for name in names}
    # What was changed is still in the record. Claude is told of it as such, and the rest is as it was.
    assert [line for line in after[2] if "no longer in the transcript" not in line] == before[2]
    told = (stored(branch.id) / paths.SUMMARY_NAME).read_text()
    assert "Cost" not in told and "pull/7" not in told and "pull/7" not in "".join(after[2])
    branch.main.note("cost-state", totalCostUSD=0.5)
    assert recorded(branch)[1]["recorded_cost_usd"] == 0.5


def test_what_was_under_way_at_a_branch_ends_in_it(farm):
    """Claude Code goes on in the branch, so what is still running reports there."""
    late, stopped = farm.main.reply(call("Agent", prompt="Weed", description="Weed"), call("Agent", prompt="Wait", description="Wait"))
    weeder, waiter = farm.agent(late), farm.agent(stopped)
    flow = farm.workflow("sow", ["one"], status=None)
    branch = branched(farm)
    branch.main.prompt("Try peas instead")
    branch.main.notification(weeder.agent_id, result="Weeded.", tool_use_id=late.id)
    branch.main.notification(flow.task_id, result="Sown in rows.")
    resumed = branch.resume(farm.digger, "Dig the other bed")
    branch.main.notification(farm.digger.agent_id, result="Dug the other.")
    branch.main.reply("Peas grow too.")
    session, counted, lines = recorded(branch)
    assert counted["agents"] == {"count": 2, "in_workflows": 0, "outcomes": {"completed": 2}}
    assert counted["workflows"] == {"count": 1, "outcomes": {"completed": 1}}
    text = "\n".join(lines)
    assert "AGENT ENDED, completed: Weed. It reported:\n| Weeded." in text and "completed: Dig. It reported:\n| Dug the other." in text
    assert "WORKFLOW ENDED, completed: sow.\nIts result:\n| Sown in rows." in text
    assert "Dug deeper" not in text and "harvest" not in text and "Wait" not in text and "unning" not in text
    digger = next(agent for agent in session.agents if agent.description == "Dig")
    assert [run.outcome for run in digger.runs] == ["completed"] * 3 and digger.runs[2].call == f"c-{resumed.id[-8:]}"
    waiting = next(agent for agent in session.agents if agent.description == "Wait")
    assert waiting.copied and waiting.outcome == "unknown"


def test_a_session_that_moved_is_not_named_after_the_folder_it_left(shell):
    session = shell.home.session(project="-work-orchard")
    session.main.prompt("Plant the beans")
    session.main.reply("Planted.")
    shell.settle(session, "/work/shed")
    with session.main.path.open("a") as out:
        for role, words in (("user", "Now the apples"), ("assistant", "Picked.")):
            message = {"role": role, "content": words} if role == "user" else {
                "model": MODEL, "id": "msg_moved", "type": "message", "role": role, "content": [text(words)], "stop_reason": "end_turn"}
            out.write(json.dumps({"parentUuid": session.main.parent, "type": role, "message": message, "uuid": session.uuid(), "sessionId": session.id,
                                  "timestamp": session.now(), "cwd": "/work/orchard", **({"origin": {"kind": "human"}} if role == "user" else {})}) + "\n")
    assert shell("process", "--no-summaries").code == 0
    assert "orchard" in shell("list").out
    shown = shell("show", "beans").out.partition("Session  ")[0]
    assert "/work/orchard and 1 more" in shown
    page_text, = shell.chronicle.glob("sessions/*/*/detail.html")
    assert "<code>/work/orchard</code> and 1 more" in page_text.read_text()
    assert "1 summary" in shell("process", "--session", session.id).out
    assert "Folder: /work/orchard, /work/shed\n" in shell.claude.calls[-1]["prompt"]
    shell("story", "orchard")
    story = (shell.chronicle / "stories/-work-orchard/story.md").read_text()
    assert "orchard" in story.splitlines()[0]


# --- Transcripts that are not as they should be ---

def test_a_row_that_was_joined_to_a_torn_one_is_shown_and_reported(main, tell):
    main.prompt("Dig the north bed")
    main.reply("Dug.")
    main.raw(b'{"type":"user","message":{"role":"user","content":"Now the so', newline=False)
    main.prompt("Now the east bed")
    main.reply("Dug as well.")
    told = tell()
    assert "Now the east bed" in told.page and "Dug as well." in told.digest
    assert told.facts["missing"]["unreadable rows"] == 1 and "unreadable" in told.page.partition("application/x-chronicle")[0]


@pytest.mark.parametrize("line", [b"null", b"[1, 2]", b"17", b'"beans"', b"true", b'{"type":"user","sessionId":17,"uuid":5,"message":{"content":3}}'])
def test_a_line_that_is_no_object_stops_no_other_session(home, line):  # noqa: F811
    odd, good = home.session(), home.session(project="-work-shed")
    odd.main.raw(line)
    odd.main.prompt("Plant beans")
    odd.main.raw(line)
    good.main.prompt("Paint the shed")
    (odd.main.path.parent / "rows.jsonl").write_bytes(line + b"\n")
    (odd.main.path.parent / f"{UUID(int=7, version=4)}.jsonl").write_bytes(line + b"\n" + line + b"\n")
    scan = library.scan(wait_for_quiet=True)
    assert [result.error for result in scan.results if result.error] == [] and not library.index(db.asides)
    assert {row.title for row in rows()} >= {"Plant beans", "Paint the shed"}


def test_every_command_works_beside_lines_that_are_no_objects(shell):
    odd = shell.home.session()
    for line in (b"null", b"[1, 2]", b"17", b'{"type":"user","sessionId":17}'):
        odd.main.raw(line)
    odd.main.prompt("Plant beans")
    shell.settle(odd)
    shell.session("/work/shed", "Paint the shed", "Painted.")
    (odd.main.path.parent / "rows.jsonl").write_text("[1, 2]\n")
    for words in (["process"], ["list"], ["doctor"], ["show", "shed"], ["search", "beans"]):
        done = shell(*words)
        assert (done.code, done.err) == (0, ""), words
    assert "Plant beans" in shell("list").out and "Paint the shed" in shell("list").out


@pytest.mark.parametrize("damage", [b"\xf0\x9f", rb"\ud83d"], ids=["bytes", "escape"])
def test_half_a_character_costs_only_itself(home, damage):  # noqa: F811
    session = home.session()
    row = json.dumps({"type": "user", "uuid": "0a", "parentUuid": None, "sessionId": session.id, "timestamp": session.now(),
                      "origin": {"kind": "human"}, "message": {"role": "user", "content": "Plant HALF beans"}})
    session.main.raw(row.encode().replace(b"HALF", damage))
    session.main.parent = "0a"
    session.main.reply("Planted.")
    scan = library.scan()
    assert [(result.status, result.error) for result in scan.results] == [("new", "")]
    stood = model.derive(record.load(stored(session.id) / paths.RECORD_NAME))
    assert re.search("\\| Plant \ufffd+ beans", digest.build(stood, facts.compute(stood)).text.encode().decode())
    assert library.index(db.search, "beans") and library.index(db.search, "Planted")


@pytest.mark.parametrize("made", [
    pytest.param(call("Bash", command=["ls", "-l"]), id="list_for_text"),
    pytest.param(call("Edit", file_path="/work/garden/a.py", old_string=7, new_string="beans"), id="number_for_text"),
    pytest.param(call("Write", file_path=["a"], content=None), id="list_for_path"), pytest.param({"type": "text", "text": None}, id="no_text"),
    pytest.param({"type": "tool_use", "id": None, "name": 3, "input": "ls"}, id="nothing_right")])
def test_a_malformed_call_costs_only_itself(home, made):  # noqa: F811
    session = home.session(requests=False)
    session.main.prompt("Look around")
    session.main.reply("I will look.", made)
    if isinstance(made, sessions.Call):
        session.main.result(made, "InputValidationError", error=True)
    session.main.reply("That was no valid call.")
    scan = library.scan()
    assert [(result.status, result.error) for result in scan.results] == [("new", "")]
    stood = model.derive(record.load(stored(session.id) / paths.RECORD_NAME))
    told = digest.build(stood, facts.compute(stood)).text
    assert "| Look around" in told and "| I will look." in told and "| That was no valid call." in told


@pytest.mark.parametrize("name", ["ja_JP.eucJP", "ja_JP.SJIS", "zh_CN.GBK", "fr_FR.ISO8859-1", "C"])
def test_a_transcript_is_read_as_utf_8_in_every_locale(shell, name):
    words = "Le café est à côté du thé, 茶馆"
    session = shell.session("/work/garden", words, "D'accord, à bientôt.")
    done = shell("process", env={"LC_ALL": name, "LANG": name})
    assert done.code == 0 and "Recorded 1 session" in done.out
    directory, = shell.chronicle.glob(f"sessions/*/{session.id}")
    assert words in (directory / paths.DETAIL_NAME).read_text("utf-8")
    asked, = shell.claude.calls
    assert f"| {words}" in asked["prompt"] and "| D'accord, à bientôt." in asked["prompt"]


@pytest.mark.parametrize("where", ["output", "prompt"])  # a prompt can come out of a pipe
def test_a_page_with_nul_characters_is_still_text(main, tell, tmp_path, where):
    main.prompt("Count these: " + ("beans.txt\0peas.txt\0" if where == "prompt" else "all files"))
    made, = main.reply(call("Bash", command="find . -print0"))
    main.result(made, "beans.txt\0peas.txt\0")
    main.reply("Two.")
    told = tell()
    assert "beans.txt" in told.page and "peas.txt" in told.page
    assert b"\0" not in (tmp_path / "out" / paths.DETAIL_NAME).read_bytes() and "\0" not in told.digest


# --- Search ---

@pytest.mark.parametrize("words", ['print("grand total", total)', r're.sub(r"\d+", "", name)', "print('it is')", "sum(rows)\nprint"])
def test_a_command_is_found_by_text_with_quotes_and_backslashes(home, words):  # noqa: F811
    command = "python3 - <<'EOF'\n" + "# " + "count the beds " * 20 + "\nrows = load()\ntotal = sum(rows)\nprint(\"grand total\", total)\n" \
        "name = re.sub(r\"\\d+\", \"\", name)\nprint('it is')\nEOF"
    session = home.session()
    session.main.prompt("Add it up")
    session.main.result(session.main.reply(call("Bash", command=command))[0], "ok")
    session.main.reply("Done.")
    library.scan()
    hit, = library.index(db.search, words)
    assert (hit.kind, hit.session_id) == ("command", session.id)


def test_a_session_that_another_one_started_names_it(main, tell):
    main.note("derived-from", v=1, sessions=[{"type": "session", "id": main.session.id, "via": "compact"},
                                             {"type": "session", "id": "0f7e2c1a-aaaa-4bbb-8ccc-123456789abc", "via": "subprocess"}])
    main.prompt("Count the beds")
    main.reply("Four.")
    told = tell()
    assert told.facts["origins"] == {"0f7e2c1a-aaaa-4bbb-8ccc-123456789abc": "subprocess"} and told.facts["prompts"] == 1
    assert "<code>0f7e2c1a-aaaa-4bbb-8ccc-123456789abc</code> (subprocess)" in told.page and "BRANCH" not in told.digest
