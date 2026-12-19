"""The output keys: pinned for one PDF and one PNG, and the normaliser's promise checked on
generated variants: volatile fields and serialisation never change the hash, one content byte
always does."""

import datetime
import pathlib
import tempfile
from typing import Any

import pikepdf
from helpers import FIXTURES
from hypothesis import given, settings
from hypothesis import strategies as st

from renderdiff import image, pdf, pdfread

# A dependency bump that changes these fails here on purpose, because each accepted.json entry
# in use would stop matching. If the new hash is right, bump the normaliser's number in
# src/renderdiff/output.py, so old entries name the cause, and say so in CHANGELOG.md.
DOC_PDF = "pdf-2:sha256:06a1843307b39681d2db001c8d1f03e4ee07ba40eb46ac8215e55ae16e5389f0"
CARD_PNG = "image-1:sha256:c037cde1f44a3e06f0f8550176c476a372a02e63eae9d8bec16f517baa45de63"


def test_the_output_of_a_pdf_is_pinned():
    assert pdf.output_of(FIXTURES / "doc.pdf", []) == DOC_PDF


def test_the_output_of_a_png_is_pinned():
    assert image.output_of(FIXTURES / "card.png", 10**8) == CARD_PNG


DATES = st.datetimes(
    min_value=datetime.datetime(1990, 1, 1), max_value=datetime.datetime(2099, 12, 31)
)
# qpdf cannot write a linearized QDF file.
SAVES = st.fixed_dictionaries(
    {
        "object_stream_mode": st.sampled_from(
            [
                pikepdf.ObjectStreamMode.disable,
                pikepdf.ObjectStreamMode.preserve,
                pikepdf.ObjectStreamMode.generate,
            ]
        ),
        "linearize": st.booleans(),
        "compress_streams": st.booleans(),
        "qdf": st.booleans(),
    }
).filter(lambda s: not (s["qdf"] and s["linearize"]))
FIXED = datetime.datetime(2026, 12, 19, 12, 0, 0)


def variant(
    out: pathlib.Path,
    created: datetime.datetime = FIXED,
    modified: datetime.datetime = FIXED,
    xmp_date: datetime.datetime = FIXED,
    doc_id: bytes = b"0" * 16,
    content: tuple[int, int] | None = None,
    **save: Any,
) -> pathlib.Path:
    """doc.pdf with the given dates in its info and its XMP, the given trailer /ID, saved
    with the given options; content=(index, xor) also changes one byte of the page's content."""
    with pikepdf.open(FIXTURES / "doc.pdf") as p:
        p.docinfo.CreationDate = pikepdf.String(created.strftime("D:%Y%m%d%H%M%S+00'00'"))
        p.docinfo.ModDate = pikepdf.String(modified.strftime("D:%Y%m%d%H%M%S+00'00'"))
        with p.open_metadata(set_pikepdf_as_editor=False, update_docinfo=False) as meta:
            meta["xmp:CreateDate"] = xmp_date.isoformat()
            meta["xmp:MetadataDate"] = xmp_date.isoformat()
            meta["dc:title"] = "Service report"
        p.trailer.ID = pikepdf.Array([pikepdf.String(doc_id), pikepdf.String(doc_id[::-1])])
        if content is not None:
            stream = p.pages[0].obj.Contents
            data = bytearray(stream.read_bytes())
            index, xor = content
            data[index % len(data)] ^= xor
            stream.write(bytes(data))
        # static_id keeps the /ID written above, which the normaliser must remove itself.
        # Object streams need PDF 1.5, and the header version is part of the hash (a
        # structure finding of its own), so every variant declares 1.5.
        p.save(out, static_id=True, min_version="1.5", **save)
    return out


def hash_of(path: pathlib.Path) -> str:
    return pdfread.normalised_hash(path, "", drop_tool=False)


@settings(max_examples=100, deadline=None)
@given(
    created=DATES,
    modified=DATES,
    xmp_date=DATES,
    doc_id=st.binary(min_size=16, max_size=16),
    save=SAVES,
)
def test_dates_ids_and_serialisation_never_change_the_hash(
    created, modified, xmp_date, doc_id, save
):
    with tempfile.TemporaryDirectory() as t:
        tmp = pathlib.Path(t)
        reference = hash_of(variant(tmp / "reference.pdf"))
        changed = variant(tmp / "variant.pdf", created, modified, xmp_date, doc_id, **save)
        assert changed.read_bytes() != (tmp / "reference.pdf").read_bytes()
        assert hash_of(changed) == reference


@settings(max_examples=100, deadline=None)
@given(
    index=st.integers(min_value=0),
    xor=st.integers(min_value=1, max_value=255),
    save=SAVES,
)
def test_one_content_byte_always_changes_the_hash(index, xor, save):
    with tempfile.TemporaryDirectory() as t:
        tmp = pathlib.Path(t)
        reference = hash_of(variant(tmp / "reference.pdf"))
        assert hash_of(variant(tmp / "variant.pdf", content=(index, xor), **save)) != reference
