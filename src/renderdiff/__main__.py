"""renderdiff compare BASE HEAD, and renderdiff accept OUT --id PATTERN --reason TEXT.

The classes, exit codes and file formats are in README.md.
"""

import argparse
import datetime
import io
import math
import pathlib
import sys
from collections.abc import Callable
from importlib.metadata import version

from PIL import Image

from . import accept, core, files, inputs, poppler, report, settings
from .model import EXIT_PASS, EXIT_TROUBLE, FAIL_ON, HarnessError
from .poppler import Poppler
from .settings import Settings
from .text import code, printable, traceback_text

DEFAULT_OUT = pathlib.Path("renderdiff-out")
DEFAULT_ACCEPTED = pathlib.Path("accepted.json")


def positive[T: (int, float)](kind: Callable[[str], T]) -> Callable[[str], T]:
    def parse(text: str) -> T:
        try:
            value = kind(text)
            usable = math.isfinite(value) and value > 0
        except ValueError:
            raise argparse.ArgumentTypeError(f"{text!r} is not a number") from None
        except OverflowError:
            raise argparse.ArgumentTypeError(f"{text!r} is too large") from None
        if not usable:
            raise argparse.ArgumentTypeError(f"{text!r} must be a finite number above 0")
        return value

    return parse


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="renderdiff",
        description="Compare two renders of the same PDFs and screenshots, layer by layer.",
    )
    ap.add_argument("--version", action="version", version=f"%(prog)s {version('renderdiff')}")
    sub = ap.add_subparsers(dest="command", required=True, metavar="COMMAND")

    c = sub.add_parser(
        "compare",
        help="compare BASE with HEAD and write the report",
        description="Compare BASE with HEAD, two files or two directories, and write the "
        "report to --out. Exit 0: no unaccepted diff at or above --fail-on. 1: at least one. "
        "2: trouble, such as bad arguments or an unreadable accepted.json.",
    )
    c.add_argument("base", type=pathlib.Path, metavar="BASE")
    c.add_argument("head", type=pathlib.Path, metavar="HEAD")
    c.add_argument("--out", type=pathlib.Path, default=DEFAULT_OUT, help=f"default: {DEFAULT_OUT}/")
    c.add_argument("--accepted", type=pathlib.Path, metavar="FILE", help="accepted.json to apply")
    c.add_argument(
        "--fail-on",
        choices=list(FAIL_ON),
        default="review",
        help="the lowest class tier that fails the run: review (default), block, or never",
    )
    c.add_argument(
        "--password",
        action="append",
        default=[],
        help="tried on encrypted PDFs; repeatable; visible to other users of the machine, "
        "so prefer --password-file",
    )
    c.add_argument(
        "--password-file",
        action="append",
        default=[],
        type=pathlib.Path,
        metavar="FILE",
        help="a UTF-8 file of passwords, one per line, tried like --password; repeatable",
    )
    c.add_argument(
        "--critical-attachment",
        action="append",
        default=[],
        metavar="NAME",
        help="a PDF attachment whose loss is a checks finding, not a structure one; "
        "matched without case; repeatable",
    )
    c.add_argument(
        "--max-pixels",
        type=positive(int),
        default=settings.MAX_PIXELS,
        metavar="N",
        help="the most pixels of a screenshot, or of a PDF page at 100 dpi; "
        f"default {settings.MAX_PIXELS}",
    )
    c.add_argument(
        "--max-pages",
        type=positive(int),
        default=settings.MAX_PAGES,
        metavar="N",
        help=f"the most pages of a PDF; default {settings.MAX_PAGES}",
    )
    c.add_argument(
        "--page-timeout",
        type=positive(float),
        default=poppler.PAGE_TIMEOUT,
        metavar="SECONDS",
        help="the time a poppler program, or qpdf on Linux, may take per page it reads, and at "
        f"least {poppler.MIN_CALL_SECONDS:g} s a call; default {poppler.PAGE_TIMEOUT:g}",
    )
    c.add_argument(
        "--max-text-bytes",
        type=positive(int),
        default=poppler.MAX_TEXT_BYTES,
        metavar="N",
        help="the most bytes a poppler program may print about one PDF; "
        f"default {poppler.MAX_TEXT_BYTES}",
    )
    c.add_argument(
        "--max-poppler-memory",
        type=positive(int),
        default=poppler.MAX_MEMORY_BYTES,
        metavar="N",
        help="the most bytes of address space a poppler program may use, on Linux only; "
        f"default {poppler.MAX_MEMORY_BYTES}",
    )
    c.add_argument(
        "--max-diff-steps",
        type=positive(int),
        default=settings.MAX_DIFF_STEPS,
        metavar="N",
        help=f"the most steps of one word or line diff of a PDF; default {settings.MAX_DIFF_STEPS}",
    )
    c.add_argument(
        "--max-decoded-bytes",
        type=positive(int),
        default=settings.MAX_DECODED_BYTES,
        metavar="N",
        help="the most bytes a PDF may decode to, its streams included; "
        f"default {settings.MAX_DECODED_BYTES}",
    )
    c.add_argument(
        "--poppler-path",
        type=pathlib.Path,
        metavar="DIR",
        help="the directory of pdfinfo, pdffonts, pdftotext and pdftoppm; "
        "default: the absolute directories on PATH",
    )

    a = sub.add_parser(
        "accept",
        help="add diffs from a report to accepted.json, with a reason",
        description="Add the unaccepted diffs of OUT whose id matches --id to accepted.json, "
        "each with the reason given.",
    )
    a.add_argument("out", type=pathlib.Path, metavar="OUT", help="the --out of a compare run")
    a.add_argument(
        "--id",
        action="append",
        required=True,
        dest="patterns",
        metavar="PATTERN",
        help="a document id, or a pattern where * matches any characters, / included; "
        "repeatable; '*' takes every unaccepted diff",
    )
    a.add_argument("--reason", required=True, help="why the diff is fine; must not be empty")
    a.add_argument("--tag", action="append", default=[], help="a free label; repeatable")
    a.add_argument(
        "--accepted",
        type=pathlib.Path,
        default=DEFAULT_ACCEPTED,
        metavar="FILE",
        help=f"created when missing; default: {DEFAULT_ACCEPTED}",
    )
    return ap


