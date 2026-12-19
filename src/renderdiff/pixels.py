"""Pixel comparison shared by PDF pages and screenshots."""

import io
import pathlib
from dataclasses import dataclass

import numpy as np
from PIL import Image

# Changed pixels are painted this colour over a faded copy of the head image.
OVERLAY_RGBA = (220, 30, 30, 255)
FADE = 0.35


@dataclass
class PixelDiff:
    identical: bool
    changed: int
    max_delta: int
    summary: str
    overlay_png: bytes | None


def load(path: pathlib.Path) -> tuple[np.ndarray, str]:
    with Image.open(path) as img:
        return np.asarray(img.convert("RGBA")), img.format or "unknown"


def png_bytes(arr: np.ndarray) -> bytes:
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, format="PNG")
    return buf.getvalue()


def compare_arrays(a: np.ndarray, b: np.ndarray, tolerance: int) -> PixelDiff:
    """A pixel counts as changed when any channel differs by more than tolerance."""
    if a.shape != b.shape:
        raise ValueError(f"shapes differ: {a.shape} and {b.shape}")
    delta = np.abs(a.astype(np.int16) - b.astype(np.int16)).max(axis=2)
    mask = delta > tolerance
    changed, max_delta = int(mask.sum()), int(delta.max())
    if not changed:
        summary = (
            "pixels equal"
            if not max_delta
            else f"within tolerance {tolerance}, max channel diff {max_delta}"
        )
        return PixelDiff(True, 0, max_delta, summary, None)
    faded = (b.astype(np.float32) * FADE + 255 * (1 - FADE)).astype(np.uint8)
    faded[..., 3] = 255
    faded[mask] = OVERLAY_RGBA
    summary = (
        f"{changed} px differ ({100 * changed / mask.size:.3f}%), max channel diff {max_delta}"
    )
    return PixelDiff(False, changed, max_delta, summary, png_bytes(faded))


def compare_files(a: pathlib.Path, b: pathlib.Path, tolerance: int) -> PixelDiff:
    (aa, _), (bb, _) = load(a), load(b)
    if aa.shape != bb.shape:
        return PixelDiff(
            False, 0, 0, f"size {aa.shape[1]}x{aa.shape[0]} -> {bb.shape[1]}x{bb.shape[0]}", None
        )
    return compare_arrays(aa, bb, tolerance)
