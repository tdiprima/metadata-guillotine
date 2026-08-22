"""Output naming rules.

Pure functions: no filesystem access, no side effects, trivially testable.
IMG_4929.jpg tells a story about a camera, a sequence, and a moment.
f7a9c2e1a90b4d13.jpg tells nothing.
"""

import re
import secrets
from pathlib import PurePath

MAX_EXTENSION_LENGTH = 10
MAX_STEM_LENGTH = 64
SAFE_STEM_PATTERN = re.compile(r"[^A-Za-z0-9._-]+")
FALLBACK_STEM = "file"


def safe_extension(filename: str) -> str:
    """Returns a lowercase, alphanumeric extension including the dot, or ''.

    Anything odd (no extension, absurdly long, non-alphanumeric) yields '' so a
    crafted name cannot smuggle path separators or shell characters downstream.
    """
    suffix = PurePath(filename).suffix
    if not suffix:
        return ""
    candidate = suffix[1:].lower()
    if not candidate.isalnum() or len(candidate) > MAX_EXTENSION_LENGTH:
        return ""
    return f".{candidate}"


def sanitize_stem(filename: str) -> str:
    """Strips a name down to characters that are safe as a single path segment."""
    stem = PurePath(filename).stem
    cleaned = SAFE_STEM_PATTERN.sub("_", stem).strip("._-")
    if not cleaned:
        return FALLBACK_STEM
    return cleaned[:MAX_STEM_LENGTH]


def random_stem(name_bytes: int) -> str:
    """Returns a hex stem drawn from the OS CSPRNG."""
    if name_bytes < 1:
        raise ValueError("name_bytes must be at least 1")
    return secrets.token_hex(name_bytes)


def build_output_name(original_name: str, randomize: bool, name_bytes: int) -> str:
    """Chooses the output filename for a scrubbed copy."""
    extension = safe_extension(original_name)
    stem = random_stem(name_bytes) if randomize else sanitize_stem(original_name)
    return f"{stem}{extension}"


def next_available_name(existing_names: set[str], candidate: str) -> str:
    """Returns `candidate`, or a `-1`, `-2`, ... variant that is not taken yet.

    Callers pass the names already present in the destination folder. Collision
    handling stays here so the caller does not have to loop over the disk.
    """
    if candidate not in existing_names:
        return candidate

    path = PurePath(candidate)
    stem, extension = path.stem, path.suffix
    counter = 1
    while True:
        alternative = f"{stem}-{counter}{extension}"
        if alternative not in existing_names:
            return alternative
        counter += 1
