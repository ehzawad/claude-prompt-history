"""Which programs a shell command line runs in the end, and which of them can only repeat what others printed."""
from __future__ import annotations

import re
from dataclasses import replace

from .shell import Command, commands

# Programs that run the command behind them: (words between, options that take a value, further words before it).
STARTERS = {
    **dict.fromkeys("builtin bunx caffeinate command doas exec nohup setsid stdbuf time unbuffer".split(), ("", "", 0)),
    **dict.fromkeys("poetry pipenv pdm rye pixi pipx".split(), ("run", "-C --directory -p --project --python -e", 0)),
    **dict.fromkeys("conda mamba micromamba".split(), ("run", "-n --name -p --prefix --cwd", 0)),
    **dict.fromkeys(("docker", "podman", "docker-compose"), (
        "compose container exec run", "-e --env --env-file -f --file -u --user -v --volume -w --workdir --name --network "
        "-p --publish --profile --project-name --entrypoint --platform --mount", 1)),
    **dict.fromkeys(("timeout", "gtimeout"), ("", "-k --kill-after -s --signal", 1)),
    **dict.fromkeys(("uv", "uvx"), (
        "tool run", "-p --python -C --directory --project --with --with-editable --with-requirements --from --extra --group "
        "--only-group --no-group --package --env-file --index --default-index --index-url --extra-index-url --find-links "
        "--config-file --cache-dir --color --exclude-newer --resolution --prerelease", 0)),
    "bun": ("x", "--cwd --filter", 0),
    "bundle": ("exec", "", 0),
    "coverage": ("run", "--rcfile --source --include --omit --context --data-file", 0),
    "env": ("", "-u --unset -C --chdir", 0),
    "nice": ("", "-n --adjustment", 0),
    "npm": ("exec x", "--prefix -w --workspace -p --package", 0),
    "npx": ("", "-p --package -w --workspace", 0),
    "pnpm": ("exec dlx", "-C --dir -F --filter", 0),
    "ssh": ("", "-b -c -D -E -e -F -i -J -L -l -m -o -p -R -S -W", 1),
    "sudo": ("", "-u --user -g --group -D -C -p -h", 0),
    "xargs": ("", "-n -P -I -L -s -d -E -a", 0),
    "yarn": ("exec dlx run", "--cwd", 0),
}
_SHELLS = frozenset(("sh", "bash", "zsh", "dash", "ksh"))
_DEEPEST = 20  # shells that run shells
_PYTHON = re.compile(r"python[\d.]*|pypy3?")

# What says nothing of its own about tests, commits and pushes: programs that read files or ask for text kept elsewhere...
READERS = frozenset(
    "awk bat cat column comm cut diff egrep fgrep fold gawk grep head less more nl rg sed sort strings tac tail tr uniq zcat".split())
# ...and those that find, move or start things. Any other program may be a script that does the work.
QUIET = READERS | frozenset(
    ". : [ basename break case cd chmod chown clear cmp continue cp curl date declare df dirname docker du echo exit false fd "
    "file find for gh git glab hash jq journalctl kill kubectl ln ls lsof md5 md5sum mkdir mktemp mount mv open pgrep pkill "
    "podman popd print printf ps pushd pwd read return rm rmdir rsync scp select seq set shasum sha256sum shift sleep source "
    "stat sysctl tar tee test touch trap tree true type umount uname unset unzip uptime wait wc wget which yq zip".split())

TESTERS = frozenset(("ava", "bats", "ctest", "jest", "mocha", "nox", "phpunit", "py.test", "pytest", "rspec", "tox", "unittest",
                     "vitest"))


def is_tester(word: str) -> bool:
    return word.partition("@")[0] in TESTERS


def is_script(words: list[str]) -> bool:
    """Whether a program may do more than its line says."""
    return bool(words) and words[0] not in QUIET and not words[0].startswith("[[")


def programs(line: str, depth: int = 0) -> list[tuple[list[str], Command]]:
    """What a line runs in the end, behind `timeout 60`, `uv run` or `bash -c`: words and the command they stand in."""
    found = []
    for one in commands(line):
        words = _program(one.words)
        script = " ".join(words[1:]) if words[:1] == ["eval"] else _script(words, one.text)
        if not script or depth == _DEEPEST:
            found.append((words, one))
            continue
        for inner, part in programs(script, depth + 1):
            found.append((inner, replace(part, after=part.after or one.after, decides=part.decides and one.decides,
                                         repeats=part.repeats or one.repeats, redirects=one.redirects + part.redirects)))
    return found


def _script(words: list[str], text: str) -> str:
    """What a shell is told to run, as an argument or as its input, also by a program such as `docker exec box bash`."""
    shell = next((place for place, word in enumerate(words) if word.rsplit("/", 1)[-1] in _SHELLS), len(words))
    for place, word in enumerate(words[shell + 1:], shell + 2):
        if re.fullmatch(r"-[a-zA-Z]*c", word):
            return words[place] if place < len(words) else ""
        if not word.startswith("-"):
            return ""
    return text if shell < len(words) else ""


def _program(words: list[str]) -> list[str]:
    """A command without what only starts it, such as `timeout 60`, `env A=1`, `uv run --python 3.14` or `python -m`."""
    while words:
        name, rest = words[0].rsplit("/", 1)[-1], words[1:]
        if name.startswith("$") or _PYTHON.fullmatch(name):
            if words := _module(rest):
                continue
            if name.startswith("$"):
                return [re.sub(r"\W", "", name).lower(), *rest]  # "$PYTEST" -q
            script = behind_options(rest, "-W -X")
            return [script[0].rsplit("/", 1)[-1], *script[1:]] if script and script[0].endswith(".py") else []
        if name not in STARTERS:
            return [name, *rest]
        if name == "command" and rest[:1] in (["-v"], ["-V"]):
            return []
        between, values, further = STARTERS[name]
        behind = behind_options(rest, values)
        if between and not (behind and (behind[0] in between.split() or is_tester(behind[0]))):
            return [name, *behind]
        while behind and behind[0] in between.split():
            behind = behind_options(behind[1:], values)
        words = behind[further:]
        if name == "ssh":
            return ["eval", *words]
    return []


def _module(words: list[str]) -> list[str]:
    """The module that Python is told to run, with its arguments."""
    values = iter(enumerate(words, 1))
    for place, word in values:
        if match := re.fullmatch(r"-[a-zA-Z]*?m(\w.*)?", word):
            return [match[1], *words[place:]] if match[1] else words[place:]
        if word in ("-W", "-X"):
            next(values, None)
        elif word in ("-c", "-") or not word.startswith("-"):
            break
    return []


def behind_options(words: list[str], values: str) -> list[str]:
    known = values.split()
    while words and (words[0].startswith("-") or re.match(r"\w+=", words[0])):
        if words[0] in ("-m", "--module"):
            return ["python", "-m", *words[1:]]
        words = words[2 if words[0] in known else 1:]
    return words
