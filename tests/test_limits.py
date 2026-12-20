"""The caps on work, memory and output that a crafted document could otherwise drive without
bound: the diff steps, the text poppler prints, the bytes a PDF decodes to, and the images
report.html holds. Each ends as an error finding on the layer limits, in bounded time."""

import difflib
import io
import os
import pathlib
import random
import re
import signal
import subprocess
import sys
import time
import zlib

import numpy as np
import pikepdf
import pytest
from helpers import FIXTURES, POPPLER, SHELL_SCRIPTS, compare
from hypothesis import given
from hypothesis import strategies as st
from PIL import Image

from renderdiff import core, diff, inputs, output, pdf, pdfread, pixels, poppler, settings
from renderdiff.model import DocResult, HarnessError, LimitExceeded
from renderdiff.poppler import Poppler
from renderdiff.settings import Settings

# Two word lists on which SequenceMatcher takes cubic time: 4,000 words took 183 s.
CUBIC = (["x", "y"] * 2000, ["x", "x", "y", "y"] * 1000)
WORDS = st.lists(st.sampled_from("abcd"), max_size=40)


def limits(res):
    return [f for f in res.findings if f.layer == "limits"]


def first_look(path=FIXTURES / "doc.pdf"):
    return pdfread.first_look(path, (), 2**30, poppler.call_seconds, settings.MAX_PAGES)


def font(p):
    return p.make_indirect(
        pikepdf.Dictionary(
            Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica
        )
    )


def lines(path, *runs):
    """A one-page PDF that shows each run on a line of its own."""
    with pikepdf.new() as p:
        p.add_blank_page()
        p.pages[0].Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font(p)))
        shown = "".join(f"BT /F1 6 Tf 20 {700 - 8 * n} Td ({r}) Tj ET " for n, r in enumerate(runs))
        p.pages[0].Contents = p.make_stream(shown.encode())
        p.save(path)
    return path


# The diff cap


@given(WORDS, WORDS)
def test_below_its_cap_the_matcher_is_difflibs(a, b):
    want = difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
    assert diff.Matcher(a, b, 10**9).get_opcodes() == want


@given(WORDS, WORDS)
def test_the_opcodes_turn_a_into_b(a, b):
    ops = diff.opcodes(a, b, 10**9)
    ends = [(0, 0)] + [(i2, j2) for _, _, i2, _, j2 in ops]
    assert [(i1, j1) for _, i1, _, j1, _ in ops] == ends[:-1]
    assert ends[-1] == (len(a), len(b))
    for tag, i1, i2, j1, j2 in ops:
        assert (tag == "equal") == (a[i1:i2] == b[j1:j2])


@given(WORDS, WORDS, st.integers(0, 3))
def test_the_hunks_are_difflibs(a, b, context):
    ops = difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
    want = difflib.SequenceMatcher(None, a, b, autojunk=False).get_grouped_opcodes(context)
    assert list(diff.grouped(ops, context)) == [list(map(tuple, h)) for h in want]


@given(WORDS, WORDS, st.integers(0, 3))
def test_the_unified_diff_is_difflibs_when_the_opcodes_agree(a, b, context):
    if diff.opcodes(a, b, 10**9) != difflib.SequenceMatcher(None, a, b, False).get_opcodes():
        return
    want = difflib.unified_diff(a, b, "base", "head", n=context, lineterm="")
    assert list(diff.unified(a, b, ("base", "head"), context, 10**9)) == list(want)


def test_the_matcher_stops_at_its_cap_in_bounded_time():
    start = time.monotonic()
    with pytest.raises(LimitExceeded) as e:
        diff.Matcher(*CUBIC, cap=10**7).get_opcodes()
    assert time.monotonic() - start < 5
    assert e.value.data["limit"] == "diff_steps" and e.value.data["cap"] == 10**7
    assert e.value.data["value"] > 10**7


