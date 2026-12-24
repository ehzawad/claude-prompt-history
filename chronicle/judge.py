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

_PARTS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
# What may stand behind the word that says what a name holds: API_KEY_2, passwordProd, client-key-data.
_ADDED = frozenset(
    "v data value string text raw plain base old new prod production dev staging test live sandbox default primary"
    " secondary current previous backup local".split())
_PASSWORDS = re.compile(
    r".*(?:passwor[dt]|passwd|passphrase|passcode)|(?:.*[^aeiou])?pwd|pw"
    r"|(?:admin|db|my|pg|require|root|smtp|sql|ssh|user)pass")
_TOKENS = re.compile(
    r"(access|api|app|auth|bearer|bot|client|csrf|db|id|jwt|personal|refresh|session|user|xsrf)?"
    r"(?:secret|token|credential)")
_KEYS = re.compile(
    r"(?:access|account|api|app|auth|client|encryption|hmac|master|private|secret|service|shared|signing|ssh)key")
_ACCOUNTS = frozenset(
    "admin auth bind database db email ftp http imap key keystore login mail mongo mysql pg redis root smtp ssh store"
    " user".split())
# Before "key" or "token": what is looked up, sorted or counted by, not what opens a door.
_ORDINARY = frozenset(
    "alt arrow bos cache child cls column composite continuation count ctrl current cursor dedup dedupe dict end eos"
    " field file first foreign group hash hot i18n idempotency index input is item job last lock locale lookup map mask"
    " max message meta min natural next node num object on output pad page parent partition path prefix press previous"
    " primary prompt pub public query queue registry route row s3 sep shift shortcut sort special start stop storage"
    " sub surrogate tab task total translation unique unk".split())


@lru_cache(8192)
def kind_of(name: str) -> str | None:
    """How sure it is that `name` holds a secret: DB_PASSWORD and apiKey do, tokenizer and primary_key do not."""
    words = [word.lower() for word in _PARTS.findall(name)]
    if words[:1] == ["identified"]:  # by, in SQL
        return PASSWORD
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
    if _PASSWORDS.fullmatch(last):
        return PASSWORD
    if last == "pass":
        return PASSWORD if name == "--pass" or before and (marked or before in _ACCOUNTS) else MAYBE if before else WORD
    if last == "auth":
        return KEY if name.isupper() and before else MAYBE
    if before in _ORDINARY:
        return None
    if token := _TOKENS.fullmatch(last):
        if plural and not (before and marked):
            return MAYBE
        return KEY if before or marked or token[1] else WORD
    if _KEYS.fullmatch(last) or last == "key" and _KEYS.fullmatch(before + last):
        return KEY
    return MAYBE if last == "key" and (before or marked) else None


# --- Values ---

NOTHING, ANY, MIXED, RANDOM = range(4)  # how much a text looks like a secret
_LEAST = {PASSWORD: ANY, KEY: ANY, WORD: MIXED, MAYBE: RANDOM}

_PLACEHOLDER = re.compile(
    r"(?i)[$<*?{\[]|%(?![0-9a-f]{2})|--|.*(?:&lt;|\{[a-z_][^{}]*\}|\{\{|<[a-z_ -]+>|\*\*\*|xxxx|\[redacted)"
    r"|.*(?:\[[a-z0-9^]+-|\\[dswb][+*{)|]|\\[$.(\[]|\\[nrt].)"  # patterns and texts of many lines
    r"|\d+\.\d+\w{0,3}$|.{0,24}(?:\.\.\.|\u2026).{0,12}$"
    r"|(?:none|null|undefined|unset|empty|true|false|yes|no|string|str|text|bytes|optional|required|missing|invalid"
    r"|disabled|enabled|change[_-]?me|example|placeholder|redacted|hidden|value)$"
    r"|your[_-]|my[_-](?:\w+[_-])*(?:secret|password|token|key)$")
