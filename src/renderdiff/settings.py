"""What a run compares with: passwords, critical attachments, the caps, and poppler."""

from dataclasses import dataclass, field

from .poppler import Poppler

# The caps. A document that hits one gets an error finding on the layer "limits": never a
# crashed run, and never identical. README.md, "Limits", gives the reasons for the numbers.
# Pixels of one screenshot, or of one PDF page at the raster resolution. A pair of 50 million
# pixel images took about 2.4 GB at peak (measured 2026-12-19, about 47 bytes a pixel).
MAX_PIXELS = 50_000_000
# Pages of one PDF.
MAX_PAGES = 10_000


@dataclass(frozen=True)
class Settings:
    passwords: tuple[str, ...] = ()
    # Attachment names whose loss is a checks finding; matched without case.
    critical_attachments: tuple[str, ...] = ()
    max_pixels: int = MAX_PIXELS
    max_pages: int = MAX_PAGES
    poppler: Poppler = field(default_factory=Poppler.find)
