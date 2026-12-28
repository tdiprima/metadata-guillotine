"""Shared fixtures."""

import os
from pathlib import Path

import pytest

from guillotine.config import Config, ensure_directories

GUILLOTINE_ENVIRONMENT_PREFIX = "GUILLOTINE_"


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch, tmp_path):
    """Keeps the developer's own GUILLOTINE_* variables and .env out of the tests."""
    monkeypatch.chdir(tmp_path)
    for key in list(os.environ):
        if key.startswith(GUILLOTINE_ENVIRONMENT_PREFIX):
            monkeypatch.delenv(key, raising=False)


@pytest.fixture
def config(tmp_path: Path) -> Config:
    """A validated config rooted in a temporary directory."""
    built = Config(
        dirty_dir=tmp_path / "dirty",
        clean_dir=tmp_path / "clean",
        quarantine_dir=tmp_path / "quarantine",
        randomize_names=True,
        name_bytes=8,
        shred_original=True,
        shred_passes=1,
        reencode_images=True,
        jpeg_quality=92,
        max_file_bytes=10 * 1024 * 1024,
        settle_seconds=0.05,
        workers=1,
        log_level="DEBUG",
        log_format="text",
    )
    ensure_directories(built)
    return built