_CODE = re.compile(r"[A-Za-z_]\w*(?:(?:[?!]?[.:][A-Za-z_]\w*)+(?:\([^()]*\))?|\([^()]*\)|=+[^=].*)")
_NAME_OF_SECRET = re.compile(r"[A-Z0-9_]+|[a-z0-9_]+|[A-Za-z][a-z]+(?:[A-Z][a-z]+|API)*")
_FILE = re.compile(r"/[^/]*\.[A-Za-z]{1,5}(?::\d+)*$")
_NAMELIKE = re.compile(r"[\w.:@#/-]+")
_WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+")
_UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_CHECKSUM = re.compile(r"(?:[a-z0-9]+[:-])?[0-9a-f]+")
_SPECIAL = re.compile(r"[A-Za-z0-9][!$%^&*~][A-Za-z0-9]")
_TECHNICAL = re.compile(
    r"(?i)(?<![a-z0-9])(?:sha|md|base|utf|argon|pbkdf|aes|rsa|ed|es|hs|rs|int|uint|float|oauth|step|part|line|page)"
    r"-?\d+\w{0,3}(?![a-z0-9])")
# Words that tell about a password instead of being one.
_ABOUT = re.compile(
    r"(?i)\b(?:enter|your|passwords?|passphrase|must|required?|invalid|incorrect|wrong|missing|characters?|fields?"
    r"|login|users?|username|please|choose|forgot|reset|confirm|minimum|optional|used|default|this|that|which|when|if"
    r"|is|are|not|cannot|should)\b|[.:?]$")


def is_secret(name: str, value: str, least: int = ANY) -> bool:
    """Whether `value`, found where the value of `name` stands, is a secret.

    `least` is how much it must look like one because of the place: ANY where nothing but a value can stand, MIXED where
    code or a word of a sentence may stand too, RANDOM where that is likely.
    """
    kind = kind_of(name)
    if kind not in _LEAST:
        return False
    look = _look(value, literal=least == ANY)
    if look == ANY and kind != PASSWORD and (
            len(value) < 8 or value.isdigit() or " " in value or _CODE.fullmatch(value)):
        return False
    if kind == MAYBE and not name.isupper() and (_UUID.fullmatch(value) or _CHECKSUM.fullmatch(value)):
        return False
    return look >= max(least, _LEAST[kind])


def is_credential(value: str, least: int = RANDOM) -> bool:
    """Whether a text without a name, as in a header or an address, is a secret."""
    return _look(value, literal=True) >= least


def is_secret_alone(name: str, value: str) -> bool:
    """Whether a value from a file of secrets is one wherever it stands, without its name beside it."""
    if len(value) < 8:
        return False
    if kind_of(name) in (PASSWORD, KEY, WORD):
        return is_secret(name, value, MIXED)
    return is_credential(value) and not _UUID.fullmatch(value) and not _CHECKSUM.fullmatch(value)


def is_placeholder(value: str) -> bool:
    return bool(_PLACEHOLDER.match(value))


def _look(value: str, literal: bool) -> int:
    """How much `value` looks like a secret. `literal`: it is certain not to be an expression of code."""
    value = value[:200]
    if len(value) < 4 or value != value.strip() or _PLACEHOLDER.match(value) or _is_path(value, literal):
        return NOTHING
    if kind_of(value) and _NAME_OF_SECRET.fullmatch(value) or value[-1] == "=" and _is_name(value.rstrip("=")):
        return NOTHING
    digits = any(map(str.isdigit, _TECHNICAL.sub("", value)))
    if _CODE.fullmatch(value) and not (literal and (digits or not _tells_of_secrets(value))):
        return NOTHING
    if any(map(str.isspace, value)):
        return ANY if literal and len(value) <= 100 and not _ABOUT.search(value) else NOTHING
    if looks_random(value):
        return RANDOM
    return MIXED if len(value) >= 6 and any(map(str.isalpha, value)) and (digits or _SPECIAL.search(value)) else ANY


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


def _is_path(value: str, literal: bool) -> bool:
    if value.startswith(("~", "./", "../")) or "://" in value or _FILE.search(value):
        return True
    parts = value.strip("/").split("/")
    return _is_name(parts[0]) and (value.startswith("/") or len(parts) > 2 and _is_name(parts[-1])
                                   and not (literal and not _tells_of_secrets(value)))


def _tells_of_secrets(value: str) -> bool:
    """Whether a text is about secrets, as config.api_key and login.password are, and so none itself."""
    return "(" in value or any(map(kind_of, re.findall(r"\w+", value)))
