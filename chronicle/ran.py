"""What a session ran in a shell: tests, commits and pushes."""
from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import replace

from .bodies import dig, string
from .shell import Command, commands

# Programs that run the command behind them: (words between, options that take a value, further words before it).
_STARTERS = {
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
_GIT_VALUES = "-C -c --git-dir --work-tree --namespace"
_SHELLS = frozenset(("sh", "bash", "zsh", "dash", "ksh"))
_DEEPEST = 20  # shells that run shells
_PYTHON = re.compile(r"python[\d.]*|pypy3?")

_TESTERS = frozenset(("ava", "bats", "ctest", "jest", "mocha", "nox", "phpunit", "py.test", "pytest", "rspec", "tox",
                      "unittest", "vitest"))
_BUILDERS = frozenset((
    "artisan", "bazel", "bun", "cargo", "dart", "deno", "dotnet", "flutter", "go", "gradle", "gradlew", "just", "make",
    "manage.py", "meson", "mix", "mvn", "mvnw", "ninja", "npm", "nx", "playwright", "pnpm", "rails", "rake", "sbt",
    "swift", "task", "turbo", "xcodebuild", "yarn", "zig"))
_TARGET = re.compile(r"(?::[\w:-]*:)?tests?(?:[-:_]\S*|[A-Z]\w*)?|nextest")
_NAMES_NEXT = frozenset(("-C", "-f", "-p", "-scheme", "-target", "--bin", "--package"))  # options before a name, not a target
_ONLY_ASKS = frozenset(("--help", "-h", "--version", "--collect-only", "--co", "--fixtures", "--markers", "--listTests"))

_COUNTED = re.compile(
    r"\b\d+ (?:tests? )?(?:passed|failed|passing|failing|failures?)\b|\b\d+ errors? in [\d.]+ ?s|^test result: "
    r"|^(?:OK|FAILED)\b|^(?:ok|FAIL)\s|^[#ℹ] (?:pass|fail) \d|^\d+ (?:pass|fail)$|\bFailed: +\d|^\*\* TEST (?:SUCCEEDED|FAILED)")
_FAILED = re.compile(
    r"\b[1-9]\d* (?:tests? )?(?:failed|failing|failures?|errors?)\b|^FAIL|^[#ℹ] fail [1-9]|^[1-9]\d* fail$"
    r"|\bFailed: +[1-9]|^\*\* TEST FAILED")
# What pytest prints beside its count: tests that failed, why it stopped, lines of an error, a sign for every test.
_NO_COUNT = re.compile(r"(?:FAILED|ERROR) \S+\.\w+\b|!!!")
_BROKEN = re.compile(r"ERROR \S+\.py\b|E {3,}\S|[.sxX]*[FE][.sxXFE]* +\[ *\d+%\]$")
_ALL_DOTS = re.compile(r"[.sxX]+ +\[100%\]$")

_COMMITTED = re.compile(r"^\[(.+?) (?:\(root-commit\) )?([0-9a-f]{7,40})\] (.*)$", re.M)
_PUSHED = re.compile(r"^ ?[ *+][ \t]*(?:[0-9a-f]+\.{2,3}[0-9a-f]+|\[new (?:branch|tag|reference)\])\s+\S+ -> (\S+)", re.M)
_NOT_PUSHED = re.compile(r"^(?:error|fatal): |rejected\]|^Everything up-to-date", re.M)
_UNKNOWN = re.compile(r"\$(?:\w+|\{.*\}|\(.*\))|`.*`", re.S)  # a text of which the line does not tell a word


def output(call: dict) -> str:
    """The text of a call's result, as the model saw it."""
    return "\n".join(string(part.get("text")) for part in dig(call, "result", "body") or ())


def failed(call: dict) -> bool:
    return bool(dig(call, "result", "error"))


# --- Programs ---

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
                                         redirects=one.redirects + part.redirects)))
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
            script = _behind_options(rest, "-W -X")
            return [script[0].rsplit("/", 1)[-1], *script[1:]] if script and script[0].endswith(".py") else []
        if name not in _STARTERS:
            return [name, *rest]
        if name == "command" and rest[:1] in (["-v"], ["-V"]):
            return []
        between, values, further = _STARTERS[name]
        behind = _behind_options(rest, values)
        if between and not (behind and (behind[0] in between.split() or _is_tester(behind[0]))):
            return [name, *behind]
        while behind and behind[0] in between.split():
            behind = _behind_options(behind[1:], values)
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


def _behind_options(words: list[str], values: str) -> list[str]:
    known = values.split()
    while words and (words[0].startswith("-") or re.match(r"\w+=", words[0])):
        if words[0] in ("-m", "--module"):
            return ["python", "-m", *words[1:]]
        words = words[2 if words[0] in known else 1:]
    return words


def _options(words: list[str], letters: str, names: tuple[str, ...]) -> Iterator[tuple[str, str]]:
    """The options of a git command with their values, and its other arguments as ("", argument)."""
    rest = iter(words)
    for word in rest:
        if word == "--":
            yield from (("", one) for one in rest)
        elif word.startswith("--"):
            name, equals, value = word[2:].partition("=")
            yield name, value if equals or name not in names else next(rest, "")
        elif word.startswith("-") and word != "-":
            for place, letter in enumerate(word[1:], 2):
                if letter in letters:
                    yield letter, word[place:] or next(rest, "")
                    break
                yield letter, ""
        else:
            yield "", word


# --- Tests ---