def test_a_change_in_a_long_text_costs_steps_for_the_change_only():
    words = [f"w{i % 977}" for i in range(500_000)]
    changed = [*words[:250_000], "new", *words[250_001:]]
    ops = diff.opcodes(words, changed, cap=10)
    assert [op[0] for op in ops] == ["equal", "replace", "equal"]


def test_changes_spread_through_a_long_text_cost_steps_for_the_stretches_only():
    # Words drawn by Zipf's law, as in prose: a few very common, many rare. The whole text
    # in the matcher went over 1.4 billion steps for 100,000 words (measured 2026-12-19).
    rng = random.Random(1)  # noqa: S311 - test data
    vocabulary = [f"w{n}" for n in range(20_000)]
    words = rng.choices(vocabulary, [1 / (n + 1) for n in range(len(vocabulary))], k=100_000)
    changed = list(words)
    for n in range(50, len(words), 100):
        changed[n] = f"new{n}"
    ops = diff.opcodes(words, changed, cap=10**6)
    # A change next to a copy of the word it replaced can be split in two, as difflib does.
    changes = [op[1] for op in ops if op[0] != "equal"]
    assert {i // 100 for i in changes} == set(range(len(words) // 100))


def test_an_element_that_occurs_once_is_not_an_anchor_when_out_of_order():
    a, b = ["x", "a", "b", "c", "y"], ["x", "c", "a", "b", "y"]
    assert diff.anchors(a, b, 1, 1) == [(1, 2), (2, 3)]


def test_the_word_diff_over_its_cap_is_an_error_and_the_other_layers_still_compare(tmp_path):
    base = lines(tmp_path / "base.pdf", "x y " * 40, "a b c")
    head = lines(tmp_path / "head.pdf", "x x y y " * 20, "a b d")
    res = compare(base, head, max_diff_steps=50)
    [finding] = limits(res)
    assert finding.data["limit"] == "diff_steps" and finding.data["cap"] == 50
    assert "the word diff of 83 and 83 words" in finding.message
    assert "were not compared" in finding.message
    assert "raster" in res.classes
    assert not limits(compare(base, head))


def test_the_tag_tree_diff_over_its_cap_is_an_error():
    res = DocResult("doc", "pdf")
    pdf.compare_tag_trees(res, "\n".join(CUBIC[0]), "\n".join(CUBIC[1]), 1000)
    [finding] = res.findings
    assert (finding.cls, finding.layer, finding.data["limit"]) == ("error", "limits", "diff_steps")
    assert "the tag tree diff of 4000 and 4000 lines" in finding.message


def test_the_tag_tree_diff_lists_removed_and_added_lines():
    res = DocResult("doc", "pdf")
    pdf.compare_tag_trees(res, "a\n  b\nc", "a\n  B\nc\nd", 1000)
    [finding] = res.findings
    assert finding.message == "tag tree changed: -b; +B; +d"
    assert finding.data == {"removed": 1, "added": 2}


def test_the_text_diff_over_its_cap_says_so(monkeypatch):
    texts = iter(["\n".join(CUBIC[0]), "\n".join(CUBIC[1])])
    monkeypatch.setattr(Poppler, "run", lambda self, *a, pages: next(texts))
    out = pdf.text_diff(FIXTURES / "doc.pdf", FIXTURES / "doc.pdf", POPPLER, (1, 1), 1000)
    assert (
        out == "No text diff: the diff of 4000 and 4000 lines went over the diff cap of 1000 steps."
    )


# The text cap


def nested_forms(path, depth, fanout):
    """A one-page PDF whose page draws a Form XObject that draws the one below it fanout
    times, depth levels down, to a form that shows one word: fanout ** depth words."""
    with pikepdf.new() as p:
        p.add_blank_page()
        f1 = font(p)
        form = p.make_stream(
            b"BT /F1 12 Tf 10 10 Td (word) Tj ET",
            Type=pikepdf.Name.XObject,
            Subtype=pikepdf.Name.Form,
            BBox=[0, 0, 600, 800],
            Resources=pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=f1)),
        )
        for _ in range(depth):
            form = p.make_stream(
                b"/X Do " * fanout,
                Type=pikepdf.Name.XObject,
                Subtype=pikepdf.Name.Form,
                BBox=[0, 0, 600, 800],
                Resources=pikepdf.Dictionary(XObject=pikepdf.Dictionary(X=form)),
            )
        p.pages[0].Resources = pikepdf.Dictionary(XObject=pikepdf.Dictionary(X=form))
        p.pages[0].Contents = p.make_stream(b"/X Do")
        p.save(path)
    return path


