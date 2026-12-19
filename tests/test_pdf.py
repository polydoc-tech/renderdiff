"""Each pair must come back as exactly its class. The fixtures are real Chrome renders
(tests/fixtures/provenance.json); the edits below change one thing each with pikepdf."""

import itertools
import re

import pikepdf
import pytest
from helpers import FIXTURES, POPPLER, compare, messages, with_nested_xmp_tool

from renderdiff import output, pdf, pdfread
from renderdiff.model import DocResult
from renderdiff.poppler import Poppler


def is_pdf_output(value):
    return re.fullmatch(r"pdf-2:sha256:[0-9a-f]{64}", value or "") is not None


def first_struct_element(pdf_, kind):
    stack = [pdf_.Root.StructTreeRoot.K]
    while stack:
        node = stack.pop()
        if isinstance(node, pikepdf.Array):
            stack.extend(reversed(list(node)))
        elif isinstance(node, pikepdf.Dictionary) and "/S" in node:
            if kind == node.S:
                return node
            stack.append(node.get("/K"))
    raise AssertionError(f"no {kind} element")


def struct_elements(pdf_):
    out, stack = [], [pdf_.Root.StructTreeRoot.K]
    while stack:
        node = stack.pop()
        if isinstance(node, pikepdf.Array):
            stack.extend(reversed(list(node)))
        elif isinstance(node, pikepdf.Dictionary) and "/S" in node:
            out.append(node)
            stack.append(node.get("/K"))
    return out


def rename_ids(names):
    """Rename element IDs the way a producer would, keeping /Headers and the /IDTree consistent.
    names maps each old ID to the new ID, as str or bytes."""

    def fn(p):
        entries = []
        for el in struct_elements(p):
            if "/ID" in el:
                el.ID = pikepdf.String(names[str(el.ID)])
                entries.append((bytes(el.ID), el))
            for attr in el.get("/A", []):
                if isinstance(attr, pikepdf.Dictionary) and "/Headers" in attr:
                    attr.Headers = pikepdf.Array(
                        [pikepdf.String(names[str(h)]) for h in attr.Headers]
                    )
        # One /Kids level, as Chrome writes it, so the raw-key walk sees a tree, not one leaf.
        entries.sort(key=lambda e: e[0])
        leaf = p.make_indirect(
            pikepdf.Dictionary(
                Limits=pikepdf.Array(
                    [pikepdf.String(entries[0][0]), pikepdf.String(entries[-1][0])]
                ),
                Names=pikepdf.Array([x for k, el in entries for x in (pikepdf.String(k), el)]),
            )
        )
        p.Root.StructTreeRoot.IDTree = pikepdf.Dictionary(Kids=pikepdf.Array([leaf]))

    return fn


def drop_uri_link(p):
    page = p.pages[0].obj
    page.Annots = pikepdf.Array([a for a in page.Annots if "/A" not in a])


def set_uri(p):
    for a in p.pages[0].obj.Annots:
        if "/A" in a:
            a.A.URI = pikepdf.String("https://example.com/other")


def attach(name, data=b"<Invoice/>"):
    def fn(p):
        p.attachments[name] = pikepdf.AttachedFileSpec(p, data, mime_type="text/xml")

    return fn


def encrypt(**kw):
    return {"encryption": pikepdf.Encryption(user="u-pass", owner="o-pass", R=6, **kw)}


# Identical and no-action classes.


def test_two_renders_of_the_same_html_are_identical():
    # Two browser launches, so the files differ in their dates and IDs.
    assert (FIXTURES / "doc.pdf").read_bytes() != (FIXTURES / "doc-again.pdf").read_bytes()
    res = compare(FIXTURES / "doc.pdf", FIXTURES / "doc-again.pdf")
    assert res.classes == ["identical"]
    assert is_pdf_output(res.output)


def test_two_runs_of_a_second_producer_are_identical():
    # Ghostscript's pdfwrite: two runs differ in their dates, XMP dates, XMP document ID and
    # trailer /ID, which the normaliser removes. WeasyPrint 70.0 writes the same bytes twice,
    # so it would test nothing here (checked 2026-12-19).
    base, head = FIXTURES / "doc-gs.pdf", FIXTURES / "doc-gs-again.pdf"
    for path in (base, head):
        with pikepdf.open(path) as p:
            assert str(p.docinfo.Producer).startswith("GPL Ghostscript")
    assert base.read_bytes() != head.read_bytes()
    res = compare(base, head)
    assert res.classes == ["identical"]
    assert is_pdf_output(res.output)


