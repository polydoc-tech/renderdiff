"""Pair the documents of two sides and compare each pair."""

import pathlib
import sys
from dataclasses import replace

from . import image, output, pdf
from .inputs import Entry, Side
from .model import DocResult, HarnessError
from .settings import Settings
from .text import printable, traceback_text

# report.html holds at most this many bytes of images, whatever the number of documents. A
# document past it gets a note instead of its images. Each image is a preview of at most
# pixels.PREVIEW_PIXELS.
MAX_REPORT_IMAGE_BYTES = 256 * 2**20
SIZE_NOTE_RATIO = 0.10
TIME_NOTE_RATIO = 0.5
TIME_NOTE_SECONDS = 2.0


def ok(status: int | str | None) -> bool:
    return status is None or status == 200


def shown(status: int | str | None) -> str:
    return "none" if status is None else str(status)


def body(e: Entry) -> bytes | None:
    return e.path.read_bytes() if e.path and e.path.exists() else None


def head_output(h: Entry | None, settings: Settings) -> str:
    """The output key of the head alone, for a document whose pair cannot be compared."""
    if h is None:
        return output.ABSENT
    if not ok(h.status):
        return output.error(h.status, body(h))
    if h.path is None or not h.path.exists():
        return output.MISSING
    if h.kind == "pdf":
        return pdf.output_of(
            h.path,
            list(settings.passwords),
            settings.max_decoded_bytes,
            settings.poppler.timeout,
            settings.max_pages,
        )
    if h.kind == "image":
        return image.output_of(h.path, settings.max_pixels)
    return output.raw(h.path.read_bytes())


def with_entry_passwords(settings: Settings, b: Entry | None, h: Entry | None) -> Settings:
    """The passwords of results.json come first, the head's before the base's."""
    own = tuple(e.password for e in (h, b) if e is not None and e.password)
    return replace(settings, passwords=own + settings.passwords)


def compare_entry(doc: str, b: Entry | None, h: Entry | None, settings: Settings) -> DocResult:
    settings = with_entry_passwords(settings, b, h)
    if b is None or h is None:
        res = DocResult(doc, next(e.kind for e in (h, b) if e is not None))
        res.add(
            "error",
            "presence",
            f"only in {'head' if b is None else 'base'}",
            data={"sides": ["base" if b is None else "head"]},
        )
        res.output = head_output(h, settings)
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
        res.output = head_output(h, settings)
        return res
    bpath, hpath = b.path, h.path
    if bpath is None or hpath is None or not bpath.exists() or not hpath.exists():
        missing = [
            label for label, p in (("base", bpath), ("head", hpath)) if not p or not p.exists()
        ]
        res.add(
            "error", "presence", f"no output on {' and '.join(missing)}", data={"sides": missing}
        )
        res.output = head_output(h, settings)
        return res
    if res.kind == "pdf":
        pdf.compare(res, bpath, hpath, settings)
    elif res.kind == "image":
        image.compare(res, bpath, hpath, settings.max_pixels)
    else:
        data = hpath.read_bytes()
        res.output = output.raw(data)
        if bpath.read_bytes() != data:
            res.add("content", "bytes", "the bytes differ")
    notes(res, bpath, hpath, b.seconds, h.seconds)
    return res


def input_error(e: Exception, *entries: Entry | None) -> HarnessError | None:
    """An input file that cannot be read is trouble, as an unreadable results.json is: the
    cause is the checkout or the runner, not the document."""
    paths = {str(x.path) for x in entries if x is not None and x.path is not None}
    if isinstance(e, OSError) and e.filename in paths:
        return HarnessError(f"cannot read {e.filename}: {e.strerror}")
    return None


def failed(
    doc: str, b: Entry | None, h: Entry | None, settings: Settings, e: Exception
) -> DocResult:
    """The result of a document whose comparison raised: an error, so the run goes on."""
    res = DocResult(doc, next(x.kind for x in (h, b) if x is not None))
    name = type(e).__name__
    res.add(
        "error",
        "read",
        f"renderdiff could not compare this document: {name}: {e}",
        data={"exception": name},
    )
    settings = with_entry_passwords(settings, b, h)
    try:
        res.output = head_output(h, settings)
    except Exception as again:  # the head cannot be read as its kind either
        if unreadable := input_error(again, h):
            raise unreadable from again
        res.output = output.raw(h.path.read_bytes()) if h and h.path else output.MISSING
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


def compare_sides(base: Side, head: Side, settings: Settings) -> list[DocResult]:
    """One result per document. A document that cannot be compared is an error finding of
    its own; only trouble with the run itself, a HarnessError, stops the run."""
    results = []
    images = 0
    for d in sorted(base.entries.keys() | head.entries.keys()):
        b, h = base.entries.get(d), head.entries.get(d)
        try:
            res = compare_entry(d, b, h, settings)
        except HarnessError:
            raise
        except Exception as e:  # one document's failure is its own error
            if unreadable := input_error(e, b, h):
                raise unreadable from e
            print(f"renderdiff: {printable(d)}: {traceback_text(e)}", file=sys.stderr)
            res = failed(d, b, h, settings, e)
        images += keep_images(res, MAX_REPORT_IMAGE_BYTES - images)
        results.append(res)
    return results


def keep_images(res: DocResult, room: int) -> int:
    """The bytes of res's images, or 0 when they do not fit in room and are dropped."""
    size = sum(
        len(png or b"") for v in res.visuals for png in (v.base_png, v.head_png, v.overlay_png)
    )
    if size <= room:
        return size
    res.visuals = []
    res.notes.append(
        f"its images are left out of report.html, which holds at most {MAX_REPORT_IMAGE_BYTES} "
        "bytes of images"
    )
    return 0
