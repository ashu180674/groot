"""Reading files out of a folder the user shared, and nothing else."""

import os
import stat
from pathlib import Path

from groot.errors import ToolError

KEY_FILES = frozenset({".pem", ".key", ".p12", ".pfx"})


def read_inside(root: Path, path: Path, limit: int) -> bytes:
    """A file at `path`, relative to `root`, and one byte past `limit` if it is longer.

    Every folder on the way is opened without following a link, so nothing
    outside `root` can be reached, also when it changes while this runs.
    """
    if (
        not path.parts
        or path.is_absolute()
        or any(part.startswith(".") for part in path.parts)
        or path.suffix.lower() in KEY_FILES
    ):
        raise ToolError("Use relative, non-hidden source files inside the configured directory")
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            os.close(directory)
            directory = child
        descriptor = os.open(
            path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory
        )
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ToolError("Expected a regular file without links")
            with os.fdopen(descriptor, "rb", closefd=False) as source:
                return source.read(limit + 1)
        finally:
            os.close(descriptor)
    finally:
        os.close(directory)
