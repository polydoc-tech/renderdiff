"""Compare two PDFs layer by layer: bytes, pages, words, fonts, structure, pixels. What qpdf
reads, the hash and the structure, comes from pdfread; poppler reads the rest."""

import codecs
import collections
import math
import pathlib
import re
import tempfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import Any

from . import diff, output, pdfread, pixels
from .model import DocResult, LimitExceeded, Visual
from .poppler import Poppler, ToolFailed, call_seconds
from .settings import MAX_DECODED_BYTES, MAX_DIFF_STEPS, MAX_PAGES, Settings
from .text import clip, xml_parser, xml_text

DPI = 100
# pdftoppm writes raw PPM, 3 bytes a pixel. PNG took 20 times as long, almost all of it in
# compressing: 100 pages took 8.3 s as PNG and 0.4 s as PPM (measured 2026-12-19).
PPM_BYTES_PER_PIXEL = 3
# Pages are rendered in batches whose PPM files, both sides together, take at most this many
# bytes, and each batch is deleted once compared. So a long document never has all its pages
# on disk at once, and nor does a batch of large pages. A page pair alone can be larger: at the
# pixel cap it takes 300 MB.
RASTER_BATCH_BYTES = 256 * 2**20
# A word box that moved by more than this counts as layout. Provisional: set from
# Chrome-to-Chrome comparisons only.
LAYOUT_TOLERANCE_PT = 0.5
MAX_MESSAGES = 5
# Characters of one item of a message, and of one quoted run of words.
MAX_ITEM_CHARS = 300
MAX_QUOTE_CHARS = 100
MAX_VISUAL_PAGES = 5
MAX_TEXT_DIFF_LINES = 200
XHTML = "{http://www.w3.org/1999/xhtml}"
# pdftotext's XML is read in pieces of this size.
READ_BYTES = 2**20

# A word and its box: text, xMin, yMin, xMax, yMax.
Word = tuple[str, float, float, float, float]
# A page as pdfinfo gives it: "<width> x <height> pts, rotated <degrees>", width, height.
Page = tuple[str, float, float]


def page_geometry(path: pathlib.Path, pop: Poppler, pages: int, max_pages: int) -> list[Page]:
    """Every page as poppler reads it: the size and rotation pdfinfo prints, and the width
    and height of the MediaBox, which pdftoppm renders. pikepdf and poppler can count a
    damaged page tree differently, so the page cap applies to poppler's count too."""
    out = pop.run("pdfinfo", "-box", "-f", "1", "-l", str(max_pages), str(path), pages=pages)
    # pdfinfo prints the document's Info strings, line breaks and all, before its own
    # "Pages:" line, so only what follows the last one is pdfinfo's.
    counts = list(re.finditer(r"^Pages:\s+(\d+)$", out, re.MULTILINE))
    if not counts:
        raise ToolFailed(f"pdfinfo printed no page count for {path.name}")
    count, out = counts[-1], out[counts[-1].end() :]
    if int(count[1]) > max_pages:
        raise LimitExceeded(
            "pages",
            max_pages,
            f"{count[1]} pages as poppler reads them, over the page cap of {max_pages}, so the "
            "pages were not compared",
            value=int(count[1]),
        )

    def per_page(field: str, value: str) -> dict[int, tuple[str, ...]]:
        found = re.findall(rf"^Page\s+(\d+) {field}:\s+{value}$", out, re.MULTILINE)
        return {int(n): tuple(v) for n, *v in found}

    # pdfinfo prints a size with %g, so a very large or small one has an exponent.
    sizes = per_page("size", r"(\S+ x \S+) pts.*")
    rots = per_page("rot", r"(\d+)")
    boxes = per_page("MediaBox", r"(\S+)\s+(\S+)\s+(\S+)\s+(\S+)")
    geometry = []
    for n in range(1, int(count[1]) + 1):
        if n not in sizes or n not in boxes:
            raise ToolFailed(f"pdfinfo printed no size for page {n} of {path.name}")
        x0, y0, x1, y1 = map(float, boxes[n])
        rot = rots.get(n, ("0",))[0]
        geometry.append((f"{sizes[n][0]} pts, rotated {rot}", abs(x1 - x0), abs(y1 - y0)))
    return geometry


