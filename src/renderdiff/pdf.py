"""Compare two PDFs layer by layer: bytes, pages, words, fonts, structure, pixels."""

import codecs
import collections
import contextlib
import hashlib
import io
import json
import math
import pathlib
import re
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Buffer, Iterator, Mapping, Sequence
from typing import Any, BinaryIO, cast

import pikepdf

from . import diff, output, pixels
from .model import DocResult, LimitExceeded, Visual
from .poppler import Poppler, ToolFailed
from .settings import MAX_DECODED_BYTES, MAX_DIFF_STEPS, Settings
from .text import Refused, clip, parse_xml, xml_parser, xml_text

# Part of every hash as well as of the visible output key, so a change to what
# normalisation removes invalidates old accepted.json entries loudly instead of matching
# them by accident.
NORMALISER = f"renderdiff-{output.PDF}\n".encode()
VOLATILE_INFO = ("/CreationDate", "/ModDate")
TOOL_INFO = ("/Producer", "/Creator")
XAP, XAPMM, PDFNS = (
    "http://ns.adobe.com/xap/1.0/",
    "http://ns.adobe.com/xap/1.0/mm/",
    "http://ns.adobe.com/pdf/1.3/",
)
RDF, DC = "http://www.w3.org/1999/02/22-rdf-syntax-ns#", "http://purl.org/dc/elements/1.1/"
# Some producers stamp dc:date with the time of the request.
XMP_VOLATILE = frozenset(
    {
        f"{{{XAP}}}CreateDate",
        f"{{{XAP}}}ModifyDate",
        f"{{{XAP}}}MetadataDate",
        f"{{{XAPMM}}}DocumentID",
        f"{{{XAPMM}}}InstanceID",
        f"{{{XAPMM}}}History",
        f"{{{RDF}}}about",
        f"{{{DC}}}date",
    }
)
# An attached file's /Params carry the time it was attached.
VOLATILE_PARAMS = ("/CreationDate", "/ModDate")
# What Stream.write() drops or recomputes when it replaces a stream's data.
STREAM_ENCODING_KEYS = ("/Length", "/Filter", "/DecodeParms")
XMP_TOOL = frozenset({f"{{{PDFNS}}}Producer", f"{{{XAP}}}CreatorTool", "{adobe:ns:meta/}xmptk"})
# Elements that only group properties. XMP paths start below them.
XMP_WRAPPERS = frozenset({"{adobe:ns:meta/}xmpmeta", f"{{{RDF}}}RDF", f"{{{RDF}}}Description"})
# Namespace URIs contain slashes, so path steps are joined with this.
XMP_STEP = " > "
CATALOG_KEYS = (
    "/Lang",
    "/MarkInfo",
    "/ViewerPreferences",
    "/OutputIntents",
    "/PageLabels",
    # A /Version here overrides the header's; /Extensions declares extension levels.
    "/Version",
    "/Extensions",
)
# Element entries that pdfinfo -struct does not print.
STRUCT_ATTRIBUTES = ("/Alt", "/ActualText", "/Lang", "/E", "/T")
DPI = 100
# pdftoppm renders this many pages per call, and their images are deleted once compared, so
# a long document never has all its pages on disk at once.
RASTER_BATCH_PAGES = 50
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
# The most an LZW filter can expand its input: a 12-bit code stands for at most 3,839 bytes
# (codes 258 to 4095, each one byte longer than an earlier one), 2,559 bytes per input byte.
# qpdf has no memory limit for its LZW decoder, so a stream with one counts at this size.
LZW_RATIO = 2560
# The most the other filters qpdf decodes can expand their input: zlib's 1,032 to 1, a
# RunLength run of 128 bytes from 2, an ASCII85 "z" of 4 bytes from 1.
EXPANSION = {
    "/FlateDecode": 1032,
    "/RunLengthDecode": 64,
    "/ASCII85Decode": 4,
    "/LZWDecode": LZW_RATIO,
}
# The short filter names qpdf also decodes in a stream, from PDF 1.7, table 94 (inline images).
FILTER_NAMES = {
    "/AHx": "/ASCIIHexDecode",
    "/A85": "/ASCII85Decode",
    "/LZW": "/LZWDecode",
    "/Fl": "/FlateDecode",
    "/RL": "/RunLengthDecode",
    "/CCF": "/CCITTFaxDecode",
    "/DCT": "/DCTDecode",
}
# qpdf's memory limits take a 32-bit number.
QPDF_LIMIT_MAX = 2**32 - 1

