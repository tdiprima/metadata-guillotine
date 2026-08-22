"""Per-file-kind scrub strategies. Each one cleans a file in place."""

from .document import scrub_document
from .image import scrub_image
from .media import scrub_media

__all__ = ["scrub_document", "scrub_image", "scrub_media"]
