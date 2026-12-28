"""Shredding: content is overwritten, the file is gone, errors surface."""

import pytest

from guillotine.errors import ScrubError
from guillotine.secure_delete import shred


def test_file_is_removed(tmp_path):
    target = tmp_path / "secret.txt"
    target.write_bytes(b"latitude 40.7128 longitude -74.0060")
    shred(target, passes=1)
    assert not target.exists()


def test_empty_file_is_removed(tmp_path):
    target = tmp_path / "empty.txt"
    target.touch()
    shred(target, passes=1)
    assert not target.exists()


def test_large_file_crosses_the_chunk_boundary(tmp_path):
    target = tmp_path / "big.bin"
    target.write_bytes(b"A" * (3 * 1024 * 1024 + 17))
    shred(target, passes=2)
    assert not target.exists()


def test_missing_file_is_not_an_error(tmp_path):
    shred(tmp_path / "never-existed.txt", passes=1)


def test_symlink_is_unlinked_without_touching_the_target(tmp_path):
    real = tmp_path / "real.txt"
    real.write_text("do not destroy me")
    link = tmp_path / "link.txt"
    link.symlink_to(real)

    shred(link, passes=1)

    assert not link.exists()
    assert real.read_text() == "do not destroy me"


def test_zero_passes_is_refused(tmp_path):
    target = tmp_path / "a.txt"
    target.write_text("x")
    with pytest.raises(ValueError):
        shred(target, passes=0)


def test_unwritable_file_raises_a_domain_error(tmp_path):
    directory = tmp_path / "locked"
    directory.mkdir()
    target = directory / "a.txt"
    target.write_text("x")
    directory.chmod(0o500)  # readable and traversable, not writable

    try:
        with pytest.raises(ScrubError, match="could not shred"):
            shred(target, passes=1)
    finally:
        directory.chmod(0o700)


def test_hard_linked_file_is_refused_and_untouched(tmp_path):
    original = tmp_path / "original.txt"
    original.write_text("do not destroy me")
    link = tmp_path / "link.txt"
    link.hardlink_to(original)

    with pytest.raises(ScrubError, match="hard-linked"):
        shred(link, passes=1)

    assert original.read_text() == "do not destroy me"