def raster_pixels(page: Page) -> int:
    """The pixels pdftoppm makes of a page at DPI, rounded up."""
    return math.ceil(page[1] * DPI / 72) * math.ceil(page[2] * DPI / 72)


def words(path: pathlib.Path, pop: Poppler, pages: int) -> list[list[Word]]:
    """The words of each page with their boxes. pdftotext's XML is parsed as it is read, so
    only the words are kept in memory, not the XML or a tree of it."""
    out: list[list[Word]] = []
    box: dict[str, str] | None = None
    chars: list[str] = []
    page_tag, word_tag = XHTML[1:] + "page", XHTML[1:] + "word"

    def start(tag: str, attrs: dict[str, str]) -> None:
        nonlocal box
        if tag == page_tag:
            out.append([])
        elif tag == word_tag:
            box = attrs
            chars.clear()

    def data(text: str) -> None:
        if box is not None:
            chars.append(text)

    def end(tag: str) -> None:
        nonlocal box
        if tag == word_tag and box is not None:
            if not out:
                out.append([])
            out[-1].append(
                (
                    "".join(chars),
                    float(box["xMin"]),
                    float(box["yMin"]),
                    float(box["xMax"]),
                    float(box["yMax"]),
                )
            )
            box = None

    parser = xml_parser(doctype=True)
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = data
    utf8 = codecs.getincrementaldecoder("utf-8")("replace")
    with pop.output("pdftotext", "-bbox-layout", str(path), "-", pages=pages) as f:
        # pdftotext escapes markup in the PDF's text, but passes on control characters that
        # XML cannot hold, which a PDF's text can map to.
        while chunk := f.read(READ_BYTES):
            parser.Parse(xml_text(utf8.decode(chunk)).encode(), False)
        parser.Parse(xml_text(utf8.decode(b"", final=True)).encode(), True)
    return out


def fonts(path: pathlib.Path, pop: Poppler, pages: int) -> set[tuple[str, str, str, str]]:
    out: set[tuple[str, str, str, str]] = set()
    for line in pop.run("pdffonts", str(path), pages=pages).splitlines()[2:]:
        parts = line.rsplit(None, 5)
        if len(parts) != 6:
            continue
        head, emb = parts[0].split(), parts[1]
        name = re.sub(r"^[A-Z]{6}\+", "", head[0])
        out.add(
            (name, " ".join(head[1:-1]), head[-1], "embedded" if emb == "yes" else "not embedded")
        )
    return out


def struct_tree(path: pathlib.Path, pop: Poppler, pages: int) -> str:
    # Object numbers of referenced annotations depend on serialisation, and element IDs
    # on the producer's counters (Chrome's shift when a style tag is added). IDs are
    # renumbered in order of appearance, so a reference such as a TD's /Headers still
    # shows when it points at another element.
    text = re.sub(
        r"Object \d+ \d+", "Object", pop.run("pdfinfo", "-struct", str(path), pages=pages)
    )
    ids = {
        element_id: f"#{n}"
        for n, element_id in enumerate(dict.fromkeys(re.findall(r"<([^<>\s]+)>:", text)), start=1)
    }
    if not ids:
        return text
    return re.sub(r"(?<=[<(])([^<>()\s]+)(?=[>)])", lambda m: ids.get(m[1], m[1]), text)


def capped(items: list[str]) -> str:
    more = len(items) - MAX_MESSAGES
    shown = [clip(item, MAX_ITEM_CHARS) for item in items[:MAX_MESSAGES]]
    return "; ".join(shown) + (f"; and {more} more" if more > 0 else "")


def compare_lists(
    res: DocResult, cls: str, layer: str, label: str, a: list[str], b: list[str]
) -> None:
    if a == b:
        return
    ca, cb = collections.Counter(a), collections.Counter(b)
    removed, added = list((ca - cb).elements()), list((cb - ca).elements())
    parts = [f"removed {x}" for x in removed] + [f"added {x}" for x in added]
    res.add(
        cls,
        layer,
        f"{label}: " + capped(parts or ["order changed"]),
        data={"removed": len(removed), "added": len(added)},
    )


