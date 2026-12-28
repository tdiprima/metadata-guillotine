"""Discovery and invocation of the external strippers (mat2, exiftool, ffmpeg).

Every call uses an argument list, never a shell string, so a filename can never
be interpreted as a command.
"""

import logging
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path

from .errors import ToolError

logger = logging.getLogger(__name__)

MAT2 = "mat2"
EXIFTOOL = "exiftool"
FFMPEG = "ffmpeg"

DEFAULT_TIMEOUT_SECONDS = 300

PDF_MARKER = b"%PDF-"
PDF_HEADER_SEARCH_BYTES = 1024


@lru_cache(maxsize=None)
def find_tool(name: str) -> str | None:
    """Returns the absolute path of an external tool, or None if absent."""
    return shutil.which(name)


def require_tool(name: str) -> str:
    """Returns the absolute path of a tool, or raises ToolError."""
    path = find_tool(name)
    if path is None:
        raise ToolError(f"required tool {name!r} is not installed or not on PATH")
    return path


def available_tools() -> dict[str, str | None]:
    """Snapshot of which strippers this host can use. Logged at startup."""
    return {name: find_tool(name) for name in (MAT2, EXIFTOOL, FFMPEG)}


def run_tool(argv: list[str], timeout: int = DEFAULT_TIMEOUT_SECONDS) -> str:
    """Runs a command and returns stdout. Raises ToolError on failure.

    stderr is captured and folded into the error so failures are diagnosable
    instead of silent.
    """
    if not argv:
        raise ValueError("argv must not be empty")

    logger.debug("running tool", extra={"event": "tool_exec", "argv": argv})
    try:
        completed = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            shell=False,
            # Ctrl-C reaches the whole process group; active work must finish.
            start_new_session=True,
        )
    except FileNotFoundError as exc:
        raise ToolError(f"{argv[0]} disappeared before it could run: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise ToolError(f"{argv[0]} timed out after {timeout}s") from exc
    except OSError as exc:
        raise ToolError(f"{argv[0]} could not be started: {exc}") from exc

    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()[:500]
        raise ToolError(f"{argv[0]} exited {completed.returncode}: {detail}")

    return completed.stdout


def strip_with_exiftool(path: Path) -> None:
    """Removes every writable tag in place: EXIF, XMP, IPTC, GPS, maker notes.

    Orientation is kept: it identifies nobody, and the pixels depend on it.

    Refuses PDFs whatever their extension: exiftool goes by content, and its PDF
    edits are incremental updates that leave the old metadata recoverable.
    """
    exiftool = require_tool(EXIFTOOL)
    try:
        with open(path, "rb") as handle:
            header = handle.read(PDF_HEADER_SEARCH_BYTES)
    except OSError as exc:
        raise ToolError(f"cannot read {path.name}: {exc}") from exc
    if PDF_MARKER in header:
        raise ToolError(f"{path.name} is a PDF; exiftool cannot clean it irreversibly")

    run_tool([
        exiftool,
        "-all=",              # drop every tag exiftool knows how to delete
        "-CommonIFD0=",       # -all= cannot delete these from a TIFF
        "-tagsfromfile", "@", "-Orientation",  # without it photos turn sideways
        "-overwrite_original",
        "-quiet",
        "--",                 # end of options: a filename cannot become a flag
        str(path),
    ])


def strip_with_mat2(path: Path) -> None:
    """Removes metadata in place with mat2, the stricter of the two strippers."""
    mat2 = require_tool(MAT2)
    run_tool([mat2, "--inplace", "--", str(path)])