def test_a_resave_with_object_streams_is_identical(edited):
    # Object streams need PDF 1.5, and the header version is part of the hash, so both
    # sides declare 1.5.
    base = edited("doc.pdf", min_version="1.5")
    head = edited("doc.pdf", object_stream_mode=pikepdf.ObjectStreamMode.generate)
    assert base.read_bytes() != head.read_bytes()
    assert compare(base, head).classes == ["identical"]


def test_dates_and_ids_are_identical(edited):
    def fn(p):
        p.docinfo.CreationDate = pikepdf.String("D:20300101000000Z")
        p.docinfo.ModDate = pikepdf.String("D:20300101000000Z")
        p.trailer.ID = pikepdf.Array([pikepdf.String(b"a" * 16), pikepdf.String(b"b" * 16)])

    assert compare(FIXTURES / "doc.pdf", edited("doc.pdf", fn)).classes == ["identical"]


def xmp(title, created):
    def fn(p):
        with p.open_metadata(set_pikepdf_as_editor=False, update_docinfo=False) as m:
            m["dc:title"] = title
            m["xmp:CreateDate"] = created

    return fn


def test_xmp_dates_are_identical_and_xmp_values_are_structure(edited):
    base = edited("doc.pdf", xmp("Service report", "2026-01-01T00:00:00Z"))
    later = edited("doc.pdf", xmp("Service report", "2030-01-01T00:00:00Z"))
    retitled = edited("doc.pdf", xmp("Other report", "2026-01-01T00:00:00Z"))
    assert compare(base, later).classes == ["identical"]
    res = compare(base, retitled)
    assert res.cls == "structure"
    assert "xmp: {http://purl.org/dc/elements/1.1/}title" in messages(res, "structure")


def test_dc_date_is_identical(edited):
    def dated(when):
        def fn(p):
            with p.open_metadata(set_pikepdf_as_editor=False, update_docinfo=False) as m:
                m["dc:date"] = [when]

        return fn

    assert compare(
        edited("doc.pdf", dated("2026-01-01T00:00:00Z")),
        edited("doc.pdf", dated("2030-01-01T00:00:00Z")),
    ).classes == ["identical"]


def test_attachment_dates_are_identical(edited):
    def attached(when):
        def fn(p):
            p.attachments["factur-x.xml"] = pikepdf.AttachedFileSpec(
                p, b"<Invoice/>", mime_type="text/xml", creation_date=when, mod_date=when
            )

        return fn

    assert compare(
        edited("doc.pdf", attached("D:20260101000000Z")),
        edited("doc.pdf", attached("D:20300101000000Z")),
    ).classes == ["identical"]


def test_producer_only_is_metadata(edited):
    def fn(p):
        p.docinfo.Producer = pikepdf.String("another tool")

    with pikepdf.open(FIXTURES / "doc.pdf") as p:
        producer = str(p.docinfo.Producer)
    res = compare(FIXTURES / "doc.pdf", edited("doc.pdf", fn))
    assert res.classes == ["metadata"]
    assert f"/Producer {producer} -> another tool" in messages(res, "metadata")
    assert not res.needs_acceptance


def test_a_no_op_content_stream_is_unexplained(edited):
    def fn(p):
        p.pages[0].contents_add(pikepdf.Stream(p, b"q Q"), prepend=False)

    res = compare(FIXTURES / "doc.pdf", edited("doc.pdf", fn))
    assert res.classes == ["unexplained"]
    # No detector names why the bytes differ, so a person looks.
    assert res.needs_acceptance


# Review classes, one per detector.


def test_a_planted_two_pixel_square_is_raster():
    res = compare(FIXTURES / "doc.pdf", FIXTURES / "doc-rect.pdf")
    assert res.classes == ["raster"]
    assert res.needs_acceptance
    assert len(res.visuals) == 1 and (res.visuals[0].overlay_png or b"").startswith(b"\x89PNG")


def test_changed_text_is_content():
    res = compare(FIXTURES / "doc.pdf", FIXTURES / "doc-text.pdf")
    assert res.cls == "content"
    assert 'page 1: "due" -> "paid"' in messages(res, "content")
    assert "-" in res.text_diff and "paid" in res.text_diff


