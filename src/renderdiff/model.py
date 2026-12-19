"""Result classes and the per-document result."""

from dataclasses import dataclass, field
from typing import Any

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
# unexplained needs a review: the bytes differ for a reason no detector names.
NO_ACTION = frozenset(ORDER[:2])
REVIEW = frozenset(ORDER[2:8])
BLOCK = frozenset(ORDER[8:])


class HarnessError(Exception):
    """The comparison itself could not run: bad input, bad accepted.json, a tool missing."""


@dataclass
class Finding:
    cls: str
    message: str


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
    # Identifies the head output for accepted.json: a normalised hash, or error:<status>.
    head_hash: str | None = None
    base_pages: int | None = None
    head_pages: int | None = None
    text_diff: str = ""
    visuals: list[Visual] = field(default_factory=list)
    accepted: dict[str, Any] | None = None

    def add(self, cls: str, message: str) -> None:
        if cls not in RANK:
            raise ValueError(f"unknown class {cls!r}")
        self.findings.append(Finding(cls, message))

    @property
    def classes(self) -> list[str]:
        return sorted({f.cls for f in self.findings}, key=RANK.__getitem__) or ["identical"]

    @property
    def cls(self) -> str:
        return self.classes[-1]

    @property
    def needs_acceptance(self) -> bool:
        return self.cls not in NO_ACTION
