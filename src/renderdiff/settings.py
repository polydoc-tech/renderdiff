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
# Steps of one word or line diff: about 40 s at most (diff.py says what a step is). A document
# of 100,000 words with changes spread over it took 1.5 billion steps (measured 2026-12-19).
MAX_DIFF_STEPS = 1_000_000_000
# Bytes of one PDF with its streams decoded, which also caps each stream. qpdf holds the
# stream it decodes in memory. A document of 3,848 pages decodes to 61 MB (measured 2026-12-19).
MAX_DECODED_BYTES = 2**30


@dataclass(frozen=True)
class Settings:
    passwords: tuple[str, ...] = ()
    # Attachment names whose loss is a checks finding; matched without case.
    critical_attachments: tuple[str, ...] = ()
    max_pixels: int = MAX_PIXELS
    max_pages: int = MAX_PAGES
    max_diff_steps: int = MAX_DIFF_STEPS
    max_decoded_bytes: int = MAX_DECODED_BYTES
    poppler: Poppler = field(default_factory=Poppler.find)