def test_a_block_moved_by_one_and_a_half_points_is_layout():
    res = compare(FIXTURES / "doc.pdf", FIXTURES / "doc-moved.pdf")
    assert res.cls == "layout"
    assert "by 1.50 pt" in messages(res, "layout")


def test_moved_page_breaks_are_layout():
    res = compare(FIXTURES / "pages.pdf", FIXTURES / "pages-shift.pdf")
    assert res.cls == "layout"
    assert "page breaks moved" in messages(res, "layout")
    assert (res.base_pages, res.head_pages) == (3, 3)


def test_a_removed_page_is_layout_and_content(edited):
    def fn(p):
        del p.pages[-1]

    res = compare(FIXTURES / "pages.pdf", edited("pages.pdf", fn))
    assert "page count 3 -> 2" in messages(res, "layout")
    assert res.cls == "content"


@pytest.mark.parametrize(
    "change, expected",
    [
        (lambda page: setattr(page, "MediaBox", pikepdf.Array([0, 0, 612, 792])), "612 x 792 pts"),
        (lambda page: setattr(page, "Rotate", 90), "rotated 90"),
    ],
)
def test_page_size_and_rotation_are_layout(edited, change, expected):
    res = compare(FIXTURES / "doc.pdf", edited("doc.pdf", lambda p: change(p.pages[0].obj)))
    assert expected in messages(res, "layout")


def test_a_swapped_font_is_fonts():
    res = compare(FIXTURES / "doc.pdf", FIXTURES / "doc-font.pdf")
    assert res.cls == "fonts"
    assert "added LiberationMono" in messages(res, "fonts")


def test_a_removed_link_is_structure(edited):
    res = compare(FIXTURES / "doc.pdf", edited("doc.pdf", drop_uri_link))
    assert res.cls == "structure"
    assert "removed page 1 link to uri https://example.com/terms" in messages(res, "structure")


def test_a_changed_link_target_is_structure(edited):
    res = compare(FIXTURES / "doc.pdf", edited("doc.pdf", set_uri))
    assert "added page 1 link to uri https://example.com/other" in messages(res, "structure")


def test_a_named_destination_resolves_to_its_page():
    with pikepdf.open(FIXTURES / "doc.pdf") as p:
        assert "page 1 link to page 1" in pdfread.links(p, pdfread.page_numbers(p))


def test_named_destinations_resolve_whatever_their_key_bytes():
    # Anchor ids reach the PDF as bytes, such as UTF-8 for "€". A name tree is sorted by those
    # bytes, so a lookup by decoded text can search the wrong half and miss.
    keys = [b"\xe2\x82\xac", b"\x85a", b"\x9f", b"\x7f", b"\xad", b"\xfe\xff\x00\xfc", b"abc"]
    p = pikepdf.new()
    for _ in keys:
        p.add_blank_page()
    page_of = {k: n for n, k in enumerate(keys, start=1)}
    entries = sorted(keys)
    p.Root.Names = pikepdf.Dictionary(
        Dests=pikepdf.Dictionary(
            Names=pikepdf.Array(
                [
                    x
                    for k in entries
                    for x in (
                        pikepdf.String(k),
                        pikepdf.Array([p.pages[page_of[k] - 1].obj, pikepdf.Name.Fit]),
                    )
                ]
            )
        )
    )
    pages = pdfread.page_numbers(p)
    assert {k: pdfread.describe_dest(p, pikepdf.String(k), pages) for k in keys} == {
        k: f"page {n}" for k, n in page_of.items()
    }


def test_a_changed_outline_title_is_structure(edited):
    def fn(p):
        p.Root.Outlines.First.Title = pikepdf.String("Another title")

    res = compare(FIXTURES / "doc.pdf", edited("doc.pdf", fn))
    assert res.cls == "structure"
    assert "outline: removed Service report -> page 1" in messages(res, "structure")


def test_a_changed_tag_is_structure(edited):
    def fn(p):
        first_struct_element(p, "/H2").S = pikepdf.Name("/P")

    res = compare(FIXTURES / "doc.pdf", edited("doc.pdf", fn))
    assert res.cls == "structure"
    assert "tag tree changed" in messages(res, "structure")


def test_element_ids_renumber_but_references_still_count():
    base = pdf.struct_tree(FIXTURES / "doc.pdf", POPPLER, pages=1)
    assert "<#1>:" in base and "(#1)" in base
    assert base == pdf.struct_tree(FIXTURES / "doc-moved.pdf", POPPLER, pages=1)


