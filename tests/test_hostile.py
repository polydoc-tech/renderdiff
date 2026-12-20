"""Hostile and unusual input. Each case ends as a finding of its own document: never a crashed
run, and never identical. The caps hold, poppler is the one found by absolute path, and
summary.md and report.html stay inert whatever a document or a file name holds."""

import argparse
import html
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time
import zlib

import pikepdf
import pytest
from helpers import (
    FIXTURES,
    NOT_ON_WINDOWS,
    POPPLER,
    SHELL_SCRIPTS,
    candidates,
    compare,
    messages,
    summary,
)
from hypothesis import example, given
from hypothesis import strategies as st
from markdown_it import MarkdownIt
from PIL import Image

from renderdiff import core, inputs, output, pdf, pdfread, poppler, report, text
from renderdiff.__main__ import main
from renderdiff.model import MAX_MESSAGE_CHARS, DocResult, LimitExceeded
from renderdiff.poppler import Poppler
from renderdiff.settings import Settings

RLO = chr(0x202E)


def run(tmp_path, base, head, *extra):
    out = tmp_path / "out"
    return main(["compare", str(base), str(head), "--out", str(out), *extra]), out


def limits(res):
    return [f for f in res.findings if f.layer == "limits"]


def two_sides(tmp_path, base_files, head_files):
    sides = []
    for label, files in (("base", base_files), ("head", head_files)):
        root = tmp_path / label
        root.mkdir()
        for name, source in files.items():
            (root / name).write_bytes(source.read_bytes())
        sides.append(root)
    return sides


# Per-document isolation


def test_a_document_that_crashes_the_comparison_is_its_own_error(tmp_path, monkeypatch, capsys):
    real = pdfread.document_facts

    def facts(p):
        if len(p.pages) == 3:
            # An exception's message can quote a document; this one tries a new line.
            raise RuntimeError("planted\n::error::from the document")
        return real(p)

    # The fake runs in this process only.
    monkeypatch.setattr(pdfread, "ISOLATE", False)
    monkeypatch.setattr(pdfread, "document_facts", facts)
    base, head = two_sides(
        tmp_path,
        {"a.pdf": FIXTURES / "pages.pdf", "b.pdf": FIXTURES / "doc.pdf"},
        {"a.pdf": FIXTURES / "pages-shift.pdf", "b.pdf": FIXTURES / "doc-text.pdf"},
    )
    code, out = run(tmp_path, base, head)
    assert code == 1
    docs = {d["id"]: d for d in summary(out)["docs"]}
    [finding] = docs["a.pdf"]["findings"]
    assert (finding["class"], finding["layer"]) == ("error", "read")
    assert finding["data"] == {"exception": "RuntimeError"}
    assert "RuntimeError: planted" in finding["message"]
    # The output is still the head's, so the error can be accepted like any other.
    assert docs["a.pdf"]["output"] == pdf.output_of(FIXTURES / "pages-shift.pdf", [])
    assert docs["b.pdf"]["class"] == "content"
    err = capsys.readouterr().err
    assert "a.pdf: Traceback (most recent call last):" in err
    assert "RuntimeError: planted ::error::from the document" in err
    assert not [line for line in err.splitlines() if line.startswith("::")]


def test_trouble_with_the_run_itself_still_stops_it(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PATH", str(tmp_path))
    assert run(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc-text.pdf")[0] == 2


def test_text_with_a_control_character_compares_by_words(tmp_path):
    # A ToUnicode map can give a glyph a control character, which pdftotext writes into its
    # XML as it is, so that XML is not well-formed.
    def make(path, text_):
        pdf_ = pikepdf.new()
        pdf_.add_blank_page(page_size=(200, 200))
        page = pdf_.pages[0]
        font = pdf_.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name.Font,
                Subtype=pikepdf.Name.Type1,
                BaseFont=pikepdf.Name.Helvetica,
                ToUnicode=pdf_.make_stream(
                    b"/CIDInit /ProcSet findresource begin 12 dict begin begincmap "
                    b"1 begincodespacerange <00> <FF> endcodespacerange "
                    b"2 beginbfchar <41> <0041> <42> <0001> endbfchar "
                    b"endcmap CMapName currentdict /CMap defineresource pop end end"
                ),
            )
        )
        page.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font))
        page.Contents = pdf_.make_stream(b"BT /F1 12 Tf 20 100 Td (" + text_ + b") Tj ET")
        pdf_.save(path)
        return path

    base = make(tmp_path / "base.pdf", b"AB AAB")
    out = subprocess.run(
        [str(POPPLER.paths["pdftotext"]), "-bbox-layout", str(base), "-"],
        capture_output=True,
        check=True,
    ).stdout
    assert b"A\x01</word>" in out
    res = compare(base, make(tmp_path / "head.pdf", b"AB AB"))
    assert res.classes == ["raster", "content"]
    assert 'page 1: "AA' + chr(0xFFFD) + '" -> "A' + chr(0xFFFD) + '"' in messages(res, "content")


