"""The secondary renaming tool."""

from anonymize import EXIT_FILES_FAILED, EXIT_OK, anonymize_directory, main, plan_renames
from guillotine.errors import ScrubError
from guillotine.timestamps import NEUTRAL_TIMESTAMP


class TestPlanRenames:
    def test_every_name_gets_a_replacement(self):
        plan = plan_renames(["a.jpg", "b.png", "c.pdf"], name_bytes=8)
        assert set(plan) == {"a.jpg", "b.png", "c.pdf"}

    def test_extensions_are_preserved(self):
        plan = plan_renames(["holiday.JPG"], name_bytes=8)
        assert plan["holiday.JPG"].endswith(".jpg")

    def test_original_names_do_not_survive(self):
        plan = plan_renames(["IMG_4929.jpg"], name_bytes=8)
        assert "IMG" not in plan["IMG_4929.jpg"]

    def test_no_two_files_share_a_new_name(self):
        names = [f"file-{index}.jpg" for index in range(500)]
        plan = plan_renames(names, name_bytes=3)
        assert len(set(plan.values())) == len(names)

    def test_duplicate_input_names_are_tolerated(self):
        plan = plan_renames(["a.jpg", "a.jpg"], name_bytes=8)
        assert len(plan) == 1

    def test_empty_input(self):
        assert plan_renames([], name_bytes=8) == {}


class TestAnonymizeDirectory:
    def test_files_are_renamed_and_dated_neutrally(self, tmp_path):
        for name in ("IMG_1.jpg", "IMG_2.jpg"):
            (tmp_path / name).write_bytes(b"data")

        changed, failed = anonymize_directory(tmp_path, name_bytes=8, dry_run=False)

        names = sorted(entry.name for entry in tmp_path.iterdir())
        assert (changed, failed) == (2, 0)
        assert all("IMG" not in name for name in names)
        assert all(
            int(entry.stat().st_mtime) == NEUTRAL_TIMESTAMP for entry in tmp_path.iterdir()
        )

    def test_dry_run_changes_nothing(self, tmp_path):
        (tmp_path / "IMG_1.jpg").write_bytes(b"data")

        changed, failed = anonymize_directory(tmp_path, name_bytes=8, dry_run=True)

        assert (changed, failed) == (1, 0)
        assert (tmp_path / "IMG_1.jpg").exists()

    def test_content_is_preserved(self, tmp_path):
        (tmp_path / "a.bin").write_bytes(b"payload-bytes")

        anonymize_directory(tmp_path, name_bytes=8, dry_run=False)

        survivor = next(tmp_path.iterdir())
        assert survivor.read_bytes() == b"payload-bytes"

    def test_hidden_files_and_directories_are_left_alone(self, tmp_path):
        (tmp_path / ".hidden.jpg").write_bytes(b"x")
        (tmp_path / "subdir").mkdir()

        assert anonymize_directory(tmp_path, name_bytes=8, dry_run=False) == (0, 0)
        assert (tmp_path / ".hidden.jpg").exists()
        assert (tmp_path / "subdir").is_dir()

    def test_symlinks_are_left_alone(self, tmp_path):
        real = tmp_path / "real.jpg"
        real.write_bytes(b"x")
        (tmp_path / "link.jpg").symlink_to(real)

        anonymize_directory(tmp_path, name_bytes=8, dry_run=False)

        assert (tmp_path / "link.jpg").is_symlink()

    def test_empty_directory(self, tmp_path):
        assert anonymize_directory(tmp_path, name_bytes=8, dry_run=False) == (0, 0)

    def test_many_files_with_short_names_still_collide_free(self, tmp_path):
        for index in range(200):
            (tmp_path / f"f{index}.jpg").write_bytes(bytes([index % 256]))

        anonymize_directory(tmp_path, name_bytes=3, dry_run=False)

        assert len(list(tmp_path.iterdir())) == 200

    def test_a_failure_is_reported_in_the_exit_status(self, tmp_path, monkeypatch):
        (tmp_path / "a.jpg").write_bytes(b"x")
        assert main([str(tmp_path)]) == EXIT_OK

        def fail(path):
            raise ScrubError("boom")

        monkeypatch.setattr("anonymize.wipe_timestamps", fail)
        assert main([str(tmp_path)]) == EXIT_FILES_FAILED
