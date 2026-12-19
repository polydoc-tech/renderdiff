"""Compare two screenshots: size, then decoded pixels."""

import hashlib
import pathlib

import numpy as np
from PIL import UnidentifiedImageError

from . import pixels
from .model import DocResult, Visual

NORMALISER = b"renderdiff-image-1\n"
# A renderer's JPEG and WebP encoders change between versions (Chrome's do), so their noise
# is not a change. A channel difference at or below this counts as noise. Provisional: set
# from Chrome-to-Chrome comparisons only. WebP counts as lossy whatever its mode, because the
# file does not say reliably.
LOSSY_FORMATS = frozenset({"JPEG", "WEBP"})
LOSSY_CHANNEL_TOLERANCE = 16


def pixel_hash(arr: np.ndarray) -> str:
    return hashlib.sha256(NORMALISER + f"{arr.shape}\n".encode() + arr.tobytes()).hexdigest()


def compare(res: DocResult, base: pathlib.Path, head: pathlib.Path) -> None:
    loaded = {}
    for label, path in (("base", base), ("head", head)):
        try:
            loaded[label] = pixels.load(path)
        except (UnidentifiedImageError, OSError) as e:
            res.add("error", f"the {label} output is not a readable image: {e}")
    if "head" not in loaded:
        res.head_hash = "error:unreadable"
        return
    harr, hfmt = loaded["head"]
    if "base" not in loaded:
        res.head_hash = "error:base-unreadable"
        return
    res.head_hash = pixel_hash(harr)
    if base.read_bytes() == head.read_bytes():
        return
    barr, bfmt = loaded["base"]
    if bfmt != hfmt:
        res.add("structure", f"image format {bfmt} -> {hfmt}")
    if barr.shape != harr.shape:
        res.add(
            "layout",
            f"image size {barr.shape[1]}x{barr.shape[0]} -> {harr.shape[1]}x{harr.shape[0]}",
        )
        res.visuals.append(Visual("screenshot", pixels.png_bytes(barr), pixels.png_bytes(harr)))
        return
    lossy = bfmt in LOSSY_FORMATS or hfmt in LOSSY_FORMATS
    diff = pixels.compare_arrays(barr, harr, LOSSY_CHANNEL_TOLERANCE if lossy else 0)
    if diff.identical:
        if not res.findings:
            res.add("unexplained", f"the bytes differ, decoded {diff.summary}")
        return
    res.add("raster", diff.summary)
    res.visuals.append(
        Visual("screenshot", pixels.png_bytes(barr), pixels.png_bytes(harr), diff.overlay_png)
    )