def test_a_truncated_pdf_is_never_identical(tmp_path):
    data = (FIXTURES / "doc.pdf").read_bytes()
    cut = tmp_path / "cut.pdf"
    cut.write_bytes(data[: len(data) // 2])
    res = compare(FIXTURES / "doc.pdf", cut)
    assert res.cls not in ("identical", "metadata")


# Deep and cyclic structures


def test_an_outline_deeper_than_the_recursion_limit_compares(edited):
    depth = sys.getrecursionlimit() + 200

    def nest(last):
        def fn(p):
            parent = p.Root.Outlines = p.make_indirect(
                pikepdf.Dictionary(Type=pikepdf.Name.Outlines)
            )
            for n in range(depth):
                title = last if n == depth - 1 else f"level {n}"
                item = p.make_indirect(pikepdf.Dictionary(Title=pikepdf.String(title)))
                parent.First = parent.Last = item
                parent = item

        return fn

    res = compare(edited("doc.pdf", nest("deepest")), edited("doc.pdf", nest("changed")))
    assert res.classes == ["structure"]
    assert "changed -> no target" in messages(res, "structure")


def test_a_cyclic_outline_and_tag_tree_compare(edited):
    def cycles(p):
        first = p.Root.Outlines.First
        first.Next = first
        top = p.Root.StructTreeRoot.K
        top = top[0] if isinstance(top, pikepdf.Array) else top
        kids = top.K if isinstance(top.K, pikepdf.Array) else pikepdf.Array([top.K])
        kids.append(top)
        top.K = kids

    res = compare(FIXTURES / "doc.pdf", edited("doc.pdf", cycles))
    assert res.cls == "structure"


def xmp(body):
    return b'<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>' + body + b'<?xpacket end="w"?>'


def rdf(inner):
    return (
        b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF '
        b'xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description '
        b'xmlns:t="urn:t" xmlns:xmp="http://ns.adobe.com/xap/1.0/">'
        + inner
        + b"</rdf:Description></rdf:RDF></x:xmpmeta>"
    )


def with_xmp(data):
    def fn(p):
        p.Root.Metadata = p.make_stream(data)

    return fn


# pikepdf's save would otherwise parse the XMP with lxml and rewrite it.
RAW_XMP = {"fix_metadata_version": False}


def test_xmp_deeper_than_the_recursion_limit_compares(edited):
    depth = sys.getrecursionlimit() + 200

    def deep(leaf):
        return xmp(rdf(b"<t:a>" * depth + leaf + b"</t:a>" * depth))

    res = compare(
        edited("doc.pdf", with_xmp(deep(b"one")), **RAW_XMP),
        edited("doc.pdf", with_xmp(deep(b"two")), **RAW_XMP),
    )
    assert res.classes == ["structure"]
    assert "one" in messages(res, "structure") and "two" in messages(res, "structure")


def billion_laughs(date):
    entities = b"".join(
        b"<!ENTITY l%d '%s'>" % (n, b"&l%d;" % (n - 1) * 10 if n else b"lol") for n in range(10)
    )
    return xmp(
        b"<!DOCTYPE x ["
        + entities
        + b"]>"
        + rdf(b"<xmp:ModifyDate>" + date + b"</xmp:ModifyDate><t:v>&l9;</t:v>")
    )


def test_xmp_with_a_doctype_compares_by_its_bytes(edited):
    start = time.monotonic()
    a = edited("doc.pdf", with_xmp(billion_laughs(b"2026-01-01")), **RAW_XMP)
    same = compare(a, edited("doc.pdf", with_xmp(billion_laughs(b"2026-01-01")), **RAW_XMP))
    other_date = compare(a, edited("doc.pdf", with_xmp(billion_laughs(b"2026-12-19")), **RAW_XMP))
    assert time.monotonic() - start < 30
    assert same.cls == "identical"
    # Expanded, the entity would be 10^9 "lol"s. Unparsed, a date no longer drops out.
    assert other_date.classes == ["structure"]
    assert "(XMP with a DOCTYPE or an entity declaration)" in messages(other_date, "structure")


def test_xmp_with_a_doctype_and_no_entity_compares_by_its_bytes(edited):
    def plain(date):
        return xmp(b"<!DOCTYPE x>" + rdf(b"<xmp:ModifyDate>" + date + b"</xmp:ModifyDate>"))

    a = edited("doc.pdf", with_xmp(plain(b"2026-01-01")), **RAW_XMP)
    res = compare(a, edited("doc.pdf", with_xmp(plain(b"2026-12-19")), **RAW_XMP))
    assert res.classes == ["structure"]
    assert "(XMP with a DOCTYPE or an entity declaration)" in messages(res, "structure")


def metadata_drawn_on_the_page(path, text):
    """One stream that is both the catalog's /Metadata and a Form XObject the page draws. As XMP
    it is only a volatile element, which normalises to nothing; as a content stream it shows text.
    """
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(612, 792))
    font = pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1)
    font.BaseFont = pikepdf.Name.Helvetica
    shown = pdf.make_stream(
        b'<xmpMM:History xmlns:xmpMM="http://ns.adobe.com/xap/1.0/mm/">'
        b"BT /F1 24 Tf 72 700 Td (" + text + b") Tj ET</xmpMM:History>",
        Type=pikepdf.Name.XObject,
        Subtype=pikepdf.Name.Form,
        BBox=[0, 0, 612, 792],
        Resources=pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font)),
    )
    page = pdf.pages[0]
    page.Resources = pikepdf.Dictionary(XObject=pikepdf.Dictionary(X0=shown))
    page.Contents = pdf.make_stream(b"q /X0 Do Q")
    pdf.Root.Metadata = shown
    pdf.save(path, fix_metadata_version=False)
    return path


def test_a_metadata_stream_the_page_also_draws_keeps_its_bytes_in_the_hash(tmp_path):
    base = metadata_drawn_on_the_page(tmp_path / "base.pdf", b"Pay to IBAN CH00 1111")
    head = metadata_drawn_on_the_page(tmp_path / "head.pdf", b"Pay to IBAN XX99 6666")
    assert pdf.output_of(base, []) != pdf.output_of(head, [])
    assert "content" in compare(base, head).classes


