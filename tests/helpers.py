"""Shared by the test modules: the fixture directory, one-pair comparisons, and the JSON
Schemas every report file a test reads is checked against."""

import json
import pathlib
import sys
from collections.abc import Collection, Iterable
from typing import Any

import jsonschema
import pytest

from renderdiff import core, inputs
from renderdiff.model import DocResult
from renderdiff.poppler import Poppler
from renderdiff.settings import Settings

FIXTURES = pathlib.Path(__file__).parent / "fixtures"
SCHEMAS = pathlib.Path(__file__).parent.parent / "schemas"
POPPLER = Poppler.find()
# For a test whose stand-in for a poppler program is a shell script.
SHELL_SCRIPTS = pytest.mark.skipif(sys.platform == "win32", reason="Windows runs no shell script")
# NTFS refuses "?" and the control characters in a file name.
NOT_ON_WINDOWS = pytest.mark.skipif(sys.platform == "win32", reason="NTFS refuses this name")


def compare(
    base: pathlib.Path,
    head: pathlib.Path,
    passwords: Iterable[str] = (),
    critical_attachments: Collection[str] = (),
    **settings: Any,
) -> DocResult:
    """One document, compared as compare_sides would, with Settings(**settings)."""
    s = Settings(
        passwords=tuple(passwords),
        critical_attachments=tuple(critical_attachments),
        **{"poppler": POPPLER, **settings},
    )
    [res] = core.compare_sides(
        inputs.Side({}, {"doc": inputs.Entry("doc", base)}),
        inputs.Side({}, {"doc": inputs.Entry("doc", head)}),
        s,
    )
    return res


def messages(res: DocResult, cls: str) -> str:
    return " | ".join(f.message for f in res.findings if f.cls == cls)


def schema(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((SCHEMAS / name).read_text(encoding="utf-8"))
    return data


def strict(node: Any) -> Any:
    """A copy of a schema in which an object that lists its properties allows no others.
    The published summary schema is open, so a consumer copes with a later added key; the
    tests use this copy, so a key the schema does not describe fails them."""
    if isinstance(node, list):
        return [strict(v) for v in node]
    if not isinstance(node, dict):
        return node
    out = {k: strict(v) for k, v in node.items()}
    if "properties" in out and "additionalProperties" not in out:
        out["additionalProperties"] = False
    return out


def validate(name: str, data: object, *, strict_copy: bool = False) -> None:
    s = schema(name)
    jsonschema.Draft202012Validator(strict(s) if strict_copy else s).validate(data)


def summary(out: pathlib.Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    validate("summary-1.json", data, strict_copy=True)
    return data


def candidates(out: pathlib.Path) -> list[dict[str, Any]]:
    """The entries of accept-candidates.json, checked as written."""
    data = json.loads((out / "accept-candidates.json").read_text(encoding="utf-8"))
    validate("candidates-2.json", data, strict_copy=True)
    entries: list[dict[str, Any]] = data["entries"]
    return entries


def with_nested_xmp_tool(tool):
    """XMP whose only CreatorTool sits below another element: the tool-free hash drops it,
    but the tool facts list only top-level properties."""
    body = (
        b'<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?><x:xmpmeta xmlns:x="adobe:ns:meta/">'
        b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description '
        b'xmlns:t="urn:t" xmlns:xmp="http://ns.adobe.com/xap/1.0/"><t:v><xmp:CreatorTool>'
        + tool.encode()
        + b'</xmp:CreatorTool></t:v></rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end="w"?>'
    )

    def fn(p):
        p.Root.Metadata = p.make_stream(body)

    return fn