# A word and its box: text, xMin, yMin, xMax, yMax.
Word = tuple[str, float, float, float, float]
# Page object (number, generation) to page number.
PageNumbers = dict[tuple[int, int], int]
# A page as pdfinfo gives it: "<width> x <height> pts, rotated <degrees>", width, height.
Page = tuple[str, float, float]


@contextlib.contextmanager
def decoding_limit(cap: int) -> Iterator[None]:
    """qpdf's decoders stop at cap bytes a stream, those that can, until the block ends. A
    stream past the limit raises LimitExceeded when read, and is written undecoded by a save,
    with a warning normalised_hash looks for. The limits are process-wide, so the old ones
    come back afterwards."""
    n = min(cap, QPDF_LIMIT_MAX)
    old = pikepdf.settings.set_qpdf_limits(
        flate_max_memory=n, run_length_max_memory=n, png_max_memory=n, tiff_max_memory=n
    )
    try:
        yield
    except pikepdf.DataDecodingError as e:
        if not over_limit(str(e)):
            raise
        raise LimitExceeded(
            "decoded_bytes", cap, f"a stream decodes to more than the decoding cap of {cap} bytes"
        ) from e
    finally:
        pikepdf.settings.set_qpdf_limits(**old)  # type: ignore[arg-type]


def over_limit(message: str) -> bool:
    """Whether qpdf's message says a decoder reached its memory limit."""
    return "memory limit exceeded" in message.lower()


def check_lzw(pdf: pikepdf.Pdf, cap: int) -> None:
    """Raises LimitExceeded for a stream with an LZW filter that could decode to more than cap
    bytes: qpdf cannot stop an LZW decoder early."""
    for obj in pdf.objects:
        if not isinstance(obj, pikepdf.Stream):
            continue
        filters = obj.stream_dict.get("/Filter")
        given = filters if isinstance(filters, pikepdf.Array) else [filters]
        names = [FILTER_NAMES.get(str(f), str(f)) for f in given]
        if "/LZWDecode" not in names:
            continue
        most = len(obj.read_raw_bytes())
        for name in names:
            most *= EXPANSION.get(name, 1)
        if most > cap:
            raise LimitExceeded(
                "decoded_bytes",
                cap,
                f"an LZW stream could decode to {most} bytes, more than the decoding cap of "
                f"{cap} bytes",
                value=most,
            )


def decoded(stream: pikepdf.Object) -> bytes:
    """The decoded data of stream, or its raw data when qpdf cannot decode it. A stream past
    the decoding limit raises, through decoding_limit."""
    try:
        return stream.read_bytes()
    except pikepdf.PdfError as e:
        if over_limit(str(e)):
            raise
        return stream.read_raw_bytes()


def open_pdf(path: pathlib.Path, passwords: list[str]) -> tuple[pikepdf.Pdf, str]:
    for pw in ["", *passwords]:
        try:
            return pikepdf.open(path, password=pw), pw
        except pikepdf.PasswordError:
            continue
    raise pikepdf.PasswordError("encrypted, and no given password opens it")


def short(name: str) -> str:
    return name.replace(f"{{{RDF}}}", "rdf:")


