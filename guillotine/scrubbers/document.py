"""Document scrubbing (PDF, office formats, ebooks, SVG).

mat2 is the right tool here: it rebuilds office and PDF files rather than
editing tags, so it also removes revision history and embedded thumbnails.
exiftool is the fallback, and it is a weaker one — it clears document
properties but leaves internal structure alone. It is never used on PDFs, where its edits are
incremental updates that leave the old metadata recoverable.
"""

import logging
from pathlib import Path

from ..errors import ScrubError, ToolError
from ..tools import EXIFTOOL, MAT2, find_tool, strip_with_exiftool, strip_with_mat2

logger = logging.getLogger(__name__)

# Formats where exiftool alone is not an acceptable substitute for mat2.
MAT2_ONLY_EXTENSIONS = frozenset({".pdf", ".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp", ".epub"})


def scrub_document(path: Path) -> list[str]:
    """Cleans a document in place. Returns the steps that ran."""
    extension = path.suffix.lower()

    if find_tool(MAT2):
        try:
            strip_with_mat2(path)
        except ToolError as exc:
            raise ScrubError(f"mat2 failed for {path.name}: {exc}") from exc
        return ["strip_with_mat2"]

    if extension in MAT2_ONLY_EXTENSIONS:
        raise ScrubError(
            f"{path.name} needs mat2 (exiftool cannot clean {extension} safely); "
            "install mat2 and retry"
        )

    if not find_tool(EXIFTOOL):
        raise ScrubError(f"no stripper available for {path.name}: install mat2 or exiftool")

    logger.warning(
        "falling back to exiftool for a document",
        extra={"event": "stripper_fallback", "path": str(path), "extension": extension},
    )
    try:
        strip_with_exiftool(path)
    except ToolError as exc:
        raise ScrubError(f"exiftool failed for {path.name}: {exc}") from exc
    return ["strip_with_exiftool"]