def wordy(path, pages, words):
    """A PDF of pages that each draw the same form of words at their own places: a few
    kilobytes that pdftotext prints as about 120 bytes a word."""
    with pikepdf.new() as p:
        f1 = font(p)
        moves = "".join(
            "(w) Tj " if n == 0 else "-495 -5 Td (w) Tj " if n % 100 == 0 else "5 0 Td (w) Tj "
            for n in range(words)
        )
        form = p.make_stream(
            f"BT /F1 3 Tf 0 700 Td {moves}ET".encode(),
            Type=pikepdf.Name.XObject,
            Subtype=pikepdf.Name.Form,
            BBox=[0, 0, 612, 792],
            Resources=pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=f1)),
        )
        for _ in range(pages):
            p.add_blank_page()
            p.pages[-1].Resources = pikepdf.Dictionary(XObject=pikepdf.Dictionary(X=form))
            p.pages[-1].Contents = p.make_stream(b"/X Do")
        p.save(path)
    return path


def test_a_small_pdf_that_prints_much_text_stops_at_the_text_cap(tmp_path):
    head = wordy(tmp_path / "head.pdf", pages=100, words=1000)
    assert head.stat().st_size < 50_000
    pop = Poppler(POPPLER.paths, max_bytes=2**20)
    res = compare(FIXTURES / "pages.pdf", head, poppler=pop)
    [finding] = limits(res)
    assert finding.data["limit"] == "text_bytes" and finding.data["cap"] == 2**20
    assert finding.data["value"] > 2**20
    assert "printed more than the text cap of 1048576 bytes" in finding.message
    assert not limits(compare(FIXTURES / "pages.pdf", head))


@pytest.mark.skipif(sys.platform != "linux", reason="the memory cap is Linux only")
def test_a_page_of_nested_forms_stops_at_the_memory_cap(tmp_path):
    head = nested_forms(tmp_path / "head.pdf", depth=7, fanout=10)
    cap = 512 * 2**20
    start = time.monotonic()
    res = compare(FIXTURES / "doc.pdf", head, poppler=Poppler(POPPLER.paths, max_memory=cap))
    assert time.monotonic() - start < 30
    [finding] = [f for f in res.findings if f.cls == "error"]
    assert "perhaps at the memory cap of 536870912 bytes" in finding.message
    import resource

    # The largest child process this test process has waited for, in KiB on Linux.
    assert resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss * 1024 < cap


@SHELL_SCRIPTS
def test_the_text_cap_stops_a_program_that_never_ends_its_output(tmp_path, monkeypatch):
    loud = tmp_path / "bin" / "pdftotext"
    loud.parent.mkdir()
    loud.write_text("#!/bin/sh\nexec yes renderdiff\n", encoding="utf-8")
    loud.chmod(0o755)
    monkeypatch.setattr(poppler, "MIN_CALL_SECONDS", 20.0)
    pop = Poppler({**POPPLER.paths, "pdftotext": loud}, max_bytes=2**20)
    start = time.monotonic()
    with pytest.raises(LimitExceeded) as e:
        pop.run("pdftotext", "-layout", "x.pdf", "-", pages=1)
    assert time.monotonic() - start < 10
    assert e.value.data["limit"] == "text_bytes"