def compare_dicts(
    res: DocResult,
    cls: str,
    layer: str,
    label: str,
    a: Mapping[str, object],
    b: Mapping[str, object],
) -> None:
    keys = sorted(k for k in a.keys() | b.keys() if a.get(k) != b.get(k))
    if keys:
        res.add(
            cls,
            layer,
            f"{label}: "
            + capped([f"{k} {a.get(k, '(none)')} -> {b.get(k, '(none)')}" for k in keys]),
            data={"keys": keys},
        )


def compare_words(
    res: DocResult,
    base: list[list[Word]],
    head: list[list[Word]],
    max_steps: int = MAX_DIFF_STEPS,
) -> None:
    bflat = [(p + 1, w) for p, page in enumerate(base) for w in page]
    hflat = [(p + 1, w) for p, page in enumerate(head) for w in page]
    btext, htext = [w[0] for _, w in bflat], [w[0] for _, w in hflat]
    ops: Sequence[diff.Opcode]
    try:
        ops = diff.opcodes(btext, htext, max_steps)
    except LimitExceeded as e:
        res.add(
            "error",
            "limits",
            f"the word diff of {len(btext)} and {len(htext)} words went {e}, so the words "
            "were not compared",
            data=e.data,
        )
        return
    changes: list[str] = []
    moved: list[tuple[float, str]] = []
    repaged: list[str] = []
    # Pages of the head, or of the base for text the head no longer has.
    changed_pages: set[int] = set()
    moved_pages: set[int] = set()
    repaged_pages: set[int] = set()
    for tag, i1, i2, j1, j2 in ops:
        if tag != "equal":
            old = clip(" ".join(btext[i1:i2]), MAX_QUOTE_CHARS)
            new = clip(" ".join(htext[j1:j2]), MAX_QUOTE_CHARS)
            page = hflat[j1][0] if j1 < len(hflat) else bflat[i1][0]
            changed_pages.add(page)
            changes.append(
                f'page {page}: "{old}" -> "{new}"'
                if old and new
                else f'page {page}: removed "{old}"'
                if old
                else f'page {page}: added "{new}"'
            )
            continue
        for k in range(i2 - i1):
            (bp, b), (hp, h) = bflat[i1 + k], hflat[j1 + k]
            if bp != hp:
                repaged.append(f'"{b[0]}" from page {bp} to page {hp}')
                repaged_pages.add(hp)
                continue
            delta = max(abs(x - y) for x, y in zip(b[1:], h[1:], strict=True))
            if delta > LAYOUT_TOLERANCE_PT:
                moved.append((delta, f'"{b[0]}" on page {bp} by {delta:.2f} pt'))
                moved_pages.add(hp)
    if changes:
        res.add(
            "content",
            "words",
            f"text changed ({len(changes)} places): " + capped(changes),
            pages=sorted(changed_pages),
            data={"places": len(changes)},
        )
    if repaged:
        res.add(
            "layout",
            "words",
            f"page breaks moved, {len(repaged)} words on another page: " + capped(repaged),
            pages=sorted(repaged_pages),
            data={"repaged_words": len(repaged)},
        )
    if moved:
        moved.sort(reverse=True)
        res.add(
            "layout",
            "words",
            f"{len(moved)} words moved by more than {LAYOUT_TOLERANCE_PT} pt: "
            + capped([m for _, m in moved]),
            pages=sorted(moved_pages),
            data={
                "moved_words": len(moved),
                "max_shift_pt": round(moved[0][0], 2),
                "tolerance_pt": LAYOUT_TOLERANCE_PT,
            },
        )


def compare_tag_trees(res: DocResult, base: str, head: str, max_steps: int) -> None:
    if base == head:
        return
    a, b = base.splitlines(), head.splitlines()
    try:
        ops = diff.opcodes(a, b, max_steps)
    except LimitExceeded as e:
        res.add(
            "error",
            "limits",
            f"the tag tree diff of {len(a)} and {len(b)} lines went {e}, so the tag trees were "
            "not compared",
            data=e.data,
        )
        return
    removed = [line for tag, i1, i2, _, _ in ops if tag != "equal" for line in a[i1:i2]]
    added = [line for tag, _, _, j1, j2 in ops if tag != "equal" for line in b[j1:j2]]
    res.add(
        "structure",
        "tags",
        "tag tree changed: "
        + capped([f"-{line.strip()}" for line in removed] + [f"+{line.strip()}" for line in added]),
        data={"removed": len(removed), "added": len(added)},
    )