def xmp_items(pdf: pikepdf.Pdf, drop: frozenset[str]) -> dict[str, list[str]]:
    """XMP as {path: values in document order}, for every leaf text and every attribute.

    Walks the XML itself, so nested values such as PDF/A extension schemas count, and
    the xpacket padding drops out. An element or attribute named in drop is left out
    with everything below it.
    """
    if "/Metadata" not in pdf.Root:
        return {}
    raw = decoded(pdf.Root.Metadata)
    try:
        # XMP has no use for a DOCTYPE, and an entity declaration is how an entity expansion
        # attack starts, so XMP with either compares by its bytes.
        root = parse_xml(raw, doctype=False)
    except Refused:
        return {"(XMP with a DOCTYPE or an entity declaration)": [hashlib.sha256(raw).hexdigest()]}
    except ET.ParseError:
        return {"(XMP that is not XML)": [hashlib.sha256(raw).hexdigest()]}
    out: collections.defaultdict[str, list[str]] = collections.defaultdict(list)
    # Depth first in document order, without recursion: XMP can nest deeper than Python's
    # recursion limit.
    stack: list[tuple[ET.Element, list[str]]] = [(root, [])]
    while stack:
        el, path = stack.pop()
        if el.tag in drop:
            continue
        here = path if el.tag in XMP_WRAPPERS else [*path, short(el.tag)]
        for key, value in el.attrib.items():
            if key not in drop:
                out[XMP_STEP.join([*here, "@" + short(key)])].append(value)
        children = list(el)
        stack.extend((child, here) for child in reversed(children))
        text = (el.text or "").strip()
        if not children and text:
            out[XMP_STEP.join(here)].append(text)
    return dict(out)


def is_tool_path(path: str) -> bool:
    return path.split(XMP_STEP)[0].lstrip("@") in XMP_TOOL


def encryption_label(pdf: pikepdf.Pdf) -> str:
    enc = pdf.encryption if pdf.is_encrypted else None
    return f"R{enc.R}, {enc.bits} bits, permissions {enc.P}" if enc else "none"


def struct_elements(pdf: pikepdf.Pdf) -> list[pikepdf.Dictionary]:
    """Tag tree elements in tree order, each once."""
    root = pdf.Root.get("/StructTreeRoot")
    if not isinstance(root, pikepdf.Dictionary):
        return []
    out: list[pikepdf.Dictionary] = []
    seen: set[tuple[int, int]] = set()
    stack = [root.get("/K")]
    while stack:
        node = stack.pop()
        if isinstance(node, pikepdf.Array):
            stack.extend(reversed(list(node)))
        elif isinstance(node, pikepdf.Dictionary) and "/S" in node:
            if node.is_indirect:
                if node.objgen in seen:
                    continue
                seen.add(node.objgen)
            out.append(node)
            stack.append(node.get("/K"))
    return out


def renumber_element_ids(pdf: pikepdf.Pdf) -> None:
    """Rename element IDs in tree order, in /ID, the /IDTree and /Headers, as struct_tree does.

    Chrome derives the IDs from DOM node ids, which differ between two renders of the same
    page, in value and in order. The /IDTree is sorted by ID, so a new order also moves
    the elements it lists, and with them qpdf's object numbering."""
    elements = struct_elements(pdf)
    ids: dict[bytes, bytes] = {}
    for el in elements:
        if isinstance(el.get("/ID"), pikepdf.String):
            ids.setdefault(bytes(el.ID), f"#{len(ids) + 1:08d}".encode())
    if not ids:
        return

    def renamed(value: pikepdf.Object) -> pikepdf.String:
        return pikepdf.String(ids.get(bytes(value), bytes(value)))

    for el in elements:
        if isinstance(el.get("/ID"), pikepdf.String):
            el.ID = renamed(el.ID)
        attrs = el.get("/A")
        for attr in attrs if isinstance(attrs, pikepdf.Array) else [attrs]:
            if not isinstance(attr, pikepdf.Dictionary):
                continue
            headers = attr.get("/Headers")
            if isinstance(headers, pikepdf.Array):
                attr.Headers = pikepdf.Array(
                    [renamed(h) if isinstance(h, pikepdf.String) else h for h in headers]
                )
    root = pdf.Root.StructTreeRoot
    if "/IDTree" in root:
        entries = sorted(
            ((bytes(renamed(k)), v) for k, v in name_tree_entries(root.IDTree)), key=lambda e: e[0]
        )
        root.IDTree = pikepdf.Dictionary(
            Names=pikepdf.Array([x for k, v in entries for x in (pikepdf.String(k), v)])
        )


