"""Pair the documents of two sides and compare each pair."""

import pathlib
from collections.abc import Collection

from . import image, output, pdf
from .inputs import Entry, Side
from .model import DocResult

SIZE_NOTE_RATIO = 0.10
TIME_NOTE_RATIO = 0.5
TIME_NOTE_SECONDS = 2.0


def ok(status: int | str | None) -> bool:
    return status is None or status == 200


def shown(status: int | str | None) -> str:
    return "none" if status is None else str(status)


def body(e: Entry) -> bytes | None:
    return e.path.read_bytes() if e.path and e.path.exists() else None


def head_output(h: Entry | None, passwords: list[str]) -> str:
    """The output key of the head alone, for a document whose pair cannot be compared."""
    if h is None:
        return output.ABSENT
    if not ok(h.status):
        return output.error(h.status, body(h))
    if h.path is None or not h.path.exists():
        return output.MISSING
    if h.kind == "pdf":
        return pdf.output_of(h.path, passwords)
    if h.kind == "image":
        return image.output_of(h.path)
    return output.raw(h.path.read_bytes())


def compare_entry(
    doc: str,
    b: Entry | None,
    h: Entry | None,
    passwords: list[str],
    critical_attachments: Collection[str] = (),
) -> DocResult:
    tried = [e.password for e in (h, b) if e is not None and e.password] + passwords
    if b is None or h is None:
        res = DocResult(doc, next(e.kind for e in (h, b) if e is not None))
        res.add(
            "error",
            "presence",
            f"only in {'head' if b is None else 'base'}",
            data={"sides": ["base" if b is None else "head"]},
        )
        res.output = head_output(h, tried)
        return res
    res = DocResult(doc, h.kind)
    compare_checks(res, b, h)
    if not (ok(b.status) and ok(h.status)):
        if b.status != h.status:
            res.add(
                "error",
                "status",
                f"status {shown(b.status)} -> {shown(h.status)}",
                data={"base": b.status, "head": h.status},
            )
        elif body(b) != body(h):
            res.add("content", "status", f"the output written with status {h.status} changed")
        res.output = head_output(h, tried)
        return res
    bpath, hpath = b.path, h.path
    if bpath is None or hpath is None or not bpath.exists() or not hpath.exists():
        missing = [
            label for label, p in (("base", bpath), ("head", hpath)) if not p or not p.exists()
        ]
        res.add(
            "error", "presence", f"no output on {' and '.join(missing)}", data={"sides": missing}
        )
        res.output = head_output(h, tried)
        return res
    if res.kind == "pdf":
        pdf.compare(res, bpath, hpath, tried, critical_attachments)
    elif res.kind == "image":
        image.compare(res, bpath, hpath)
    else:
        data = hpath.read_bytes()
        res.output = output.raw(data)
        if bpath.read_bytes() != data:
            res.add("content", "bytes", "the bytes differ")
    notes(res, bpath, hpath, b.seconds, h.seconds)
    return res


def compare_checks(res: DocResult, b: Entry, h: Entry) -> None:
    for name in sorted(b.checks.keys() | h.checks.keys()):
        bc, hc = b.checks.get(name), h.checks.get(name)
        if bc is None or hc is None:
            side = "head" if bc is None else "base"
            res.add("checks", "checks", f"check {name} only on {side}", data={"check": name})
        elif bc["passed"] != hc["passed"]:
            res.add(
                "checks",
                "checks",
                f"{name}: passed {bc['passed']} -> {hc['passed']}",
                data={"check": name, "base": bc["passed"], "head": hc["passed"]},
            )
        elif sorted(bc.get("rules", [])) != sorted(hc.get("rules", [])):
            brules, hrules = set(bc.get("rules", [])), set(hc.get("rules", []))
            fixed, new = sorted(brules - hrules), sorted(hrules - brules)
            res.add(
                "checks",
                "checks",
                f"{name}: rules no longer failing {fixed}, newly failing {new}",
                data={"check": name, "fixed": fixed, "new": new},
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
