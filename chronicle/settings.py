"""User settings: `config.json` in Chronicle's home, checked against a fixed list."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass

from . import paths

EFFORTS = ("low", "medium", "high", "xhigh", "max")


@dataclass(frozen=True)
class Setting:
    default: object
    help: str
    allowed: str = "true or false, without quotes"  # in the file


SETTINGS = {
    "summaries": Setting(False, "write summaries automatically, using your Claude plan"),
    "model": Setting("sonnet", "model for summaries", 'the name of a model, such as "sonnet"'),
    "effort": Setting("medium", "effort for summaries: " + ", ".join(EFFORTS), "one of " + ", ".join(EFFORTS)),
    "daily_cap": Setting(40, "most automatic Claude calls in one day", "a whole number of 0 or more, without quotes"),
    "api_key_billing": Setting(False, "let Claude calls bill an API key from the environment"),
    "session_titles": Setting(False, "show Claude the titles of recent sessions when one starts"),
    "skip_projects": Setting([], "projects to leave out: folders with all that is in them, or words in the names of folders. A session that was "
                             "ever in one is not sent to Claude", 'a list in brackets, such as ["garden"]'),
}

# What 0.12 and older versions kept in the same file and this one has no use for.
OLD_NAMES = {"processing_mode", "concurrency", "poll_interval_seconds", "quiet_minutes", "scan_interval_minutes", "max_retries",
             "fallback_model"}

# Together in one file these are not a choice of the user: up to 0.8.9 the first run wrote them by itself.
_WRITTEN_BY_0_8 = {"model": "opus", "fallback_model": "sonnet", "max_retries": 3}


class SettingsError(ValueError):
    """The settings file or a new value cannot be used; the message says why."""


class WrongValue(SettingsError):
    """One value cannot be used, wherever it comes from."""


def load() -> dict:
    """Every setting with its value. Raises SettingsError if the file is unusable."""
    values = {name: setting.default for name, setting in SETTINGS.items()}
    try:
        return values | {name: _check(name, value) for name, value in _read().items() if name in SETTINGS and value is not None}
    except WrongValue as error:
        raise SettingsError(f"{error}. The wrong value is in {paths.config_file()}.") from error


def parse(name: str, text: str) -> object:
    """Turn what the user typed into a value for `name`."""
    if name not in SETTINGS:
        raise SettingsError(f"unknown setting {name!r}; known: {', '.join(SETTINGS)}")
    default = SETTINGS[name].default
    word = text.strip()
    if isinstance(default, bool):
        if word.lower() in ("on", "true", "yes", "1"):
            return True
        if word.lower() in ("off", "false", "no", "0"):
            return False
        raise SettingsError(f"{name} is on or off, not {text!r}")
    if isinstance(default, int):
        try:
            return _check(name, int(word))
        except ValueError as error:
            raise SettingsError(f"{name} is a whole number of 0 or more, not {text!r}") from error
    if isinstance(default, list):
        parts = filter(None, map(str.strip, word.split(",")))
        return [os.path.normpath(paths.absolute(part)) if re.match(r"\.\.?(/|$)", part) else part for part in parts]  # as a shell reads it
    return _check(name, word)


def save(name: str, value: object) -> None:
    """Store one setting. Keys this version does not know are kept."""
    if name not in SETTINGS:
        raise SettingsError(f"unknown setting {name!r}; known: {', '.join(SETTINGS)}")
    content = _read()
    content[name] = _check(name, value)
    paths.make_dir(paths.home())
    paths.write_atomic(paths.config_file(), json.dumps(content, indent=2, ensure_ascii=False) + "\n")


def _read() -> dict:
    file = paths.config_file()
    try:
        content = json.loads(file.read_text("utf-8-sig"))  # some editors begin a file with a byte order mark
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise SettingsError(f"cannot read {file}: {error}. Repair the file or delete it.") from error
    if not isinstance(content, dict):
        raise SettingsError(f"{file} must hold a JSON object. Repair the file or delete it.")
    if _WRITTEN_BY_0_8.items() <= content.items():
        return {name: value for name, value in content.items() if name not in _WRITTEN_BY_0_8}
    return content


def _check(name: str, value: object) -> object:
    default = SETTINGS[name].default
    if isinstance(default, list):
        good = isinstance(value, list) and all(isinstance(item, str) for item in value)
    elif isinstance(default, str):
        good = isinstance(value, str) and value.strip() != "" and not value.startswith("-")
    else:
        good = type(value) is type(default)
    if name == "effort":
        good = value in EFFORTS
    if name == "daily_cap":
        good = good and value >= 0
    if not good:
        raise WrongValue(f"{name} cannot be {value!r}, only {SETTINGS[name].allowed}")
    return value
