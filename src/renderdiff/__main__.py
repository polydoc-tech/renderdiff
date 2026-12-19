"""renderdiff BASE HEAD --out DIR [--accepted FILE] [--password PW] [--critical-attachment NAME]

BASE and HEAD are two files or two directories (see renderdiff/inputs.py). The classes
and exit codes are in README.md.
"""

import argparse
import datetime
import pathlib
import sys
import traceback
from importlib.metadata import version

from . import accept, core, inputs, report
from .model import HarnessError

HARNESS_FAILURE = 3


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="renderdiff",
        description="Compare two renders of the same PDFs, layer by layer.",
    )
    ap.add_argument("--version", action="version", version=f"%(prog)s {version('renderdiff')}")
    ap.add_argument("base", type=pathlib.Path)
    ap.add_argument("head", type=pathlib.Path)
    ap.add_argument("--out", type=pathlib.Path, required=True)
    ap.add_argument("--accepted", type=pathlib.Path, help="accepted.json")
    ap.add_argument(
        "--password", action="append", default=[], help="tried on encrypted PDFs; repeatable"
    )
    ap.add_argument(
        "--critical-attachment",
        action="append",
        default=[],
        metavar="NAME",
        help="a PDF attachment whose loss is a checks finding, not a structure one; "
        "matched without case; repeatable",
    )
    a = ap.parse_args(argv)
    try:
        entries = accept.load(a.accepted)
        if a.base.is_file() != a.head.is_file() and a.base.exists() and a.head.exists():
            raise HarnessError("BASE and HEAD must both be files or both be directories")
        base, head = inputs.load(a.base), inputs.load(a.head)
        if a.base.is_file() and a.head.is_file():
            # Two single files are one document, whatever their names.
            head.entries = {a.base.name: inputs.Entry(a.base.name, a.head)}
        results = core.compare_sides(base, head, a.password, a.critical_attachment)
        stale = accept.apply(results, entries)
        code = report.exit_code(results)
        today = datetime.date.today().isoformat()
        report.write(a.out, results, code, base.meta, head.meta, stale, today)
    except HarnessError as e:
        print(f"renderdiff: {e}", file=sys.stderr)
        return HARNESS_FAILURE
    except Exception:  # noqa: BLE001 - any crash is a failed comparison, never a verdict
        traceback.print_exc()
        return HARNESS_FAILURE
    sys.stdout.write((a.out / "summary.md").read_text(encoding="utf-8"))
    return code


if __name__ == "__main__":
    sys.exit(main())