def name_tree_entries(node: pikepdf.Object) -> list[tuple[pikepdf.Object, pikepdf.Object]]:
    """A name tree's keys as stored. pikepdf.NameTree decodes keys to str, which loses bytes
    that are not PDFDocEncoding text, so they would no longer match an element's /ID."""
    out: list[tuple[pikepdf.Object, pikepdf.Object]] = []
    seen: set[tuple[int, int]] = set()
    stack = [node]
    while stack:
        node = stack.pop()
        if not isinstance(node, pikepdf.Dictionary) or (node.is_indirect and node.objgen in seen):
            continue
        if node.is_indirect:
            seen.add(node.objgen)
        names = node.get("/Names")
        if isinstance(names, pikepdf.Array):
            out += [
                (names[i], names[i + 1])
                for i in range(0, len(names) - 1, 2)
                if isinstance(names[i], pikepdf.String)
            ]
        kids = node.get("/Kids")
        if isinstance(kids, pikepdf.Array):
            stack.extend(reversed(list(kids)))
    return out


class Hashing(io.RawIOBase):
    """A file that hashes what is written to it and refuses more than cap bytes."""

    def __init__(self, prefix: bytes, cap: int):
        self.hash = hashlib.sha256(prefix)
        self.size = 0
        self.cap = cap

    def writable(self) -> bool:
        return True

    def write(self, data: Buffer) -> int:
        size = memoryview(data).nbytes
        self.size += size
        if self.size > self.cap:
            raise LimitExceeded(
                "decoded_bytes",
                self.cap,
                f"the PDF decodes to more than the decoding cap of {self.cap} bytes",
                value=self.size,
            )
        self.hash.update(data)
        return size


def normalised_hash(
    path: pathlib.Path, password: str, drop_tool: bool, cap: int = MAX_DECODED_BYTES
) -> str:
    """Hash with dates, IDs and serialisation removed; drop_tool also removes Producer and Creator.
    The file is hashed as qpdf writes it, so it is never in memory as a whole. Raises
    LimitExceeded when it decodes to more than cap bytes."""
    with decoding_limit(cap), pikepdf.open(path, password=password) as pdf:
        check_lzw(pdf, cap)
        # The save below writes the file decrypted, so the encryption settings enter
        # the hash here.
        settings = f"encryption {encryption_label(pdf)}\n".encode()
        if "/Info" in pdf.trailer:
            for key in VOLATILE_INFO + (TOOL_INFO if drop_tool else ()):
                if key in pdf.docinfo:
                    del pdf.docinfo[key]
        if "/Metadata" in pdf.Root:
            items = xmp_items(pdf, XMP_VOLATILE | (XMP_TOOL if drop_tool else frozenset()))
            # A new stream, not the old one rewritten: a page may draw the same stream, and its
            # bytes must stay in the hash there. The old one drops out of the save when nothing
            # else uses it.
            old = pdf.Root.Metadata.stream_dict
            keys = {k: v for k, v in old.items() if k not in STREAM_ENCODING_KEYS}
            pdf.Root.Metadata = pdf.make_stream(json.dumps(items, sort_keys=True).encode(), keys)
        if "/ID" in pdf.trailer:
            del pdf.trailer["/ID"]
        for spec in pdf.attachments.values():
            for stream in spec.obj.get("/EF", pikepdf.Dictionary()).values():
                params = stream.get("/Params")
                for key in VOLATILE_PARAMS:
                    if isinstance(params, pikepdf.Dictionary) and key in params:
                        del params[key]
        renumber_element_ids(pdf)
        sink = Hashing(NORMALISER + (b"tool\n" if drop_tool else b"") + settings, cap)
        warned = len(pdf.get_warnings())
        # qpdf renumbers objects in traversal order, so object numbering and object
        # streams drop out. fix_metadata_version would parse the JSON written above as
        # XMP, fail, and replace it with empty XMP.
        pdf.save(
            cast(BinaryIO, sink),
            static_id=True,
            object_stream_mode=pikepdf.ObjectStreamMode.disable,
            compress_streams=False,
            stream_decode_level=pikepdf.StreamDecodeLevel.generalized,
            fix_metadata_version=False,
        )
        # A stream past the decoding limit is written undecoded, with a warning.
        if any(over_limit(w) for w in pdf.get_warnings()[warned:]):
            raise LimitExceeded(
                "decoded_bytes",
                cap,
                f"a stream decodes to more than the decoding cap of {cap} bytes",
            )
    return sink.hash.hexdigest()