@SHELL_SCRIPTS
def test_a_failed_program_is_the_documents_error_with_its_message(tmp_path):
    failing = tmp_path / "pdffonts"
    failing.write_text("#!/bin/sh\necho 'bad xref' >&2\nexit 3\n", encoding="utf-8")
    failing.chmod(0o755)
    pop = Poppler({**POPPLER.paths, "pdffonts": failing})
    with pytest.raises(poppler.ToolFailed, match=r"pdffonts x\.pdf failed: bad xref"):
        pop.run("pdffonts", "x.pdf", pages=1)


def test_words_are_parsed_as_pdftotext_prints_them(monkeypatch):
    real = pdf.READ_BYTES
    whole = pdf.words(FIXTURES / "pages.pdf", POPPLER, 3)
    monkeypatch.setattr(pdf, "READ_BYTES", 7)
    assert pdf.words(FIXTURES / "pages.pdf", POPPLER, 3) == whole
    assert real > 7 and len(whole) == 3 and all(whole)


# The decoding cap


def flate_bomb(p, size):
    """A stream of size zero bytes, compressed twice: a few hundred bytes on disk."""
    c = zlib.compressobj(9)
    data = b"".join(c.compress(b"\0" * 2**20) for _ in range(size // 2**20)) + c.flush()
    stream = p.make_stream(b"")
    stream.write(zlib.compress(data, 9), filter=[pikepdf.Name.FlateDecode] * 2)
    return stream


def test_a_stream_that_decodes_past_the_cap_is_an_error_keyed_on_its_bytes(edited):
    def bomb(p):
        p.Root.Bomb = flate_bomb(p, 64 * 2**20)

    head = edited("doc.pdf", bomb)
    res = compare(FIXTURES / "doc.pdf", head, max_decoded_bytes=16 * 2**20)
    [finding] = limits(res)
    assert finding.data["limit"] == "decoded_bytes" and finding.data["cap"] == 16 * 2**20
    assert res.output == output.raw(head.read_bytes())
    assert pdf.output_of(head, [], 16 * 2**20) == res.output
    assert not limits(compare(FIXTURES / "doc.pdf", head, max_decoded_bytes=128 * 2**20))


def test_many_streams_below_the_cap_still_count_together(edited):
    def streams(p):
        p.Root.Many = pikepdf.Array([flate_bomb(p, 2**20) for _ in range(12)])

    res = compare(FIXTURES / "doc.pdf", edited("doc.pdf", streams), max_decoded_bytes=8 * 2**20)
    [finding] = limits(res)
    assert finding.data["limit"] == "decoded_bytes" and finding.data["value"] > 8 * 2**20


@pytest.mark.parametrize("name", ["/LZWDecode", "/LZW"])
def test_an_lzw_stream_counts_at_the_most_it_could_decode_to(edited, name):
    def lzw(p):
        p.Root.Lzw = p.make_stream(b"")
        p.Root.Lzw.write(b"\0" * 1000, filter=pikepdf.Name(name))

    # qpdf turns an LZW stream into a Flate one unless the save leaves streams alone.
    none = pikepdf.StreamDecodeLevel.none
    head = edited("doc.pdf", lzw, compress_streams=False, stream_decode_level=none)
    [finding] = limits(compare(FIXTURES / "doc.pdf", head, max_decoded_bytes=2_559_999))
    assert finding.data == {"limit": "decoded_bytes", "cap": 2_559_999, "value": 2_560_000}
    assert not limits(compare(FIXTURES / "doc.pdf", head, max_decoded_bytes=2_560_000))


def lzw(prefix: bytes, byte: int, length: int, suffix: bytes) -> bytes:
    """prefix, length copies of byte, then suffix, as PDF's LZWDecode reads them: the run in
    codes one byte longer each, with a clear code before the table fills. 1 MB of the run is
    about 750 bytes."""
    codes = [(256, 9), *((c, 9) for c in prefix)]
    width, left = 9, length
    while left:
        codes.append((256, width))
        width, size, entries = 9, 1, 258
        while left >= size and entries < 4093:
            codes.append((byte if size == 1 else 256 + size, width))
            left, size, entries = left - size, size + 1, entries + 1
            if entries >= 1 << width and width < 12:
                width += 1
    codes += [(256, width), *((c, 9) for c in suffix), (257, 9)]
    out, bits, held = bytearray(), 0, 0
    for code, w in codes:
        bits, held = (bits << w) | code, held + w
        while held >= 8:
            held -= 8
            out.append((bits >> held) & 0xFF)
        bits &= (1 << held) - 1
    return bytes(out + (bytes([(bits << (8 - held)) & 0xFF]) if held else b""))


def lzw_pdf(path, where, size):
    """A one-page PDF whose object stream ("object") or cross-reference stream ("xref") is LZW
    data that decodes to more than size bytes. Object 6 lies in the object stream, object 4."""
    entries = 7
    objstm = lzw(b"6 0 ", 0x20, size, b"null") if where == "object" else b"6 0 null"
    filters = b"/Filter /LZWDecode " if where == "object" else b""
    objects = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        3: b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /X 6 0 R >>",
        4: b"<< /Type /ObjStm /N 1 /First 4 %s/Length %d >>\nstream\n%s\nendstream"
        % (filters, len(objstm), objstm),
    }
    out = bytearray(b"%PDF-1.7\n")
    offsets = {}
    for n, body in objects.items():
        offsets[n] = len(out)
        out += b"%d 0 obj\n%s\nendobj\n" % (n, body)
    offsets[5] = len(out)
    rows = [(0, 0, 65535), *((1, offsets[n], 0) for n in range(1, 6)), (2, 4, 0)]
    table = b"".join(bytes([t]) + a.to_bytes(4, "big") + b.to_bytes(2, "big") for t, a, b in rows)
    xref, xfilter = (table, b"")
    if where == "xref":
        xref, xfilter = lzw(table, 0, size, b""), b"/Filter /LZWDecode "
    out += (
        b"5 0 obj\n<< /Type /XRef /Size %d /W [1 4 2] /Root 1 0 R %s/Length %d >>\nstream\n"
        % (entries, xfilter, len(xref))
        + xref
        + b"\nendstream\nendobj\nstartxref\n%d\n%%%%EOF\n" % offsets[5]
    )
    path.write_bytes(bytes(out))
    return path


def peak_memory():
    """This process's peak resident memory in bytes since reset_peak_memory."""
    status = pathlib.Path("/proc/self/status").read_text(encoding="ascii")
    match = re.search(r"VmHWM:\s+(\d+) kB", status)
    assert match
    return int(match[1]) * 1024


def reset_peak_memory():
    pathlib.Path("/proc/self/clear_refs").write_text("5", encoding="ascii")


@pytest.mark.skipif(not pdfread.ISOLATE, reason="the reader runs in a child on Linux only")
@pytest.mark.parametrize("where", ["object", "xref"])
def test_an_lzw_object_or_xref_stream_stops_at_the_cap_outside_renderdiffs_memory(
    tmp_path, monkeypatch, where
):
    """qpdf decodes these before any check can read their filters, and cannot stop LZW."""
    monkeypatch.setattr(pdfread, "CHILD_BYTES", 64 * 2**20)
    head = lzw_pdf(tmp_path / "head.pdf", where, 512 * 2**20)
    assert head.stat().st_size < 2**20
    reset_peak_memory()
    before = peak_memory()
    res = compare(FIXTURES / "doc.pdf", head, max_decoded_bytes=16 * 2**20)
    assert peak_memory() - before < 64 * 2**20
    [finding] = limits(res)
    assert (finding.data["limit"], finding.data["cap"]) == ("decoded_bytes", 16 * 2**20)
    assert res.output == output.raw(head.read_bytes())


@pytest.mark.skipif(not pdfread.ISOLATE, reason="the reader runs in a child on Linux only")
def test_a_reader_that_dies_is_this_documents_error_and_the_next_read_works():
    with pytest.raises(pdfread.ReaderFailed, match="was stopped by signal 6"):
        pdfread.isolated(os.abort, cap=2**20, seconds=60)
    look = first_look()
    assert look.pages == 1


@pytest.mark.skipif(not pdfread.ISOLATE, reason="the reader runs in a child on Linux only")
def test_a_read_that_does_not_end_stops_at_its_time_budget_and_the_next_read_works():
    """qpdf may loop on a crafted PDF. A sleep stands in for it: the budget is enforced by the
    kernel, whatever the child is doing."""
    start = time.monotonic()
    with pytest.raises(LimitExceeded, match=r"ran out of time after 0\.5 s") as e:
        pdfread.isolated(time.sleep, 30, cap=2**20, seconds=0.5)
    assert time.monotonic() - start < 10
    assert (e.value.data["limit"], e.value.data["cap"]) == ("seconds", 0.5)
    assert first_look().pages == 1


@pytest.mark.skipif(not pdfread.ISOLATE, reason="the reader runs in a child on Linux only")
def test_a_read_that_runs_out_of_time_is_the_documents_error_on_limits(monkeypatch):
    monkeypatch.setattr(poppler, "MIN_CALL_SECONDS", 0)
    head = FIXTURES / "doc-text.pdf"
    res = compare(FIXTURES / "doc.pdf", head, poppler=Poppler(POPPLER.paths, page_timeout=1e-6))
    [finding] = limits(res)
    assert (finding.data["limit"], finding.data["cap"]) == ("seconds", 1e-6)
    assert "qpdf ran out of time" in finding.message
    assert res.output == output.raw(head.read_bytes())


def test_a_page_count_over_the_cap_does_not_stretch_the_time_for_the_hash(monkeypatch):
    """A PDF says how many pages it has, so a crafted one could ask for days."""
    budgets = []
    real = pdfread.isolated

    def recording(fn, *args, cap, seconds):
        budgets.append(seconds)
        return real(fn, *args, cap=cap, seconds=seconds)

    monkeypatch.setattr(pdfread, "isolated", recording)
    look = pdfread.first_look(FIXTURES / "pages.pdf", (), 2**30, float, max_pages=2)
    assert look.pages > 2
    assert budgets == [1, 2]


@pytest.mark.skipif(not pdfread.ISOLATE, reason="the reader runs in a child on Linux only")
def test_the_time_budget_holds_when_renderdiff_starts_with_sigalrm_ignored(monkeypatch):
    """An ignored signal stays ignored across fork and exec, so the server would inherit it."""
    monkeypatch.setattr(pdfread, "SERVER", pdfread.Server())
    old = signal.signal(signal.SIGALRM, signal.SIG_IGN)
    try:
        with pytest.raises(LimitExceeded, match="ran out of time"):
            pdfread.isolated(time.sleep, 30, cap=2**20, seconds=0.5)
    finally:
        signal.signal(signal.SIGALRM, old)
        pdfread.SERVER.stop()


@pytest.mark.skipif(not pdfread.ISOLATE, reason="the reader runs in a child on Linux only")
def test_a_reader_server_that_dies_is_trouble_and_the_next_read_starts_another():
    first_look()
    server = pdfread.SERVER.process
    assert server
    server.kill()
    server.wait()
    with pytest.raises(HarnessError, match="the process that reads PDFs stopped"):
        first_look()
    assert first_look()


@pytest.mark.skipif(not pdfread.ISOLATE, reason="the reader runs in a child on Linux only")
def test_the_reader_imports_nothing_from_the_directory_renderdiff_runs_in(tmp_path, monkeypatch):
    (tmp_path / "pikepdf.py").write_text("raise SystemExit(3)", encoding="ascii")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(pdfread, "SERVER", pdfread.Server())
    try:
        look = first_look()
    finally:
        pdfread.SERVER.stop()
    assert look.pages == 1


def test_the_reader_loads_no_numpy():
    # The server forks a child for each read, and numpy starts threads that a fork leaves out.
    code = "import sys, renderdiff.pdfread; print(sorted(m for m in sys.modules if 'numpy' in m))"
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, check=True, encoding="ascii"
    )
    assert done.stdout.strip() == "[]"


