"""End-to-end behaviour of the scrub pipeline, including its refusals."""

import errno
from dataclasses import replace

import pytest
from PIL import Image

from guillotine import pipeline
from guillotine.errors import ScrubError, ValidationError
from guillotine.filetypes import FileKind
from guillotine.pipeline import STAGING_PREFIX, WORK_NAME, handle_file, process_file
from guillotine.timestamps import NEUTRAL_TIMESTAMP
from guillotine.tools import EXIFTOOL, MAT2, find_tool
from main import EXIT_FILES_FAILED, EXIT_OK, run_once

needs_stripper = pytest.mark.skipif(
    find_tool(EXIFTOOL) is None and find_tool(MAT2) is None,
    reason="needs exiftool or mat2 installed",
)

MAKE_TAG = 0x010F


def _dirty_jpeg(config, name="IMG_4929.jpg", size=(48, 32)):
    """Drops a JPEG carrying EXIF into the watched folder."""
    path = config.dirty_dir / name
    exif = Image.Exif()
    exif[MAKE_TAG] = "SuperPhone 12"
    Image.new("RGB", size, (10, 120, 200)).save(path, format="JPEG", exif=exif)
    return path


@needs_stripper
class TestHappyPath:
    def test_clean_copy_is_written_and_original_destroyed(self, config):
        source = _dirty_jpeg(config)

        result = process_file(source, config)

        assert result.kind is FileKind.IMAGE
        assert result.output_path.parent == config.clean_dir
        assert result.output_path.is_file()
        assert not source.exists()
        assert result.original_shredded is True

    def test_output_name_carries_no_story(self, config):
        result = process_file(_dirty_jpeg(config), config)
        assert result.output_path.suffix == ".jpg"
        assert "IMG" not in result.output_path.stem
        assert "4929" not in result.output_path.stem

    def test_output_name_is_preserved_when_randomizing_is_off(self, config):
        plain = replace(config, randomize_names=False)
        result = process_file(_dirty_jpeg(plain), plain)
        assert result.output_path.name == "IMG_4929.jpg"

    def test_output_has_no_exif(self, config):
        result = process_file(_dirty_jpeg(config), config)
        with Image.open(result.output_path) as image:
            assert dict(image.getexif()) == {}

    def test_output_timestamps_are_flattened(self, config):
        result = process_file(_dirty_jpeg(config), config)
        assert int(result.output_path.stat().st_mtime) == NEUTRAL_TIMESTAMP

    def test_output_is_owner_readable_only(self, config):
        result = process_file(_dirty_jpeg(config), config)
        assert result.output_path.stat().st_mode & 0o777 == 0o600

    def test_original_survives_when_shredding_is_off(self, config):
        keeping = replace(config, shred_original=False)
        source = _dirty_jpeg(keeping)
        result = process_file(source, keeping)
        assert source.exists()
        assert result.original_shredded is False

    def test_two_identical_names_do_not_overwrite_each_other(self, config):
        plain = replace(config, randomize_names=False)
        first = process_file(_dirty_jpeg(plain), plain)
        second = process_file(_dirty_jpeg(plain), plain)

        assert first.output_path != second.output_path
        assert first.output_path.is_file() and second.output_path.is_file()

    def test_no_working_files_are_left_behind(self, config):
        process_file(_dirty_jpeg(config), config)
        leftovers = [entry for entry in config.clean_dir.iterdir() if entry.is_dir()]
        assert leftovers == []


class TestRefusals:
    def test_empty_file_is_rejected(self, config):
        target = config.dirty_dir / "empty.jpg"
        target.touch()
        with pytest.raises(ValidationError, match="empty"):
            process_file(target, config)

    def test_oversized_file_is_rejected(self, config):
        tiny_limit = replace(config, max_file_bytes=16)
        target = tiny_limit.dirty_dir / "big.jpg"
        target.write_bytes(b"x" * 64)
        with pytest.raises(ValidationError, match="exceeds"):
            process_file(target, tiny_limit)

    def test_executable_is_rejected(self, config):
        target = config.dirty_dir / "payload.exe"
        target.write_bytes(b"MZ\x90\x00")
        with pytest.raises(ValidationError, match="refused"):
            process_file(target, config)

    def test_symlink_is_rejected(self, config, tmp_path):
        outside = tmp_path / "outside.jpg"
        outside.write_bytes(b"\xff\xd8\xff\xdb")
        link = config.dirty_dir / "link.jpg"
        link.symlink_to(outside)

        with pytest.raises(ValidationError, match="symlink"):
            process_file(link, config)
        assert outside.exists()

    def test_hidden_file_is_skipped(self, config):
        target = config.dirty_dir / ".in-progress.jpg"
        target.write_bytes(b"\xff\xd8\xff\xdb")
        with pytest.raises(ValidationError, match="hidden"):
            process_file(target, config)

    def test_unknown_type_is_rejected(self, config):
        target = config.dirty_dir / "notes.xyz"
        target.write_text("hello")
        with pytest.raises(ValidationError, match="unsupported"):
            process_file(target, config)

    def test_missing_file_is_rejected(self, config):
        with pytest.raises(ValidationError, match="not a regular file"):
            process_file(config.dirty_dir / "gone.jpg", config)