def output_of(path: pathlib.Path, passwords: list[str], cap: int = MAX_DECODED_BYTES) -> str:
    """The output key of one PDF: normalised, or its raw bytes when it cannot be opened or
    decodes to more than cap bytes."""
    try:
        pdf, password = open_pdf(path, passwords)
    except (pikepdf.PdfError, pikepdf.PasswordError):
        return output.raw(path.read_bytes())
    pdf.close()
    try:
        return output.digest(output.PDF, normalised_hash(path, password, False, cap))
    except LimitExceeded:
        return output.raw(path.read_bytes())


def plain(obj: object, depth: int = 0) -> object:
    """A pikepdf object as plain data that compares by value. Streams compare by decoded bytes."""
    if depth > 8:
        return "..."
    if isinstance(obj, pikepdf.Stream):
        data = decoded(obj)
        d = {
            str(k): plain(v, depth + 1)
            for k, v in obj.stream_dict.items()
            if k not in ("/Length", "/Filter", "/DecodeParms")
        }
        return {"stream_sha256": hashlib.sha256(data).hexdigest(), **d}
    if isinstance(obj, pikepdf.Dictionary):
        return {str(k): plain(v, depth + 1) for k, v in obj.items() if k != "/Parent"}
    if isinstance(obj, pikepdf.Array):
        return [plain(v, depth + 1) for v in obj]
    if isinstance(obj, (bool, int, type(None))):
        return obj
    return str(obj)


def page_numbers(pdf: pikepdf.Pdf) -> PageNumbers:
    return {page.obj.objgen: i + 1 for i, page in enumerate(pdf.pages)}


def describe_dest(pdf: pikepdf.Pdf, dest: pikepdf.Object, pages: PageNumbers) -> str:
    if isinstance(dest, (pikepdf.Name, pikepdf.String)):
        key = str(dest)[1:] if isinstance(dest, pikepdf.Name) else str(dest)
        target = None
        if "/Dests" in pdf.Root:
            target = pdf.Root.Dests.get("/" + key)
        if target is None and "/Names" in pdf.Root and "/Dests" in pdf.Root.Names:
            if isinstance(dest, pikepdf.String):
                target = next(
                    (
                        v
                        for k, v in name_tree_entries(pdf.Root.Names.Dests)
                        if bytes(k) == bytes(dest)
                    ),
                    None,
                )
            else:
                target = pikepdf.NameTree(pdf.Root.Names.Dests).get(key)
        if target is None:
            return f"unresolved destination {key}"
        dest = target
    if isinstance(dest, pikepdf.Dictionary) and "/D" in dest:
        dest = dest.D
    if isinstance(dest, pikepdf.Array) and len(dest) and isinstance(dest[0], pikepdf.Dictionary):
        return f"page {pages.get(dest[0].objgen, '?')}"
    return "unresolved destination"


def describe_action(pdf: pikepdf.Pdf, node: pikepdf.Object, pages: PageNumbers) -> str:
    """The target of a link or outline item: its /Dest or its /A action."""
    if "/Dest" in node:
        return describe_dest(pdf, node.Dest, pages)
    return describe_action_dict(pdf, node.get("/A"), pages)


