"""Overwrite-then-unlink deletion of processed originals.

Honest limits, because a false sense of erasure is worse than none:
overwriting a file in place only reaches the same blocks on a filesystem that
writes in place. On SSDs (wear levelling), on copy-on-write filesystems
(btrfs, ZFS), on journalled writes, and on any snapshotted or network volume,
old contents can survive in blocks this code cannot address. For those, use
full-disk encryption; that is the control that actually holds.

Work in a tmpfs-backed /dirty (see README) and the original never reaches a
platter in the first place, which is the strongest version of this guarantee.
"""

import logging
import os
import stat
from pathlib import Path

from .errors import ScrubError

logger = logging.getLogger(__name__)

CHUNK_SIZE = 1024 * 1024


def _open_no_follow(path: str, flags: int) -> int:
    return os.open(path, flags | os.O_NOFOLLOW)


def _overwrite_file(path: Path, passes: int) -> None:
    """Writes random bytes over the file's whole length, `passes` times.

    Checks the opened descriptor, not the path, so a swap cannot slip past.
    """
    with open(path, "r+b", buffering=0, opener=_open_no_follow) as handle:
        opened = os.fstat(handle.fileno())
        if not stat.S_ISREG(opened.st_mode):
            raise ScrubError(f"refusing to shred {path}: not a regular file")
        if opened.st_nlink > 1:
            raise ScrubError(
                f"refusing to shred {path}: hard-linked, "
                "overwriting would destroy the other copies"
            )
        size = opened.st_size
        for pass_number in range(passes):
            handle.seek(0)
            remaining = size
            while remaining > 0:
                block = min(CHUNK_SIZE, remaining)
                handle.write(os.urandom(block))
                remaining -= block
            handle.flush()
            os.fsync(handle.fileno())
            logger.debug(
                "overwrite pass complete",
                extra={"event": "shred_pass", "path": str(path), "pass": pass_number + 1},
            )


def shred(path: Path, passes: int) -> None:
    """Overwrites and removes `path`. Raises ScrubError if it cannot.

    A file that no longer exists is treated as already gone, not as an error.
    """
    if passes < 1:
        raise ValueError("passes must be at least 1")

    try:
        if not path.is_file():
            logger.debug(
                "nothing to shred", extra={"event": "shred_skip", "path": str(path)}
            )
            return
        if path.is_symlink():
            # Never follow a symlink into somebody else's file.
            path.unlink()
            return

        _overwrite_file(path, passes)
        path.unlink()
    except OSError as exc:
        raise ScrubError(f"could not shred {path}: {exc}") from exc

    logger.info(
        "original destroyed",
        extra={"event": "shred", "status": "ok", "path": str(path), "passes": passes},
    )
