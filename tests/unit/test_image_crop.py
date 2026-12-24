"""A close-up is cut from the original pixels, upright, and is never the whole frame."""

from __future__ import annotations

import io

import pytest

from dendro_inspector.nodes.evidence_probe import FOCUS_MIN_SIDE, close_up_box
from dendro_inspector.providers.base import ImageInput, InvalidImageError
from dendro_inspector.schemas.investigation import FocusBox

Image = pytest.importorskip("PIL.Image", reason="the 'images' extra is not installed")


def _photo(path, size=(4000, 2000), *, orientation=None):
    """Red everywhere except one blue quarter: upper right, as stored."""
    image = Image.new("RGB", size, (200, 0, 0))
    image.paste((0, 0, 200), (size[0] // 2, 0, size[0], size[1] // 2))
    exif = Image.Exif()
    if orientation is not None:
        exif[0x0112] = orientation
    image.save(path, quality=95, exif=exif)
    return path


def _open(data):
    image = Image.open(io.BytesIO(data))
    image.load()
    return image


def _is_blue(image):
    red, _, blue = image.convert("RGB").getpixel((image.width // 2, image.height // 2))
    return blue > 150 and red < 50


def test_the_region_keeps_the_pixels_the_whole_photograph_loses(tmp_path):
    path = _photo(tmp_path / "p.jpg")
    whole = _open(ImageInput("a", path, max_edge_px=1000).read_bytes())
    region = _open(ImageInput("a", path, max_edge_px=1000, crop=(500, 0, 700, 400)).read_bytes())
    assert whole.size == (1000, 500)
    # A fifth of the width: 200 pixels of the reduced photograph, 800 of the original.
    assert region.size == (800, 800)
    assert _is_blue(region)


def test_the_size_bound_still_holds(tmp_path):
    path = _photo(tmp_path / "p.jpg")
    region = _open(ImageInput("a", path, max_edge_px=300, crop=(0, 0, 1000, 500)).read_bytes())
    assert max(region.size) == 300
    unbounded = _open(ImageInput("a", path, crop=(0, 0, 1000, 500)).read_bytes())
    assert unbounded.size == (4000, 1000)


def test_the_box_refers_to_the_photograph_as_it_is_seen(tmp_path):
    # Stored lying down, shown turned a quarter clockwise: upper right becomes lower right.
    path = _photo(tmp_path / "p.jpg", orientation=6)
    seen = {
        name: _is_blue(_open(ImageInput("a", path, crop=box).read_bytes()))
        for name, box in {
            "upper_right": (550, 50, 950, 450),
            "lower_right": (550, 550, 950, 950),
            "lower_left": (50, 550, 450, 950),
        }.items()
    }
    assert seen == {"upper_right": False, "lower_right": True, "lower_left": False}


def test_metadata_does_not_travel_with_it(tmp_path):
    path = _photo(tmp_path / "p.jpg", orientation=1)
    region = _open(ImageInput("a", path, max_edge_px=1000, crop=(0, 0, 500, 500)).read_bytes())
    assert not region.getexif()


def test_payload_and_bytes_agree_whatever_the_name_says(tmp_path):
    path = tmp_path / "p.jpg"
    Image.new("RGB", (100, 100), (0, 0, 200)).save(path, format="PNG")
    data, media_type = ImageInput("a", path, crop=(0, 0, 500, 500)).read_payload()
    assert media_type == "image/png"
    assert _open(data).size == (50, 50)


def test_a_file_that_cannot_be_cut_is_never_sent_as_a_close_up(tmp_path):
    path = tmp_path / "p.gif"
    Image.new("RGB", (100, 100)).save(path)
    image = ImageInput("a", path, media_type="image/gif", crop=(0, 0, 500, 500))
    assert not image.can_be_cropped
    with pytest.raises(InvalidImageError):
        image.read_bytes()
    assert not ImageInput("a", tmp_path / "missing.jpg").can_be_cropped
    assert ImageInput("a", _photo(tmp_path / "p.jpg")).can_be_cropped


@pytest.mark.parametrize(
    ("focus", "expected"),
    [
        ((400, 400, 600, 600), (350, 350, 650, 650)),
        ((0, 0, 200, 1000), (0, 0, 300, 1000)),
        ((990, 990, 1000, 1000), (850, 850, 1000, 1000)),
        ((0, 0, 1, 1), (0, 0, 150, 150)),
        ((0, 0, 1000, 1000), (0, 0, 1000, 1000)),
    ],
)
def test_a_box_gets_a_margin_and_never_becomes_a_sliver(focus, expected):
    box = close_up_box(
        FocusBox(**dict(zip(("left", "top", "right", "bottom"), focus, strict=True)))
    )
    assert box == expected
    assert min(box[2] - box[0], box[3] - box[1]) >= FOCUS_MIN_SIDE


def test_an_empty_box_is_refused():
    with pytest.raises(ValueError, match="left < right"):
        FocusBox(left=500, top=0, right=500, bottom=10)
