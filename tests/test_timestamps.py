"""Timestamp flattening."""

import os

import pytest

from guillotine.errors import ScrubError
from guillotine.timestamps import NEUTRAL_TIMESTAMP, wipe_timestamps


def test_mtime_and_atime_are_flattened(tmp_path):
    target = tmp_path / "a.txt"
    target.write_text("x")
    os.utime(target, (1_700_000_000, 1_700_000_000))

    wipe_timestamps(target)

    stat = target.stat()
    assert int(stat.st_mtime) == NEUTRAL_TIMESTAMP
    assert int(stat.st_atime) == NEUTRAL_TIMESTAMP


def test_missing_file_raises_a_domain_error(tmp_path):
    with pytest.raises(ScrubError, match="could not reset timestamps"):
        wipe_timestamps(tmp_path / "absent.txt")
