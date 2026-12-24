"""What is a secret: whether a name names one, and whether a text looks like one.

Neither is certain alone. `password` is a sure name, so any word under it counts; `cache_key` is none; under `sort_key`
or `auth` only random characters count.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from functools import lru_cache

# --- Names ---

PASSWORD, KEY, WORD, MAYBE = "password", "key", "word", "maybe"  # from sure to unsure
AUTHORIZATION, COOKIE, LOGIN = "authorization", "cookie", "login"  # what they hold has parts
SIGNATURE = "signature"  # of an address: whoever has it may read what is there

_PARTS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
# What may stand behind the word that says what a name holds: API_KEY_2, passwordProd, client-key-data.
_ADDED = frozenset(
    "v data value str string text raw plain base old new prod production dev staging test live sandbox default primary"
    " secondary current previous backup local".split())
_PASSWORDS = re.compile(
    r".*(?:passwor[dt]|passwd|passphrase|passcode)|(?:.*[^aeiou])?pwd|pw|masterauth|psk"
    r"|(?:admin|db|my|pg|require|root|smtp|sql|ssh|user|(?:src|dest)?(?:key|store))pass")
_TOKENS = re.compile(
    r"(access|api|app|auth|bearer|bot|client|csrf|db|id|jwt|personal|refresh|session|user|xsrf)?"
    r"(?:secret|token|cred(?:ential)?)")
_KEYS = re.compile(
    r"(?:access|account|api|app|auth|client|encryption|functions?|hmac|master|private|secret|service|shared|signing|ssh"
    r"|subscription)key")
_ACCOUNTS = frozenset(
    "admin auth become bind database db default email ftp http imap key keystore login mail mongo mysql pg redis root smtp ssh store"
    " sudo user".split())
# Before "key" or "token": what is looked up, sorted or counted by, not what opens a door.
_ORDINARY = frozenset(
    "alt arrow bos cache child cls column composite continuation count ctrl current cursor dedup dedupe dict end eos"
    " field file first foreign group hash hot i18n idempotency index input is item job last lock locale lookup map mask"
    " max message meta min natural next node num object on output pad page parent partition path prefix press previous"
    " primary progress prompt pub public query queue registry resume route row s3 sep shift shortcut sort special start"
    " stop storage sub surrogate sync tab tag task total translation unexpected unique unk".split())


@lru_cache(8192)
def kind_of(name: str) -> str | None:
    """How sure it is that `name` holds a secret: DB_PASSWORD and apiKey do, tokenizer and primary_key do not."""
    words = [word.lower() for word in _PARTS.findall(name)]
    if words[:1] == ["identified"]:  # by, in SQL
        return PASSWORD
    if len(name) > 24 and looks_random(name):  # an id that ends in "Pw"
        return None
    while len(words) > 1 and (words[-1].isdigit() or words[-1] in _ADDED):
        words.pop()
    last, before = words[-1] if words else "", words[-2] if len(words) > 1 else ""
    plural = last.endswith("s") and not last.endswith("ss")
    last = last[:-1] if plural else last
    marked = name.isupper() or name.startswith("--")  # as in the environment or a command
    if last in (AUTHORIZATION, COOKIE, LOGIN):
        return last
    if name.lower() in ("log in", "sign in"):
        return LOGIN
    if words in (["http", "only"], ["same", "site"]):  # a field that only the cookies of a browser have
        return COOKIE
    if last == SIGNATURE:
        return SIGNATURE if before in ("amz", "goog") else None
    if _PASSWORDS.fullmatch(last):
        return PASSWORD
    if last == "pass":
        return PASSWORD if name == "--pass" or before and (marked or before in _ACCOUNTS) else MAYBE if before else WORD
    if last == "pat":  # a personal access token
        return KEY if name.isupper() and before in ("access", "azure", "ext", "gh", "git", "github", "gitlab") else None
    if last == "auth":
        return None if before == "o" else KEY if name.isupper() and before else MAYBE
    if before in _ORDINARY:
        return None
    if token := _TOKENS.fullmatch(last):
        if plural and not (before and marked):
            return MAYBE
        return KEY if before or marked or token[1] else WORD
    if _KEYS.fullmatch(last) or last == "key" and _KEYS.fullmatch(before + last):
        return KEY
    return MAYBE if last == "key" and (before or marked) else None


def is_plural(name: str) -> bool:
    return name.rstrip("0123456789_-")[-1:] in ("s", "S")


# --- Values ---

# How much a text looks like a secret: any word; with digits or special characters; not even a name of code; random.
NOTHING, ANY, MIXED, ODD, RANDOM = range(5)
SHORTEST = 4  # characters of a secret that is recognised by its name or its place
_LEAST = {PASSWORD: ANY, KEY: ANY, WORD: MIXED, MAYBE: RANDOM, SIGNATURE: RANDOM}

# What stands in the place of a value: a variable, a gap to fill in, a pattern, the name of a type.
_PLACEHOLDER = re.compile(
    r"(?i)[<{\[]|\$(?:[a-z_]\w*[\])}]?$|\W|$)|%(?![0-9a-f]{2})|--|\*\*|\?+$|[&*][a-z_-]+$"
    r"|.*(?:&lt;|[$#]\{|\{[a-z_][^{}]*\}|\{\d?\}|\{\{|<[a-z_ -]+>|\*\*\*|xxxx|\[redacted)"
    r"|.*(?:\[[a-z0-9^]+-|\(\?[:=!<]|\\[dswb][+*{)|]|\\[$.(\[]|\\[nrt].)|/(?:\^|.*[\\\[(+*{|]).*/[dgimsuvy]*$"
    r"|.{0,24}(?:\.\.\.|\u2026).{0,12}$"
    r"|(?:none|null|nil|undefined|unset|empty|true|false|yes|no|optional|required|missing|invalid|disabled|enabled"
    r"|example|placeholder|redacted|hidden|values?\d*|string|str|text|varchar|char|bytes?|buffer|blob|bool|boolean"
    r"|int|integer|float|double|number|any|object|function|symbol|unknown|never|void|change[_-]?me|to[_-]?do|latest"
    r"|(?:hashed|salted|encrypted)(?:&\w+)?)[!?\d]*$"
    r"|your[_-]|my[_-](?:\w+[_-])*(?:secret|password|token|key)$")
# What has a form of its own: numbers, versions, times, colours, other kinds of address, escaped characters.
_DATA = re.compile(
    r"(?i)[-+]?(?:0x[0-9a-f_]{1,16}|0b[01_]+|0o[0-7]+|[\d_]*\.?\d+e[-+]?\d+)"
    r"|[~^<>= ]{0,3}v?\d+(?:\.\d+)+(?:[-+.]?[a-z][\w.+-]*)?|\d{4}-\d\d-\d\d(?:[t ]\d\d:\d\d.*)?|#[0-9a-f]{3,8}"
    r"|(?:[a-z\d]-[a-z\d])+|(?:arn|blob|data|file|magnet|mailto|urn):.*|(?:\\u[0-9a-f]{4}|\\x[0-9a-f]{2})+")
_OPERATORS = re.compile(r"^(?:!|&|\*|\+|~|\.\.\.)+(?=[A-Za-z_$])")
_CODE = re.compile(
    r"[A-Za-z_$][\w$]*(?:(?:(?:[?!]?\.|::?|->)[A-Za-z_$][\w$]*|\[[^\[\]]*\])+(?:\([^()]*\)?)?|\([^()]*\)|=+[^=].*)[,;:]?")
_IDENTIFIER = re.compile(r"[A-Za-z_$][\w$]*")
_SYNTAX = re.compile(r"[()\[\]{}|<>\\;*]|\$[A-Za-z_]")
_CALL = re.compile(r"[A-Za-z_][\w.]*(?:\(.*\)|\[.*\]|<.*>)")  # next_token(), rows[2], list[str]
_NAME_OF_SECRET = re.compile(r"[A-Z0-9_]+|[a-z0-9_]+|[A-Za-z][a-z]+(?:[A-Z][a-z]+|API)*\d{0,2}")
_CHOSEN = re.compile(r"(?i)[a-z](?<!_)\d{3,}$|^[a-z]*(?:passwor[dt]|passwd|pwd?)\d+$")
_TAILS = frozenset(
    "here name id hash str field input type file path env var label error hint url schema model param arg ref".split())
_FILE = re.compile(
    r"(?i)/[^/]*\.[a-z]{1,5}(?::\d+)*$|[\w@.-]+\.(?:pem|key|crt|cer|der|p8|p12|pfx|jks|json|ya?ml|toml|ini|txt|env|conf"
    r"|pub|asc|gpg|py|js|ts|go|rb|sh|html?|md|xml|csv|log)$")
_PATH_START = re.compile(r"@?(?:~\w*/|\.\.?/|[A-Za-z]:\\)|@/")
_NAMELIKE = re.compile(r"[\w.:@#/|=-]+")
_WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+")
_UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_CHECKSUM = re.compile(r"(?:[a-z0-9]+[:-])?[0-9a-f]+")
_SPECIAL = re.compile(r"[A-Za-z0-9][!$%^&*~][A-Za-z0-9]")
_TECHNICAL = re.compile(
    r"(?i)(?<![a-z0-9])(?:sha|md|base|utf|argon|pbkdf|aes|rsa|ed|es|hs|rs|int|uint|float|oauth|step|part|line|page)"
    r"-?\d+\w{0,3}(?![a-z0-9])")

# Words of a sentence that tells about a password instead of being one: what it is about, and what it says of it.
_ABOUT = re.compile(
    r"(?i)\b(?:pass(?:words?|phrases?|codes?)|credentials?|tokens?|secrets?|(?:api|access|private|secret) keys?"
    r"|(?:log|sign)(?:ged)?[ -]?(?:in|on|out|up)|username|passwort|kennwort|mot de passe|contrase\u00f1a|senha|wachtwoord)\b"
    r"|\u043f\u0430\u0440\u043e\u043b|\u5bc6\u7801|\u5bc6\u78bc|\u30d1\u30b9\u30ef\u30fc\u30c9|\ube44\ubc00\ubc88\ud638")
_SAYS = re.compile(
    r"(?i)\b(?:enter|your|please|must|requires?d?|invalid|incorrect|wrong|missing|characters?|choose|forgot|reset"
    r"|confirm|minimum|at least|optional|cannot|should|here|expired|change (?:me|this)"
    r"|not (?:\w+ )?(?:found|set|match|allowed|valid|specified)"
    r"|too (?:short|long|weak|common)|fields?|does not|do not|don't|goes)\b")
# Names of what somebody chose, perhaps some words. A token or the key of an API is given, and has no spaces.
_FREE = re.compile(r"(?i)pass|pwd|pw$|secret|encrypt|sign|master|hmac")
_SENTENCE = re.compile(r"[A-Z][a-z]*(?: \S+){3,}[.!?]")
_FAULT = re.compile(r"(?i)invalid|missing|wrong|expired|incorrect|weak|bad|forgot|empty|unknown|error")


def is_secret(name: str, value: str, least: int = ANY) -> bool:
    """Whether `value`, found where the value of `name` stands, is a secret.

    `least` is how much it must look like one because of the place: ANY where nothing but a value can stand, MIXED where
    a word may stand too, ODD where that is mostly code, RANDOM where it is only likely to be about the name.
    """
    kind = kind_of(name)
    if kind not in _LEAST:
        return False
    look = _look(value, sure=least == ANY)
    if any(map(str.isspace, value)):
        return look == least and kind != MAYBE and not _is_told(name, value)
    if kind != PASSWORD and (look == ANY and (len(value) < 8 or value.isdigit() or _CODE.fullmatch(value))
                             or look < RANDOM and _repeats(name, value)):
        return False
    if kind == MAYBE and not name.isupper() and (_UUID.fullmatch(value) or _CHECKSUM.fullmatch(value)):
        return False
    return look >= max(least, _LEAST[kind])


def is_credential(value: str, least: int = RANDOM) -> bool:
    """Whether a text without a name, as in a header or an address, is a secret."""
    return _look(value, sure=True) >= least


def is_secret_alone(name: str, value: str) -> bool:
    """Whether a value from a file of secrets is one wherever it stands, without its name beside it."""
    if len(value) < 8:
        return False
    if kind_of(name) in (PASSWORD, KEY, WORD):
        return is_secret(name, value, MIXED)
    return is_credential(value) and not _UUID.fullmatch(value) and not _CHECKSUM.fullmatch(value)


def is_placeholder(value: str) -> bool:
    return bool(_PLACEHOLDER.match(value))


def _look(value: str, sure: bool) -> int:
    """How much `value` looks like a secret. `sure`: nothing but a value stands there, and no expression of code."""
    value = value[:200]
    if len(value) < SHORTEST or value != value.strip() or _PLACEHOLDER.match(value) or _DATA.fullmatch(value):
        return NOTHING
    if _CALL.fullmatch(value) or _names_secret(value.rstrip(":!")) or value[-1] == "=" and _is_name(value.rstrip("=")):
        return NOTHING
    if not sure:
        value = _OPERATORS.sub("", value)
        if _SYNTAX.search(value) and not _is_strong(value):
            return NOTHING
    digits = any(map(str.isdigit, _TECHNICAL.sub("", value)))
    if _is_path(value, sure) or _CODE.fullmatch(value) and not (sure and _is_chosen(value)):
        return NOTHING
    if any(map(str.isspace, value)):
        return ANY if sure else NOTHING
    if looks_random(value):
        return RANDOM
    if len(value) < 6 or not any(map(str.isalpha, value)) or not (digits or _SPECIAL.search(value)):
        return ANY
    return ODD if digits and not _IDENTIFIER.fullmatch(value) else MIXED


def _is_chosen(value: str) -> bool:
    """Whether a text that could be code, as Trail.Mix, is not about secrets, as row.password2 and config.api_key are."""
    return not _tells_of_secrets(value) or bool(_CHOSEN.search(value)) or looks_random(value.rstrip(",;:"))


def _is_strong(value: str) -> bool:
    """Whether special characters are those of a password and not of code: aB3$kL9xZ!q, but not List[Row2]."""
    if len(value) < 8 or not value.isascii() or _is_name(re.sub(r"\W+", "-", value).strip("-")):
        return False
    return bool(re.search(r"[A-Za-z]\d[A-Za-z]", value)) or all(
        any(map(kind, value)) for kind in (str.isupper, str.islower, str.isdigit))


def looks_random(text: str) -> bool:
    """Long, mixed characters that no person would choose as a name."""
    if len(text) < 12 or not any(map(str.isalpha, text)) or text.islower() and not any(map(str.isdigit, text)):
        return False
    return _entropy(text) >= 3 and not _is_name(text)


def _entropy(text: str) -> float:
    size = len(text)
    return -sum(n / size * math.log2(n / size) for n in Counter(text).values())


def _is_name(text: str) -> bool:
    """Whether a text is made of words and short numbers: garden-beds-2031, src/app.py, primaryButton2."""
    text = _UUID.sub("", text.strip("\"'`"))
    words = _WORDS.findall(text)
    return (bool(_NAMELIKE.fullmatch(text)) and not re.search(r"\d{6}", text)
            and sum(map(len, words)) >= 3 * len(words) and len(re.findall(r"\d[A-Za-z]", text)) < 2)


def _names_secret(value: str) -> bool:
    """Whether a text is itself the name of a secret: DB_PASSWORD, secretStr, NEW_PASSWORD_HERE, but not password123."""
    if not _NAME_OF_SECRET.fullmatch(value) or _CHOSEN.search(value):
        return False
    words = [word.lower() for word in _PARTS.findall(value)]
    while len(words) > 1 and words[-1] in _TAILS:
        words.pop()
    return bool(kind_of("_".join(words)))


def _repeats(name: str, value: str) -> bool:
    """Whether a value only says the name again, as constants do: USE_CREDENTIALS = "use-credentials"."""
    said = re.sub(r"\W|_", "", value).lower()
    own = re.sub(r"\W|_", "", name).lower()
    return said == own or said.isalpha() and said in own or _names_secret(value.replace("-", "_"))


def _is_path(value: str, sure: bool) -> bool:
    if _PATH_START.match(value) or "://" in value or _FILE.search(value):
        return True
    parts = value.strip("/").split("/")
    if value.startswith("/") and _is_name(parts[0]):
        return True
    if not sure:
        return len(parts) > 1 and all(part.isdigit() or _is_name(part) for part in parts)
    return len(parts) > 2 and _is_name(parts[0]) and _is_name(parts[-1]) and _tells_of_secrets(value)


def _tells_of_secrets(value: str) -> bool:
    """Whether a text is about secrets, as config.api_key and login.password are, and so none itself."""
    return "(" in value or any(map(kind_of, re.findall(r"\w+", value)))


def _is_told(name: str, value: str) -> bool:
    """Whether words under the name of a secret tell about it. In the environment they mostly are the secret itself."""
    about, says = _ABOUT.search(value), _SAYS.search(value)
    is_free = kind_of(name) == PASSWORD or _FREE.search(name)
    if name.isupper() and not _FAULT.search(name):
        return bool(about and says) if is_free else bool(about or says)
    return bool(not is_free or about or says or _SENTENCE.fullmatch(value) or _FAULT.search(name))