def read_passwords(files: list[pathlib.Path]) -> list[str]:
    """One password per line. Only the line ending is removed: a password may hold spaces."""
    out: list[str] = []
    for f in files:
        try:
            text = f.read_text(encoding="utf-8")
        except (OSError, ValueError) as e:
            raise HarnessError(f"cannot read --password-file {f}: {e}") from e
        out += [line.removesuffix("\r") for line in text.split("\n") if line.removesuffix("\r")]
    return out


def compare(a: argparse.Namespace) -> int:
    files.check_directory(a.out, "--out")
    entries = accept.load(a.accepted)
    if a.base.is_file() != a.head.is_file() and a.base.exists() and a.head.exists():
        raise HarnessError("BASE and HEAD must both be files or both be directories")
    base, head = inputs.load(a.base), inputs.load(a.head)
    if a.base.is_file() and a.head.is_file():
        # Two single files are one document, whatever their names.
        head.entries = {a.base.name: inputs.Entry(a.base.name, a.head)}
    s = Settings(
        passwords=(*a.password, *read_passwords(a.password_file)),
        critical_attachments=tuple(a.critical_attachment),
        max_pixels=a.max_pixels,
        max_pages=a.max_pages,
        max_diff_steps=a.max_diff_steps,
        max_decoded_bytes=a.max_decoded_bytes,
        poppler=Poppler.find(
            a.poppler_path, a.page_timeout, a.max_text_bytes, a.max_poppler_memory
        ),
    )
    if inputs.has_pdf(base, head):
        s.poppler.require()
    # pixels.load refuses what Pillow warns about, so Pillow's limit follows the cap.
    Image.MAX_IMAGE_PIXELS = s.max_pixels
    results = core.compare_sides(base, head, s)
    run = report.Run(
        results=results,
        base=base.meta,
        head=head.meta,
        stale=accept.apply(results, entries),
        fail_on=a.fail_on,
        today=datetime.date.today().isoformat(),
        settings=s,
    )
    report.write(a.out, run)
    sys.stdout.write(report.summary_md(run))
    return run.exit_code


def accept_command(a: argparse.Namespace) -> int:
    new = accept.accept(
        a.out, a.patterns, a.reason, a.tag, a.accepted, datetime.date.today().isoformat()
    )
    # Each entry in full, because OUT may come from somewhere else, such as a CI artifact.
    print(f"{a.accepted}: accepted {len(new)}, each with the reason given:")
    for e in new:
        # In a code span, a line starts with a backtick, never with a workflow command.
        print(f"  {code(e['id'])}: {', '.join(e['classes'])}; {e['output']}")
    return EXIT_PASS


def main(argv: list[str] | None = None) -> int:
    # The report quotes text in any script, and a terminal or pipe may default to another
    # encoding (Windows before Python 3.15).
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            # "\n" also on Windows, so that stdout holds the same bytes as summary.md.
            stream.reconfigure(encoding="utf-8", newline="\n")
    try:
        # argparse exits 2 on a usage error, which is trouble here too.
        a = parser().parse_args(argv)
        return compare(a) if a.command == "compare" else accept_command(a)
    except HarnessError as e:
        print(f"renderdiff: {printable(str(e))}", file=sys.stderr)
        return EXIT_TROUBLE
    except Exception as e:  # noqa: BLE001 - any crash is trouble, never a verdict
        print(traceback_text(e), file=sys.stderr)
        return EXIT_TROUBLE


if __name__ == "__main__":
    sys.exit(main())
