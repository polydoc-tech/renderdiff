"""What qpdf reads from a PDF: its normalised hash, its page count, and the facts the structure
layer compares. On Linux it reads in a child process with a cap on its address space.

qpdf has no memory limit for its LZW decoder. It decodes a cross-reference stream when it opens
a file, and an object stream when it first needs an object in it, so their filters are decoded
before any check here can see them. A PDF of 735 KB with an LZW object stream took the process
to 1 GB that way (measured 2026-12-19). The child that reads one PDF may grow by twice the
decoding cap and CHILD_BYTES more, and a child that runs out of memory is a document that hit
the decoding cap. A child that takes longer than its time budget is ended by SIGALRM, whose
default action the kernel carries out even while qpdf runs in C++. This module loads no numpy: the child is forked from a server process that
has loaded this module only, and numpy starts threads, which a fork does not copy.
"""

import atexit
import collections
import contextlib
import hashlib
import io
import json
import os
import pathlib
import pickle
import signal
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections.abc import Buffer, Callable, Iterator
from dataclasses import dataclass
from typing import Any, BinaryIO, cast

import pikepdf

from . import output
from .model import HarnessError, LimitExceeded
from .settings import MAX_DECODED_BYTES
from .text import Refused, parse_xml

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

# Page object (number, generation) to page number.
PageNumbers = dict[tuple[int, int], int]
# The address space the child that reads one PDF may add to what it starts with, besides
# twice the decoding cap, which covers a decoded stream in qpdf's buffer and as Python's bytes.
# This part is for qpdf's objects and the facts: reading the facts of a PDF of 3,848 pages and
# 223,005 objects added 629 MB (measured 2026-12-19), so one at the page cap of 10,000 pages
# with as many objects a page would need about 1.6 GB.
CHILD_BYTES = 2 * 2**30
# Seconds the server may take to end once renderdiff closes its input.
SERVER_STOP_SECONDS = 5.0
# Off where RLIMIT_AS does nothing: macOS does not enforce it, and Windows has no rlimits.
ISOLATE = sys.platform == "linux"


class Unreadable(Exception):
    """pikepdf cannot open the file, or no password given opens it."""


class ReaderFailed(Exception):
    """The child process that reads a PDF failed without a result about the document."""


@dataclass(frozen=True)
class Look:
    """A PDF opened: the password that opened it, its normalised hash with Producer and Creator
    kept, and its pages as qpdf counts them."""

    password: str
    hash: str
    pages: int


@dataclass(frozen=True)
class Details:
    """What the layers compare when two normalised hashes differ: the facts of the structure
    layer, the normalised hash without Producer and Creator, and the file poppler reads."""

    facts: dict[str, Any]
    tool_hash: str
    readable: pathlib.Path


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


def opened(path: pathlib.Path, passwords: tuple[str, ...], cap: int) -> tuple[str, int]:
    """The password that opens the PDF, and its pages as qpdf counts them. Raises Unreadable, or
    LimitExceeded when the PDF decodes to more than cap bytes."""
    with decoding_limit(cap):
        try:
            pdf, password = open_pdf(path, list(passwords))
        except (pikepdf.PdfError, pikepdf.PasswordError) as e:
            raise Unreadable(str(e)) from e
        with pdf:
            return password, len(pdf.pages)


def first_look(
    path: pathlib.Path,
    passwords: tuple[str, ...],
    cap: int,
    timeout: Callable[[int], float],
    max_pages: int,
) -> Look:
    """Raises Unreadable, or LimitExceeded when the PDF decodes to more than cap bytes or a read
    runs out of time. timeout(pages) is the seconds a read of that many pages may take: opening
    the PDF and counting its pages may take as long as one page, and the hash as long as its
    pages, counted up to max_pages, since the PDF says how many it has."""
    password, pages = isolated(opened, path, passwords, cap, cap=cap, seconds=timeout(1))
    seconds = timeout(min(pages, max_pages))
    digest = isolated(normalised_hash, path, password, False, cap, cap=cap, seconds=seconds)
    return Look(password, digest, pages)


def details(path: pathlib.Path, password: str, cap: int, copy: pathlib.Path) -> Details:
    """poppler reads the original; an encrypted file is decrypted to copy first."""
    with decoding_limit(cap), pikepdf.open(path, password=password) as pdf:
        facts = document_facts(pdf)
        readable = path
        if pdf.is_encrypted:
            pdf.save(copy)
            readable = copy
    return Details(facts, normalised_hash(path, password, True, cap), readable)


def isolated[T](fn: Callable[..., T], *args: Any, cap: int, seconds: float) -> T:
    """fn(*args), in a child process whose address space may grow by twice the decoding cap,
    cap, and CHILD_BYTES, and that may run for seconds, when ISOLATE is on. Raises
    what fn raises of Unreadable, LimitExceeded and OSError, so that an input file that cannot
    be read stays trouble. A child that runs out of memory raises LimitExceeded on the decoding
    cap, one that runs out of time LimitExceeded on seconds, and one that fails otherwise
    ReaderFailed."""
    if not ISOLATE:
        return fn(*args)
    allowance = 2 * cap + CHILD_BYTES
    kind, value = SERVER.ask(pickle.dumps((fn, args, allowance, seconds)))
    if kind == "ok":
        return cast(T, value)
    if kind == "unreadable":
        raise Unreadable(value)
    if kind == "limit":
        raise LimitExceeded(*value)
    if kind == "oserror":
        raise OSError(*value)
    if kind == "memory":
        raise LimitExceeded(
            "decoded_bytes",
            cap,
            f"reading the PDF took more memory than the decoding cap of {cap} bytes allows",
        )
    if kind == "died" and value == -signal.SIGALRM:
        raise LimitExceeded(
            "seconds", seconds, f"qpdf ran out of time after {seconds:g} s reading the PDF"
        )
    if kind == "died":
        how = f"was stopped by signal {-value}" if value < 0 else f"ended with exit code {value}"
        raise ReaderFailed(
            f"the process that reads the PDF {how}, perhaps at its memory cap of {allowance} bytes"
        )
    raise ReaderFailed(value)


