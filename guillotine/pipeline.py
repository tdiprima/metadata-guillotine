"""The scrub pipeline: one dirty file in, one clean file out.

Every file follows the same path:
  claim -> validate -> copy to a private work file -> scrub -> wipe timestamps ->
  publish under a new name -> destroy the original.

The original is never edited in place, so a crash mid-scrub cannot leave a
half-stripped file that looks clean.

Claiming renames the original into a private staging folder inside the dirty
folder. Everything after that, including the shred, acts on the claimed file, so
a new file that arrives under the old name is never touched.
"""

import logging
import os
import shutil
import tempfile
import threading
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
STAGING_PREFIX = ".guillotine-"

_quarantine_lock = threading.Lock()


@dataclass(frozen=True)
class ScrubResult:
    """What happened to one file."""

    source_name: str
    output_path: Path
    kind: FileKind
    steps: list[str]
    original_shredded: bool


def is_staged(path: Path) -> bool:
    """True for a file that sits in a staging folder."""
    return path.parent.name.startswith(STAGING_PREFIX)


def interrupted_files(config: Config) -> list[Path]:
    """Claimed originals that an earlier run did not finish."""
    return sorted(
        entry
        for entry in config.dirty_dir.glob(f"{STAGING_PREFIX}*/*")
        if entry.is_file()
    )


def _remove_staging(directory: Path) -> None:
    """Removes a staging folder. One that still holds a file is left alone."""
    try:
        directory.rmdir()
    except OSError as exc:
        logger.debug(
            "staging folder kept",
            extra={"event": "staging", "path": str(directory), "error": str(exc)},
        )


def _claim(path: Path, config: Config) -> Path:
    """Atomically moves the original where no other writer can replace it.

    The staging folder is inside the dirty folder so that the move is a rename
    on one filesystem, and so a RAM-backed dirty folder never spills to disk.
    """
    try:
        staging = Path(tempfile.mkdtemp(prefix=STAGING_PREFIX, dir=config.dirty_dir))
    except OSError as exc:
        raise ScrubError(f"{path.name}: cannot create a staging folder: {exc}") from exc

    claimed = staging / path.name
    try:
        os.rename(path, claimed)
    except FileNotFoundError as exc:
        _remove_staging(staging)
        raise ValidationError(f"{path.name}: not a regular file, or already gone") from exc
    except OSError as exc:
        _remove_staging(staging)
        raise ScrubError(f"{path.name}: cannot claim the original: {exc}") from exc

    if is_staged(path):
        _remove_staging(path.parent)
    return claimed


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
        info = path.stat()
    except OSError as exc:
        raise ValidationError(f"{path.name}: cannot stat: {exc}") from exc

    size = info.st_size
    if config.shred_original and info.st_nlink > 1:
        raise ValidationError(
            f"{path.name}: hard-linked; shredding it would destroy the other copies"
        )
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
    try:
        # Two workers can hold files of the same name; one must not replace the other.
        with _quarantine_lock:
            while destination.exists():
                counter += 1
                destination = config.quarantine_dir / f"{path.stem}-{counter}{path.suffix}"
            shutil.move(str(path), str(destination))
    except OSError as exc:
        logger.error(
            "quarantine failed; file left where it is",
            extra={"event": "quarantine", "status": "error", "path": str(path),
                   "error": str(exc)},
        )
        return

    logger.warning(
        "file quarantined",
        extra={"event": "quarantine", "status": "ok", "path": str(destination)},
    )


def _scrub_original(path: Path, config: Config) -> ScrubResult:
    """Runs every step after the claim."""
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


def process_file(path: Path, config: Config) -> ScrubResult:
    """Scrubs one file. Raises GuillotineError if the file cannot be cleaned.

    A file that fails is quarantined here, because only this function knows
    where the claimed original is; `path` may already name a different file.
    """
    # An original that is kept is never written to, so it needs no claim. Moving
    # it out and back would also make the watcher pick it up again.
    original = _claim(path, config) if config.shred_original else path
    try:
        return _scrub_original(original, config)
    except Exception:
        _quarantine(original, config)
        raise
    finally:
        if original != path:
            _remove_staging(original.parent)


def handle_file(path: Path, config: Config) -> ScrubResult | None:
    """Scrubs one file and logs the outcome. Never raises.

    This is the boundary the watcher and the CLI both call: failures are
    logged (and quarantined by process_file), so one bad file cannot stop the queue.
    """
    try:
        result = process_file(path, config)
    except ValidationError as exc:
        logger.warning(
            "file rejected",
            extra={"event": "reject", "status": "skipped", "path": str(path),
                   "error": str(exc)},
        )
        return None
    except GuillotineError as exc:
        logger.error(
            "scrub failed",
            extra={"event": "scrub", "status": "error", "path": str(path),
                   "error": str(exc)},
        )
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
