"""What one output says about a session, all others say too: `list`, `show`, summary.md, the page and what Claude gets."""
import html
import re

import pytest

from tests.support.sessions import everything
from tests.support.shell import Shell


@pytest.fixture
def shell(tmp_path):
    return Shell(tmp_path)


def said(done) -> str:
    return " ".join((done.out + done.err).split())


def stored(shell, session):
    directory, = shell.chronicle.glob(f"sessions/*/{session.id}")
    return directory


def page(shell, session) -> str:
    """The words of the page that stand there without a script."""
    source = re.sub(r"<(style|script)\b.*?</\1>", "", (stored(shell, session) / "detail.html").read_text(), flags=re.S)
    return " ".join(html.unescape(re.sub(r"<[^>]*>", " ", source)).split())


def test_a_denied_call_is_no_failed_one(shell):
    session = shell.settle(everything(shell.home))
    shell.session("/work/garden", seed=2)
    shell("process", "--no-summaries")
    shell("list")
    assert "Tool calls 29 1 failed 1 denied" in page(shell, session)
    assert "29 tool calls, 1 of them failed, 1 denied |" in (stored(shell, session) / "summary.md").read_text()
    assert "29 tool calls, 1 of them failed, 1 denied" in said(shell("show", session.id))
    compared = shell("show", session.id, "--diff", "which seeds").out
    assert re.search(r"^\* Failed calls +1 +-$", compared, re.M) and re.search(r"^\* Denied calls +1 +-$", compared, re.M)
