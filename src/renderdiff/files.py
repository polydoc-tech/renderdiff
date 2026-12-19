"""Writing a file without following a symlink planted in its place."""

import os
import pathlib
import secrets
from collections.abc import Iterable

from .model import HarnessError


def replace(path: pathlib.Path, parts: Iterable[bytes]) -> None:
    """parts written to a new file next to path, then moved over path. A failure leaves the old
    file whole.

    O_EXCL refuses a name that exists, a planted symlink included, and the move replaces a
    symlink at path rather than writing through it, so the bytes never land in another file.
    The mode is the usual 0o666 less the umask."""
    tmp = path.with_name(f"{path.name}.{secrets.token_hex(8)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    fd = os.open(tmp, flags, 0o666)
    try:
        with os.fdopen(fd, "wb") as f:
            for part in parts:
                f.write(part)
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def check_directory(path: pathlib.Path, what: str) -> None:
    """Refuses a directory that is a symlink, or lies in one below the current directory: in a
    checkout of untrusted files, a committed symlink could lead the writes anywhere. Above the
    current directory a symlink is the machine's own, such as /tmp on macOS."""
    here = pathlib.Path.cwd()
    absolute = here / path
    below = [p for p in reversed(absolute.parents) if p != here and p.is_relative_to(here)]
    for step in [*below, absolute]:
        if step.is_symlink():
            raise HarnessError(
                f"{what} {path} leads through the symlink {step}; give a path without one"
            )