def tests(calls: list[dict], details: dict[str, dict]) -> list[dict]:
    """Test runs, one entry for each call. `passed` is None when neither the exit code nor the output can tell."""
    found = []
    for line, call in _shell(calls):
        ran = programs(line)
        runs = [place for place, (words, _) in enumerate(ran) if _is_test(words)]
        if not runs:
            continue
        lines = [text.strip() for text in output(call).splitlines()]
        counted = [text for text in lines if _COUNTED.search(text)]
        bad = [text for text in counted if _FAILED.search(text)]
        last = runs[-1]
        while ran[last][1].after == "|" and last + 1 < len(ran):
            last += 1
        more = last + 1 < len(ran)  # something ran after the tests, so a failure may be that of this
        if bad or any(map(_BROKEN.match, lines)) or dig(details.get(call["id"]), "hiddenRunFailure") == "tests":
            passed = False
        elif counted or any(map(_ALL_DOTS.match, lines)):
            passed = more or not failed(call)
        elif failed(call):
            passed = None if more else False
        else:
            is_known = all(ran[place][1].decides for place in runs) and not dig(call, "input", "run_in_background")
            passed = True if is_known else None
        found.append({"call": call["id"], "passed": passed, "said": _said(counted, bad, len(runs))})
    return found


def _is_tester(word: str) -> bool:
    return word.partition("@")[0] in _TESTERS


def _is_test(words: list[str]) -> bool:
    if not words or not _ONLY_ASKS.isdisjoint(words):
        return False
    name, rest = words[0].partition("@")[0], words[1:]
    return _is_tester(name) or name == "node" and "--test" in rest \
        or name in _BUILDERS and (name == "npm" and rest[:1] == ["t"] or any(
            _TARGET.fullmatch(word) for before, word in zip(words, rest) if before not in _NAMES_NEXT))


def _said(counted: list[str], bad: list[str], runs: int) -> str | None:
    """The last count, or every count when the last one does not tell of all runs."""
    if not counted:
        return None
    if runs == 1 and (not bad or counted[-1] in bad):
        return counted[-1][:200]
    counts = [text for text in counted if not _NO_COUNT.match(text)] or counted
    return " · ".join(dict.fromkeys(counts))[:200]


# --- Commits and pushes ---

def commits(calls: list[dict]) -> list[dict]:
    """Commits made. The hash is None when neither the commit nor a log in the same output printed it."""
    found: dict[object, dict] = {}
    for line, call in _shell(calls):
        ran = programs(line)
        made = [(options, one) for words, one in ran if (options := _git(words, "commit")) is not None]
        if not made:
            continue
        text = output(call)
        printed = _COMMITTED.findall(text)
        for branch, name, subject in printed:
            found.setdefault(name, {"hash": name, "branch": branch, "subject": subject, "call": call["id"]})
        files = {place: one.text for _, one in ran if one.text for stream, place in one.redirects if stream == "1"}
        silent = []
        for options, one in made:
            subject = _subject(options, one, files)
            if ("q" in options or "quiet" in options or one.hides("1")) and subject not in {said for *_, said in printed}:
                silent.append((subject, one))
        for subject, one in silent[:max(0, len(made) - len(printed))]:
            logged = subject and re.findall(rf"^[^\w\n]*([0-9a-f]{{7,40}})\b[^\n]*{re.escape(subject)}", text, re.M)
            name = next((name for name in logged or () if name not in found), None)
            if name or not failed(call) or not one.decides:
                found[name or len(found)] = {"hash": name, "branch": None, "subject": subject, "call": call["id"]}
    return list(found.values())


def _git(words: list[str], what: str) -> dict[str, list[str]] | None:
    """The options of a git command, when the words are that command and it is meant."""
    rest = _behind_options(words[1:], _GIT_VALUES) if words[:1] == ["git"] else []
    if rest[:1] != [what]:
        return None
    options: dict[str, list[str]] = {}
    for name, value in _options(rest[1:], *(("mFCct", ("message", "file")) if what == "commit" else ("o", ("repo",)))):
        options.setdefault(name, []).append(value)
    return None if options.keys() & {"help", "h", "dry-run", *(("n", "d", "delete") if what == "push" else ())} else options


def _subject(options: dict[str, list[str]], one: Command, files: dict[str, str]) -> str | None:
    message = next(iter(options.get("m", []) + options.get("message", [])), None)
    if message is None:
        file = next(iter(options.get("F", []) + options.get("file", [])), "")
        message = one.text if file in ("-", "/dev/stdin") else files.get(file, "")
    message = message.strip()
    return None if not message or _UNKNOWN.fullmatch(message) else message.split("\n", 1)[0].strip()


def pushes(calls: list[dict], details: dict[str, dict]) -> list[dict]:
    """Pushes made: the refs that git printed, or what is known of one that printed nothing."""
    found = []
    for line, call in _shell(calls):
        noted = string(dig(details.get(call["id"]), "gitOperation", "push", "branch"))
        made = [(options, one) for words, one in programs(line) if (options := _git(words, "push")) is not None]
        refs = _PUSHED.findall(output(call)) if made else []
        for options, one in made:
            is_quiet = "q" in options or "quiet" in options
            if (is_quiet or one.hides("2") and not refs) and not _NOT_PUSHED.search(output(call)) \
                    and not (failed(call) and one.decides):
                refs.append(noted or _target(options))
        found += [{"ref": ref, "call": call["id"]} for ref in dict.fromkeys(refs or filter(None, [noted]))]
    return found


def _target(options: dict[str, list[str]]) -> str:
    """The branch that the command names: `git push origin HEAD:peas`."""
    named = options.get("", [])[1:]
    branch = named[0].rpartition(":")[2].removeprefix("refs/heads/") if named else ""
    return branch if branch not in ("", "HEAD") and not _UNKNOWN.search(branch) else "branch not printed"


def _shell(calls: list[dict]) -> Iterator[tuple[str, dict]]:
    for call in calls:
        command = string(dig(call["input"], "command"))
        if command and call["result"] and not dig(call, "permission", "denial"):
            yield command, call
