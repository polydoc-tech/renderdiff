"""poppler's programs: found once, by absolute path, and run with a time limit."""

import contextlib
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import BinaryIO

from .model import HarnessError, LimitExceeded

PROGRAMS = ("pdfinfo", "pdffonts", "pdftotext", "pdftoppm")
# Seconds a program may take per page it reads. Generous: pdftoppm at 100 dpi takes about
# 0.1 s a page, pdftotext about 0.002 s. A call that runs out is a hang, or a page built to be
# slow.
PAGE_TIMEOUT = 5.0
# Each call gets at least this, so a document of a few pages has time to start.
MIN_CALL_SECONDS = 60.0
# The bytes a program may print about one document, on stdout and stderr together. Form
# XObjects drawn inside each other make a one-page PDF print gigabytes of text. A document of
# 3,848 pages printed 118 MB with pdftotext -bbox-layout (measured 2026-12-19).
MAX_TEXT_BYTES = 256 * 2**20
# The address space each program may use, on Linux only: a page that draws forms inside each
# other makes pdftotext grow by about 40 MB a second while it prints nothing (850 MB after
# 20 s, measured 2026-12-19). pdftoppm needs about 4 bytes a pixel of the page it renders.
MAX_MEMORY_BYTES = 2 * 2**30
# How often a running program's output is measured. A program can write past the cap by what
# it writes in this time.
POLL_SECONDS = 0.05
INSTALL = {
    "linux": "install poppler-utils with the package manager, such as apt install poppler-utils",
    "darwin": "install it with brew install poppler",
    "win32": "install it with conda install -c conda-forge poppler, or run renderdiff in WSL",
}


class ToolFailed(Exception):
    """A poppler program rejected one file. That is the file's error, not the run's."""


def search_path(directory: pathlib.Path | None) -> list[pathlib.Path]:
    if directory is not None:
        return [directory.absolute()]
    # A relative entry, such as "." or an empty one, would search the current directory, so a
    # program planted in an untrusted checkout would run.
    dirs = map(pathlib.Path, os.environ.get("PATH", "").split(os.pathsep))
    return [d for d in dirs if d.is_absolute()]


def locate(name: str, dirs: list[pathlib.Path]) -> pathlib.Path | None:
    filename = name + (".exe" if sys.platform == "win32" else "")
    for d in dirs:
        path = d / filename
        if path.is_file() and os.access(path, os.X_OK):
            return path
    return None


def call_seconds(pages: int, page_timeout: float = PAGE_TIMEOUT) -> float:
    """The seconds a call that reads pages pages may take."""
    return max(MIN_CALL_SECONDS, page_timeout * pages)


