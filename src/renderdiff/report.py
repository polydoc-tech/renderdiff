"""Write summary.json, summary.md, report.html and accept-candidates.json."""

import base64
import collections
import html
import json
import pathlib
from typing import Any

from . import accept
from .inputs import label
from .model import BLOCK, ORDER, DocResult

VERDICTS = {0: "no unaccepted diff", 1: "review needed", 2: "blocked"}


def exit_code(results: list[DocResult]) -> int:
    open_ = [r for r in results if r.needs_acceptance and not r.accepted]
    if any(r.cls in BLOCK for r in open_):
        return 2
    return 1 if open_ else 0


def doc_json(r: DocResult) -> dict[str, Any]:
    return {
        "doc": r.doc,
        "kind": r.kind,
        "class": r.cls,
        "classes": r.classes,
        "accepted": r.accepted is not None,
        "acceptance_reason": (r.accepted or {}).get("reason"),
        "findings": [{"class": f.cls, "message": f.message} for f in r.findings],
        "notes": r.notes,
        "head_hash": r.head_hash,
        "base_pages": r.base_pages,
        "head_pages": r.head_pages,
    }


def first(r: DocResult) -> str:
    """The first finding of the document's worst class."""
    return next((f.message for f in r.findings if f.cls == r.cls), "")


def side_label(meta: dict[str, str]) -> str:
    return label(meta) or "unknown"


def summary_md(
    results: list[DocResult],
    code: int,
    base: dict[str, str],
    head: dict[str, str],
    stale: list[dict[str, Any]],
) -> str:
    counts = collections.Counter(r.cls for r in results)
    lines = [
        f"## Render diff: {VERDICTS[code]}",
        "",
        f"Base: {side_label(base)}. Head: {side_label(head)}.",
        "",
        "| Class | Documents |",
        "|---|---|",
    ]
    lines += [f"| {c} | {counts[c]} |" for c in ORDER if counts[c]]
    open_ = [r for r in results if r.needs_acceptance and not r.accepted]
    done = [(r, r.accepted) for r in results if r.accepted is not None]
    if open_:
        lines += ["", f"### Needs a decision ({len(open_)})", ""]
        lines += [f"- `{r.doc}` **{r.cls}**: {first(r)}" for r in open_]
    if done:
        lines += ["", f"### Accepted ({len(done)})", ""]
        lines += [
            f"- `{r.doc}` {r.cls}{' (block class accepted)' if r.cls in BLOCK else ''}: "
            f"{accepted['reason']}"
            for r, accepted in done
        ]
    noted = [r for r in results if r.notes]
    if noted:
        lines += ["", "### Notes", ""] + [f"- `{r.doc}`: {'; '.join(r.notes)}" for r in noted]
    if stale:
        lines += [
            "",
            f"{len(stale)} accepted.json entries match no current diff and can be removed.",
        ]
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


def report_html(
    results: list[DocResult], code: int, base: dict[str, str], head: dict[str, str]
) -> str:
    e = html.escape
    rows: list[str] = []
    details: list[str] = []
    for r in results:
        pages = f"{r.base_pages} -> {r.head_pages}" if r.base_pages is not None else ""
        rows.append(
            f'<tr><td><a href="#d{len(rows)}">{e(r.doc)}</a></td><td>{badge(r)}</td>'
            f"<td>{e(', '.join(r.classes))}</td><td>{pages}</td></tr>"
        )
        if r.cls == "identical":
            continue
        body = [f"<p>{e(f.cls)}: {e(f.message)}</p>" for f in r.findings]
        body += [f'<p class="muted">Note: {e(n)}</p>' for n in r.notes]
        if r.accepted:
            body.append(f"<p>Accepted on {e(r.accepted['date'])}: {e(r.accepted['reason'])}</p>")
        if r.text_diff:
            body.append(f"<pre>{e(r.text_diff)}</pre>")
        for v in r.visuals:
            body.append(
                f'<h4>{e(v.label)}</h4><div class="pages">{img(v.base_png, "base")}'
                f"{img(v.head_png, 'head')}{img(v.overlay_png, 'changed pixels in red')}</div>"
            )
        body.append(f'<p class="muted">Head hash {e(str(r.head_hash))}</p>')
        details.append(
            f'<details id="d{len(rows) - 1}"><summary>{e(r.doc)} {badge(r)}</summary>{"".join(body)}</details>'
        )
    return (
        f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Render diff</title>'
        f"<style>{CSS}</style></head><body><h1>Render diff: {VERDICTS[code]}</h1>"
        f"<p>Base: {e(side_label(base))}<br>Head: {e(side_label(head))}</p>"
        f"<table><tr><th>Document</th><th>Class</th><th>All classes</th><th>Pages</th></tr>{''.join(rows)}</table>"
        f"{''.join(details)}</body></html>"
    )


def write(
    out: pathlib.Path,
    results: list[DocResult],
    code: int,
    base: dict[str, str],
    head: dict[str, str],
    stale: list[dict[str, Any]],
    today: str,
) -> None:
    out.mkdir(parents=True, exist_ok=True)
    summary = {
        "exit_code": code,
        "verdict": VERDICTS[code],
        "base": base,
        "head": head,
        "counts": dict(collections.Counter(r.cls for r in results)),
        "docs": [doc_json(r) for r in results],
        "stale_acceptances": [
            {"doc": s["doc"], "hash": s["hash"], "reason": s["reason"]} for s in stale
        ],
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    (out / "summary.md").write_text(summary_md(results, code, base, head, stale), encoding="utf-8")
    (out / "report.html").write_text(report_html(results, code, base, head), encoding="utf-8")
    candidates = [
        accept.candidate(r, base, head, today)
        for r in results
        if r.needs_acceptance and not r.accepted
    ]
    (out / "accept-candidates.json").write_text(
        json.dumps({"version": accept.VERSION, "entries": candidates}, indent=2) + "\n",
        encoding="utf-8",
    )
