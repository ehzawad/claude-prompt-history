"""No test waits for ever: one that hangs fails where it waits, and its fixtures still end what it started."""
import signal

import pytest

# What a job in the background ignores, all that the tests start would ignore too.
signal.signal(signal.SIGINT, signal.default_int_handler)
signal.signal(signal.SIGHUP, signal.SIG_DFL)
LIMIT = 300  # seconds, several times what the slowest test takes on a busy computer


def _limited():
    def end(*_):
        raise TimeoutError(f"this test took more than {LIMIT} seconds")

    before = signal.signal(signal.SIGALRM, end)
    signal.setitimer(signal.ITIMER_REAL, LIMIT, 10)  # and again, because leaving `with Popen()` waits as well
    try:
        return (yield)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_setup():
    return (yield from _limited())


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call():
    return (yield from _limited())