def describe_action_dict(
    pdf: pikepdf.Pdf, action: pikepdf.Object | None, pages: PageNumbers
) -> str:
    if not isinstance(action, pikepdf.Dictionary):
        return "no target"
    kind = str(action.get("/S", ""))
    if kind == "/URI":
        return f"uri {action.get('/URI', '')}"
    if kind == "/GoTo" and "/D" in action:
        return describe_dest(pdf, action.D, pages)
    if kind == "/JavaScript":
        js = action.get("/JS")
        data = (
            decoded(js) if isinstance(js, pikepdf.Stream) else bytes(js) if js is not None else b""
        )
        return f"javascript sha256 {hashlib.sha256(data).hexdigest()[:16]}"
    return f"action {kind}"


def links(pdf: pikepdf.Pdf, pages: PageNumbers) -> list[str]:
    out: list[str] = []
    for i, page in enumerate(pdf.pages):
        for annot in page.obj.get("/Annots", None) or []:
            if annot.get("/Subtype") == "/Link":
                out.append(f"page {i + 1} link to {describe_action(pdf, annot, pages)}")
    return out


def annotations(pdf: pikepdf.Pdf) -> list[str]:
    """Every annotation that is not a link: its type, flags and text."""
    out: list[str] = []
    for i, page in enumerate(pdf.pages):
        for annot in page.obj.get("/Annots", None) or []:
            kind = annot.get("/Subtype")
            if kind != "/Link":
                out.append(
                    f"page {i + 1} {kind} flags {annot.get('/F', 0)} contents {annot.get('/Contents', '')!s}"
                )
    return out


def catalog_actions(pdf: pikepdf.Pdf, pages: PageNumbers) -> dict[str, object]:
    """What the document does when opened: open action, additional actions, form fields, name trees."""
    root = pdf.Root
    out: dict[str, object] = {}
    if "/OpenAction" in root:
        action = root.OpenAction
        out["/OpenAction"] = (
            describe_dest(pdf, action, pages)
            if isinstance(action, pikepdf.Array)
            else describe_action_dict(pdf, action, pages)
        )
    if isinstance(root.get("/AA"), pikepdf.Dictionary):
        out["/AA"] = {str(k): describe_action_dict(pdf, v, pages) for k, v in root.AA.items()}
    if isinstance(root.get("/AcroForm"), pikepdf.Dictionary):
        out["/AcroForm"] = sorted(
            f"{f.get('/T', '')!s} {f.get('/FT', '')!s}"
            for f in root.AcroForm.get("/Fields", None) or []
        )
    if isinstance(root.get("/Names"), pikepdf.Dictionary):
        out["/Names"] = sorted(str(k) for k in root.Names)
        if "/JavaScript" in root.Names:
            out["/Names /JavaScript"] = {
                k: describe_action_dict(pdf, v, pages)
                for k, v in pikepdf.NameTree(root.Names.JavaScript).items()
            }
    return out


def struct_attributes(pdf: pikepdf.Pdf) -> list[str]:
    """STRUCT_ATTRIBUTES of each tag tree element, numbered in tree order."""
    return [
        f"element {n} {node.S}: {key} {node[key]!s}"
        for n, node in enumerate(struct_elements(pdf), start=1)
        for key in STRUCT_ATTRIBUTES
        if key in node
    ]


def outline(pdf: pikepdf.Pdf, pages: PageNumbers) -> list[str]:
    """Each item once, depth first in document order, without recursion: an outline can nest
    deeper than Python's recursion limit."""
    out: list[str] = []
    seen: set[tuple[int, int]] = set()
    root = pdf.Root.get("/Outlines")
    # The next item of each level that is still open, innermost last.
    stack: list[tuple[pikepdf.Object | None, int]] = (
        [(root.get("/First"), 0)] if isinstance(root, pikepdf.Dictionary) else []
    )
    while stack:
        node, level = stack.pop()
        if not isinstance(node, pikepdf.Dictionary) or node.objgen in seen:
            continue
        seen.add(node.objgen)
        out.append(f"{'  ' * level}{node.get('/Title', '')} -> {describe_action(pdf, node, pages)}")
        stack.append((node.get("/Next"), level))
        stack.append((node.get("/First"), level + 1))
    return out


