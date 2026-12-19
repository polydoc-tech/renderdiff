"""poppler's programs: found once, by absolute path, and run with a time limit."""

import os
import pathlib
import re
import subprocess
import sys
from dataclasses import dataclass

from .model import HarnessError, LimitExceeded

PROGRAMS = ("pdfinfo", "pdffonts", "pdftotext", "pdftoppm")
# Seconds a program may take per page it reads. Generous: pdftoppm at 100 dpi takes about
# 0.1 s a page, pdftotext about 0.002 s. A call that runs out is a hang, or a page built to be
# slow.
PAGE_TIMEOUT = 5.0
# Each call gets at least this, so a document of a few pages has time to start.
MIN_CALL_SECONDS = 60.0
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


@dataclass(frozen=True)
class Poppler:
    # Program name to its absolute path, None when it was not found.
    paths: dict[str, pathlib.Path | None]
    page_timeout: float = PAGE_TIMEOUT
    directory: pathlib.Path | None = None

    @classmethod
    def find(
        cls, directory: pathlib.Path | None = None, page_timeout: float = PAGE_TIMEOUT
    ) -> "Poppler":
        """directory: look only there; None: the absolute entries of PATH."""
        dirs = search_path(directory)
        return cls({p: locate(p, dirs) for p in PROGRAMS}, page_timeout, directory)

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
        return max(MIN_CALL_SECONDS, self.page_timeout * pages)

    def run(self, program: str, *args: str, pages: int) -> str:
        """program's stdout. pages: how many pages the call reads, which sets its time limit."""
        path = self.paths[program]
        if path is None:
            raise self.missing() or HarnessError(f"{program} not found")
        timeout = self.timeout(pages)
        try:
            # An absolute program path and file paths, never a shell.
            done = subprocess.run(  # noqa: S603
                [str(path), *args], capture_output=True, check=True, timeout=timeout
            )
        except subprocess.TimeoutExpired as e:
            raise LimitExceeded(
                "seconds",
                timeout,
                f"{program} ran out of time after {timeout:g} s "
                f"({self.page_timeout:g} s a page for {pages} pages, at least "
                f"{MIN_CALL_SECONDS:g} s)",
            ) from e
        except subprocess.CalledProcessError as e:
            raise ToolFailed(
                f"{program} {args[0]} failed: {e.stderr.decode('utf-8', 'replace')[:300]}"
            ) from e
        except OSError as e:
            raise HarnessError(f"{path} cannot run: {e}") from e
        return done.stdout.decode("utf-8", "replace")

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
