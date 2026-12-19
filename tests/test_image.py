import re

import numpy as np
import pytest
from helpers import FIXTURES, compare, messages
from PIL import Image

from renderdiff import image, output


def save(tmp_path, name, arr, **kw):
    out = tmp_path / name
    Image.fromarray(arr).save(out, **kw)
    return out


def pixels(name, mode="RGBA"):
    with Image.open(FIXTURES / name) as img:
        return np.array(img.convert(mode))


def test_the_same_file_is_identical():
    res = compare(FIXTURES / "card.png", FIXTURES / "card.png")
    assert res.classes == ["identical"]
    assert re.fullmatch(r"image-1:sha256:[0-9a-f]{64}", res.output or "")


def test_a_png_reencode_is_unexplained(tmp_path):
    head = save(tmp_path, "card.png", pixels("card.png"), compress_level=1)
    assert head.read_bytes() != (FIXTURES / "card.png").read_bytes()
    res = compare(FIXTURES / "card.png", head)
    assert res.classes == ["unexplained"]
    assert res.output == compare(FIXTURES / "card.png", FIXTURES / "card.png").output


def test_one_changed_png_pixel_is_raster(tmp_path):
    arr = pixels("card.png")
    arr[10, 10] = [0, 0, 0, 255] if arr[10, 10, 0] > 128 else [255, 255, 255, 255]
    res = compare(FIXTURES / "card.png", save(tmp_path, "card.png", arr))
    assert res.classes == ["raster"]
    assert messages(res, "raster").startswith("1 px differ")
    assert (res.visuals[0].overlay_png or b"").startswith(b"\x89PNG")


def test_changed_dimensions_are_layout():
    res = compare(FIXTURES / "card.png", FIXTURES / "card-tall.png")
    assert res.classes == ["layout"]
    assert "image size 400x200 -> 400x220" in messages(res, "layout")


def test_another_jpeg_encoding_of_the_same_picture_is_unexplained(tmp_path):
    # Stands in for a renderer with a changed JPEG encoder: card.png is the same page as
    # card.jpg, rendered losslessly, and Pillow encodes it at Chrome's quality and 4:2:0
    # subsampling. optimize changes only the entropy coding, so the bytes differ even where
    # the two encoders agree on every pixel.
    head = save(
        tmp_path, "card.jpg", pixels("card.png", "RGB"), quality=80, subsampling=2, optimize=True
    )
    assert head.read_bytes() != (FIXTURES / "card.jpg").read_bytes()
    assert compare(FIXTURES / "card.jpg", head).classes == ["unexplained"]


def test_changed_text_in_a_jpeg_is_raster():
    res = compare(FIXTURES / "card.jpg", FIXTURES / "card-text.jpg")
    assert res.classes == ["raster"]


@pytest.mark.parametrize(
    "fmt, kw, expected",
    [
        ("png", {}, "raster"),
        ("webp", {"lossless": True}, "unexplained"),
    ],
)
def test_the_lossy_tolerance_applies_to_lossy_formats_only(tmp_path, fmt, kw, expected):
    arr = pixels("card.png")
    nudged = arr.copy()
    nudged[..., :3] = np.clip(
        nudged[..., :3].astype(np.int16) + image.LOSSY_CHANNEL_TOLERANCE // 2, 0, 255
    )
    base = save(tmp_path, f"base.{fmt}", arr, **kw)
    head = save(tmp_path, f"head.{fmt}", nudged, **kw)
    assert compare(base, head).classes == [expected]


def test_a_changed_format_is_structure(tmp_path):
    head = save(tmp_path, "card.webp", pixels("card.png"), lossless=True)
    res = compare(FIXTURES / "card.png", head)
    assert res.classes == ["structure"]
    assert "image format PNG -> WEBP" in messages(res, "structure")


def test_unreadable_images_are_errors(tmp_path):
    broken = tmp_path / "broken.png"
    broken.write_bytes(b"not an image")
    head_broken = compare(FIXTURES / "card.png", broken)
    assert head_broken.cls == "error" and head_broken.output == output.raw(b"not an image")
    # An unreadable base: the key is the head's own output, so the entry accepts that output.
    base_broken = compare(broken, FIXTURES / "card.png")
    assert base_broken.classes == ["error"]
    assert base_broken.output == compare(FIXTURES / "card.png", FIXTURES / "card.png").output


@pytest.mark.parametrize("step, expected", [(0, "unexplained"), (1, "raster")])
def test_the_lossy_tolerance_edge(tmp_path, step, expected):
    # Lossless WebP keeps every value exactly, and WebP counts as lossy, so its tolerance
    # applies. One channel of one pixel moves by the tolerance, or by one more.
    arr = pixels("card.png")
    moved = arr.copy()
    value = int(moved[5, 5, 0])
    delta = image.LOSSY_CHANNEL_TOLERANCE + step
    moved[5, 5, 0] = value - delta if value >= delta else value + delta
    base = save(tmp_path, "base.webp", arr, lossless=True)
    head = save(tmp_path, "head.webp", moved, lossless=True)
    res = compare(base, head)
    assert res.classes == [expected]
    assert res.findings[0].data["max_delta"] == delta


@pytest.mark.parametrize("fmt, kw", [("PNG", {}), ("WEBP", {"lossless": True})])
def test_an_animated_image_compares_by_its_bytes_so_a_later_frame_counts(tmp_path, fmt, kw):
    first = pixels("card.png")
    second = 255 - first
    second[..., 3] = 255
    changed = second.copy()
    changed[10, 10] = [0, 0, 0, 255] if changed[10, 10, 0] > 128 else [255, 255, 255, 255]

    def animation(name, frames):
        out = tmp_path / name
        imgs = [Image.fromarray(f) for f in frames]
        imgs[0].save(out, format=fmt, save_all=True, append_images=imgs[1:], **kw)
        return out

    base = animation(f"base.{fmt.lower()}", [first, second])
    head = animation(f"head.{fmt.lower()}", [first, changed])
    res = compare(base, head)
    assert res.classes == ["content"] and "the head output is animated" in messages(res, "content")
    assert res.output == output.raw(head.read_bytes())
    same = compare(base, base)
    assert same.classes == ["identical"] and same.output == output.raw(base.read_bytes())
    assert image.output_of(head, 10**8) == res.output