def text_diff(
    base: pathlib.Path, head: pathlib.Path, pop: Poppler, pages: tuple[int, int], max_steps: int
) -> str:
    a = pop.run("pdftotext", "-layout", str(base), "-", pages=pages[0]).splitlines()
    b = pop.run("pdftotext", "-layout", str(head), "-", pages=pages[1]).splitlines()
    try:
        lines = list(diff.unified(a, b, ("base", "head"), 2, max_steps))
    except LimitExceeded as e:
        return f"No text diff: the diff of {len(a)} and {len(b)} lines went {e}."
    if len(lines) > MAX_TEXT_DIFF_LINES:
        lines = [*lines[:MAX_TEXT_DIFF_LINES], f"... {len(lines) - MAX_TEXT_DIFF_LINES} more lines"]
    return "\n".join(lines)


def rasterise(
    path: pathlib.Path, outdir: pathlib.Path, prefix: str, pop: Poppler, first: int, last: int
) -> dict[int, pathlib.Path]:
    """Pages first to last as PPM files in outdir, by page number."""
    pop.run(
        "pdftoppm",
        "-r",
        str(DPI),
        "-f",
        str(first),
        "-l",
        str(last),
        str(path),
        str(outdir / prefix),
        pages=last - first + 1,
    )
    return {int(p.stem.rsplit("-", 1)[1]): p for p in outdir.glob(f"{prefix}-*.ppm")}


def batches(pair_pixels: list[int]) -> Iterator[tuple[int, int]]:
    """Page ranges, first to last, whose PPM files take at most RASTER_BATCH_BYTES, given the
    pixels of each page pair; a page pair larger than that is a batch of its own."""
    first, size = 1, 0
    for n, pixels_of_pair in enumerate(pair_pixels, start=1):
        cost = pixels_of_pair * PPM_BYTES_PER_PIXEL
        if n > first and size + cost > RASTER_BATCH_BYTES:
            yield first, n - 1
            first, size = n, 0
        size += cost
    if pair_pixels:
        yield first, len(pair_pixels)


def compare_raster(
    res: DocResult,
    base: pathlib.Path,
    head: pathlib.Path,
    tmp: pathlib.Path,
    geometry: tuple[list[Page], list[Page]],
    settings: Settings,
) -> None:
    # A page on one side only is a page count finding already, so zip stops at the shorter.
    sizes = {
        n: max(raster_pixels(b), raster_pixels(h))
        for n, (b, h) in enumerate(zip(*geometry, strict=False), start=1)
    }
    over = [n for n, size in sizes.items() if size > settings.max_pixels]
    if over:
        res.add(
            "error",
            "limits",
            f"{len(over)} pages over the pixel cap of {settings.max_pixels} at {DPI} dpi, "
            "so no page was rasterised: " + capped([f"page {n}: {sizes[n]} px" for n in over]),
            pages=over,
            data={"limit": "pixels", "cap": settings.max_pixels, "value": max(sizes.values())},
        )
        return
    changed: list[str] = []
    pages: list[int] = []
    changed_px = max_delta = 0
    pair_pixels = [raster_pixels(b) + raster_pixels(h) for b, h in zip(*geometry, strict=False)]
    for first, last in batches(pair_pixels):
        bppm = rasterise(base, tmp, "base", settings.poppler, first, last)
        hppm = rasterise(head, tmp, "head", settings.poppler, first, last)
        try:
            for n in range(first, last + 1):
                if n not in bppm or n not in hppm:
                    raise ToolFailed(f"pdftoppm wrote no image of page {n}")
                a, _ = pixels.load(bppm[n], settings.max_pixels, pixels.PAGE_FORMATS, "RGB")
                b, _ = pixels.load(hppm[n], settings.max_pixels, pixels.PAGE_FORMATS, "RGB")
                shown = len(res.visuals) < MAX_VISUAL_PAGES
                change = pixels.compare_sizes(a, b, 0, shown)
                if change.identical:
                    continue
                changed.append(f"page {n}: {change.summary}")
                pages.append(n)
                changed_px += change.changed
                max_delta = max(max_delta, change.max_delta)
                if shown:
                    res.visuals.append(
                        Visual(
                            f"page {n}", pixels.preview(a), pixels.preview(b), change.overlay_png
                        )
                    )
        finally:
            for ppm in [*bppm.values(), *hppm.values()]:
                ppm.unlink()
    if changed:
        res.add(
            "raster",
            "raster",
            f"{len(changed)} pages differ at {DPI} dpi: " + capped(changed),
            pages=pages,
            data={"dpi": DPI, "changed_px": changed_px, "max_delta": max_delta},
        )