def th_ids():
    """The IDs of the fixture's three TH elements, in tree order, as Chrome wrote them."""
    with pikepdf.open(FIXTURES / "doc.pdf") as p:
        ids = [str(el.ID) for el in struct_elements(p) if el.S == "/TH"]
    assert len(ids) == 3 and ids == sorted(ids), ids
    return ids


def test_renamed_and_reordered_element_ids_are_identical(edited):
    # The new names sort in the opposite order, so the /IDTree order changes too.
    reversed_ids = dict(
        zip(th_ids(), ["node00000099", "node00000098", "node00000097"], strict=True)
    )
    head = edited("doc.pdf", rename_ids(reversed_ids))
    assert (FIXTURES / "doc.pdf").read_bytes() != head.read_bytes()
    assert compare(FIXTURES / "doc.pdf", head).classes == ["identical"]


def test_element_ids_that_are_not_text_are_renumbered_too(edited):
    # A UTF-16 ID, and one with a byte that PDFDocEncoding maps to another character.
    raw = dict(zip(th_ids(), [b"\xfe\xff\x04\x10", b"\x85a", b"\x85b"], strict=True))
    head = edited("doc.pdf", rename_ids(raw))
    with pikepdf.open(head) as p:
        assert sorted(bytes(el.ID) for el in struct_elements(p) if "/ID" in el) == sorted(
            raw.values()
        )
    assert compare(FIXTURES / "doc.pdf", head).classes == ["identical"]


def test_a_header_reference_to_another_element_changes_the_hash(edited):
    # The first TD's header is the first TH; point it at the second.
    second_th = th_ids()[1]

    def fn(p):
        first_struct_element(p, "/TD").A[0].Headers = pikepdf.Array([pikepdf.String(second_th)])

    head = edited("doc.pdf", fn)
    assert pdfread.normalised_hash(FIXTURES / "doc.pdf", "", False) != pdfread.normalised_hash(
        head, "", False
    )


EXTENSION_XMP = """<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
<rdf:Description rdf:about="" xmlns:fx="urn:factur-x:pdfa:CrossIndustryDocument:invoice:1p0#"
    xmlns:pdfaExtension="http://www.aiim.org/pdfa/ns/extension/" xmlns:pdfaSchema="http://www.aiim.org/pdfa/ns/schema#">
  <fx:ConformanceLevel>EN 16931</fx:ConformanceLevel>
  <pdfaExtension:schemas><rdf:Bag><rdf:li rdf:parseType="Resource">
    <pdfaSchema:schema>{schema}</pdfaSchema:schema>
  </rdf:li></rdf:Bag></pdfaExtension:schemas>
</rdf:Description></rdf:RDF></x:xmpmeta>
<?xpacket end="w"?>"""


def raw_xmp(schema, padding=""):
    def fn(p):
        p.Root.Metadata = p.make_stream(
            (EXTENSION_XMP.format(schema=schema) + padding).encode(),
            Type=pikepdf.Name.Metadata,
            Subtype=pikepdf.Name.XML,
        )

    return fn


def test_a_nested_xmp_value_is_structure(edited):
    base = edited("doc.pdf", raw_xmp("Factur-X PDFA Extension Schema"))
    padded = edited("doc.pdf", raw_xmp("Factur-X PDFA Extension Schema", " " * 2000))
    renamed = edited("doc.pdf", raw_xmp("Another schema"))
    assert compare(base, padded).classes == ["identical"]
    res = compare(base, renamed)
    assert res.cls == "structure"
    assert (
        "rdf:li > {http://www.aiim.org/pdfa/ns/schema#}schema ['Factur-X PDFA Extension Schema'] -> "
        "['Another schema']" in messages(res, "structure")
    )
    assert res.output != compare(base, base).output


def add_to_element(kind, key, value):
    def fn(p):
        first_struct_element(p, kind)[key] = value

    return fn


@pytest.mark.parametrize(
    "fn, expected",
    [
        (add_to_element("/H1", "/Alt", pikepdf.String("Logo")), "/H1: /Alt Logo"),
        (add_to_element("/P", "/ActualText", pikepdf.String("due")), "/P: /ActualText due"),
        (add_to_element("/P", "/Lang", pikepdf.String("de")), "/P: /Lang de"),
    ],
)
def test_tag_attributes_pdfinfo_does_not_print_are_structure(edited, fn, expected):
    res = compare(FIXTURES / "doc.pdf", edited("doc.pdf", fn))
    assert res.cls == "structure"
    assert expected in messages(res, "structure")


