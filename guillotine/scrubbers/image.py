"""Image scrubbing: tag removal, re-encoding, and LSB steganography flattening."""

import logging
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

from ..errors import ScrubError, ToolError
from ..tools import MAT2, find_tool, strip_with_exiftool, strip_with_mat2

logger = logging.getLogger(__name__)

# Formats whose pixels survive a re-encode byte for byte. LSB payloads survive
# with them, so those images get their low bits flattened as well.
LOSSLESS_FORMATS = frozenset({"PNG", "BMP", "TIFF", "GIF", "WEBP"})

# Modes whose channel bytes we may safely rewrite. Palette and 1-bit images are
# converted first, since touching a palette index changes the visible colour.
DIRECT_LSB_MODES = frozenset({"L", "LA", "RGB", "RGBA"})

# 16-bit grayscale, mapped to the offset of the low byte in each sample.
# Converting these to RGB clips every value above 255.
SIXTEEN_BIT_LOW_BYTE = {"I;16": 0, "I;16L": 0, "I;16B": 1}

LSB_CLEAR_MASK = 0xFE
LSB_CLEAR_TABLE = bytes(value & LSB_CLEAR_MASK for value in range(256))

TIFF_BITS_PER_SAMPLE = 258
TIFF_PHOTOMETRIC = 262
TIFF_BLACK_IS_ZERO = 1


def _reject_unsupported_depth(image: Image.Image) -> None:
    """Refuses images whose samples Pillow cannot carry through a re-encode.

    Must run before load(), which discards the tile descriptors. Pillow opens
    16-bit colour as an 8-bit mode, so the mode alone does not reveal the loss.
    """
    supported = image.mode not in ("I", "F")

    tags = getattr(image, "tag_v2", None)
    if tags is not None:
        bits = tags.get(TIFF_BITS_PER_SAMPLE, (1,))
        if max(bits) > 8:
            # Pillow saves 16-bit gray as black-is-zero without inverting it.
            supported = (
                image.mode in SIXTEEN_BIT_LOW_BYTE
                and bits == (16,)
                and tags.get(TIFF_PHOTOMETRIC) == TIFF_BLACK_IS_ZERO
            )
    elif image.format == "PNG" and image.mode not in SIXTEEN_BIT_LOW_BYTE:
        supported = supported and not any(
            str(tile[3]).endswith(";16B") for tile in image.tile
        )

    if not supported:
        raise ScrubError(
            f"unsupported high-bit-depth image (mode {image.mode}); "
            "re-encoding would lose pixel data"
        )


def _needs_lossless_strip(path: Path) -> bool:
    """True if mat2 would lose pixel data: it redraws every image at 8 bits."""
    try:
        with Image.open(path) as image:
            if image.mode in ("I", "F") or image.mode in SIXTEEN_BIT_LOW_BYTE:
                return True
            tags = getattr(image, "tag_v2", None)
            if tags is not None:
                return max(tags.get(TIFF_BITS_PER_SAMPLE, (1,))) > 8
            return image.format == "PNG" and any(
                str(tile[3]).endswith(";16B") for tile in image.tile
            )
    except Image.DecompressionBombError:
        return True  # depth unknown, so take the path that keeps pixels
    except OSError:
        return False  # not readable by Pillow (HEIC): leave it to the stripper


def _flatten_least_significant_bits(image: Image.Image) -> Image.Image:
    """Zeroes the low bit of every channel sample.

    LSB steganography hides a payload in exactly those bits. Clearing them
    destroys the payload and shifts each channel by at most 1/255, which no eye
    resolves. A lossy re-encode does this for free; a lossless one does not.
    """
    if image.mode in SIXTEEN_BIT_LOW_BYTE:
        samples = bytearray(image.tobytes())
        low_bytes = slice(SIXTEEN_BIT_LOW_BYTE[image.mode], None, 2)
        samples[low_bytes] = samples[low_bytes].translate(LSB_CLEAR_TABLE)
        return Image.frombytes(image.mode, image.size, bytes(samples))

    if image.mode not in DIRECT_LSB_MODES:
        image = image.convert("RGBA" if "A" in image.getbands() else "RGB")

    return Image.merge(
        image.mode,
        [band.point(lambda value: value & LSB_CLEAR_MASK) for band in image.split()],
    )


def _render_visible_pixels(image: Image.Image) -> Image.Image:
    """Converts encoded colour models into direct visible pixels."""
    if image.mode == "1":
        return image.convert("RGB")
    if image.mode == "P":
        return image.convert("RGBA" if "transparency" in image.info else "RGB")
    return image


def _apply_orientation(image: Image.Image) -> Image.Image:
    """Bakes the EXIF orientation into the pixels, since the tag gets dropped."""
    try:
        return ImageOps.exif_transpose(image)
    except Exception as exc:  # noqa: BLE001 - damaged EXIF raises many types
        raise ScrubError(f"cannot apply the EXIF orientation: {exc}") from exc


def _rebuild_without_metadata(image: Image.Image) -> Image.Image:
    """Returns a fresh image holding only pixels.

    Rebuilding from raw bytes leaves every `info` entry behind: EXIF blocks, ICC
    profiles, PNG text chunks, XMP packets. Nothing carries over except colour.
    """
    rendered = _render_visible_pixels(image)
    return Image.frombytes(rendered.mode, rendered.size, rendered.tobytes())


def _reencode(path: Path, jpeg_quality: int) -> bool:
    """Rewrites the image from its pixels alone. Raises ScrubError on failure."""
    try:
        with Image.open(path) as opened:
            image_format = opened.format
            frame_count = getattr(opened, "n_frames", 1)

            if frame_count > 1:
                # Re-encoding would flatten an animation to a single frame, which
                # is data loss the user did not ask for. Tag stripping still ran.
                logger.info(
                    "animated image left encoded as-is",
                    extra={
                        "event": "reencode_skip",
                        "reason": "animated",
                        "path": str(path),
                    },
                )
                return False

            _reject_unsupported_depth(opened)
            opened.load()
            clean = _rebuild_without_metadata(_apply_orientation(opened))

        if image_format in LOSSLESS_FORMATS:
            clean = _flatten_least_significant_bits(clean)

        save_options: dict[str, object] = {}
        if image_format == "JPEG":
            save_options["quality"] = jpeg_quality
            if clean.mode not in ("RGB", "L"):
                clean = clean.convert("RGB")

        clean.save(path, format=image_format, **save_options)
        return True
    except (UnidentifiedImageError, Image.DecompressionBombError) as exc:
        raise ScrubError(f"refusing to re-encode {path.name}: {exc}") from exc
    except (OSError, ValueError) as exc:
        raise ScrubError(f"re-encode failed for {path.name}: {exc}") from exc


def scrub_image(path: Path, reencode: bool, jpeg_quality: int) -> list[str]:
    """Cleans an image in place. Returns the list of steps that actually ran.

    Order matters: re-encode first so the pixel rewrite cannot reintroduce tags,
    then strip whatever tags the encoder wrote on its way out.
    """
    steps: list[str] = []

    if reencode:
        if _reencode(path, jpeg_quality):
            steps.append("reencode")

    use_mat2 = find_tool(MAT2) and not _needs_lossless_strip(path)
    stripper = strip_with_mat2 if use_mat2 else strip_with_exiftool
    try:
        stripper(path)
    except ToolError as exc:
        raise ScrubError(f"tag stripping failed for {path.name}: {exc}") from exc
    steps.append(stripper.__name__)

    return steps