@dataclass(frozen=True)
class Poppler:
    # Program name to its absolute path, None when it was not found.
    paths: dict[str, pathlib.Path | None]
    page_timeout: float = PAGE_TIMEOUT
    directory: pathlib.Path | None = None
    max_bytes: int = MAX_TEXT_BYTES
    max_memory: int = MAX_MEMORY_BYTES

    @classmethod
    def find(
        cls,
        directory: pathlib.Path | None = None,
        page_timeout: float = PAGE_TIMEOUT,
        max_bytes: int = MAX_TEXT_BYTES,
        max_memory: int = MAX_MEMORY_BYTES,
    ) -> "Poppler":
        """directory: look only there; None: the absolute entries of PATH."""
        dirs = search_path(directory)
        programs = {p: locate(p, dirs) for p in PROGRAMS}
        return cls(programs, page_timeout, directory, max_bytes, max_memory)

    def missing(self) -> HarnessError | None:
        missing = [p for p, path in self.paths.items() if path is None]
        if not missing:
            return None
        where = f"in {self.directory}" if self.directory else "on PATH"
        hint = INSTALL.get(sys.platform, "install poppler")
        return HarnessError(
            f"poppler's {', '.join(missing)} not found {where}, and PDFs need it: {hint}"
        )

    def require(self) -> None:
        if error := self.missing():
            raise error

    def timeout(self, pages: int) -> float:
        return call_seconds(pages, self.page_timeout)

    def run(self, program: str, *args: str, pages: int) -> str:
        """program's stdout. pages: how many pages the call reads, which sets its time limit."""
        with self.output(program, *args, pages=pages) as out:
            text = out.read().decode("utf-8", "replace")
        # On Windows poppler's programs print in text mode, which turns each "\n" into "\r\n".
        return text.replace("\r\n", "\n") if sys.platform == "win32" else text

    @contextlib.contextmanager
    def output(self, program: str, *args: str, pages: int) -> Iterator[BinaryIO]:
        """program's stdout as a file, read from the start, for output too large to hold twice.
        pages: how many pages the call reads, which sets its time limit."""
        path = self.paths[program]
        if path is None:
            raise self.missing() or HarnessError(f"{program} not found")
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            code = self.wait(program, [str(path), *args], pages, out, err)
            if code:
                err.seek(0)
                message = err.read(300).decode("utf-8", "replace")
                how = f"was stopped by signal {-code}" if code < 0 else "failed"
                if code < 0 and sys.platform == "linux":
                    how += f", perhaps at the memory cap of {self.max_memory} bytes"
                raise ToolFailed(f"{program} {args[0]} {how}: {message}")
            out.seek(0)
            yield out

    def wait(
        self, program: str, command: list[str], pages: int, out: BinaryIO, err: BinaryIO
    ) -> int:
        """Runs command into out and err and returns its exit status. Raises LimitExceeded
        when it runs out of time or prints more than max_bytes."""
        timeout = self.timeout(pages)
        deadline = time.monotonic() + timeout
        try:
            # An absolute program path and file paths, never a shell.
            proc = subprocess.Popen(command, stdout=out, stderr=err)  # noqa: S603
        except OSError as e:
            raise HarnessError(f"{command[0]} cannot run: {e}") from e
        try:
            self.limit_memory(proc.pid)
            while True:
                try:
                    code: int | None = proc.wait(POLL_SECONDS)
                except subprocess.TimeoutExpired:
                    code = None
                printed = os.fstat(out.fileno()).st_size + os.fstat(err.fileno()).st_size
                if printed > self.max_bytes:
                    raise LimitExceeded(
                        "text_bytes",
                        self.max_bytes,
                        f"{program} printed more than the text cap of {self.max_bytes} bytes",
                        value=printed,
                    )
                if code is not None:
                    return code
                if time.monotonic() > deadline:
                    raise LimitExceeded(
                        "seconds",
                        timeout,
                        f"{program} ran out of time after {timeout:g} s "
                        f"({self.page_timeout:g} s a page for {pages} pages, at least "
                        f"{MIN_CALL_SECONDS:g} s)",
                    )
        finally:
            if proc.returncode is None:
                proc.kill()
                proc.wait()

    def limit_memory(self, pid: int) -> None:
        """The address space cap for a program just started, on Linux only: macOS does not
        enforce RLIMIT_AS, and Windows has no rlimits. In the moment before, the program has
        only begun to load."""
        if sys.platform == "linux":
            import resource

            with contextlib.suppress(ProcessLookupError):
                resource.prlimit(pid, resource.RLIMIT_AS, (self.max_memory, self.max_memory))

    def version(self) -> str | None:
        """The version pdfinfo reports, or None without pdfinfo."""
        path = self.paths["pdfinfo"]
        if path is None:
            return None
        # An absolute program path and a fixed flag, never a shell.
        done = subprocess.run(  # noqa: S603
            [str(path), "-v"], capture_output=True, check=False, timeout=MIN_CALL_SECONDS
        )
        found = re.search(rb"pdfinfo version (\S+)", done.stderr + done.stdout)
        return found[1].decode("ascii", "replace") if found else None

    def programs(self) -> dict[str, str | None]:
        return {p: None if path is None else str(path) for p, path in self.paths.items()}
