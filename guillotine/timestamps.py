"""Timestamp flattening.

A fixed, meaningless timestamp. Zero (1970) trips some viewers, so we use the
DOS epoch, 1980-01-01, which every format already tolerates.
"""

import os
from pathlib import Path

from .errors import ScrubError

NEUTRAL_TIMESTAMP = 315532800


def wipe_timestamps(path: Path) -> None:
    """Flattens mtime and atime on a file.

    Note the limit: Linux exposes no portable way to set a file's birth time, so
    a filesystem that records one (ext4, xfs, btrfs) keeps the moment this copy
    was written. That leaks when you scrubbed, never when you shot.
    """
    try:
        os.utime(path, (NEUTRAL_TIMESTAMP, NEUTRAL_TIMESTAMP))
    except OSError as exc:
        raise ScrubError(f"could not reset timestamps on {path.name}: {exc}") from exc
