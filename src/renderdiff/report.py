"""Write summary.json, summary.md, report.html, junit.xml and accept-candidates.json."""

import base64
import collections
import html
import json
import pathlib
import pyexpat
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from dataclasses import dataclass, field
from importlib.metadata import version
from typing import Any

import pikepdf

from . import accept, files, image, output, pdf
from .inputs import label
from .model import BLOCK, EXIT_DIFF, EXIT_PASS, FAIL_ON, ORDER, DocResult
from .settings import Settings
from .text import clip, code, printable, xml_text

SCHEMA = "renderdiff-summary/1"
VERDICTS = {"pass": "no unaccepted diff", "review": "review needed", "block": "blocked"}
# The report loads nothing and runs nothing, so a value that escaping ever missed can do
# neither. Its images are data: URIs and its style is inline.
CSP = "default-src 'none'; img-src data:; style-src 'unsafe-inline'"
# summary.md lists at most this many documents, so it fits a pull request comment and a step
# summary, and each value it quotes is cut to these lengths. GitHub refuses a comment over
# 65,536 characters.
MAX_LISTED = 50
MAX_ID_CHARS = 200
MAX_QUOTED_CHARS = 300


@dataclass
class Run:
    results: list[DocResult]
    base: dict[str, str]
    head: dict[str, str]
    # From accept.apply: the entries no open diff uses.
    stale: list[dict[str, Any]]
    fail_on: str
    today: str
    settings: Settings = field(default_factory=Settings)

    @property
    def verdict(self) -> str:
        """pass, review or block: the worst tier among the open diffs, whatever --fail-on is."""
        open_ = [r for r in self.results if r.open]
        if any(r.cls in BLOCK for r in open_):
            return "block"
        return "review" if open_ else "pass"

    def fails(self, r: DocResult) -> bool:
        return r.open and r.cls in FAIL_ON[self.fail_on]

    @property
    def exit_code(self) -> int:
        return EXIT_DIFF if any(self.fails(r) for r in self.results) else EXIT_PASS


def tool(settings: Settings) -> dict[str, Any]:
    """The versions that decide the output keys and the findings, so a report says what made
    it, and the poppler programs it ran."""
    return {
        "name": "renderdiff",
        "version": version("renderdiff"),
        "normalisers": {"pdf": output.PDF, "image": output.IMAGE},
        "dependencies": {
            "pikepdf": version("pikepdf"),
            "qpdf": pikepdf.__libqpdf_version__,
            "pillow": version("pillow"),
            "numpy": version("numpy"),
            "poppler": settings.poppler.version(),
            "expat": pyexpat.EXPAT_VERSION,
        },
        "programs": settings.poppler.programs(),
    }


def doc_json(r: DocResult) -> dict[str, Any]:
    accepted = r.accepted
    return {
        "id": r.doc,
        "kind": r.kind,
        "class": r.cls,
        "classes": r.classes,
        "open": r.open,
        "output": r.output,
        "accepted": None
        if accepted is None
        else {
            "reason": accepted["reason"],
            "date": accepted["date"],
            "tags": accepted.get("tags", []),
        },
        "uncovered_classes": r.uncovered,
        "findings": [
            {
                "class": f.cls,
                "layer": f.layer,
                "pages": f.pages,
                "data": f.data,
                "message": f.message,
            }
            for f in r.findings
        ],
        "notes": r.notes,
        "base_pages": r.base_pages,
        "head_pages": r.head_pages,
    }


def summary_json(run: Run) -> dict[str, Any]:
    counts = collections.Counter(r.cls for r in run.results)
    return {
        "schema": SCHEMA,
        "tool": tool(run.settings),
        "settings": {
            "fail_on": run.fail_on,
            "dpi": pdf.DPI,
            "layout_tolerance_pt": pdf.LAYOUT_TOLERANCE_PT,
            "lossy_channel_tolerance": image.LOSSY_CHANNEL_TOLERANCE,
            "critical_attachments": sorted(run.settings.critical_attachments),
            "max_pixels": run.settings.max_pixels,
            "max_pages": run.settings.max_pages,
            "page_timeout": run.settings.poppler.page_timeout,
            "max_text_bytes": run.settings.poppler.max_bytes,
            "max_poppler_memory": run.settings.poppler.max_memory,
            "max_diff_steps": run.settings.max_diff_steps,
            "max_decoded_bytes": run.settings.max_decoded_bytes,
        },
        "verdict": run.verdict,
        "exit_code": run.exit_code,
        "base": run.base,
        "head": run.head,
        "counts": {c: counts[c] for c in ORDER},
        "docs": [doc_json(r) for r in run.results],
        "stale": run.stale,
    }


def first(r: DocResult) -> str:
    """The first finding of the document's worst class."""
    return next((f.message for f in r.findings if f.cls == r.cls), "")