class Server:
    """The process that forks a child for each read, started on first use. It loads this module
    and nothing else: a multiprocessing child would also import the caller's __main__, which for
    the installed renderdiff command is all of renderdiff and numpy, about 0.1 s a read."""

    def __init__(self) -> None:
        self.process: subprocess.Popen[bytes] | None = None

    def ask(self, request: bytes) -> tuple[str, Any]:
        if self.process is None:
            self.process = subprocess.Popen(
                # -P: -c would put the working directory first on the module path.
                [sys.executable, "-P", "-c", "from renderdiff.pdfread import serve; serve()"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
            )
            atexit.register(self.stop)
        process = self.process
        try:
            write_message(cast(BinaryIO, process.stdin), request)
            reply = read_message(cast(BinaryIO, process.stdout))
        except BrokenPipeError:
            reply = None
        if reply is None:
            self.stop()
            raise HarnessError(f"the process that reads PDFs stopped: exit code {process.poll()}")
        return cast(tuple[str, Any], pickle.loads(reply))  # noqa: S301 - our own child's reply

    def stop(self) -> None:
        if self.process is not None:
            process, self.process = self.process, None
            with contextlib.suppress(OSError):
                cast(BinaryIO, process.stdin).close()
            try:
                process.wait(SERVER_STOP_SECONDS)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            cast(BinaryIO, process.stdout).close()


SERVER = Server()


def write_message(f: BinaryIO, data: bytes) -> None:
    f.write(len(data).to_bytes(8, "big") + data)
    f.flush()


def read_message(f: BinaryIO) -> bytes | None:
    """The next message, or None at the end of the stream."""
    head = f.read(8)
    if len(head) < 8:
        return None
    data = f.read(int.from_bytes(head, "big"))
    return data if len(data) == int.from_bytes(head, "big") else None


def serve() -> None:
    """The server's loop: a request from stdin, a child forked to run it, its reply to stdout.
    It ends when stdin ends, which is when renderdiff exits. Ctrl-C stops renderdiff and the
    child, not the server."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    replies = os.fdopen(os.dup(1), "wb")
    # What a child prints must not land among the replies.
    os.dup2(os.open(os.devnull, os.O_WRONLY), 1)
    while (request := read_message(sys.stdin.buffer)) is not None:
        write_message(replies, answer(request))


def answer(request: bytes) -> bytes:
    """The reply to one request, from a child forked to run it."""
    receive, send = os.pipe()
    pid = os.fork()
    if pid == 0:
        # The child never returns into the server's loop, whatever happens here.
        code = 1
        try:
            os.close(receive)
            signal.signal(signal.SIGINT, signal.SIG_DFL)
            fn, args, allowance, seconds = pickle.loads(request)  # noqa: S301 - from renderdiff
            # The default action, set here in case renderdiff was started with SIGALRM ignored.
            signal.signal(signal.SIGALRM, signal.SIG_DFL)
            signal.setitimer(signal.ITIMER_REAL, seconds)
            result = run(fn, args, allowance)
            # A timer that fired during the write would leave a cut reply.
            signal.setitimer(signal.ITIMER_REAL, 0)
            with os.fdopen(send, "wb") as f:
                f.write(pickle.dumps(result))
            code = 0
        finally:
            os._exit(code)
    os.close(send)
    with os.fdopen(receive, "rb") as f:
        reply = f.read()
    _, status = os.waitpid(pid, 0)
    code = os.waitstatus_to_exitcode(status)
    # A child stopped by a signal may have written part of its reply.
    return reply if reply and code >= 0 else pickle.dumps(("died", code))


def run(fn: Callable[..., object], args: tuple[Any, ...], allowance: int) -> tuple[str, object]:
    """In the child: fn(*args) under the address space cap, its result as plain data."""
    try:
        limit_address_space(allowance)
        return ("ok", fn(*args))
    except LimitExceeded as e:
        return ("limit", (e.data["limit"], e.data["cap"], str(e), e.data.get("value")))
    except Unreadable as e:
        return ("unreadable", str(e))
    except MemoryError:
        return ("memory", None)
    except OSError as e:
        return ("oserror", (e.errno, e.strerror, e.filename))
    except Exception as e:  # noqa: BLE001 - the parent reports it as this document's error
        return ("failed", f"{type(e).__name__}: {e}")


def limit_address_space(allowance: int) -> None:
    """Caps this process's address space at its present size plus allowance."""
    import resource

    pages = int(pathlib.Path("/proc/self/statm").read_text(encoding="ascii").split()[0])
    size = pages * os.sysconf("SC_PAGE_SIZE")
    _, hard = resource.getrlimit(resource.RLIMIT_AS)
    cap = size + allowance
    if hard != resource.RLIM_INFINITY:
        cap = min(cap, hard)
    resource.setrlimit(resource.RLIMIT_AS, (cap, cap))