def output_of(
    path: pathlib.Path,
    passwords: list[str],
    cap: int = MAX_DECODED_BYTES,
    timeout: Callable[[int], float] = call_seconds,
    max_pages: int = MAX_PAGES,
) -> str:
    """The output key of one PDF: normalised, or its raw bytes when it cannot be opened, decodes
    to more than cap bytes, or runs out of time."""
    try:
        look = pdfread.first_look(path, tuple(passwords), cap, timeout, max_pages)
    except (pdfread.Unreadable, LimitExceeded):
        return output.raw(path.read_bytes())
    return output.digest(output.PDF, look.hash)


def compare(res: DocResult, base: pathlib.Path, head: pathlib.Path, settings: Settings) -> None:
    """A lost attachment named in settings.critical_attachments, matched without case, is a
    checks finding, the block class, instead of a structure one. A side that decodes to more
    than settings.max_decoded_bytes is an error on the layer limits."""
    try:
        compare_pdfs(res, base, head, settings)
    except LimitExceeded as e:
        res.add("error", "limits", str(e), data=e.data)
        if res.output is None:
            res.output = output.raw(head.read_bytes())


def compare_pdfs(
    res: DocResult, base: pathlib.Path, head: pathlib.Path, settings: Settings
) -> None:
    passwords = tuple(settings.passwords)
    cap = settings.max_decoded_bytes
    # Findings already made come from results.json, not from the files.
    own = len(res.findings)
    looks: dict[str, pdfread.Look] = {}
    errors: dict[str, pdfread.Unreadable | LimitExceeded] = {}
    for side, path in (("base", base), ("head", head)):
        try:
            looks[side] = pdfread.first_look(
                path, passwords, cap, settings.poppler.timeout, settings.max_pages
            )
        except (pdfread.Unreadable, LimitExceeded) as e:
            errors[side] = e
    for side, error in errors.items():
        if isinstance(error, pdfread.Unreadable):
            res.add(
                "error",
                "read",
                f"the {side} output is not a readable PDF: {error}",
                data={"side": side},
            )
    # In this order: the head's output first, and the base's cap only when both sides open.
    if "head" in looks:
        res.output = output.digest(output.PDF, looks["head"].hash)
    elif isinstance(errors["head"], LimitExceeded):
        raise errors["head"]
    else:
        res.output = output.raw(head.read_bytes())
    if any(isinstance(error, pdfread.Unreadable) for error in errors.values()):
        return
    if "base" in errors:
        raise errors["base"]
    blook, hlook = looks["base"], looks["head"]
    if blook.hash == hlook.hash:
        return
    res.base_pages, res.head_pages = blook.pages, hlook.pages
    most = max(res.base_pages, res.head_pages)
    if most > settings.max_pages:
        res.add(
            "error",
            "limits",
            f"{most} pages, over the page cap of {settings.max_pages}, so the pages were "
            "not compared",
            data={"limit": "pages", "cap": settings.max_pages, "value": most},
        )
        return
    with tempfile.TemporaryDirectory() as t:
        tmp = pathlib.Path(t)
        bd, hd = (
            pdfread.isolated(
                pdfread.details,
                path,
                look.password,
                cap,
                tmp / f"{side}.pdf",
                cap=cap,
                seconds=settings.poppler.timeout(look.pages),
            )
            for side, path, look in (("base", base, blook), ("head", head, hlook))
        )
        if bd.tool_hash == hd.tool_hash:
            compare_dicts(
                res,
                "metadata",
                "metadata",
                "producer",
                bd.facts["tool_info"] | bd.facts["xmp_tool"],
                hd.facts["tool_info"] | hd.facts["xmp_tool"],
            )
            if len(res.findings) == own:
                res.add("metadata", "metadata", "Producer or Creator differ")
            return
        try:
            compare_layers(res, bd.facts, hd.facts, bd.readable, hd.readable, tmp, settings)
        except ToolFailed as e:
            res.add("error", "read", f"poppler cannot read one side: {e}")
        except LimitExceeded as e:
            res.add("error", "limits", str(e), data=e.data)