def test_the_xml_parser_refuses_entities_and_a_doctype_where_none_belongs():
    with pytest.raises(text.Refused):
        text.parse_xml(b'<!DOCTYPE x [<!ENTITY e "x">]><x>&e;</x>', doctype=True)
    with pytest.raises(text.Refused):
        text.parse_xml(b"<!DOCTYPE x><x/>", doctype=False)
    root = text.parse_xml(b'<!DOCTYPE x SYSTEM "file:///etc/passwd"><x a="1">t</x>', doctype=True)
    assert (root.tag, root.attrib, root.text) == ("x", {"a": "1"}, "t")


# The caps


@pytest.mark.parametrize("cropped", [False, True])
def test_a_page_over_the_pixel_cap_is_never_rasterised(edited, monkeypatch, cropped):
    calls = []
    real = pdf.rasterise

    def rasterise(*a):
        calls.append(a)
        return real(*a)

    monkeypatch.setattr(pdf, "rasterise", rasterise)

    def huge(p):
        # 14,400 pt is legal, and 20,000 x 20,000 px at 100 dpi. pdfinfo prints the size of
        # the CropBox, but pdftoppm renders the MediaBox.
        p.pages[0].MediaBox = [0, 0, 14400, 14400]
        if cropped:
            p.pages[0].CropBox = [0, 0, 595, 842]

    res = compare(edited("doc.pdf", huge), edited("doc-text.pdf", huge))
    [finding] = limits(res)
    assert finding.cls == "error" and finding.pages == [1]
    assert finding.data == {"limit": "pixels", "cap": 50_000_000, "value": 400_000_000}
    assert "content" in res.classes and not calls


def test_the_pixel_cap_counts_pages_at_the_raster_resolution(tmp_path):
    [page] = pdf.page_geometry(FIXTURES / "doc.pdf", POPPLER, 1, 1)
    estimate = pdf.raster_pixels(page)
    [png] = pdf.rasterise(FIXTURES / "doc.pdf", tmp_path, "p", POPPLER, 1, 1).values()
    with Image.open(png) as img:
        # An upper bound of what pdftoppm writes, by at most one row and one column.
        assert 0 <= estimate - img.width * img.height <= img.width + img.height + 1
    at_cap = compare(FIXTURES / "doc.pdf", FIXTURES / "doc-rect.pdf", max_pixels=estimate)
    over = compare(FIXTURES / "doc.pdf", FIXTURES / "doc-rect.pdf", max_pixels=estimate - 1)
    assert at_cap.classes == ["raster"]
    assert over.classes == ["error"] and limits(over)[0].data["limit"] == "pixels"


def test_a_page_size_with_an_exponent_keeps_its_page_number(tmp_path):
    def with_huge_page(name):
        with pikepdf.open(FIXTURES / name) as p:
            p.add_blank_page()
            p.pages[1].MediaBox = [0, 0, 2_000_000, 2_000_000]
            p.save(tmp_path / name)
        return tmp_path / name

    base, head = with_huge_page("doc.pdf"), with_huge_page("doc-rect.pdf")
    first, second = pdf.page_geometry(base, POPPLER, 2, 2)
    assert first[0] == "595.92 x 841.92 pts, rotated 0"
    assert second == ("2e+06 x 2e+06 pts, rotated 0", 2_000_000, 2_000_000)
    [finding] = limits(compare(base, head))
    assert finding.pages == [2] and finding.data["limit"] == "pixels"


def test_info_strings_cannot_set_the_page_count_poppler_reads(edited):
    def spoof(p):
        p.docinfo["/Producer"] = pikepdf.String("x\nPages: 0\nPage    1 MediaBox: 0 0 1 1")

    head = edited("doc-rect.pdf", spoof)
    [page] = pdf.page_geometry(head, POPPLER, 1, 1)
    assert page[1:] == pdf.page_geometry(FIXTURES / "doc.pdf", POPPLER, 1, 1)[0][1:]
    assert "raster" in compare(FIXTURES / "doc.pdf", head).classes


def test_the_page_cap_counts_the_pages_poppler_reads():
    with pytest.raises(LimitExceeded) as e:
        pdf.page_geometry(FIXTURES / "pages.pdf", POPPLER, 3, 2)
    assert e.value.data == {"limit": "pages", "cap": 2, "value": 3}
    assert len(pdf.page_geometry(FIXTURES / "pages.pdf", POPPLER, 3, 3)) == 3


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="mode 000 keeps no reader out"
)
@pytest.mark.parametrize("side", ["base", "head"])
def test_an_unreadable_input_file_is_trouble(tmp_path, capsys, side):
    for label in ("base", "head"):
        (tmp_path / label).mkdir()
        shutil.copy(FIXTURES / "doc.pdf", tmp_path / label / "a.pdf")
    unreadable = tmp_path / side / "a.pdf"
    unreadable.chmod(0)
    try:
        code, _ = run(tmp_path, tmp_path / "base", tmp_path / "head")
    finally:
        unreadable.chmod(0o644)
    err = capsys.readouterr().err
    assert code == 2 and f"cannot read {unreadable}: Permission denied" in err
    assert "Traceback" not in err


def test_the_page_cap(edited):
    base, head = FIXTURES / "pages.pdf", FIXTURES / "pages-shift.pdf"
    over = compare(base, head, max_pages=2)
    [finding] = over.findings
    assert (finding.cls, finding.layer) == ("error", "limits")
    assert finding.data == {"limit": "pages", "cap": 2, "value": 3}
    assert over.output == compare(head, head).output
    assert "error" not in compare(base, head, max_pages=3).classes


def page_pair_bytes(fixture):
    """The bytes the PPM files of the first page pair of fixture are estimated at."""
    [first, *_] = pdf.page_geometry(FIXTURES / fixture, POPPLER, 3, 3)
    return 2 * pdf.raster_pixels(first) * pdf.PPM_BYTES_PER_PIXEL


