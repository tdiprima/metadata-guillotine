"""Audio and video scrubbing.

Container metadata (title, artist, encoder, GPS on phone video, chapters) lives
outside the media streams, so ffmpeg can drop all of it while copying the
streams untouched. No re-encode, no quality loss.
"""

import logging
from pathlib import Path

from ..errors import ScrubError, ToolError
from ..tools import FFMPEG, EXIFTOOL, find_tool, require_tool, run_tool, strip_with_exiftool

logger = logging.getLogger(__name__)


def _remux_without_metadata(source: Path, destination: Path) -> None:
    """Copies streams into a new container that carries no metadata."""
    ffmpeg = require_tool(FFMPEG)
    run_tool([
        ffmpeg,
        "-hide_banner",
        "-loglevel", "error",
        "-nostdin",
        "-y",
        "-i", str(source),
        "-map", "0",
        "-map_metadata", "-1",     # drop global and per-stream metadata
        "-map_chapters", "-1",     # chapters carry titles and timestamps
        "-c", "copy",              # no transcode: bit-identical streams
        "-fflags", "+bitexact",    # no encoder/muxer version strings
        "-flags:v", "+bitexact",
        "-flags:a", "+bitexact",
        str(destination),
    ])


def scrub_media(path: Path) -> list[str]:
    """Cleans an audio or video file in place. Returns the steps that ran."""
    remuxed = path.with_name(f"{path.name}.remux{path.suffix}")

    try:
        _remux_without_metadata(path, remuxed)
        remuxed.replace(path)
    except ToolError as exc:
        raise ScrubError(f"remux failed for {path.name}: {exc}") from exc
    except OSError as exc:
        raise ScrubError(f"could not replace {path.name} with its remux: {exc}") from exc
    finally:
        remuxed.unlink(missing_ok=True)

    steps = ["remux"]

    # Belt and braces: exiftool reaches tags in MP4/MOV atoms that ffmpeg's
    # metadata map does not cover. Absence of exiftool is not fatal here.
    if find_tool(EXIFTOOL):
        try:
            strip_with_exiftool(path)
            steps.append("strip_with_exiftool")
        except ToolError as exc:
            logger.warning(
                "exiftool pass failed after remux",
                extra={"event": "strip_partial", "path": str(path), "error": str(exc)},
            )

    return steps