def attachments(pdf: pikepdf.Pdf) -> dict[str, str]:
    out: dict[str, str] = {}
    for name, spec in pdf.attachments.items():
        f = spec.get_file()
        out[name] = (
            f"sha256 {hashlib.sha256(decoded(f.obj)).hexdigest()[:16]}, type {f.mime_type or '-'}, "
            f"relationship {spec.obj.get('/AFRelationship', '-')}"
        )
    return out


def version(pdf: pikepdf.Pdf) -> str:
    """The PDF version the header declares. It is part of the hash, so it needs a name."""
    return str(pdf.pdf_version)


def document_facts(pdf: pikepdf.Pdf) -> dict[str, Any]:
    """Everything the structure layer compares, as plain data."""
    pages = page_numbers(pdf)
    info = {str(k): str(v) for k, v in pdf.docinfo.items()} if "/Info" in pdf.trailer else {}
    struct_root = pdf.Root.get("/StructTreeRoot")
    rolemap = struct_root.get("/RoleMap") if isinstance(struct_root, pikepdf.Dictionary) else None
    return {
        "links": links(pdf, pages),
        "annotations": annotations(pdf),
        "outline": outline(pdf, pages),
        "tag_attributes": struct_attributes(pdf),
        "catalog": {
            **{k: plain(pdf.Root[k]) for k in CATALOG_KEYS if k in pdf.Root},
            **catalog_actions(pdf, pages),
        },
        "rolemap": plain(rolemap) if rolemap is not None else {},
        "info": {k: v for k, v in info.items() if k not in VOLATILE_INFO + TOOL_INFO},
        "tool_info": {k: v for k, v in info.items() if k in TOOL_INFO},
        "xmp": xmp_items(pdf, XMP_VOLATILE | XMP_TOOL),
        "xmp_tool": {k: v for k, v in xmp_items(pdf, XMP_VOLATILE).items() if is_tool_path(k)},
        "attachments": attachments(pdf),
        "encryption": encryption_label(pdf),
        "version": version(pdf),
    }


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
    """Pages first to last as PNG files in outdir, by page number."""
    pop.run(
        "pdftoppm",
        "-r",
        str(DPI),
        "-f",
        str(first),
        "-l",
        str(last),
        "-png",
        str(path),
        str(outdir / prefix),
        pages=last - first + 1,
    )
    return {int(p.stem.rsplit("-", 1)[1]): p for p in outdir.glob(f"{prefix}-*.png")}


def compare_raster(
    res: DocResult,
    base: pathlib.Path,
    head: pathlib.Path,
    tmp: pathlib.Path,
    geometry: tuple[list[Page], list[Page]],
    settings: Settings,
) -> None:
    # A page on one side only is a page count finding already.
    count = min(len(geometry[0]), len(geometry[1]))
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
    for first in range(1, count + 1, RASTER_BATCH_PAGES):
        last = min(count, first + RASTER_BATCH_PAGES - 1)
        bpng = rasterise(base, tmp, "base", settings.poppler, first, last)
        hpng = rasterise(head, tmp, "head", settings.poppler, first, last)
        try:
            for n in range(first, last + 1):
                if n not in bpng or n not in hpng:
                    raise ToolFailed(f"pdftoppm wrote no image of page {n}")
                a, b = bpng[n], hpng[n]
                change = pixels.compare_files(a, b, 0, settings.max_pixels)
                if change.identical:
                    continue
                changed.append(f"page {n}: {change.summary}")
                pages.append(n)
                changed_px += change.changed
                max_delta = max(max_delta, change.max_delta)
                if len(res.visuals) < MAX_VISUAL_PAGES:
                    res.visuals.append(
                        Visual(
                            f"page {n}",
                            pixels.preview_file(a, settings.max_pixels),
                            pixels.preview_file(b, settings.max_pixels),
                            change.overlay_png,
                        )
                    )
        finally:
            for png in [*bpng.values(), *hpng.values()]:
                png.unlink()
    if changed:
        res.add(
            "raster",
            "raster",
            f"{len(changed)} pages differ at {DPI} dpi: " + capped(changed),
            pages=pages,
            data={"dpi": DPI, "changed_px": changed_px, "max_delta": max_delta},
        )