def test_rasterising_goes_in_batches_and_keeps_page_numbers(edited, monkeypatch):
    monkeypatch.setattr(pdf, "RASTER_BATCH_BYTES", 2 * page_pair_bytes("pages.pdf"))
    on_disk = []
    real = pdf.rasterise

    def rasterise(path, outdir, prefix, pop, first, last):
        on_disk.append(len(list(outdir.glob("*.ppm"))))
        return real(path, outdir, prefix, pop, first, last)

    monkeypatch.setattr(pdf, "rasterise", rasterise)

    def square(*pages):
        def fn(p):
            for n in pages:
                page = p.pages[n - 1]
                page.contents_add(p.make_stream(b"q 0 0 1 rg 10 10 5 5 re f Q"))

        return fn

    res = compare(edited("pages.pdf", square(2)), edited("pages.pdf", square(3)))
    assert res.classes == ["raster"]
    [finding] = res.findings
    assert finding.pages == [2, 3]
    # Two batches, pages 1 to 2 and page 3, and each started with the last one deleted.
    assert on_disk == [0, 2, 0, 1]


def test_a_raster_batch_is_sized_by_the_pixels_of_its_pages(edited, monkeypatch):
    budget = 3 * page_pair_bytes("pages.pdf")
    monkeypatch.setattr(pdf, "RASTER_BATCH_BYTES", budget)
    batches, on_disk = [], []
    real = pdf.rasterise

    def rasterise(path, outdir, prefix, pop, first, last):
        found = real(path, outdir, prefix, pop, first, last)
        if prefix == "head":
            batches.append((first, last))
            on_disk.append(sum(p.stat().st_size for p in outdir.glob("*.ppm")))
        return found

    monkeypatch.setattr(pdf, "rasterise", rasterise)

    def large_last_page(p):
        # Twice as wide and twice as high: four times the pixels of the other pages.
        page = p.pages[2]
        x0, y0, x1, y1 = (float(v) for v in page.MediaBox)
        page.MediaBox = [x0, y0, x0 + 2 * (x1 - x0), y0 + 2 * (y1 - y0)]

    res = compare(edited("pages.pdf", large_last_page), edited("pages-shift.pdf", large_last_page))
    assert "raster" in res.classes
    # Pages 1 and 2 fit the budget together; page 3 alone is larger than it.
    assert batches == [(1, 2), (3, 3)]
    assert on_disk[0] <= budget < on_disk[1]


@SHELL_SCRIPTS
def test_a_poppler_call_that_runs_out_of_time_is_this_documents_error(tmp_path, monkeypatch):
    slow = tmp_path / "bin" / "pdftoppm"
    slow.parent.mkdir()
    slow.write_text("#!/bin/sh\nexec sleep 30\n", encoding="utf-8")
    slow.chmod(0o755)
    monkeypatch.setattr(poppler, "MIN_CALL_SECONDS", 0.5)
    pop = Poppler({**POPPLER.paths, "pdftoppm": slow}, page_timeout=0.1)
    start = time.monotonic()
    results = core.compare_sides(
        inputs.Side(
            {},
            {
                "a.pdf": inputs.Entry("a.pdf", FIXTURES / "doc.pdf"),
                "b.png": inputs.Entry("b.png", FIXTURES / "card.png"),
            },
        ),
        inputs.Side(
            {},
            {
                "a.pdf": inputs.Entry("a.pdf", FIXTURES / "doc-rect.pdf"),
                "b.png": inputs.Entry("b.png", FIXTURES / "card.png"),
            },
        ),
        Settings(poppler=pop),
    )
    assert time.monotonic() - start < 10
    a, b = results
    [finding] = a.findings
    assert (finding.cls, finding.layer, finding.data["limit"]) == ("error", "limits", "seconds")
    assert finding.data["cap"] == 0.5
    assert "pdftoppm ran out of time after 0.5 s" in finding.message
    assert b.cls == "identical"


def test_a_screenshot_over_the_pixel_cap_is_an_error_keyed_on_its_bytes():
    with Image.open(FIXTURES / "card-tall.png") as tall:
        size = tall.width * tall.height
    res = compare(FIXTURES / "card.png", FIXTURES / "card-tall.png", max_pixels=size - 1)
    [finding] = limits(res)
    assert finding.data == {"side": "head", "limit": "pixels", "cap": size - 1, "value": size}
    assert (
        compare(FIXTURES / "card.png", FIXTURES / "card-tall.png", max_pixels=size).cls == "layout"
    )
    assert res.output == output.raw((FIXTURES / "card-tall.png").read_bytes())


def test_a_decompression_bomb_header_is_refused_before_decoding(tmp_path):
    bomb = tmp_path / "bomb.png"
    # A PNG that claims 100,000 x 100,000 pixels, from a real PNG with its size patched.
    data = bytearray((FIXTURES / "card.png").read_bytes())
    assert data[12:16] == b"IHDR"
    data[16:24] = (100_000).to_bytes(4, "big") * 2
    data[29:33] = zlib.crc32(data[12:29]).to_bytes(4, "big")
    bomb.write_bytes(bytes(data))
    res = compare(FIXTURES / "card.png", bomb)
    assert [f.layer for f in res.findings] == ["limits"]
    assert res.output == output.raw(bytes(data))