class TestHandleFile:
    """handle_file is the boundary: it must never raise, and never lose data."""

    def test_rejected_file_is_quarantined_not_deleted(self, config):
        target = config.dirty_dir / "payload.exe"
        target.write_bytes(b"MZ\x90\x00")

        assert handle_file(target, config) is None

        assert not target.exists()
        assert (config.quarantine_dir / "payload.exe").read_bytes() == b"MZ\x90\x00"

    def test_unscrubbable_file_is_quarantined(self, config):
        target = config.dirty_dir / "fake.jpg"
        target.write_text("this is not a JPEG at all")

        assert handle_file(target, config) is None

        assert not target.exists()
        assert (config.quarantine_dir / "fake.jpg").is_file()

    def test_quarantine_collision_keeps_both_files(self, config):
        for content in (b"first", b"second"):
            target = config.dirty_dir / "bad.xyz"
            target.write_bytes(content)
            handle_file(target, config)

        quarantined = sorted(entry.name for entry in config.quarantine_dir.iterdir())
        assert quarantined == ["bad-1.xyz", "bad.xyz"]

    @needs_stripper
    def test_success_returns_a_result(self, config):
        result = handle_file(_dirty_jpeg(config), config)
        assert result is not None and result.output_path.is_file()


class TestClaim:
    """Work happens on the claimed original, never on whatever holds its name."""

    @pytest.mark.parametrize("scrub_fails", [False, True])
    def test_a_replacement_file_is_never_touched(self, config, monkeypatch, scrub_fails):
        source = _dirty_jpeg(config)
        original_bytes = source.read_bytes()

        def replace_during_scrub(work_file, kind, seen_config):
            source.write_bytes(b"replacement")
            if scrub_fails:
                raise ScrubError("boom")
            return ["fake"]

        monkeypatch.setattr("guillotine.pipeline._scrub_in_place", replace_during_scrub)
        handle_file(source, config)

        assert source.read_bytes() == b"replacement"
        assert [entry.name for entry in config.dirty_dir.iterdir()] == [source.name]
        quarantined = [entry.read_bytes() for entry in config.quarantine_dir.iterdir()]
        assert quarantined == ([original_bytes] if scrub_fails else [])

    def test_hard_linked_file_is_quarantined_with_contents_intact(self, config, tmp_path):
        outside = tmp_path / "outside.jpg"
        outside.write_bytes(b"precious")
        (config.dirty_dir / "link.jpg").hardlink_to(outside)

        assert handle_file(config.dirty_dir / "link.jpg", config) is None

        assert outside.read_bytes() == b"precious"
        assert (config.quarantine_dir / "link.jpg").exists()
        assert list(config.clean_dir.iterdir()) == []

    @needs_stripper
    def test_an_interrupted_claim_is_finished_by_the_next_run(self, config):
        staging = config.dirty_dir / f"{STAGING_PREFIX}stale"
        (staging / WORK_NAME).mkdir(parents=True)
        (staging / WORK_NAME / "work.jpg").write_bytes(b"stale raw copy")
        _dirty_jpeg(config).rename(staging / "IMG_4929.jpg")

        assert run_once(config) == EXIT_OK

        assert list(config.dirty_dir.iterdir()) == []
        assert len(list(config.clean_dir.iterdir())) == 1


def _visible(directory):
    return [entry.name for entry in directory.iterdir() if not entry.name.startswith(".")]


class TestPublication:
    @pytest.mark.parametrize("shred", [True, False])
    def test_raw_data_never_enters_the_clean_folder(self, config, monkeypatch, shred):
        config = replace(config, shred_original=shred)
        seen = []

        def spy(work_file, kind, seen_config):
            seen.append(work_file)
            assert list(config.clean_dir.iterdir()) == []
            return ["fake"]

        monkeypatch.setattr("guillotine.pipeline._scrub_in_place", spy)
        assert handle_file(_dirty_jpeg(config), config) is not None

        assert config.clean_dir not in seen[0].parents
        assert not seen[0].exists()

    @pytest.mark.parametrize("hard_links", [True, False])
    def test_the_final_name_appears_complete(self, config, monkeypatch, hard_links):
        plain = replace(config, randomize_names=False)
        monkeypatch.setattr("guillotine.pipeline._scrub_in_place", lambda *_: ["fake"])
        (plain.clean_dir / "IMG_4929.jpg").write_bytes(b"already here")
        real_wipe = pipeline.wipe_timestamps

        def wipe(path):
            assert _visible(plain.clean_dir) == ["IMG_4929.jpg"]
            real_wipe(path)

        def no_links(*_):
            raise OSError(errno.ENOTSUP, "not supported")

        monkeypatch.setattr(pipeline, "wipe_timestamps", wipe)
        if not hard_links:
            monkeypatch.setattr(pipeline.os, "link", no_links)

        output = process_file(_dirty_jpeg(plain), plain).output_path

        assert output.name == "IMG_4929-1.jpg"
        assert (plain.clean_dir / "IMG_4929.jpg").read_bytes() == b"already here"
        assert output.stat().st_nlink == 1
        assert int(output.stat().st_mtime) == NEUTRAL_TIMESTAMP
        assert len(list(plain.clean_dir.iterdir())) == 2

    def test_failed_publication_leaves_nothing_in_clean(self, config, monkeypatch):
        def fail(path):
            raise ScrubError("boom")

        monkeypatch.setattr("guillotine.pipeline._scrub_in_place", lambda *_: ["fake"])
        monkeypatch.setattr(pipeline, "wipe_timestamps", fail)

        assert handle_file(_dirty_jpeg(config), config) is None
        assert list(config.clean_dir.iterdir()) == []


class TestExitStatus:
    def test_a_rejected_file_fails_the_batch(self, config):
        (config.dirty_dir / "notes.xyz").write_text("hello")
        assert run_once(config) == EXIT_FILES_FAILED

    def test_a_leftover_working_copy_fails_the_batch(self, config, monkeypatch):
        def fail(path):
            raise OSError("busy")

        monkeypatch.setattr("guillotine.pipeline._scrub_in_place", lambda *_: ["fake"])
        monkeypatch.setattr(pipeline.shutil, "rmtree", fail)
        _dirty_jpeg(config)

        assert run_once(config) == EXIT_FILES_FAILED
