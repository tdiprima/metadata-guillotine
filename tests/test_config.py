"""Configuration loading, defaults, and boundary validation."""

import pytest

from guillotine.config import load_config
from guillotine.errors import ConfigError


def _empty_config_file(tmp_path):
    path = tmp_path / "empty.conf"
    path.touch()
    return str(path)


class TestDefaults:
    def test_defaults_apply_when_nothing_is_set(self, tmp_path):
        config = load_config(_empty_config_file(tmp_path))
        assert config.randomize_names is True
        assert config.name_bytes == 8
        assert config.jpeg_quality == 95
        assert config.workers == 2
        assert config.log_format == "json"

    def test_environment_overrides_defaults(self, tmp_path, monkeypatch):
        monkeypatch.setenv("GUILLOTINE_NAME_BYTES", "16")
        monkeypatch.setenv("GUILLOTINE_RANDOMIZE_NAMES", "no")
        config = load_config(_empty_config_file(tmp_path))
        assert config.name_bytes == 16
        assert config.randomize_names is False


class TestConfigFile:
    def test_file_values_are_read(self, tmp_path):
        config_file = tmp_path / "guillotine.conf"
        config_file.write_text(
            "# a comment\n\nGUILLOTINE_WORKERS=4\nGUILLOTINE_LOG_FORMAT='text'\n"
        )
        config = load_config(str(config_file))
        assert config.workers == 4
        assert config.log_format == "text"

    def test_environment_beats_the_file(self, tmp_path, monkeypatch):
        config_file = tmp_path / "guillotine.conf"
        config_file.write_text("GUILLOTINE_WORKERS=4\n")
        monkeypatch.setenv("GUILLOTINE_WORKERS", "7")
        assert load_config(str(config_file)).workers == 7

    def test_malformed_line_is_rejected(self, tmp_path):
        config_file = tmp_path / "guillotine.conf"
        config_file.write_text("this is not a setting\n")
        with pytest.raises(ConfigError, match="expected KEY=VALUE"):
            load_config(str(config_file))


class TestValidation:
    @pytest.mark.parametrize("value", ["0", "33", "-1", "abc", "", "8.5"])
    def test_out_of_range_name_bytes_is_rejected(self, tmp_path, monkeypatch, value):
        monkeypatch.setenv("GUILLOTINE_NAME_BYTES", value)
        with pytest.raises(ConfigError):
            load_config(_empty_config_file(tmp_path))

    @pytest.mark.parametrize("value", ["3", "32"])
    def test_boundary_name_bytes_are_accepted(self, tmp_path, monkeypatch, value):
        monkeypatch.setenv("GUILLOTINE_NAME_BYTES", value)
        assert load_config(_empty_config_file(tmp_path)).name_bytes == int(value)

    def test_unknown_boolean_is_rejected(self, tmp_path, monkeypatch):
        monkeypatch.setenv("GUILLOTINE_SHRED_ORIGINAL", "maybe")
        with pytest.raises(ConfigError, match="true or false"):
            load_config(_empty_config_file(tmp_path))

    def test_unknown_log_level_is_rejected(self, tmp_path, monkeypatch):
        monkeypatch.setenv("GUILLOTINE_LOG_LEVEL", "LOUD")
        with pytest.raises(ConfigError):
            load_config(_empty_config_file(tmp_path))

    def test_clean_inside_dirty_is_rejected(self, tmp_path, monkeypatch):
        # Otherwise every output lands back in the watched folder and loops.
        monkeypatch.setenv("GUILLOTINE_DIRTY_DIR", str(tmp_path / "dirty"))
        monkeypatch.setenv("GUILLOTINE_CLEAN_DIR", str(tmp_path / "dirty" / "clean"))
        with pytest.raises(ConfigError, match="outside the watched folder"):
            load_config(_empty_config_file(tmp_path))

    def test_clean_equal_to_quarantine_is_rejected(self, tmp_path, monkeypatch):
        monkeypatch.setenv("GUILLOTINE_CLEAN_DIR", str(tmp_path / "out"))
        monkeypatch.setenv("GUILLOTINE_QUARANTINE_DIR", str(tmp_path / "out"))
        with pytest.raises(ConfigError, match="must differ"):
            load_config(_empty_config_file(tmp_path))

    def test_empty_directory_value_is_rejected(self, tmp_path, monkeypatch):
        monkeypatch.setenv("GUILLOTINE_DIRTY_DIR", "")
        with pytest.raises(ConfigError, match="must not be empty"):
            load_config(_empty_config_file(tmp_path))


class TestMissingConfigFile:
    def test_a_missing_file_named_on_the_command_line_is_rejected(self, tmp_path):
        with pytest.raises(ConfigError, match="not found"):
            load_config(str(tmp_path / "typo.conf"))

    def test_a_missing_file_named_in_the_environment_is_rejected(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("GUILLOTINE_CONFIG_FILE", str(tmp_path / "typo.conf"))
        with pytest.raises(ConfigError, match="not found"):
            load_config()

    def test_the_default_file_is_optional(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        assert load_config().shred_original is True


class TestDotenv:
    def test_dotenv_is_loaded_from_the_current_folder(self, tmp_path):
        (tmp_path / ".env").write_text(
            "GUILLOTINE_SHRED_ORIGINAL=false\nexport GUILLOTINE_WORKERS=5\n"
        )
        config = load_config()
        assert config.shred_original is False
        assert config.workers == 5

    def test_config_file_beats_dotenv_and_environment_beats_both(
        self, tmp_path, monkeypatch
    ):
        (tmp_path / ".env").write_text(
            "GUILLOTINE_WORKERS=3\nGUILLOTINE_NAME_BYTES=9\nGUILLOTINE_JPEG_QUALITY=80\n"
        )
        (tmp_path / "guillotine.conf").write_text(
            "GUILLOTINE_WORKERS=4\nGUILLOTINE_NAME_BYTES=10\n"
        )
        monkeypatch.setenv("GUILLOTINE_WORKERS", "5")
        config = load_config()
        assert (config.workers, config.name_bytes, config.jpeg_quality) == (5, 10, 80)

    def test_a_malformed_line_is_not_echoed(self, tmp_path):
        (tmp_path / ".env").write_text("hunter2\n")
        with pytest.raises(ConfigError) as caught:
            load_config()
        assert "hunter2" not in str(caught.value)
