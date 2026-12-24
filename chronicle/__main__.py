"""The `chronicle` command."""
from __future__ import annotations

import contextlib
import signal
import sys

from . import links, loading, paths


def main() -> int:
    paths.keep_to_ourselves()
    if sys.argv[1:] == links.TITLES:
        with contextlib.suppress(BaseException):  # a hook that fails would show up in the user's session
            from . import hook
            hook.main()
        return 0
    try:
        from . import cli  # here, because Ctrl-C can come while it loads
        loading.over()
        return cli.main(sys.argv[1:])
    except KeyboardInterrupt:
        return 130
    finally:
        signal.signal(signal.SIGINT, signal.SIG_IGN)  # all is said and done, and Python would show where it was


if __name__ == "__main__":
    raise SystemExit(main())
