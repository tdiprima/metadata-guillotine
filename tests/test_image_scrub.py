"""Image scrubbing: tags die, LSB payloads die, odd inputs fail loudly."""

import struct
import zlib

import pytest
from PIL import Image, ImageOps

from guillotine.errors import ScrubError
from guillotine.scrubbers.image import scrub_image
from guillotine.tools import EXIFTOOL, MAT2, find_tool, strip_with_exiftool

pytestmark = pytest.mark.skipif(
    find_tool(EXIFTOOL) is None and find_tool(MAT2) is None,
    reason="needs exiftool or mat2 installed",
)

GPS_IFD_TAG = 0x8825
MAKE_TAG = 0x010F
ORIENTATION_TAG = 0x0112
DESCRIPTION_TAG = 0x010E


def _write_jpeg_with_gps(path, size=(64, 48)):
    """Writes a JPEG carrying a Make tag and GPS coordinates."""
    image = Image.new("RGB", size, color=(120, 45, 200))
    exif = Image.Exif()
    exif[MAKE_TAG] = "SuperPhone 12"
    exif[DESCRIPTION_TAG] = "shot at home"
    exif[GPS_IFD_TAG] = {1: "N", 2: (40.0, 42.0, 46.0)}
    image.save(path, format="JPEG", exif=exif)
    return path


def _read_exif(path):
    with Image.open(path) as image:
        return dict(image.getexif())


def test_exif_is_gone_after_scrub(tmp_path):
    target = _write_jpeg_with_gps(tmp_path / "IMG_4929.jpg")
    assert _read_exif(target), "fixture should start with EXIF"

    steps = scrub_image(target, reencode=True, jpeg_quality=92)

    assert _read_exif(target) == {}
    assert "reencode" in steps


def test_scrub_without_reencode_still_removes_exif(tmp_path):
    target = _write_jpeg_with_gps(tmp_path / "IMG_4930.jpg")

    steps = scrub_image(target, reencode=False, jpeg_quality=92)

    assert _read_exif(target) == {}
    assert "reencode" not in steps


def test_image_stays_viewable_and_keeps_its_size(tmp_path):
    target = _write_jpeg_with_gps(tmp_path / "photo.jpg", size=(80, 60))

    scrub_image(target, reencode=True, jpeg_quality=92)

    with Image.open(target) as image:
        assert image.size == (80, 60)
        image.verify()


def test_png_text_chunks_are_removed(tmp_path):
    from PIL import PngImagePlugin

    target = tmp_path / "diagram.png"
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text("Author", "Tammy DiPrima")
    metadata.add_text("Comment", "drawn at 41.8781,-87.6298")
    Image.new("RGB", (32, 32), (10, 20, 30)).save(target, pnginfo=metadata)

    scrub_image(target, reencode=True, jpeg_quality=92)

    with Image.open(target) as image:
        assert "Author" not in image.info
        assert "Comment" not in image.info


def test_lsb_payload_is_destroyed_in_a_lossless_image(tmp_path):
    """A PNG survives re-encoding byte for byte, so low bits must be flattened."""
    target = tmp_path / "stego.png"
    image = Image.new("RGB", (16, 16))
    # Every channel byte odd: a maximal LSB payload.
    image.putdata([(101, 203, 55)] * (16 * 16))
    image.save(target)

    scrub_image(target, reencode=True, jpeg_quality=92)

    with Image.open(target) as scrubbed:
        channel_bytes = scrubbed.convert("RGB").tobytes()
    assert all(value % 2 == 0 for value in channel_bytes)


def test_indexed_png_keeps_its_visible_colours(tmp_path):
    target = tmp_path / "indexed.png"
    image = Image.new("P", (2, 2))
    image.putpalette([200, 40, 80] + [0, 0, 0] * 255)
    image.putdata([0, 0, 0, 0])
    image.save(target)

    scrub_image(target, reencode=True, jpeg_quality=92)

    with Image.open(target) as scrubbed:
        assert scrubbed.convert("RGB").getpixel((0, 0)) == (200, 40, 80)


def test_animated_gif_keeps_its_frames(tmp_path):
    target = tmp_path / "loop.gif"
    frames = [
        Image.new("RGB", (8, 8), colour).convert("P")
        for colour in ((255, 0, 0), (0, 255, 0), (0, 0, 255))
    ]
    frames[0].save(target, save_all=True, append_images=frames[1:], duration=100)

    steps = scrub_image(target, reencode=True, jpeg_quality=92)

    with Image.open(target) as image:
        assert getattr(image, "n_frames", 1) == 3
    assert "reencode" not in steps


