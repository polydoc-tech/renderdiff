"""Untrusted text: XML parsed without entity declarations, and text quoted for Markdown, a
terminal and XML.

PDF text, file names and the labels in results.json reach summary.md, the terminal and
junit.xml. There they must not start a new line, reorder what a reader sees, or render as a
link, an image, HTML or a mention.
"""

import re
import traceback
import xml.etree.ElementTree as ET
import xml.parsers.expat

REPLACEMENT = chr(0xFFFD)


def char_class(ranges: tuple[tuple[int, int], ...]) -> re.Pattern[str]:
    return re.compile(
        "[" + "".join(f"{re.escape(chr(a))}-{re.escape(chr(b))}" for a, b in ranges) + "]"
    )


# C0 and C1 controls with DEL, the line and paragraph separators, and the bidirectional
# formatting characters of Unicode TR 9: what can start a line or reorder text on screen.
UNSAFE = char_class(
    (
        (0x00, 0x1F),
        (0x7F, 0x9F),
        (0x061C, 0x061C),
        (0x200E, 0x200F),
        (0x2028, 0x202E),
        (0x2066, 0x2069),
    )
)
# What XML 1.0 has no form for, even as a character reference.
NOT_XML = char_class(((0x00, 0x08), (0x0B, 0x0C), (0x0E, 0x1F), (0xD800, 0xDFFF), (0xFFFE, 0xFFFF)))


def printable(text: str) -> str:
    """text on one line, in the order it is stored: each UNSAFE character becomes a space when
    it is whitespace, and U+FFFD otherwise. The [ of ##[ becomes U+FFFD too: GitHub's runner
    reads ##[ anywhere in a log line as a workflow command, in its legacy form (TryParse in
    src/Runner.Common/ActionCommand.cs of the actions/runner repository)."""
    text = UNSAFE.sub(lambda m: " " if m[0].isspace() else REPLACEMENT, text)
    return text.replace("##[", "##" + REPLACEMENT)


def code(text: str) -> str:
    """printable(text) as one Markdown code span, in which nothing renders: no link, image,
    HTML, mention or issue reference. Not for a table cell, where | still splits the cell."""
    text = printable(text)
    if not text.strip(" "):
        # Markdown keeps a span of spaces only as it is, and has no empty span.
        return f"`{text or ' '}`"
    fence = "`" * (max((len(run) for run in re.findall("`+", text)), default=0) + 1)
    # A span that starts or ends with a backtick or a space needs a space on both sides,
    # which Markdown then removes.
    pad = " " if text[0] in "` " or text[-1] in "` " else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def clip(text: str, limit: int) -> str:
    """text in at most limit characters: its middle gives way to a note of how many characters
    were cut. The middle, because the start of a finding says what changed and its end often
    holds the new value."""
    keep = limit
    while len(text) > keep:
        note = f"[... {len(text) - keep} characters cut ...]"
        if keep + len(note) <= limit:
            start = (keep + 1) // 2
            return f"{text[:start]}{note}{text[len(text) - (keep - start) :]}"
        # The note's length depends on the count it gives, which grows as keep shrinks.
        keep = limit - len(note)
    return text


def traceback_text(e: BaseException) -> str:
    """The stack of e, then e on one printable line: its message can quote a document."""
    stack = "".join(traceback.format_tb(e.__traceback__))
    return f"Traceback (most recent call last):\n{stack}{type(e).__name__}: {printable(str(e))}"


def xml_text(text: str) -> str:
    """text with each character XML 1.0 cannot hold replaced by U+FFFD."""
    return NOT_XML.sub(REPLACEMENT, text)


class Refused(ET.ParseError):
    """The XML declares an entity, or has a DOCTYPE where none is allowed."""


def xml_parser(*, doctype: bool) -> xml.parsers.expat.XMLParserType:
    """An expat parser that refuses any entity declaration, and any DOCTYPE unless doctype is
    true. Entity declarations are what entity expansion attacks need. expat fetches no
    external DTD or entity by itself. Names come as "namespace}local"."""
    parser = xml.parsers.expat.ParserCreate(namespace_separator="}")
    parser.buffer_text = True

    def refuse(*_: object) -> None:
        raise Refused("an entity declaration" if doctype else "a DOCTYPE")

    parser.EntityDeclHandler = refuse
    if not doctype:
        parser.StartDoctypeDeclHandler = refuse
    return parser


def parse_xml(data: bytes, *, doctype: bool) -> ET.Element:
    """data as an element tree, as ElementTree builds it, parsed by xml_parser(doctype).
    Raises ET.ParseError for XML that is not well-formed, and Refused."""
    builder = ET.TreeBuilder()
    parser = xml_parser(doctype=doctype)

    def name(n: str) -> str:
        return "{" + n if "}" in n else n

    def start(tag: str, attrs: dict[str, str]) -> None:
        builder.start(name(tag), {name(k): v for k, v in attrs.items()})

    def end(tag: str) -> None:
        builder.end(name(tag))

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = builder.data
    try:
        parser.Parse(data, True)
    except xml.parsers.expat.ExpatError as e:
        raise ET.ParseError(str(e)) from e
    root: ET.Element = builder.close()
    return root
