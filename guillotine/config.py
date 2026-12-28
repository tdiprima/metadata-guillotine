"""Configuration loading and validation.

Precedence: environment variables first, then an optional KEY=VALUE config file,
then .env in the current folder, then the defaults below. Validation happens once, at startup, so a bad value
kills the process instead of silently producing dirty output later.
"""

import os
from dataclasses import dataclass
from pathlib import Path

from .errors import ConfigError

DEFAULT_CONFIG_FILE = "guillotine.conf"
DOTENV_FILE = ".env"
LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})
LOG_FORMATS = frozenset({"json", "text"})
TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
FALSE_VALUES = frozenset({"0", "false", "no", "off"})

MIN_NAME_BYTES = 3
MAX_NAME_BYTES = 32
MIN_SHRED_PASSES = 1
MAX_SHRED_PASSES = 8
MIN_WORKERS = 1
MAX_WORKERS = 16
BYTES_PER_MB = 1024 * 1024


@dataclass(frozen=True)
class Config:
    """Validated runtime settings. Immutable once built."""

    dirty_dir: Path
    clean_dir: Path
    quarantine_dir: Path
    randomize_names: bool
    name_bytes: int
    shred_original: bool
    shred_passes: int
    reencode_images: bool
    jpeg_quality: int
    max_file_bytes: int
    settle_seconds: float
    workers: int
    log_level: str
    log_format: str


def _read_config_file(path: Path, required: bool) -> dict[str, str]:
    """Parses a simple KEY=VALUE file. Blank lines and '#' comments ignored."""
    if not path.is_file():
        if required:
            raise ConfigError(f"config file not found: {path}")
        return {}

    values: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"cannot read config file {path}: {exc}") from exc

    for number, raw_line in enumerate(lines, start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ConfigError(f"{path}:{number}: expected KEY=VALUE")  # line may be secret
        key, _, value = line.removeprefix("export ").partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


class _Source:
    """Looks a key up in the environment, then the config file, then a default."""

    def __init__(self, file_values: dict[str, str]):
        self._file_values = file_values

    def text(self, key: str, default: str) -> str:
        value = os.environ.get(key)
        if value is None:
            value = self._file_values.get(key, default)
        return value.strip()

    def flag(self, key: str, default: bool) -> bool:
        raw = self.text(key, "true" if default else "false").lower()
        if raw in TRUE_VALUES:
            return True
        if raw in FALSE_VALUES:
            return False
        raise ConfigError(f"{key} must be true or false, got {raw!r}")

    def integer(self, key: str, default: int, minimum: int, maximum: int) -> int:
        raw = self.text(key, str(default))
        try:
            value = int(raw)
        except ValueError as exc:
            raise ConfigError(f"{key} must be an integer, got {raw!r}") from exc
        if not minimum <= value <= maximum:
            raise ConfigError(f"{key} must be between {minimum} and {maximum}, got {value}")
        return value

    def decimal(self, key: str, default: float, minimum: float, maximum: float) -> float:
        raw = self.text(key, str(default))
        try:
            value = float(raw)
        except ValueError as exc:
            raise ConfigError(f"{key} must be a number, got {raw!r}") from exc
        if not minimum <= value <= maximum:
            raise ConfigError(f"{key} must be between {minimum} and {maximum}, got {value}")
        return value

    def directory(self, key: str, default: str) -> Path:
        raw = self.text(key, default)
        if not raw:
            raise ConfigError(f"{key} must not be empty")
        return Path(raw).expanduser().resolve()


def _reject_overlapping_directories(config_values: dict[str, Path]) -> None:
    """Output folders must not sit inside the watched folder, or we loop forever."""
    dirty = config_values["dirty_dir"]
    for name in ("clean_dir", "quarantine_dir"):
        candidate = config_values[name]
        if candidate == dirty or dirty in candidate.parents:
            raise ConfigError(
                f"{name} ({candidate}) must live outside the watched folder ({dirty})"
            )
    if config_values["clean_dir"] == config_values["quarantine_dir"]:
        raise ConfigError("clean_dir and quarantine_dir must differ")


def load_config(config_file: str | None = None) -> Config:
    """Builds a validated Config or raises ConfigError.

    A file the user named must exist: falling back to the defaults would shred
    originals that the intended settings might have kept.
    """
    dotenv_values = _read_config_file(Path(DOTENV_FILE), required=False)
    if config_file is None:
        config_file = _Source(dotenv_values).text("GUILLOTINE_CONFIG_FILE", "") or None
    path = Path(DEFAULT_CONFIG_FILE if config_file is None else config_file).expanduser()
    file_values = _read_config_file(path, required=config_file is not None)
    source = _Source({**dotenv_values, **file_values})

    directories = {
        "dirty_dir": source.directory("GUILLOTINE_DIRTY_DIR", "./dirty"),
        "clean_dir": source.directory("GUILLOTINE_CLEAN_DIR", "./clean"),
        "quarantine_dir": source.directory("GUILLOTINE_QUARANTINE_DIR", "./quarantine"),
    }
    _reject_overlapping_directories(directories)

    log_level = source.text("GUILLOTINE_LOG_LEVEL", "INFO").upper()
    if log_level not in LOG_LEVELS:
        raise ConfigError(f"GUILLOTINE_LOG_LEVEL must be one of {sorted(LOG_LEVELS)}")

    log_format = source.text("GUILLOTINE_LOG_FORMAT", "json").lower()
    if log_format not in LOG_FORMATS:
        raise ConfigError(f"GUILLOTINE_LOG_FORMAT must be one of {sorted(LOG_FORMATS)}")

    return Config(
        dirty_dir=directories["dirty_dir"],
        clean_dir=directories["clean_dir"],
        quarantine_dir=directories["quarantine_dir"],
        randomize_names=source.flag("GUILLOTINE_RANDOMIZE_NAMES", True),
        name_bytes=source.integer(
            "GUILLOTINE_NAME_BYTES", 8, MIN_NAME_BYTES, MAX_NAME_BYTES
        ),
        shred_original=source.flag("GUILLOTINE_SHRED_ORIGINAL", True),
        shred_passes=source.integer(
            "GUILLOTINE_SHRED_PASSES", 1, MIN_SHRED_PASSES, MAX_SHRED_PASSES
        ),
        reencode_images=source.flag("GUILLOTINE_REENCODE_IMAGES", True),
        jpeg_quality=source.integer("GUILLOTINE_JPEG_QUALITY", 95, 1, 100),
        max_file_bytes=source.integer("GUILLOTINE_MAX_FILE_MB", 2048, 1, 1024 * 1024)
        * BYTES_PER_MB,
        settle_seconds=source.decimal("GUILLOTINE_SETTLE_SECONDS", 2.0, 0.1, 300.0),
        workers=source.integer("GUILLOTINE_WORKERS", 2, MIN_WORKERS, MAX_WORKERS),
        log_level=log_level,
        log_format=log_format,
    )


def ensure_directories(config: Config) -> None:
    """Creates the working folders with owner-only permissions."""
    for directory in (config.dirty_dir, config.clean_dir, config.quarantine_dir):
        try:
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        except OSError as exc:
            raise ConfigError(f"cannot create {directory}: {exc}") from exc