def side_label(meta: dict[str, str]) -> str:
    return label(meta) or "unknown"


# summary.md is pasted into pull requests and printed to the terminal, and every value below
# that a document, a file name or results.json supplies goes in as code(value), cut to a length.


def quoted(value: str, limit: int = MAX_QUOTED_CHARS) -> str:
    """value as a code span of at most limit characters. The fences are one backtick longer
    than the longest run of backticks in the value, so such a value keeps fewer characters."""
    keep = limit
    while len(span := code(clip(value, keep))) > limit:
        keep = keep * limit // len(span)
    return span


def uncovered_note(r: DocResult) -> str:
    if not r.uncovered:
        return ""
    return f" (an accepted.json entry for this output lacks {', '.join(r.uncovered)})"


def summary_md(run: Run) -> str:
    results = run.results
    counts = collections.Counter(r.cls for r in results)
    lines = [
        f"## Render diff: {VERDICTS[run.verdict]}",
        "",
        f"Base: {quoted(side_label(run.base))}. Head: {quoted(side_label(run.head))}.",
        "",
        "| Class | Documents |",
        "|---|---|",
    ]
    lines += [f"| {c} | {counts[c]} |" for c in ORDER if counts[c]]
    listed = 0

    def section(title: str, items: list[str]) -> None:
        """A heading and the items that still fit in MAX_LISTED, the open decisions first."""
        nonlocal listed
        if not items:
            return
        shown = items[: max(0, MAX_LISTED - listed)]
        listed += len(shown)
        lines.extend(["", f"### {title} ({len(items)})", "", *shown])
        if len(items) > len(shown):
            lines.append(f"- and {len(items) - len(shown)} more: see report.html or summary.json")

    section(
        "Needs a decision",
        [
            f"- {quoted(r.doc, MAX_ID_CHARS)} **{r.cls}**: {quoted(first(r))}{uncovered_note(r)}"
            for r in results
            if r.open
        ],
    )
    section(
        "Accepted",
        [
            f"- {quoted(r.doc, MAX_ID_CHARS)} {r.cls}"
            f"{' (block class accepted)' if r.cls in BLOCK else ''}: {quoted(r.accepted['reason'])}"
            for r in results
            if r.accepted is not None
        ],
    )
    section(
        "Notes",
        [f"- {quoted(r.doc, MAX_ID_CHARS)}: {'; '.join(r.notes)}" for r in results if r.notes],
    )
    if run.stale:
        lines += [
            "",
            f"{len(run.stale)} accepted.json entries match no current diff and can be removed.",
        ]
        old = sum(s["cause"] == "normaliser" for s in run.stale)
        if old:
            lines.append(
                f"{old} of them were made with a normaliser this version does not use "
                f"({output.PDF}, {output.IMAGE}): a document they accepted needs a new entry "
                "if its diff still stands."
            )
    return "\n".join(lines) + "\n"


CSS = """
:root { --fg: #1d2329; --muted: #5c6670; --line: #d5dbe1; --bg: #fff; --soft: #f3f5f7; }
body { font: 14px/1.45 system-ui, sans-serif; color: var(--fg); background: var(--bg); margin: 0; padding: 16px 24px; }
h1 { font-size: 20px; } table { border-collapse: collapse; width: 100%; }
th, td { text-align: left; border-bottom: 1px solid var(--line); padding: 6px 8px; vertical-align: top; }
.cls { display: inline-block; padding: 1px 8px; border-radius: 10px; font-size: 12px; background: var(--soft); }
.review { background: #fff1d6; } .block { background: #ffd9d6; } .accepted { background: #dff3e1; }
details { border: 1px solid var(--line); border-radius: 6px; margin: 10px 0; padding: 6px 10px; }
summary { cursor: pointer; font-weight: 600; } pre { background: var(--soft); padding: 8px; overflow-x: auto; font-size: 12px; }
.pages { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 8px; }
.pages img { width: 100%; border: 1px solid var(--line); } .muted { color: var(--muted); }
"""


def img(data: bytes | None, alt: str) -> str:
    if not data:
        return ""
    return f'<figure><img alt="{alt}" src="data:image/png;base64,{base64.b64encode(data).decode()}"><figcaption class="muted">{alt}</figcaption></figure>'


def e(value: str) -> str:
    """value escaped for HTML, with control and bidirectional characters replaced as in
    summary.md, so a line shows in the order it is stored."""
    return html.escape(printable(value))


def badge(r: DocResult) -> str:
    kind = (
        "accepted"
        if r.accepted
        else "block"
        if r.cls in BLOCK
        else "review"
        if r.needs_acceptance
        else ""
    )
    return f'<span class="cls {kind}">{r.cls}{" (accepted)" if r.accepted else ""}</span>'


def report_html(run: Run) -> str:
    return "".join(report_parts(run))


