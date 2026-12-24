"""The `chronicle` command."""
from __future__ import annotations

import signal
import sys

from . import paths


def main() -> int:
    paths.keep_to_ourselves()
    try:
        from . import cli  # here, because Ctrl-C can come while it loads
        return cli.main(sys.argv[1:])
    except KeyboardInterrupt:
        return 130
    finally:
        signal.signal(signal.SIGINT, signal.SIG_IGN)  # all is said and done, and Python would show where it was


if __name__ == "__main__":
    raise SystemExit(main())
