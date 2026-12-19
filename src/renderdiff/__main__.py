"""renderdiff compare BASE HEAD, and renderdiff accept OUT --id PATTERN --reason TEXT.

The classes, exit codes and file formats are in README.md.
"""

import argparse
import datetime
import pathlib
import sys
import traceback
from importlib.metadata import version

from . import accept, core, inputs, report
from .model import EXIT_PASS, EXIT_TROUBLE, FAIL_ON, HarnessError

DEFAULT_OUT = pathlib.Path("renderdiff-out")
DEFAULT_ACCEPTED = pathlib.Path("accepted.json")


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
        "--password", action="append", default=[], help="tried on encrypted PDFs; repeatable"
    )
    c.add_argument(
        "--critical-attachment",
        action="append",
        default=[],
        metavar="NAME",
        help="a PDF attachment whose loss is a checks finding, not a structure one; "
        "matched without case; repeatable",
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


def compare(a: argparse.Namespace) -> int:
    entries = accept.load(a.accepted)
    if a.base.is_file() != a.head.is_file() and a.base.exists() and a.head.exists():
        raise HarnessError("BASE and HEAD must both be files or both be directories")
    base, head = inputs.load(a.base), inputs.load(a.head)
    if a.base.is_file() and a.head.is_file():
        # Two single files are one document, whatever their names.
        head.entries = {a.base.name: inputs.Entry(a.base.name, a.head)}
    results = core.compare_sides(base, head, a.password, a.critical_attachment)
    run = report.Run(
        results=results,
        base=base.meta,
        head=head.meta,
        stale=accept.apply(results, entries),
        fail_on=a.fail_on,
        today=datetime.date.today().isoformat(),
        critical_attachments=a.critical_attachment,
    )
    report.write(a.out, run)
    sys.stdout.write(report.summary_md(run))
    return run.exit_code


def accept_command(a: argparse.Namespace) -> int:
    ids = accept.accept(
        a.out, a.patterns, a.reason, a.tag, a.accepted, datetime.date.today().isoformat()
    )
    print(f"{a.accepted}: accepted {len(ids)}: {', '.join(ids)}")
    return EXIT_PASS


def main(argv: list[str] | None = None) -> int:
    # argparse exits 2 on a usage error, which is trouble here too.
    a = parser().parse_args(argv)
    try:
        return compare(a) if a.command == "compare" else accept_command(a)
    except HarnessError as e:
        print(f"renderdiff: {e}", file=sys.stderr)
        return EXIT_TROUBLE
    except Exception:  # noqa: BLE001 - any crash is trouble, never a verdict
        traceback.print_exc()
        return EXIT_TROUBLE


if __name__ == "__main__":
    sys.exit(main())