def test_a_new_non_link_annotation_is_structure(edited):
    def fn(p):
        note = pikepdf.Dictionary(
            Type=pikepdf.Name.Annot,
            Subtype=pikepdf.Name.Text,
            F=2,
            Rect=[0, 0, 10, 10],
            Contents=pikepdf.String("hidden note"),
        )
        p.pages[0].obj.Annots.append(p.make_indirect(note))

    res = compare(FIXTURES / "doc.pdf", edited("doc.pdf", fn))
    assert "annotations: added page 1 /Text flags 2 contents hidden note" in messages(
        res, "structure"
    )


def test_an_open_action_script_is_structure(edited):
    def script(text):
        def fn(p):
            p.Root.OpenAction = p.make_indirect(
                pikepdf.Dictionary(S=pikepdf.Name.JavaScript, JS=pikepdf.String(text))
            )

        return fn

    base = edited("doc.pdf", script("print()"))
    assert "catalog: /OpenAction (none) -> javascript sha256" in messages(
        compare(FIXTURES / "doc.pdf", base), "structure"
    )
    assert "/OpenAction javascript sha256" in messages(
        compare(base, edited("doc.pdf", script("app.alert(1)"))), "structure"
    )


def test_form_fields_are_structure(edited):
    def fn(p):
        field = p.make_indirect(pikepdf.Dictionary(FT=pikepdf.Name.Tx, T=pikepdf.String("iban")))
        p.Root.AcroForm = pikepdf.Dictionary(Fields=[field])

    assert "catalog: /AcroForm (none) -> ['iban /Tx']" in messages(
        compare(FIXTURES / "doc.pdf", edited("doc.pdf", fn)), "structure"
    )


def test_a_poppler_failure_is_this_documents_error(edited, monkeypatch):
    # Real poppler, pointed at a file that does not exist, stands in for a PDF that
    # pikepdf opens and poppler rejects.
    real = Poppler.run

    def run(self, program, *args, pages):
        args = (*args[:-1], "/no/such.pdf") if program == "pdffonts" else args
        return real(self, program, *args, pages=pages)

    monkeypatch.setattr(Poppler, "run", run)
    res = compare(FIXTURES / "doc.pdf", FIXTURES / "doc-text.pdf")
    assert res.cls == "error"
    assert "poppler cannot read one side: pdffonts" in messages(res, "error")
    assert res.output == compare(FIXTURES / "doc-text.pdf", FIXTURES / "doc-text.pdf").output


@pytest.mark.parametrize(
    "key, fn",
    [
        ("catalog", lambda p: setattr(p.Root, "Lang", pikepdf.String("de-DE"))),
        (
            "rolemap",
            lambda p: setattr(
                p.Root.StructTreeRoot, "RoleMap", pikepdf.Dictionary(Custom=pikepdf.Name.P)
            ),
        ),
        ("info", lambda p: setattr(p.docinfo, "Title", pikepdf.String("Another title"))),
    ],
)
def test_document_level_changes_are_structure(edited, key, fn):
    res = compare(FIXTURES / "doc.pdf", edited("doc.pdf", fn))
    assert res.cls == "structure"
    assert messages(res, "structure").startswith(f"{key}: ")


def test_a_missing_critical_attachment_is_checks_whatever_the_case(edited):
    base = edited("doc.pdf", attach("FACTUR-X.xml"))
    res = compare(base, FIXTURES / "doc.pdf", critical_attachments=["Factur-X.XML"])
    assert res.cls == "checks"
    assert "critical attachment FACTUR-X.xml missing" in messages(res, "checks")


def test_no_attachment_is_critical_unless_named(edited):
    base = edited("doc.pdf", attach("factur-x.xml"))
    for critical in ([], ["other.xml"]):
        res = compare(base, FIXTURES / "doc.pdf", critical_attachments=critical)
        assert res.cls == "structure"
        assert "attachment factur-x.xml missing" in messages(res, "structure")


