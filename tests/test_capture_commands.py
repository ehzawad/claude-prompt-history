"""What commands show of files that hold secrets, in the many ways that a shell and code have."""
import time

import pytest

from chronicle import sensitive

SHOWN = "PIN=crocus\nBED=north"


def output(command: str, text: str) -> str:
    """What is kept of the output of a command."""
    how = sensitive.shows({"command": command})
    return sensitive.masked_text(text, how, []) if how else text


@pytest.mark.parametrize("command", [
    # Programs that print a file.
    "python3 -m json.tool credentials.json", "python3 -m json.tool < credentials.json", "python3 -m json.tool --indent 2 credentials.json",
    "cp .env /dev/stdout", "tar xOf beds.tar .env", "curl -s file://$PWD/.env", "ansible-vault decrypt --output - beds.yml",
    "ansible-vault decrypt --output=- beds.yml", "type .env", "Get-Content .env", "script -c 'cat .env'", "cat .dev.vars",
    "deno eval 'console.log(Deno.readTextFileSync(\".env\"))'", "docker compose --env-file .env config", "docker-compose --env-file .env config",
    "docker compose --env-file .env -f beds.yaml config --format json",
    # Paths that a variable or a pattern completes.
    'cat ".env.$STAGE"', "cat .env.$STAGE", 'cat ".env.${STAGE:-dev}"', "cat .env?", "F=${F:-.env}; cat $F", 'cat "${F:-.env}"',
    'show() { cat "$1"; }; show .env', "cp .env beds.txt; cat beds.txt", "cat .env > beds.txt; cat beds.txt",
    # The settings of a file in the environment of a shell or of code.
    "eval $(cat .env); echo $PIN", 'eval "$(cat .env)"; echo $PIN', "eval $(grep -v '^#' .env); printenv PIN", "dotenv -e .env -- printenv PIN",
    "npx dotenv -e .env -- printenv PIN", "dotenv -f .env run -- printenv PIN", "sops exec-env secrets.yaml 'echo $PIN'", "set -x; source .env",
    "bash -xc 'source .env'", "set -x; . ./.env; set +x", "cat <<EOF\n$(cat .env)\nEOF", "source .env; cat <<EOF\nIt is $PIN\nEOF",
    "node -e \"require('dotenv').config(); console.log(process.env.PIN)\"", "node -r dotenv/config -e 'console.log(process.env.PIN)'",
    "python3 -c \"from dotenv import load_dotenv; load_dotenv(); import os; print(os.environ['PIN'])\"",
    "python3 -c 'from dotenv import dotenv_values; print(dotenv_values())'",
    "python3 - <<'EOF'\nfor p in ['.env', 'beds.md']:\n    print(open(p).read())\nEOF",
    "python3 - <<'EOF'\nfor p in Path('.').glob('.env*'):\n    print(p.read_text())\nEOF"])
def test_what_a_command_shows_of_a_file_of_secrets_is_masked(command):
    assert "crocus" not in output(command, SHOWN)


@pytest.mark.parametrize("command", [
    # A single value has no name before it.
    "eval $(cat .env); echo $PIN", "docker compose --env-file .env config", "python3 -m json.tool credentials.json", "dotenv -e .env -- printenv PIN",
    "node -e \"require('dotenv').config(); console.log(process.env.PIN)\"", "python3 -c \"import json; print(json.load(open('credentials.json'))['pin'])\"",
    "python3 -c \"from dotenv import load_dotenv; load_dotenv(); import os; pin = os.environ['PIN']; print(pin)\""])
def test_a_single_value_that_a_command_shows_is_masked(command):
    assert "crocus" not in output(command, "crocus")


@pytest.mark.parametrize("command", [
    "dd if=/dev/zero of=.env count=1", "dd if=.env of=beds.env", "diff -q .env .env.local", "grep -q PIN .env; ls beds", "cmp --quiet .env .env.local",
    "docker compose --env-file .env config -q", "docker compose --env-file .env config --services", "docker compose --env-file .env up -d",
    "eval $(cat .env); make beds", "set -x; make beds; source beds.sh", "python3 -m json.tool beds.json", "cp .env /srv/.env", "cp .env beds.txt; cat beds.md",
    "cat .env > beds.txt; ls", "dotenv -e .env -- make beds", "cat <<EOF\n$(cat beds.md)\nEOF", "cat <<'EOF' > notes.md\n$(cat .env)\nEOF",
    'show() { cat "$1"; }; show beds.md', "cat beds.$STAGE", "node -e \"require('dotenv').config(); start()\" beds.js && ls"])
def test_a_command_that_shows_no_secret_keeps_its_output(command):
    assert output(command, SHOWN) == SHOWN


@pytest.mark.parametrize("command", [
    "X=$X$X;" * 5_000 + "echo $X > .env", "${A:-" * 20_000 + " > .env", "echo ${A:-b} > .env;" * 3_000, "f() { cat $1; }; f .env; " * 2_000, "mv a .env; " * 5_000,
    "dotenv set a b " * 5_000, "dotenv " * 20_000 + "set", "".join(f"A{n}=$A{n + 1};" for n in range(1_000)) + "echo $A0 > .env", "docker compose " * 10_000 + "--env-file .env config",
    "python3 - <<'EOF'\n" + "p = f(" * 3_000 + "'.env'\nopen(p, 'w').write('a')\nEOF", "python3 - <<'EOF'\n" + "def f(a):\n  open(a, 'w').write(b)\n" * 2_000 + "f('.env', 'abc')\nEOF",
    "python3 -c \"" + "a = environ;print(a);" * 5_000 + "open('.env')\"", "set -x; source .env; " * 5_000, "cp .env a; cat a; " * 3_000])
def test_no_command_is_slow(command):
    start = time.process_time()
    sensitive.shows({"command": command})
    sensitive.Sensitive().mask({"command": command}, [])
    assert time.process_time() - start < 3
