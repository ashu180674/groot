"""Whether the process that left work open in a database is still there to finish it."""

import os


def is_elsewhere(pid: int | None) -> bool:
    """Whether `pid` is another running process.

    A server asks at start, before it has any work of its own, so its own id on
    a row is an old one given out again.
    """
    if pid is None or pid == os.getpid():
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True