def report_parts(run: Run) -> Iterator[str]:
    """report.html in pieces, so that the page images are never in memory as one string."""
    yield (
        f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
        f'<meta http-equiv="Content-Security-Policy" content="{CSP}"><title>Render diff</title>'
        f"<style>{CSS}</style></head><body><h1>Render diff: {VERDICTS[run.verdict]}</h1>"
        f"<p>Base: {e(side_label(run.base))}<br>Head: {e(side_label(run.head))}</p>"
        "<table><tr><th>Document</th><th>Class</th><th>All classes</th><th>Pages</th></tr>"
    )
    for n, r in enumerate(run.results):
        pages = f"{r.base_pages} -> {r.head_pages}" if r.base_pages is not None else ""
        yield (
            f'<tr><td><a href="#d{n}">{e(r.doc)}</a></td><td>{badge(r)}</td>'
            f"<td>{e(', '.join(r.classes))}</td><td>{pages}</td></tr>"
        )
    yield "</table>"
    for n, r in enumerate(run.results):
        if r.cls == "identical":
            continue
        yield f'<details id="d{n}"><summary>{e(r.doc)} {badge(r)}</summary>'
        yield "".join(f"<p>{e(f.cls)}: {e(f.message)}</p>" for f in r.findings)
        yield "".join(f'<p class="muted">Note: {e(note)}</p>' for note in r.notes)
        if r.accepted:
            yield f"<p>Accepted on {e(r.accepted['date'])}: {e(r.accepted['reason'])}</p>"
        if r.uncovered:
            yield f"<p>{e(uncovered_note(r).strip(' ()'))}.</p>"
        if r.text_diff:
            yield f"<pre>{chr(10).join(e(line) for line in r.text_diff.split(chr(10)))}</pre>"
        for v in r.visuals:
            yield f'<h4>{e(v.label)}</h4><div class="pages">'
            yield img(v.base_png, "base")
            yield img(v.head_png, "head")
            yield img(v.overlay_png, "changed pixels in red")
            yield "</div>"
        yield f'<p class="muted">Head output {e(str(r.output))}</p></details>'
    yield "</body></html>"


def findings_text(r: DocResult) -> str:
    return xml_text("\n".join(f"{f.cls} ({f.layer}): {f.message}" for f in r.findings))


def junit_xml(run: Run) -> bytes:
    """One test case per document. A document fails when --fail-on counts it: an error class
    as <error>, any other class as <failure>. Accepted and identical documents pass."""
    failing = [r for r in run.results if run.fails(r)]
    errors = sum(r.cls == "error" for r in failing)
    counts = {
        "tests": str(len(run.results)),
        "failures": str(len(failing) - errors),
        "errors": str(errors),
        "skipped": "0",
    }
    suites = ET.Element("testsuites", {"name": "renderdiff", **counts})
    suite = ET.SubElement(suites, "testsuite", {"name": "renderdiff", **counts})
    props = ET.SubElement(suite, "properties")
    for name, value in (("verdict", run.verdict), ("fail_on", run.fail_on)):
        ET.SubElement(props, "property", {"name": name, "value": value})
    for r in run.results:
        case = ET.SubElement(
            suite, "testcase", {"classname": "renderdiff", "name": xml_text(r.doc)}
        )
        props = ET.SubElement(case, "properties")
        values = [("class", r.cls), ("output", str(r.output))]
        if r.accepted:
            values += [("reason", r.accepted["reason"]), ("date", r.accepted["date"])]
        for name, value in values:
            ET.SubElement(props, "property", {"name": name, "value": xml_text(value)})
        if run.fails(r):
            tag = "error" if r.cls == "error" else "failure"
            ET.SubElement(
                case, tag, {"type": r.cls, "message": xml_text(first(r))}
            ).text = findings_text(r)
        elif r.findings:
            ET.SubElement(case, "system-out").text = findings_text(r)
    xml: bytes = ET.tostring(suites, encoding="utf-8", xml_declaration=True)
    return xml + b"\n"


def write(out: pathlib.Path, run: Run) -> None:
    """The report files in out. Each replaces what is there, a symlink included, and never
    writes through one."""
    files.check_directory(out, "--out")
    out.mkdir(parents=True, exist_ok=True)
    # ASCII with escapes: findings quote PDF text, and the file is for programs.
    summary = json.dumps(summary_json(run), indent=2) + "\n"
    files.replace(out / "summary.json", [summary.encode()])
    files.replace(out / "summary.md", [summary_md(run).encode()])
    files.replace(out / "report.html", (part.encode() for part in report_parts(run)))
    files.replace(out / "junit.xml", [junit_xml(run)])
    accept.write(
        out / accept.CANDIDATES,
        [accept.candidate(r, run.base, run.head, run.today) for r in run.results if r.open],
    )
