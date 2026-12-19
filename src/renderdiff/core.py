"""Pair the documents of two sides and compare each pair."""

import hashlib
import pathlib
import re
from collections.abc import Collection

from . import image, pdf
from .inputs import Entry, Side
from .model import DocResult

SIZE_NOTE_RATIO = 0.10
TIME_NOTE_RATIO = 0.5
TIME_NOTE_SECONDS = 2.0


def ok(status: int | str | None) -> bool:
    return status is None or status == 200


def body(e: Entry) -> bytes | None:
    return e.path.read_bytes() if e.path and e.path.exists() else None


def slug(status: int | str | None) -> str:
    return re.sub(r"[^\w.-]+", "-", str(status)).strip("-") or "unknown"


def error_hash(e: Entry) -> str:
    """error:<status>, plus the body's hash when there is one, so an accepted error
    response stops matching when its body changes."""
    data = body(e)
    digest = f":{hashlib.sha256(data).hexdigest()}" if data is not None else ""
    return f"error:{slug(e.status)}{digest}"


def compare_entry(
    doc: str,
    b: Entry | None,
    h: Entry | None,
    passwords: list[str],
    critical_attachments: Collection[str] = (),
) -> DocResult:
    if b is None or h is None:
        res = DocResult(doc, next(e.kind for e in (h, b) if e is not None))
        res.add("error", f"only in {'head' if b is None else 'base'}")
        res.head_hash = f"error:{'missing' if h is None else 'new'}"
        return res
    res = DocResult(doc, h.kind)
    compare_checks(res, b, h)
    if not (ok(b.status) and ok(h.status)):
        if b.status != h.status:
            res.add("error", f"status {b.status} -> {h.status}")
        elif body(b) != body(h):
            res.add("content", f"the {h.status} response body changed")
        res.head_hash = error_hash(h) if not ok(h.status) else f"error:base-{slug(b.status)}"
        return res
    if b.path is None or h.path is None or not b.path.exists() or not h.path.exists():
        missing = [
            label
            for label, e in (("base", b), ("head", h))
            if e.path is None or not e.path.exists()
        ]
        res.add("error", f"no output on {' and '.join(missing)}")
        res.head_hash = "error:missing" if "head" in missing else "error:base-missing"
        return res
    if res.kind == "pdf":
        tried = [p for p in (h.password, b.password) if p] + passwords
        pdf.compare(res, b.path, h.path, tried, critical_attachments)
    elif res.kind == "image":
        image.compare(res, b.path, h.path)
    else:
        data = h.path.read_bytes()
        res.head_hash = hashlib.sha256(data).hexdigest()
        if b.path.read_bytes() != data:
            res.add("content", "the bytes differ")
    notes(res, b.path, h.path, b.seconds, h.seconds)
    return res


def compare_checks(res: DocResult, b: Entry, h: Entry) -> None:
    for name in sorted(b.checks.keys() | h.checks.keys()):
        bc, hc = b.checks.get(name), h.checks.get(name)
        if bc is None or hc is None:
            res.add("checks", f"check {name} only on {'head' if bc is None else 'base'}")
        elif bc.get("passed") != hc.get("passed"):
            res.add("checks", f"{name}: passed {bc.get('passed')} -> {hc.get('passed')}")
        elif sorted(bc.get("rules", [])) != sorted(hc.get("rules", [])):
            brules, hrules = set(bc.get("rules", [])), set(hc.get("rules", []))
            res.add(
                "checks",
                f"{name}: rules no longer failing {sorted(brules - hrules)}, "
                f"newly failing {sorted(hrules - brules)}",
            )


def notes(
    res: DocResult,
    base: pathlib.Path,
    head: pathlib.Path,
    base_seconds: float | None,
    head_seconds: float | None,
) -> None:
    bs, hs = base.stat().st_size, head.stat().st_size
    if bs and abs(hs - bs) / bs > SIZE_NOTE_RATIO:
        res.notes.append(f"size {bs} -> {hs} bytes ({100 * (hs - bs) / bs:+.0f}%)")
    if base_seconds is not None and head_seconds is not None:
        slower = head_seconds > base_seconds * (1 + TIME_NOTE_RATIO)
        if slower and head_seconds - base_seconds > TIME_NOTE_SECONDS:
            res.notes.append(f"render time {base_seconds:.1f} s -> {head_seconds:.1f} s")


def compare_sides(
    base: Side, head: Side, passwords: list[str], critical_attachments: Collection[str] = ()
) -> list[DocResult]:
    docs = sorted(base.entries.keys() | head.entries.keys())
    return [
        compare_entry(d, base.entries.get(d), head.entries.get(d), passwords, critical_attachments)
        for d in docs
    ]