def compare_layers(
    res: DocResult,
    bfacts: dict[str, Any],
    hfacts: dict[str, Any],
    base: pathlib.Path,
    head: pathlib.Path,
    tmp: pathlib.Path,
    settings: Settings,
) -> None:
    own = len(res.findings)
    pop = settings.poppler
    bpages, hpages = res.base_pages or 0, res.head_pages or 0
    if bpages != hpages:
        res.add(
            "layout",
            "pages",
            f"page count {bpages} -> {hpages}",
            data={"base": bpages, "head": hpages},
        )
    bgeo = page_geometry(base, pop, bpages, settings.max_pages)
    hgeo = page_geometry(head, pop, hpages, settings.max_pages)
    # From here on poppler reads the files, so its page counts size the timeouts.
    bpages, hpages = len(bgeo), len(hgeo)
    # A page on one side only is a page count finding already.
    pairs = enumerate(zip(bgeo, hgeo, strict=False), start=1)
    geo = {n: f"page {n} {a[0]} -> {b[0]}" for n, (a, b) in pairs if a[0] != b[0]}
    if geo:
        res.add(
            "layout",
            "pages",
            "page size or rotation changed: " + capped(list(geo.values())),
            pages=list(geo),
        )
    compare_words(res, words(base, pop, bpages), words(head, pop, hpages), settings.max_diff_steps)
    bf, hf = fonts(base, pop, bpages), fonts(head, pop, hpages)
    if bf != hf:
        res.add(
            "fonts",
            "fonts",
            "fonts: "
            + capped(
                [f"removed {', '.join(f)}" for f in sorted(bf - hf)]
                + [f"added {', '.join(f)}" for f in sorted(hf - bf)]
            ),
            data={"removed": len(bf - hf), "added": len(hf - bf)},
        )
    for key, layer in (
        ("links", "links"),
        ("annotations", "annotations"),
        ("outline", "outline"),
        ("tag_attributes", "tags"),
    ):
        compare_lists(res, "structure", layer, key.replace("_", " "), bfacts[key], hfacts[key])
    compare_tag_trees(
        res, struct_tree(base, pop, bpages), struct_tree(head, pop, hpages), settings.max_diff_steps
    )
    for key in ("catalog", "rolemap", "info", "xmp"):
        compare_dicts(res, "structure", key, key, bfacts[key], hfacts[key])
    if bfacts["version"] != hfacts["version"]:
        res.add(
            "structure",
            "version",
            f"PDF version {bfacts['version']} -> {hfacts['version']}",
            data={"base": bfacts["version"], "head": hfacts["version"]},
        )
    if bfacts["encryption"] != hfacts["encryption"]:
        res.add(
            "structure",
            "encryption",
            f"encryption {bfacts['encryption']} -> {hfacts['encryption']}",
            data={"base": bfacts["encryption"], "head": hfacts["encryption"]},
        )
    ba, ha = bfacts["attachments"], hfacts["attachments"]
    critical = {n.lower() for n in settings.critical_attachments}
    for name in sorted(ba.keys() - ha.keys()):
        if name.lower() in critical:
            res.add(
                "checks",
                "attachments",
                f"critical attachment {name} missing",
                data={"name": name},
            )
        else:
            res.add("structure", "attachments", f"attachment {name} missing", data={"name": name})
    compare_dicts(
        res,
        "structure",
        "attachments",
        "attachments",
        {k: v for k, v in ba.items() if k in ha},
        ha,
    )
    compare_dicts(
        res,
        "metadata",
        "metadata",
        "producer",
        bfacts["tool_info"] | bfacts["xmp_tool"],
        hfacts["tool_info"] | hfacts["xmp_tool"],
    )
    compare_raster(res, base, head, tmp, (bgeo, hgeo), settings)
    if any(f.cls != "metadata" for f in res.findings[own:]):
        res.text_diff = text_diff(base, head, pop, (bpages, hpages), settings.max_diff_steps)
    else:
        res.add(
            "unexplained",
            "hash",
            "the bytes differ, but text, positions, fonts, structure and pixels "
            f"at {DPI} dpi are equal",
        )
