"""Extension-to-handler classification.

Pure lookup logic. The extension picks the scrub strategy; the strategy itself
still verifies the bytes, because an extension is a claim, not a fact.
"""

from enum import Enum

from .naming import safe_extension


class FileKind(Enum):
    """Which scrub strategy an input file gets routed to."""

    IMAGE = "image"
    MEDIA = "media"
    DOCUMENT = "document"
    UNKNOWN = "unknown"


IMAGE_EXTENSIONS = frozenset(
    {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".tif", ".tiff", ".webp", ".heic", ".heif"}
)
MEDIA_EXTENSIONS = frozenset(
    {".mp3", ".flac", ".wav", ".m4a", ".ogg", ".opus", ".aac",
     ".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v"}
)
DOCUMENT_EXTENSIONS = frozenset(
    {".pdf", ".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp", ".epub", ".svg", ".txt"}
)

# Extensions with no plausible reason to enter a scrubber. Rejected at the door.
BLOCKED_EXTENSIONS = frozenset(
    {".exe", ".dll", ".so", ".dylib", ".sh", ".bash", ".bat", ".cmd",
     ".ps1", ".py", ".pl", ".rb", ".jar", ".msi", ".apk", ".deb", ".rpm"}
)


def classify(filename: str) -> FileKind:
    """Maps a filename to the strategy that should handle it."""
    extension = safe_extension(filename)
    if extension in IMAGE_EXTENSIONS:
        return FileKind.IMAGE
    if extension in MEDIA_EXTENSIONS:
        return FileKind.MEDIA
    if extension in DOCUMENT_EXTENSIONS:
        return FileKind.DOCUMENT
    return FileKind.UNKNOWN


def is_blocked(filename: str) -> bool:
    """True for executable and script extensions, which we never process."""
    return safe_extension(filename) in BLOCKED_EXTENSIONS