def test_other_attachment_changes_are_structure(edited):
    base = edited("doc.pdf", attach("notes.xml"))
    assert "attachment notes.xml missing" in messages(
        compare(base, FIXTURES / "doc.pdf"), "structure"
    )
    assert "notes.xml (none) -> " in messages(compare(FIXTURES / "doc.pdf", base), "structure")
    changed = compare(base, edited("doc.pdf", attach("notes.xml", b"<Other/>")))
    assert changed.cls == "structure" and "attachments: notes.xml sha256" in messages(
        changed, "structure"
    )


# Encrypted outputs.


def test_encrypted_pairs_compare_decrypted(edited):
    base, again = edited("doc.pdf", **encrypt()), edited("doc-again.pdf", **encrypt())
    text = edited("doc-text.pdf", **encrypt())
    assert compare(base, again, ["u-pass"]).classes == ["identical"]
    res = compare(base, text, ["u-pass"])
    assert res.cls == "content" and '"due" -> "paid"' in messages(res, "content")


def test_a_new_encryption_is_structure(edited):
    res = compare(FIXTURES / "doc.pdf", edited("doc.pdf", **encrypt()), ["u-pass"])
    assert res.cls == "structure"
    assert "encryption none -> R6, 256 bits" in messages(res, "structure")


def test_changed_permissions_are_structure(edited):
    base = edited("doc.pdf", **encrypt())
    head = edited("doc.pdf", **encrypt(allow=pikepdf.Permissions(print_highres=False)))
    assert "encryption R6, 256 bits, permissions" in messages(
        compare(base, head, ["u-pass"]), "structure"
    )


def test_no_password_that_opens_the_head_is_error_keyed_on_its_bytes(edited):
    head = edited("doc.pdf", **encrypt())
    for passwords in ([], ["wrong"]):
        res = compare(FIXTURES / "doc.pdf", head, passwords)
        assert res.cls == "error" and res.output == output.raw(head.read_bytes())


def test_an_unreadable_head_is_keyed_on_its_bytes(tmp_path):
    outputs = set()
    for n, data in enumerate((b"not a pdf", b"not a pdf either")):
        broken = tmp_path / f"broken-{n}.pdf"
        broken.write_bytes(data)
        res = compare(FIXTURES / "doc.pdf", broken)
        assert res.cls == "error" and res.output == output.raw(data)
        outputs.add(res.output)
    assert len(outputs) == 2


def test_an_unreadable_base_is_error_keyed_on_the_heads_output(tmp_path):
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"not a pdf")
    for head in ("doc.pdf", "doc-text.pdf"):
        res = compare(broken, FIXTURES / head)
        assert res.classes == ["error"]
        assert res.output == compare(FIXTURES / head, FIXTURES / head).output
        assert is_pdf_output(res.output)


# Thresholds at their edges.


def word_result(delta):
    res = DocResult("doc", "pdf")
    base = [[("word", 10.0, 10.0, 20.0, 20.0)]]
    head = [[("word", 10.0 + delta, 10.0, 20.0 + delta, 20.0)]]
    pdf.compare_words(res, base, head)
    return res


def test_layout_tolerance_edges():
    assert word_result(pdf.LAYOUT_TOLERANCE_PT - 0.01).findings == []
    assert word_result(pdf.LAYOUT_TOLERANCE_PT + 0.01).classes == ["layout"]


def test_repeated_words_pair_in_order():
    res = DocResult("doc", "pdf")
    page = [("a", 0.0, 0.0, 1.0, 1.0), ("a", 0.0, 5.0, 1.0, 6.0)]
    pdf.compare_words(res, [page], [[*page[:1], ("b", 2.0, 0.0, 3.0, 1.0), *page[1:]]])
    assert res.classes == ["content"]
    assert 'added "b"' in messages(res, "content")


def test_words_pushed_across_running_footers_and_headers_are_on_another_page():
    """A word inserted on page 1 pushes the last word of each page onto the next, past the
    footer and the header that every page repeats. Matching the footer and header in place
    would make each such word removed and added; it is the same word, on another page."""
    footer, header = ["Example", "Ltd", "1", "Main", "Street"], ["Annual", "report", "draft"]
    pages = [[f"p{n}w{k}" for k in range(30)] for n in range(3)]
    # Each word keeps its box, so only its page can change.
    boxes = {w: float(n) for n, w in enumerate([*footer, *header, *itertools.chain(*pages), "new"])}

    def page(*words):
        return [(w, boxes[w], 0.0, boxes[w] + 1, 1.0) for w in [*header, *words, *footer]]

    base = [page(*words) for words in pages]
    head = [
        page("new", *pages[0][:-1]),
        page(pages[0][-1], *pages[1][:-1]),
        page(pages[1][-1], *pages[2]),
    ]
    res = DocResult("doc", "pdf")
    pdf.compare_words(res, base, head)
    assert 'page 1: added "new"' in messages(res, "content")
    assert messages(res, "layout") == (
        'page breaks moved, 2 words on another page: "p0w29" from page 1 to page 2; '
        '"p1w29" from page 2 to page 3'
    )