def test_a_file_that_is_not_an_image_is_rejected(tmp_path):
    target = tmp_path / "not-really.jpg"
    target.write_bytes(b"GPS: 40.7128,-74.0060 -- plain text pretending to be a JPEG")

    with pytest.raises(ScrubError):
        scrub_image(target, reencode=True, jpeg_quality=92)


def test_truncated_image_is_rejected(tmp_path):
    source = _write_jpeg_with_gps(tmp_path / "whole.jpg")
    truncated = tmp_path / "half.jpg"
    truncated.write_bytes(source.read_bytes()[:40])

    with pytest.raises(ScrubError):
        scrub_image(truncated, reencode=True, jpeg_quality=92)


@pytest.mark.parametrize(
    ("extension", "mode"), [("png", "I;16"), ("tif", "I;16"), ("tif", "I;16B")]
)
def test_sixteen_bit_grayscale_keeps_its_values(tmp_path, extension, mode):
    target = tmp_path / f"scan.{extension}"
    byte_order = "big" if mode == "I;16B" else "little"
    samples = b"".join(value.to_bytes(2, byte_order) for value in (1000, 50001))
    Image.frombytes(mode, (2, 1), samples).save(target)

    scrub_image(target, reencode=True, jpeg_quality=92)

    with Image.open(target) as image:
        assert image.mode.startswith("I;16")
        # 50001 loses only its low bit.
        assert [image.getpixel((x, 0)) for x in (0, 1)] == [1000, 50000]


def _write_sixteen_bit_rgb_png(path):
    """Pillow cannot write one, so the chunks are assembled by hand."""

    def chunk(kind, data):
        checksum = zlib.crc32(kind + data)
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", checksum)

    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 16, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(b"\x00" + struct.pack(">HHH", 1000, 30000, 50000)))
        + chunk(b"IEND", b"")
    )


def _write_white_is_zero_tiff(path):
    Image.new("I;16", (1, 1), 1000).save(path, tiffinfo={262: 0})
    with Image.open(path) as image:
        assert image.tag_v2[262] == 0, "fixture should be white-is-zero"


@pytest.mark.parametrize(
    ("name", "write"),
    [
        ("rgb16.png", _write_sixteen_bit_rgb_png),
        ("inverted.tif", _write_white_is_zero_tiff),
        ("int32.tif", lambda path: Image.new("I", (1, 1), 70000).save(path)),
        ("float.tif", lambda path: Image.new("F", (1, 1), 0.5).save(path)),
    ],
)
def test_unsupported_depth_is_rejected_untouched(tmp_path, name, write):
    target = tmp_path / name
    write(target)
    before = target.read_bytes()

    with pytest.raises(ScrubError, match="high-bit-depth"):
        scrub_image(target, reencode=True, jpeg_quality=92)

    assert target.read_bytes() == before


def test_sixteen_bit_colour_keeps_its_depth_without_reencode(tmp_path):
    target = tmp_path / "rgb16.png"
    _write_sixteen_bit_rgb_png(target)

    scrub_image(target, reencode=False, jpeg_quality=92)

    bit_depth = target.read_bytes()[24]
    assert bit_depth == 16


def _write_rotated(path):
    """Left half red, tagged so that a viewer turns it: red ends up on top."""
    image = Image.new("RGB", (40, 20), (0, 0, 254))
    image.paste((254, 0, 0), (0, 0, 20, 20))
    exif = Image.Exif()
    exif[ORIENTATION_TAG] = 6  # rotate 90 clockwise to display
    exif[MAKE_TAG] = "SuperPhone 12"
    image.save(path, exif=exif)


@pytest.mark.parametrize("name", ["portrait.jpg", "portrait.png", "portrait.tif"])
def test_orientation_is_applied_to_the_pixels(tmp_path, name):
    target = tmp_path / name
    _write_rotated(target)

    scrub_image(target, reencode=True, jpeg_quality=92)

    with Image.open(target) as image:
        assert image.size == (20, 40)
        red, _, blue = image.convert("RGB").getpixel((10, 5))
        assert red > 200 and blue < 60


@pytest.mark.skipif(find_tool(EXIFTOOL) is None, reason="needs exiftool installed")
@pytest.mark.parametrize("name", ["portrait.jpg", "portrait.tif"])
def test_exiftool_keeps_only_the_orientation(tmp_path, name):
    target = tmp_path / name
    _write_rotated(target)

    strip_with_exiftool(target)

    with Image.open(target) as image:
        tags = image.getexif()
        assert tags.get(MAKE_TAG) is None
        assert ImageOps.exif_transpose(image).size == (20, 40)
