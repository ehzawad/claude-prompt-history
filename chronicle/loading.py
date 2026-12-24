"""Ctrl-C while the program still loads ends it at once.

The exception that Python raises for it could be lost in the import system, or end as a traceback.
"""
from __future__ import annotations

import os
import signal
import sys


def begin() -> None:
    if signal.getsignal(signal.SIGINT) is signal.default_int_handler:  # else whoever started the program wants no Ctrl-C
        signal.signal(signal.SIGINT, _end)


def over() -> None:
    if signal.getsignal(signal.SIGINT) is _end:
        signal.signal(signal.SIGINT, signal.default_int_handler)


def _end(*_) -> None:
    if sys.argv[1:2] == ["finish-install"]:
        os.write(2, b"Interrupted.\nNothing was changed.\n")
    os._exit(130)