def test_the_lzw_pdf_decodes_as_it_claims(tmp_path):
    for where in ("object", "xref"):
        with pikepdf.open(lzw_pdf(tmp_path / f"{where}.pdf", where, 10**6)) as p:
            assert p.pages[0].obj.get("/X") is None
            if where == "object":
                assert len(p.get_object(4, 0).read_bytes()) == 10**6 + 8


def test_a_stream_read_past_the_cap_raises_and_the_limits_come_back(edited):
    def bomb(p):
        p.Root.Bomb = flate_bomb(p, 8 * 2**20)

    before = pikepdf.settings.get_qpdf_limits()
    with pikepdf.open(edited("doc.pdf", bomb)) as p:
        with pytest.raises(LimitExceeded) as e, pdfread.decoding_limit(2**20):
            pdfread.decoded(p.Root.Bomb)
        assert len(pdfread.decoded(p.Root.Bomb)) == 8 * 2**20
    assert e.value.data == {"limit": "decoded_bytes", "cap": 2**20}
    assert pikepdf.settings.get_qpdf_limits() == before


def test_an_attachment_past_the_cap_is_an_error(edited, monkeypatch):
    def attach(p):
        spec = pikepdf.AttachedFileSpec(p, b"x")
        p.attachments["big.bin"] = spec
        bomb = flate_bomb(p, 8 * 2**20)
        p.attachments["big.bin"].obj.EF = pikepdf.Dictionary(F=bomb, UF=bomb)

    head = edited("doc.pdf", attach)
    # The hash would stop first; this checks the reads that the structure layer makes.
    monkeypatch.setattr(pdfread, "ISOLATE", False)
    monkeypatch.setattr(
        pdfread, "normalised_hash", lambda path, pw, drop, cap: path.name + str(drop)
    )
    [finding] = limits(compare(FIXTURES / "doc.pdf", head, max_decoded_bytes=2**20))
    assert finding.data["limit"] == "decoded_bytes"


