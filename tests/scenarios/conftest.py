"""Fixtures of the scenarios."""
import pytest

from tests.scenarios.person import Person


@pytest.fixture
def newcomer(tmp_path):
    """Somebody who has Claude Code and no Chronicle yet."""
    person = Person(tmp_path)
    yield person
    person.shut_down()


@pytest.fixture
def person(newcomer):
    """Somebody who has installed Chronicle, without the background service."""
    newcomer.installs()
    return newcomer
