"""The scrub pipeline: one dirty file in, one clean file out.

Every file follows the same path:
  validate -> copy to a private work file -> scrub -> wipe timestamps ->
  publish under a new name -> destroy the original.

The original is never edited in place, so a crash mid-scrub cannot leave a
half-stripped file that looks clean.
"""

import logging
import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .config import Config
from .errors import GuillotineError, ScrubError, ValidationError
from .filetypes import FileKind, classify, is_blocked
from .naming import build_output_name, next_available_name
from .scrubbers import scrub_document, scrub_image, scrub_media
from .secure_delete import shred
from .timestamps import wipe_timestamps

logger = logging.getLogger(__name__)

MAX_NAME_ATTEMPTS = 64
OWNER_ONLY = 0o600


@dataclass(frozen=True)
class ScrubResult:
    """What happened to one file."""

    source_name: str
    output_path: Path
    kind: FileKind
    steps: list[str]
    original_shredded: bool


def _validate_input(path: Path, config: Config) -> None:
    """Rejects anything we should not touch, before any work is done."""
    if path.is_symlink():
        raise ValidationError(f"{path.name}: symlinks are not processed")
    if not path.is_file():
        raise ValidationError(f"{path.name}: not a regular file")
    if path.name.startswith("."):
        raise ValidationError(f"{path.name}: hidden and temporary files are skipped")
    if is_blocked(path.name):
        raise ValidationError(f"{path.name}: executable and script types are refused")

    try:
        size = path.stat().st_size
    except OSError as exc:
        raise ValidationError(f"{path.name}: cannot stat: {exc}") from exc

    if size == 0:
        raise ValidationError(f"{path.name}: file is empty")
    if size > config.max_file_bytes:
        raise ValidationError(
            f"{path.name}: {size} bytes exceeds the {config.max_file_bytes} byte limit"
        )


def _scrub_in_place(work_file: Path, kind: FileKind, config: Config) -> list[str]:
    """Dispatches to the strategy for this file kind."""
    if kind is FileKind.IMAGE:
        return scrub_image(work_file, config.reencode_images, config.jpeg_quality)
    if kind is FileKind.MEDIA:
        return scrub_media(work_file)
    if kind is FileKind.DOCUMENT:
        return scrub_document(work_file)
    raise ValidationError(f"{work_file.name}: unsupported file type")


def _publish(work_file: Path, original_name: str, config: Config) -> Path:
    """Moves the scrubbed work file into the clean folder under a fresh name.

    The destination name is reserved with an exclusive create, so two workers
    finishing at the same instant cannot claim the same path.
    """
    attempted: set[str] = set()
    candidate = build_output_name(original_name, config.randomize_names, config.name_bytes)

    for _ in range(MAX_NAME_ATTEMPTS):
        candidate = next_available_name(attempted, candidate)
        attempted.add(candidate)
        destination = config.clean_dir / candidate

        try:
            handle = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, OWNER_ONLY)
        except FileExistsError:
            continue
        except OSError as exc:
            raise ScrubError(f"cannot create {destination}: {exc}") from exc

        os.close(handle)
        try:
            os.replace(work_file, destination)
        except OSError as exc:
            raise ScrubError(f"cannot publish {destination}: {exc}") from exc

        os.chmod(destination, OWNER_ONLY)
        wipe_timestamps(destination)
        return destination

    raise ScrubError(f"gave up finding a free name in {config.clean_dir}")


def _quarantine(path: Path, config: Config) -> None:
    """Moves a file we could not clean out of the watched folder.

    It is moved, never copied and never deleted: the user still owns the data,
    and leaving it in /dirty would make the watcher retry it forever.
    """
    destination = config.quarantine_dir / path.name
    counter = 0
    while destination.exists():
        counter += 1
        destination = config.quarantine_dir / f"{path.stem}-{counter}{path.suffix}"

    try:
        shutil.move(str(path), str(destination))
    except OSError as exc:
        logger.error(
            "quarantine failed; file left in the watched folder",
            extra={"event": "quarantine", "status": "error", "path": str(path),
                   "error": str(exc)},
        )
        return

    logger.warning(
        "file quarantined",
        extra={"event": "quarantine", "status": "ok", "path": str(destination)},
    )


def process_file(path: Path, config: Config) -> ScrubResult:
    """Scrubs one file. Raises GuillotineError if the file cannot be cleaned."""
    _validate_input(path, config)

    kind = classify(path.name)
    if kind is FileKind.UNKNOWN:
        raise ValidationError(f"{path.name}: unsupported file type")

    work_directory = Path(tempfile.mkdtemp(prefix="guillotine-", dir=config.clean_dir))
    work_file = work_directory / f"work{path.suffix.lower()}"

    try:
        shutil.copyfile(path, work_file)
        os.chmod(work_file, OWNER_ONLY)

        steps = _scrub_in_place(work_file, kind, config)
        output_path = _publish(work_file, path.name, config)
    except OSError as exc:
        raise ScrubError(f"{path.name}: {exc}") from exc
    finally:
        shutil.rmtree(work_directory, ignore_errors=True)

    shredded = False
    if config.shred_original:
        shred(path, config.shred_passes)
        shredded = True

    return ScrubResult(
        source_name=path.name,
        output_path=output_path,
        kind=kind,
        steps=steps,
        original_shredded=shredded,
    )


def handle_file(path: Path, config: Config) -> ScrubResult | None:
    """Scrubs one file and logs the outcome. Never raises.

    This is the boundary the watcher and the CLI both call: failures are
    logged and quarantined, so one bad file cannot stop the queue.
    """
    try:
        result = process_file(path, config)
    except ValidationError as exc:
        logger.warning(
            "file rejected",
            extra={"event": "reject", "status": "skipped", "path": str(path),
                   "error": str(exc)},
        )
        _quarantine(path, config)
        return None
    except GuillotineError as exc:
        logger.error(
            "scrub failed",
            extra={"event": "scrub", "status": "error", "path": str(path),
                   "error": str(exc)},
        )
        _quarantine(path, config)
        return None

    logger.info(
        "file scrubbed",
        extra={
            "event": "scrub",
            "status": "ok",
            "source": result.source_name,
            "output": str(result.output_path),
            "kind": result.kind.value,
            "steps": result.steps,
            "original_shredded": result.original_shredded,
        },
    )
    return result