def readable_copy(
    pdf: pikepdf.Pdf, path: pathlib.Path, tmp: pathlib.Path, label: str
) -> pathlib.Path:
    """poppler reads the original; an encrypted file is decrypted to a copy first."""
    if not pdf.is_encrypted:
        return path
    copy = tmp / f"{label}-decrypted.pdf"
    pdf.save(copy)
    return copy


def compare(res: DocResult, base: pathlib.Path, head: pathlib.Path, settings: Settings) -> None:
    """A lost attachment named in settings.critical_attachments, matched without case, is a
    checks finding, the block class, instead of a structure one. A side that decodes to more
    than settings.max_decoded_bytes is an error on the layer limits."""
    try:
        with decoding_limit(settings.max_decoded_bytes):
            compare_pdfs(res, base, head, settings)
    except LimitExceeded as e:
        res.add("error", "limits", str(e), data=e.data)
        if res.output is None:
            res.output = output.raw(head.read_bytes())


def compare_pdfs(
    res: DocResult, base: pathlib.Path, head: pathlib.Path, settings: Settings
) -> None:
    passwords = list(settings.passwords)
    cap = settings.max_decoded_bytes
    # Findings already made come from results.json, not from the files.
    own = len(res.findings)
    opened = {}
    for side, path in (("base", base), ("head", head)):
        try:
            opened[side] = open_pdf(path, passwords)
        except (pikepdf.PdfError, pikepdf.PasswordError) as e:
            res.add(
                "error",
                "read",
                f"the {side} output is not a readable PDF: {e}",
                data={"side": side},
            )
    if "head" not in opened:
        res.output = output.raw(head.read_bytes())
    else:
        res.output = output.digest(output.PDF, normalised_hash(head, opened["head"][1], False, cap))
    if len(opened) < 2:
        for pdf, _ in opened.values():
            pdf.close()
        return
    (bpdf, bpw), (hpdf, hpw) = opened["base"], opened["head"]
    try:
        if output.digest(output.PDF, normalised_hash(base, bpw, False, cap)) == res.output:
            return
        res.base_pages, res.head_pages = len(bpdf.pages), len(hpdf.pages)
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
        bfacts, hfacts = document_facts(bpdf), document_facts(hpdf)
        if normalised_hash(base, bpw, True, cap) == normalised_hash(head, hpw, True, cap):
            compare_dicts(
                res,
                "metadata",
                "metadata",
                "producer",
                bfacts["tool_info"] | bfacts["xmp_tool"],
                hfacts["tool_info"] | hfacts["xmp_tool"],
            )
            if len(res.findings) == own:
                res.add("metadata", "metadata", "Producer or Creator differ")
            return
        with tempfile.TemporaryDirectory() as t:
            tmp = pathlib.Path(t)
            bread, hread = (
                readable_copy(bpdf, base, tmp, "base"),
                readable_copy(hpdf, head, tmp, "head"),
            )
            try:
                compare_layers(res, bfacts, hfacts, bread, hread, tmp, settings)
            except ToolFailed as e:
                res.add("error", "read", f"poppler cannot read one side: {e}")
            except LimitExceeded as e:
                res.add("error", "limits", str(e), data=e.data)
    finally:
        bpdf.close()
        hpdf.close()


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
