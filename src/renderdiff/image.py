"""Compare two screenshots: size, then decoded pixels."""

import hashlib
import pathlib

import numpy as np
from PIL import UnidentifiedImageError

from . import output, pixels
from .model import DocResult, LimitExceeded, Visual

# A renderer's JPEG and WebP encoders change between versions (Chrome's do), so their noise
# is not a change. A channel difference at or below this counts as noise. Provisional: set
# from Chrome-to-Chrome comparisons only. WebP counts as lossy whatever its mode, because the
# file does not say reliably.
LOSSY_FORMATS = frozenset({"JPEG", "WEBP"})
LOSSY_CHANNEL_TOLERANCE = 16


def pixel_hash(arr: np.ndarray) -> str:
    prefix = f"renderdiff-{output.IMAGE}\n{arr.shape}\n".encode()
    return hashlib.sha256(prefix + arr.tobytes()).hexdigest()


def output_of(path: pathlib.Path, max_pixels: int) -> str:
    """The output key of one screenshot: its pixels, or its raw bytes when it cannot be read
    within the pixel cap."""
    try:
        arr, _ = pixels.load(path, max_pixels)
    except (UnidentifiedImageError, OSError, LimitExceeded, pixels.Animated):
        return output.raw(path.read_bytes())
    return output.digest(output.IMAGE, pixel_hash(arr))


def compare(res: DocResult, base: pathlib.Path, head: pathlib.Path, max_pixels: int) -> None:
    """An animated image on either side compares by its bytes: its output key then covers every
    frame, not only the first one that load decodes."""
    loaded = {}
    animated = []
    # Findings already made come from results.json, not from the files.
    own = len(res.findings)
    for side, path in (("base", base), ("head", head)):
        try:
            loaded[side] = pixels.load(path, max_pixels)
        except pixels.Animated as e:
            animated.append(f"the {side} output is animated ({e})")
        except (UnidentifiedImageError, OSError) as e:
            res.add(
                "error",
                "read",
                f"the {side} output is not a readable image: {e}",
                data={"side": side},
            )
        except LimitExceeded as e:
            res.add("error", "limits", f"the {side} output: {e}", data={"side": side, **e.data})
    if animated:
        body = head.read_bytes()
        res.output = output.raw(body)
        if base.read_bytes() != body:
            res.add("content", "bytes", f"the bytes differ; {'; '.join(animated)}")
        return
    if "head" not in loaded:
        res.output = output.raw(head.read_bytes())
        return
    harr, hfmt = loaded["head"]
    res.output = output.digest(output.IMAGE, pixel_hash(harr))
    if "base" not in loaded or base.read_bytes() == head.read_bytes():
        return
    barr, bfmt = loaded["base"]
    if bfmt != hfmt:
        res.add(
            "structure",
            "format",
            f"image format {bfmt} -> {hfmt}",
            data={"base": bfmt, "head": hfmt},
        )
    if barr.shape != harr.shape:
        res.add(
            "layout",
            "dimensions",
            f"image size {barr.shape[1]}x{barr.shape[0]} -> {harr.shape[1]}x{harr.shape[0]}",
            data={"base": [barr.shape[1], barr.shape[0]], "head": [harr.shape[1], harr.shape[0]]},
        )
        res.visuals.append(Visual("screenshot", pixels.preview(barr), pixels.preview(harr)))
        return
    lossy = bfmt in LOSSY_FORMATS or hfmt in LOSSY_FORMATS
    tolerance = LOSSY_CHANNEL_TOLERANCE if lossy else 0
    diff = pixels.compare_arrays(barr, harr, tolerance)
    data = {"changed_px": diff.changed, "max_delta": diff.max_delta, "tolerance": tolerance}
    if diff.identical:
        if len(res.findings) == own:
            res.add("unexplained", "hash", f"the bytes differ, decoded {diff.summary}", data=data)
        return
    res.add("raster", "pixels", diff.summary, data=data)
    res.visuals.append(
        Visual("screenshot", pixels.preview(barr), pixels.preview(harr), diff.overlay_png)
    )