# Negative and missing tests from the audit of 2026-12-19.


def test_producer_with_a_real_change_is_not_metadata_only(edited):
    def producer(p):
        p.docinfo.Producer = pikepdf.String("another producer")

    res = compare(FIXTURES / "doc.pdf", edited("doc-text.pdf", producer))
    assert res.classes == ["metadata", "raster", "content"]


def with_xmp_tool(tool):
    def fn(p):
        with p.open_metadata(set_pikepdf_as_editor=False, update_docinfo=False) as meta:
            meta["xmp:CreatorTool"] = tool
            meta["dc:title"] = "Service report"

    return fn


def test_an_xmp_creator_tool_alone_is_metadata(edited):
    res = compare(edited("doc.pdf", with_xmp_tool("one")), edited("doc.pdf", with_xmp_tool("two")))
    assert res.classes == ["metadata"]
    assert messages(res, "metadata") == (
        "producer: {http://ns.adobe.com/xap/1.0/}CreatorTool ['one'] -> ['two']"
    )


def test_a_tool_change_no_fact_names_is_still_metadata(edited):
    def nested(tool):
        return edited("doc.pdf", with_nested_xmp_tool(tool), fix_metadata_version=False)

    res = compare(nested("one"), nested("two"))
    assert res.classes == ["metadata"]
    assert messages(res, "metadata") == "Producer or Creator differ"


def retag(p):
    """Every font subset tag of doc.pdf replaced, as another subsetting run could do."""

    def renamed(name):
        return pikepdf.Name(re.sub(r"^/[A-Z]{6}\+", "/QWERTY+", str(name)))

    for font in p.pages[0].Resources.Font.values():
        font.BaseFont = renamed(font.BaseFont)
        for cid in font.get("/DescendantFonts", []):
            cid.BaseFont = renamed(cid.BaseFont)
            cid.FontDescriptor.FontName = renamed(cid.FontDescriptor.FontName)


def test_a_new_subset_tag_alone_is_not_fonts(edited):
    head = edited("doc.pdf", retag)
    assert "QWERTY+" in POPPLER.run("pdffonts", str(head), pages=1)
    res = compare(FIXTURES / "doc.pdf", head)
    assert res.classes == ["unexplained"]


def test_catalog_additional_actions_are_structure(edited):
    def aa(p):
        p.Root.AA = pikepdf.Dictionary(
            WC=pikepdf.Dictionary(S=pikepdf.Name.JavaScript, JS=pikepdf.String("app.alert(1)"))
        )

    res = compare(FIXTURES / "doc.pdf", edited("doc.pdf", aa))
    assert res.classes == ["structure"]
    assert "catalog: /AA (none) -> {'/WC': 'javascript sha256" in messages(res, "structure")


def test_a_javascript_name_tree_is_structure(edited):
    def js(p):
        action = pikepdf.Dictionary(S=pikepdf.Name.JavaScript, JS=pikepdf.String("app.alert(1)"))
        p.Root.Names = pikepdf.Dictionary(
            JavaScript=pikepdf.Dictionary(Names=[pikepdf.String("hello"), action])
        )

    res = compare(FIXTURES / "doc.pdf", edited("doc.pdf", js))
    assert res.classes == ["structure"]
    assert "/Names /JavaScript (none) -> {'hello': 'javascript sha256" in messages(res, "structure")


def test_links_in_another_order_are_structure(edited):
    def swap(p):
        annots = p.pages[0].Annots
        p.pages[0].Annots = pikepdf.Array([annots[1], annots[0], *list(annots)[2:]])

    res = compare(FIXTURES / "doc.pdf", edited("doc.pdf", swap))
    assert "structure" in res.classes
    assert "links: order changed" in messages(res, "structure")