# The images in report.html


def test_a_preview_has_at_most_preview_pixels_and_keeps_a_single_changed_pixel():
    a = np.full((3000, 2500, 4), 255, dtype=np.uint8)
    b = a.copy()
    b[1234, 777] = (0, 0, 0, 255)
    change = pixels.compare_arrays(a, b, 0)
    assert change.overlay_png
    with Image.open(io.BytesIO(change.overlay_png)) as overlay:
        assert overlay.width * overlay.height <= pixels.PREVIEW_PIXELS
        red = np.asarray(overlay.convert("RGBA"))
        assert (red == pixels.OVERLAY_RGBA).all(axis=2).sum() == 1
    with Image.open(io.BytesIO(pixels.preview(a))) as small:
        assert small.size == (1250, 1500)


def test_report_images_past_the_run_budget_become_a_note(monkeypatch):
    monkeypatch.setattr(core, "MAX_REPORT_IMAGE_BYTES", 1)
    side = {
        "a.png": inputs.Entry("a.png", FIXTURES / "card.png"),
        "b.png": inputs.Entry("b.png", FIXTURES / "card.png"),
    }
    head = {name: inputs.Entry(name, FIXTURES / "card-tall.png") for name in side}
    results = core.compare_sides(
        inputs.Side({}, side), inputs.Side({}, head), Settings(poppler=POPPLER)
    )
    assert [r.visuals for r in results] == [[], []]
    assert all("left out of report.html" in r.notes[0] for r in results)
    monkeypatch.setattr(core, "MAX_REPORT_IMAGE_BYTES", 10**9)
    results = core.compare_sides(
        inputs.Side({}, side), inputs.Side({}, head), Settings(poppler=POPPLER)
    )
    assert all(r.visuals and not r.notes for r in results)
