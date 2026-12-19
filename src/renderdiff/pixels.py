"""Pixel comparison shared by PDF pages and screenshots."""

import io
import math
import pathlib
import warnings
from dataclasses import dataclass

import numpy as np
from PIL import Image

from .model import LimitExceeded

# Pillow picks the decoder from the bytes, not the file name. Without this list an EPS file
# named shot.png would run Ghostscript.
FORMATS = ("PNG", "JPEG", "WEBP")
# Changed pixels are painted this colour over a faded copy of the head image.
OVERLAY_RGBA = (220, 30, 30, 255)
FADE = 0.35
# The images kept for report.html are scaled down to at most this many pixels, so that a page
# at the pixel cap does not put hundreds of megabytes into the report. An A4 page at 100 dpi has
# about 1 million.
PREVIEW_PIXELS = 4_000_000


class Animated(Exception):
    """An image with more than one frame. Its pixels are not one picture, so it compares by
    its bytes."""


@dataclass
class PixelDiff:
    identical: bool
    changed: int
    max_delta: int
    summary: str
    overlay_png: bytes | None


def load(path: pathlib.Path, max_pixels: int) -> tuple[np.ndarray, str]:
    """The decoded RGBA pixels and the format. Raises LimitExceeded before decoding an image
    of more than max_pixels."""
    with warnings.catch_warnings():
        # Pillow only warns above its own limit, and raises at twice that.
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        try:
            img = Image.open(path, formats=FORMATS)
        except (Image.DecompressionBombWarning, Image.DecompressionBombError) as e:
            raise LimitExceeded("pixels", max_pixels, f"over the pixel cap: {e}") from e
    with img:
        if getattr(img, "n_frames", 1) > 1:
            raise Animated(f"{img.format} with {getattr(img, 'n_frames', 1)} frames")
        size = img.width * img.height
        if size > max_pixels:
            raise LimitExceeded(
                "pixels",
                max_pixels,
                f"{img.width}x{img.height} is {size} pixels, over the pixel cap of {max_pixels}",
                size,
            )
        return np.asarray(img.convert("RGBA")), img.format or "unknown"


def png_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def shrink_factor(width: int, height: int) -> int:
    """The whole number to divide both sides by so that at most PREVIEW_PIXELS remain."""
    return max(1, math.ceil(math.sqrt(width * height / PREVIEW_PIXELS)))


def scaled(img: Image.Image) -> Image.Image:
    """img with each square of shrink_factor pixels averaged into one."""
    factor = shrink_factor(img.width, img.height)
    return img.reduce(factor) if factor > 1 else img


def preview(arr: np.ndarray) -> bytes:
    """A PNG of arr for the report, scaled down to at most PREVIEW_PIXELS."""
    return png_bytes(scaled(Image.fromarray(arr)))


def preview_file(path: pathlib.Path, max_pixels: int) -> bytes:
    """preview of a PNG file; one small enough already is kept as it is."""
    with Image.open(path, formats=["PNG"]) as img:
        if shrink_factor(img.width, img.height) == 1:
            return path.read_bytes()
    return preview(load(path, max_pixels)[0])


def compare_arrays(a: np.ndarray, b: np.ndarray, tolerance: int) -> PixelDiff:
    """A pixel counts as changed when any channel differs by more than tolerance."""
    if a.shape != b.shape:
        raise ValueError(f"shapes differ: {a.shape} and {b.shape}")
    # In uint8, which needs a quarter of the memory of a signed difference.
    delta = (np.maximum(a, b) - np.minimum(a, b)).max(axis=2)
    mask = delta > tolerance
    changed, max_delta = int(mask.sum()), int(delta.max())
    if not changed:
        summary = (
            "pixels equal"
            if not max_delta
            else f"within tolerance {tolerance}, max channel diff {max_delta}"
        )
        return PixelDiff(True, 0, max_delta, summary, None)
    summary = (
        f"{changed} px differ ({100 * changed / mask.size:.3f}%), max channel diff {max_delta}"
    )
    return PixelDiff(False, changed, max_delta, summary, overlay(b, mask))


def overlay(head: np.ndarray, mask: np.ndarray) -> bytes:
    """A preview of head, faded, with the pixels in mask painted. Scaled down, a square
    holding any changed pixel is painted, so a single changed pixel still shows."""
    faded = np.asarray(scaled(Image.fromarray(head))).astype(np.float32)
    faded *= FADE
    faded += 255 * (1 - FADE)
    out = faded.astype(np.uint8)
    out[..., 3] = 255
    marks = np.asarray(scaled(Image.fromarray(mask.astype(np.uint8) * 255))) > 0
    out[marks] = OVERLAY_RGBA
    return png_bytes(Image.fromarray(out))


def compare_files(a: pathlib.Path, b: pathlib.Path, tolerance: int, max_pixels: int) -> PixelDiff:
    (aa, _), (bb, _) = load(a, max_pixels), load(b, max_pixels)
    if aa.shape != bb.shape:
        return PixelDiff(
            False, 0, 0, f"size {aa.shape[1]}x{aa.shape[0]} -> {bb.shape[1]}x{bb.shape[0]}", None
        )
    return compare_arrays(aa, bb, tolerance)