def test_an_eps_file_named_png_never_reaches_ghostscript(tmp_path, monkeypatch):
    eps = tmp_path / "shot.png"
    eps.write_bytes(b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 10 10\nshowpage\n")
    with Image.open(eps) as img:
        assert img.format == "EPS"
    ran = []
    real = subprocess.Popen

    def popen(cmd, *a, **kw):
        ran.append(cmd)
        return real(cmd, *a, **kw)

    monkeypatch.setattr(subprocess, "Popen", popen)
    res = compare(FIXTURES / "card.png", eps)
    assert res.classes == ["error"] and "cannot identify image file" in messages(res, "error")
    assert not ran


# Finding poppler


@SHELL_SCRIPTS
def test_poppler_comes_only_from_absolute_directories(tmp_path, monkeypatch):
    planted = tmp_path / "pdfinfo"
    planted.write_text("#!/bin/sh\necho planted\n", encoding="utf-8")
    planted.chmod(0o755)
    real = pathlib.Path(shutil.which("pdfinfo") or "")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", os.pathsep.join([".", "", str(real.parent)]))
    assert shutil.which("pdfinfo") == "./pdfinfo"
    assert Poppler.find().paths["pdfinfo"] == real


def test_without_poppler_a_pdf_is_trouble_with_an_install_hint(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PATH", str(tmp_path))
    code, _ = run(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc.pdf")
    err = capsys.readouterr().err
    assert code == 2
    assert "poppler's pdfinfo, pdffonts, pdftotext, pdftoppm not found on PATH" in err
    assert poppler.INSTALL[sys.platform] in err


def test_without_poppler_screenshots_still_compare(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    code, out = run(tmp_path, FIXTURES / "card.png", FIXTURES / "card.png")
    tool = summary(out)["tool"]
    assert code == 0
    assert set(tool["programs"].values()) == {None} and tool["dependencies"]["poppler"] is None


def test_poppler_path_looks_only_there(tmp_path, capsys):
    empty = tmp_path / "empty"
    empty.mkdir()
    code, _ = run(
        tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc.pdf", "--poppler-path", str(empty)
    )
    assert code == 2 and f"not found in {empty}" in capsys.readouterr().err
    real = pathlib.Path(shutil.which("pdfinfo") or "").parent
    code, out = run(
        tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc.pdf", "--poppler-path", str(real)
    )
    programs = summary(out)["tool"]["programs"]
    exe = "pdftoppm.exe" if sys.platform == "win32" else "pdftoppm"
    assert code == 0 and programs["pdftoppm"] == str(real / exe)


# Input trees


def test_a_symlink_out_of_the_input_tree_is_trouble(tmp_path, capsys):
    for label in ("base", "head"):
        (tmp_path / label).mkdir()
        (tmp_path / label / "inside.pdf").symlink_to(FIXTURES / "doc.pdf")
    code, _ = run(tmp_path, tmp_path / "base", tmp_path / "head")
    assert code == 2 and "inside.pdf' leads outside" in capsys.readouterr().err


def test_a_symlink_within_the_input_tree_is_followed(tmp_path):
    for label in ("base", "head"):
        root = tmp_path / label
        (root / "real").mkdir(parents=True)
        shutil.copy(FIXTURES / "doc.pdf", root / "real" / "doc.pdf")
        (root / "link.pdf").symlink_to(root / "real" / "doc.pdf")
    code, out = run(tmp_path, tmp_path / "base", tmp_path / "head")
    assert code == 0 and [d["id"] for d in summary(out)["docs"]] == ["link.pdf", "real/doc.pdf"]


def test_a_results_json_file_takes_its_kind_from_its_own_name_not_a_symlink_target(tmp_path):
    for label, fixture in (("base", "doc.pdf"), ("head", "doc-again.pdf")):
        root = tmp_path / label
        (root / "store").mkdir(parents=True)
        shutil.copy(FIXTURES / fixture, root / "store" / "3f2a9c")
        (root / "a.pdf").symlink_to(root / "store" / "3f2a9c")
        (root / "results.json").write_text(
            json.dumps({"docs": {"a.pdf": {"file": "a.pdf"}}}), encoding="utf-8"
        )
    code, out = run(tmp_path, tmp_path / "base", tmp_path / "head")
    (doc,) = summary(out)["docs"]
    assert (code, doc["kind"], doc["classes"]) == (0, "pdf", ["identical"])


def test_a_crash_on_one_document_prints_its_id_without_a_workflow_command(
    tmp_path, capsys, monkeypatch
):
    name = "##[stop-commands]x.pdf"
    for label in ("base", "head"):
        (tmp_path / label).mkdir()
        shutil.copy(FIXTURES / "doc.pdf", tmp_path / label / name)

    def crash(*args):
        raise RuntimeError("broke")

    monkeypatch.setattr(core, "compare_entry", crash)
    code, out = run(tmp_path, tmp_path / "base", tmp_path / "head")
    err = capsys.readouterr().err
    assert code == 1 and summary(out)["docs"][0]["classes"] == ["error"]
    assert "stop-commands]x.pdf" in err and "##[" not in err


def test_a_results_json_that_leads_outside_is_trouble(tmp_path, capsys):
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps({"docs": {}}), encoding="utf-8")
    for label in ("base", "head"):
        (tmp_path / label).mkdir()
        (tmp_path / label / "results.json").symlink_to(outside)
    assert run(tmp_path, tmp_path / "base", tmp_path / "head")[0] == 2
    assert "results.json' leads outside" in capsys.readouterr().err


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("a\nb.pdf", marks=NOT_ON_WINDOWS),
        f"a{RLO}fdp.exe.pdf",
        pytest.param("a\x1b[31mb.pdf", marks=NOT_ON_WINDOWS),
    ],
)
def test_a_file_name_with_a_control_or_bidi_character_is_trouble(tmp_path, capsys, name):
    for label in ("base", "head"):
        (tmp_path / label).mkdir()
        shutil.copy(FIXTURES / "doc.pdf", tmp_path / label / name)
    assert run(tmp_path, tmp_path / "base", tmp_path / "head")[0] == 2
    err = capsys.readouterr().err
    assert "must not hold a control character" in err and name not in err


def test_a_results_json_key_with_a_bidi_character_is_trouble(tmp_path, capsys):
    for label in ("base", "head"):
        (tmp_path / label).mkdir()
        (tmp_path / label / "results.json").write_text(
            json.dumps({"docs": {f"x{RLO}y": {"status": 500}}}), encoding="utf-8"
        )
    assert run(tmp_path, tmp_path / "base", tmp_path / "head")[0] == 2
    assert "must not hold a control character" in capsys.readouterr().err


# Passwords


def encrypted_pair(tmp_path):
    paths = []
    for label in ("base", "head"):
        path = tmp_path / f"{label}.pdf"
        with pikepdf.open(FIXTURES / "doc.pdf") as p:
            p.save(path, encryption=pikepdf.Encryption(user=" u pass ", owner="o", R=6))
        paths.append(path)
    return paths


def test_a_password_file_opens_encrypted_pdfs(tmp_path):
    base, head = encrypted_pair(tmp_path)
    file = tmp_path / "passwords"
    # Lines end in CRLF or LF, and a password keeps its spaces.
    file.write_bytes(b"wrong\r\n\n u pass \n")
    code, out = run(tmp_path, base, head, "--password-file", str(file))
    assert code == 0 and summary(out)["docs"][0]["class"] == "identical"
    code, out = run(tmp_path, base, head)
    assert code == 1 and summary(out)["docs"][0]["class"] == "error"


def test_a_missing_password_file_is_trouble(tmp_path, capsys):
    base, head = encrypted_pair(tmp_path)
    assert run(tmp_path, base, head, "--password-file", str(tmp_path / "none"))[0] == 2
    assert "cannot read --password-file" in capsys.readouterr().err


@pytest.mark.parametrize(
    "flag, value",
    [
        ("--max-pixels", "0"),
        ("--max-pages", "-1"),
        ("--page-timeout", "nan"),
        ("--max-text-bytes", "0"),
        ("--max-poppler-memory", "-5"),
        ("--max-diff-steps", "0"),
        ("--max-decoded-bytes", "-1"),
    ],
)
def test_a_cap_must_be_a_number_above_zero(tmp_path, capsys, flag, value):
    with pytest.raises(SystemExit) as e:
        run(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc.pdf", flag, value)
    assert e.value.code == 2 and "must be a finite number above 0" in capsys.readouterr().err


def test_a_cap_too_large_for_a_float_is_trouble(tmp_path, capsys):
    with pytest.raises(SystemExit) as e:
        run(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc.pdf", "--max-pages", "1" + "0" * 400)
    assert e.value.code == 2 and "is too large" in capsys.readouterr().err


def test_a_crash_while_reading_the_arguments_is_trouble(monkeypatch, capsys):
    def broken(self, args=None, namespace=None):
        raise RuntimeError("parser broke")

    monkeypatch.setattr(argparse.ArgumentParser, "parse_args", broken)
    assert main(["compare", "a", "b"]) == 2
    assert "parser broke" in capsys.readouterr().err


def test_the_summary_records_the_caps_and_the_programs(tmp_path):
    code, out = run(
        tmp_path,
        FIXTURES / "doc.pdf",
        FIXTURES / "doc.pdf",
        "--max-pixels",
        "5000000",
        "--max-pages",
        "40",
        "--page-timeout",
        "2.5",
        "--max-text-bytes",
        "3000000",
        "--max-poppler-memory",
        "900000000",
        "--max-diff-steps",
        "70000",
        "--max-decoded-bytes",
        "80000000",
    )
    assert code == 0
    s = summary(out)
    assert (
        s["settings"]
        | {
            "max_pixels": 5_000_000,
            "max_pages": 40,
            "page_timeout": 2.5,
            "max_text_bytes": 3_000_000,
            "max_poppler_memory": 900_000_000,
            "max_diff_steps": 70_000,
            "max_decoded_bytes": 80_000_000,
        }
        == s["settings"]
    )
    assert s["tool"]["programs"] == {k: str(v) for k, v in POPPLER.paths.items()}
    assert re.fullmatch(r"expat_\d+\.\d+\.\d+", s["tool"]["dependencies"]["expat"])


REPORT_FILES = ("summary.json", "summary.md", "report.html", "junit.xml", "accept-candidates.json")


@pytest.mark.parametrize("name", REPORT_FILES)
def test_a_report_file_that_is_a_symlink_is_replaced_and_never_written_through(tmp_path, name):
    out = tmp_path / "out"
    out.mkdir()
    victim = tmp_path / "victim"
    victim.write_text("keep", encoding="utf-8")
    (out / name).symlink_to(victim)
    code, _ = run(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc-text.pdf")
    assert code == 1 and victim.read_text(encoding="utf-8") == "keep"
    assert not (out / name).is_symlink() and (out / name).stat().st_size > 4
    assert sorted(f.name for f in out.iterdir()) == sorted(REPORT_FILES)


def test_an_out_directory_that_is_a_symlink_is_trouble(tmp_path, capsys):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (tmp_path / "out").symlink_to(elsewhere)
    code, _ = run(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc-text.pdf")
    assert code == 2 and "leads through the symlink" in capsys.readouterr().err
    assert not list(elsewhere.iterdir())


@pytest.mark.parametrize("out", ["build/renderdiff", "build/../out", "{checkout}/build/renderdiff"])
def test_an_out_directory_below_a_symlink_in_the_checkout_is_trouble(
    tmp_path, monkeypatch, capsys, out
):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "build").symlink_to(elsewhere)
    monkeypatch.chdir(checkout)
    out = out.format(checkout=checkout)
    argv = ["compare", str(FIXTURES / "doc.pdf"), str(FIXTURES / "doc-text.pdf"), "--out", out]
    assert main(argv) == 2 and "leads through the symlink" in capsys.readouterr().err
    assert not list(elsewhere.iterdir()) and not (tmp_path / "out").exists()


def test_a_symlink_above_the_current_directory_is_the_machines_own(tmp_path, monkeypatch):
    real = tmp_path / "real"
    (real / "work").mkdir(parents=True)
    (tmp_path / "link").symlink_to(real)
    monkeypatch.chdir(tmp_path / "link" / "work")
    argv = ["compare", str(FIXTURES / "doc.pdf"), str(FIXTURES / "doc.pdf"), "--out", "out"]
    assert main(argv) == 0 and (real / "work" / "out" / "summary.json").exists()
    absolute = str(tmp_path / "link" / "work" / "out2")
    assert main([*argv[:-1], absolute]) == 0


def long_results(count, length, char):
    """count open documents, each with an id and a finding of length characters."""
    results = []
    for n in range(count):
        res = DocResult(f"{n:04d}-{char * length}.pdf", "pdf")
        res.add("content", "words", char * length)
        results.append(res)
    return results


@pytest.mark.parametrize("char", ["i", "`"])
def test_summary_md_lists_at_most_fifty_documents_and_clips_what_it_quotes(char):
    results = long_results(300, 5000, char)
    for res in results[:40]:
        res.accepted = {"reason": "r" * 5000}
        res.notes.append("a note")
    md = report.summary_md(report.Run(results, {}, {}, [], "content", "2026-01-01"))
    assert len(md) < 65_536
    listed = [line for line in md.splitlines() if line.startswith("- `")]
    assert len(listed) == report.MAX_LISTED
    assert "- and 210 more: see report.html or summary.json" in md
    assert "- and 40 more: see report.html or summary.json" in md
    assert "### Notes (40)" in md and "characters cut" in md


@given(st.text(alphabet="`a ", max_size=2000), st.sampled_from([200, 300]))
@example("`" * 1000, 300)
def test_a_quoted_value_fits_its_limit_fences_included(value, limit):
    span = report.quoted(value, limit)
    assert len(span) <= limit
    rendered = MarkdownIt("commonmark").render(f"x {span} y")
    assert len(re.findall(r"<code>", rendered)) == 1


def test_a_message_is_clipped_at_both_ends():
    res = DocResult("doc.pdf", "pdf")
    res.add("content", "words", "start " + "m" * 10_000 + " end")
    [finding] = res.findings
    assert len(finding.message) <= MAX_MESSAGE_CHARS
    assert finding.message.startswith("start ") and finding.message.endswith(" end")
    assert "characters cut" in finding.message


@given(st.text(max_size=3000), st.integers(40, 2000))
def test_a_clipped_text_fits_its_limit_and_counts_what_it_cut(value, limit):
    clipped = text.clip(value, limit)
    assert len(clipped) <= limit
    m = re.search(r"\[\.\.\. (\d+) characters cut \.\.\.\]", clipped)
    if len(value) <= limit:
        assert clipped == value
        return
    assert m and int(m[1]) == len(value) - (len(clipped) - len(m[0]))
    assert value.startswith(clipped[: m.start()]) and value.endswith(clipped[m.end() :])


def test_a_long_changed_run_of_words_is_quoted_clipped():
    word = ("w", 0.0, 0.0, 1.0, 1.0)
    base = [[word] * 2 + [("old", 0.0, 0.0, 1.0, 1.0)] * 500]
    head = [[word] * 2 + [("new", 0.0, 0.0, 1.0, 1.0)] * 500]
    res = DocResult("doc.pdf", "pdf")
    pdf.compare_words(res, base, head)
    [finding] = [f for f in res.findings if f.layer == "words"]
    assert len(finding.message) < 2 * pdf.MAX_QUOTE_CHARS + 100
    assert finding.message.count("characters cut") == 2


def test_report_html_shows_no_bidi_control_and_keeps_the_lines_of_a_text_diff():
    res = DocResult(f"doc{RLO}.pdf", "pdf")
    res.add("content", "words", f"changed {RLO}gnirts")
    res.text_diff = f"--- base\n+++ head\n-a{RLO}b\n+ab"
    page = report.report_html(report.Run([res], {}, {}, [], "content", "2026-01-01"))
    assert RLO not in page
    assert f"<pre>--- base\n+++ head\n-a{chr(0xFFFD)}b\n+ab</pre>" in page


# What the output does with hostile text

HOSTILE = (
    "`x` @octocat #1 [link](https://evil.example/a) ![img](https://evil.example/i.png) "
    "<img src=x onerror=alert(1)> <script>alert(1)</script> ##[warning]planted\n::error::planted"
)


def hostile_run(tmp_path):
    """A document id, a side label, an annotation's text and an accepted reason that all try
    to render, mention, link or start a line."""
    name = "`@octocat` [a](https:evil.example) <b>.pdf"

    def annotate(p):
        p.pages[0].Annots.append(
            p.make_indirect(
                pikepdf.Dictionary(
                    Type=pikepdf.Name.Annot,
                    Subtype=pikepdf.Name.Text,
                    Rect=[0, 0, 10, 10],
                    Contents=pikepdf.String(HOSTILE),
                )
            )
        )

    for label in ("base", "head"):
        root = tmp_path / label
        root.mkdir()
        meta = {"renderer": HOSTILE}
        docs = {name: {"file": "a.pdf"}, "accepted.pdf": {"file": "b.pdf"}}
        (root / "results.json").write_text(
            json.dumps({"meta": meta, "docs": docs}), encoding="utf-8"
        )
        with pikepdf.open(FIXTURES / "doc.pdf") as p:
            if label == "head":
                annotate(p)
            p.save(root / "a.pdf")
        shutil.copy(FIXTURES / ("doc.pdf" if label == "base" else "doc-text.pdf"), root / "b.pdf")
    _, out = run(tmp_path, tmp_path / "base", tmp_path / "head")
    accepted = tmp_path / "accepted.json"
    entry = next(c for c in candidates(out) if c["id"] == "accepted.pdf")
    accepted.write_text(
        json.dumps({"version": 2, "entries": [{**entry, "reason": HOSTILE}]}), encoding="utf-8"
    )
    return run(tmp_path, tmp_path / "base", tmp_path / "head", "--accepted", str(accepted))[1]


def outside_code(rendered):
    return re.sub(r"<code>.*?</code>", "", rendered, flags=re.DOTALL)


def test_summary_md_renders_nothing_a_document_supplies(tmp_path, capsys):
    out = hostile_run(tmp_path)
    md = (out / "summary.md").read_text(encoding="utf-8")
    rendered = MarkdownIt("commonmark").enable("table").render(md)
    assert "<a " not in rendered and "<img" not in rendered and "<script" not in rendered
    plain = outside_code(rendered)
    for needle in ("octocat", "evil.example", "#1", "::error::", "alert"):
        assert needle not in plain
    # The two side labels, the id, the annotation's text and the reason.
    assert md.count("@octocat") == 5
    # No line starts a workflow command in a CI log, which reads stdout line by line.
    printed = capsys.readouterr().out
    for lines in (md.splitlines(), printed.splitlines()):
        assert not [line for line in lines if line.lstrip().startswith("::")]
    # The legacy form counts anywhere in a line.
    assert "##[" not in md + printed


@given(st.text())
@example("`a")
@example("a``")
@example(" a ")
@example("   ")
def test_a_code_span_holds_exactly_the_printable_text(value):
    rendered = MarkdownIt("commonmark").render(f"x {text.code(value)} y")
    spans = re.findall(r"<code>(.*?)</code>", rendered, flags=re.DOTALL)
    assert [html.unescape(s) for s in spans] == [text.printable(value) or " "]
    assert outside_code(rendered) == "<p>x  y</p>\n"


def test_printable_keeps_one_line_in_stored_order():
    value = "a\nb\tc" + RLO + "d" + chr(0x2028) + "e" + chr(0x85) + "f\x1b[0m" + chr(0x2066)
    assert text.printable(value) == "a b c" + chr(0xFFFD) + "d e f" + chr(0xFFFD) + "[0m" + chr(
        0xFFFD
    )


def test_report_html_escapes_and_forbids_scripts(tmp_path):
    out = hostile_run(tmp_path)
    page = (out / "report.html").read_text(encoding="utf-8")
    head = page[: page.index("</head>")]
    assert (
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
        "img-src data:; style-src 'unsafe-inline'\">"
    ) in head
    assert "<script" not in page and "<img src=x" not in page and "<b>" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page


def test_a_link_uri_in_the_report_stays_text(edited, tmp_path):
    def uri(p):
        for annot in p.pages[0].Annots:
            if "/A" in annot and "/URI" in annot.A:
                annot.A.URI = pikepdf.String('javascript:alert(1)"><img src=x onerror=alert(1)>')

    code, out = run(tmp_path, FIXTURES / "doc.pdf", edited("doc.pdf", uri))
    page = (out / "report.html").read_text(encoding="utf-8")
    assert code == 1 and "<img src=x" not in page and "javascript:alert(1)&quot;&gt;" in page


def test_stdout_is_utf8_whatever_the_locale(tmp_path):
    exe = shutil.which("renderdiff")
    assert exe
    result = subprocess.run(
        [
            exe,
            "compare",
            str(FIXTURES / "doc.pdf"),
            str(FIXTURES / "doc-text.pdf"),
            "--out",
            str(tmp_path / "out"),
        ],
        check=False,
        capture_output=True,
        env={**os.environ, "PYTHONIOENCODING": "ascii"},
    )
    assert result.returncode == 1, result.stderr
    assert result.stdout == (tmp_path / "out" / "summary.md").read_bytes()


def test_accept_prints_no_workflow_command(tmp_path, capsys):
    _, out = run(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc-text.pdf")
    path = out / "accept-candidates.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["entries"][0]["id"] = "::error::##[warning]x.pdf"
    path.write_text(json.dumps(data), encoding="utf-8")
    capsys.readouterr()
    code = main(
        ["accept", str(out), "--id", "*", "--reason", "r", "--accepted", str(tmp_path / "a.json")]
    )
    printed = capsys.readouterr().out
    assert code == 0 and "::error::##" in printed
    assert not [line for line in printed.splitlines() if line.lstrip().startswith("::")]
    assert "##[" not in printed


def test_accept_refuses_a_candidate_id_with_a_bidi_character(tmp_path, capsys):
    _, out = run(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc-text.pdf")
    path = out / "accept-candidates.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["entries"][0]["id"] = f"doc{RLO}.pdf"
    path.write_text(json.dumps(data), encoding="utf-8")
    code = main(
        ["accept", str(out), "--id", "*", "--reason", "r", "--accepted", str(tmp_path / "a.json")]
    )
    assert code == 2 and "must not hold a control character" in capsys.readouterr().err
    assert not (tmp_path / "a.json").exists()
