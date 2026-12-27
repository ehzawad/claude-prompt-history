"""The README names only commands, settings, files and images that exist."""
import re
import shlex
from pathlib import Path
from xml.etree import ElementTree

import pytest

from chronicle import cli, paths, settings

ROOT = Path(__file__).parent.parent
README = (ROOT / "README.md").read_text()
IMAGES = sorted((ROOT / "images").glob("*.svg"))


def test_commands():
    in_text, in_blocks = re.findall(r"`(chronicle [^`]+)`", README), re.findall("^chronicle .+", README, re.M)
    assert len(in_text) > 10 and len(in_blocks) > 5
    named = [shlex.split(words)[1:] for words in in_text + in_blocks]  # zsh takes a comment that is typed for more words, too
    for name, *rest in named:
        if name.startswith("-"):
            continue
        given = cli.COMMANDS[name].parser(name).parse_args(rest)
        if name == "config" and rest:
            assert given.key in settings.SETTINGS


def test_images():
    assert {f"images/{path.name}" for path in IMAGES} == set(re.findall(r'(?:src|srcset)="([^"]+)"', README))


@pytest.mark.parametrize("path", IMAGES, ids=lambda path: path.stem)
def test_an_image_is_drawn_and_loads_nothing(path):
    drawing = ElementTree.parse(path)
    assert {element.tag.rpartition("}")[2] for element in drawing.iter()} <= {"svg", "title", "style", "clipPath", "g", "rect", "path", "text"}
    assert not re.search(r"https?://(?!www\.w3\.org/2000/svg)|data:|@import", path.read_text())


def test_files():
    shown = README.partition("## Files")[2]
    assert all(name in shown for name in (paths.RECORD_NAME, "detail.html", "summary.md", "summary.json", "files/"))
