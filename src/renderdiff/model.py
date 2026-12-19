"""Result classes, exit codes and the per-document result."""

from dataclasses import dataclass, field
from typing import Any

from .text import clip

# Severity order. A document's class is the worst one it hits.
ORDER = (
    "identical",
    "metadata",
    "unexplained",
    "raster",
    "layout",
    "content",
    "fonts",
    "structure",
    "checks",
    "error",
)
RANK = {c: i for i, c in enumerate(ORDER)}
# A finding's message quotes a document, so it gets a bound: summary.md must fit in a pull
# request comment (65,536 characters), whatever the document holds.
MAX_MESSAGE_CHARS = 2000
# unexplained needs a review: the bytes differ for a reason no detector names.
NO_ACTION = frozenset(ORDER[:2])
REVIEW = frozenset(ORDER[2:8])
BLOCK = frozenset(ORDER[8:])

# The detectors a finding can come from. README.md describes each.
LAYERS = frozenset(
    {
        "presence",
        "status",
        "checks",
        "read",
        "bytes",
        "hash",
        "metadata",
        "version",
        "pages",
        "words",
        "fonts",
        "links",
        "annotations",
        "outline",
        "tags",
        "catalog",
        "rolemap",
        "info",
        "xmp",
        "encryption",
        "attachments",
        "raster",
        "format",
        "dimensions",
        "pixels",
        "limits",
    }
)

# The diff convention: 0 nothing to report, 1 differences, 2 trouble.
EXIT_PASS = 0
EXIT_DIFF = 1
EXIT_TROUBLE = 2
# --fail-on: the classes that make an unaccepted document fail the run.
FAIL_ON = {"review": REVIEW | BLOCK, "block": BLOCK, "never": frozenset[str]()}


class HarnessError(Exception):
    """The comparison itself could not run: bad input, bad accepted.json, a tool missing."""


class LimitExceeded(Exception):
    """A document hit a cap on pixels, pages or seconds. That is the document's error."""

    def __init__(self, limit: str, cap: float, message: str, value: float | None = None):
        super().__init__(message)
        self.data: dict[str, Any] = {"limit": limit, "cap": cap}
        if value is not None:
            self.data["value"] = value


@dataclass
class Finding:
    cls: str
    # The detector that found it, such as words, fonts or raster. The README lists them.
    layer: str
    message: str
    pages: list[int] | None = None
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class Visual:
    """One page or screenshot that differs, shown in the report."""

    label: str
    base_png: bytes | None
    head_png: bytes | None
    overlay_png: bytes | None = None


@dataclass
class DocResult:
    doc: str
    kind: str
    findings: list[Finding] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    # Identifies the head output for accepted.json; the forms are in accept.OUTPUT.
    output: str | None = None
    base_pages: int | None = None
    head_pages: int | None = None
    text_diff: str = ""
    visuals: list[Visual] = field(default_factory=list)
    accepted: dict[str, Any] | None = None
    # Set when an accepted.json entry names this output but not all of its classes.
    uncovered: list[str] | None = None

    def add(
        self,
        cls: str,
        layer: str,
        message: str,
        *,
        pages: list[int] | None = None,
        data: dict[str, Any] | None = None,
    ) -> None:
        if cls not in RANK:
            raise ValueError(f"unknown class {cls!r}")
        if layer not in LAYERS:
            raise ValueError(f"unknown layer {layer!r}")
        self.findings.append(
            Finding(cls, layer, clip(message, MAX_MESSAGE_CHARS), pages, data or {})
        )

    @property
    def classes(self) -> list[str]:
        return sorted({f.cls for f in self.findings}, key=RANK.__getitem__) or ["identical"]

    @property
    def cls(self) -> str:
        return self.classes[-1]

    @property
    def needs_acceptance(self) -> bool:
        return self.cls not in NO_ACTION

    @property
    def open(self) -> bool:
        """A diff that needs a decision and has none."""
        return self.needs_acceptance and self.accepted is None
