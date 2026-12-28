"""The scrub pipeline: one dirty file in, one clean file out.

Every file follows the same path:
  claim -> validate -> copy to a private work file -> scrub -> wipe timestamps ->
  publish under a new name -> destroy the original.

The original is never edited in place, so a crash mid-scrub cannot leave a
half-stripped file that looks clean.

Claiming renames the original into a private staging folder inside the dirty
folder. Everything after that, including the shred, acts on the claimed file, so
a new file that arrives under the old name is never touched. The work file lives
there too: only finished, scrubbed bytes ever enter the clean folder.
"""

import errno
import logging
import os
import shutil
import tempfile
import threading
from dataclasses import dataclass, replace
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

# Starts with the prefix so that is_staged() covers the work file as well.
WORK_NAME = f"{STAGING_PREFIX}work"
NO_HARD_LINK_ERRORS = frozenset(
    {errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS}
)

_quarantine_lock = threading.Lock()
_publish_lock = threading.Lock()


@dataclass(frozen=True)
class ScrubResult:
    """What happened to one file."""

    source_name: str
    output_path: Path
    kind: FileKind
    steps: list[str]
    original_shredded: bool
    working_copy_removed: bool = True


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


def _create_staging(config: Config) -> Path:
    """Makes a private folder for unscrubbed data, never inside the clean folder.

    It sits in the dirty folder so that a claim is a rename on one filesystem and
    a RAM-backed dirty folder never spills to disk. When originals are kept, the
    dirty folder may be read-only, so the quarantine folder is used instead.
    """
    parent = config.dirty_dir if config.shred_original else config.quarantine_dir
    try:
        return Path(tempfile.mkdtemp(prefix=STAGING_PREFIX, dir=parent))
    except OSError as exc:
        raise ScrubError(f"cannot create a staging folder in {parent}: {exc}") from exc


def _remove_staging(directory: Path) -> bool:
    """Removes a staging folder. False if an unscrubbed working copy is left.

    An original that could not be quarantined is never deleted from it.
    """
    work_directory = directory / WORK_NAME
    try:
        if work_directory.exists():
            shutil.rmtree(work_directory)
    except OSError as exc:
        logger.error(
            "unscrubbed working copy left behind; delete it by hand",
            extra={"event": "staging", "status": "error", "path": str(work_directory),
                   "error": str(exc)},
        )
        return False

    try:
        directory.rmdir()
    except OSError as exc:
        logger.warning(
            "staging folder kept",
            extra={"event": "staging", "path": str(directory), "error": str(exc)},
        )
    return True


def _claim(path: Path, staging: Path) -> Path:
    """Atomically moves the original where no other writer can replace it."""
    claimed = staging / path.name
    try:
        os.rename(path, claimed)
    except FileNotFoundError as exc:
        raise ValidationError(f"{path.name}: not a regular file, or already gone") from exc
    except OSError as exc:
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


def _link_exclusive(source: Path, destination: Path) -> None:
    """Gives `source` a second name. Raises FileExistsError if it is taken."""
    try:
        os.link(source, destination)
        return
    except OSError as exc:
        if exc.errno not in NO_HARD_LINK_ERRORS:
            raise

    # shortcut: on filesystems without hard links (exFAT, some network shares) only
    # this process is kept out; use renameat2/renamex_np if others write to clean/.
    with _publish_lock:
        if os.path.lexists(destination):
            raise FileExistsError(destination)
        os.rename(source, destination)


def _publish(work_file: Path, original_name: str, config: Config) -> Path:
    """Puts the scrubbed work file into the clean folder under a fresh name.

    The bytes are completed under a hidden temporary name first. The final name
    then appears in one step, so nobody can see an empty or partial file, and two
    workers finishing at the same instant cannot claim the same path.
    """
    attempted: set[str] = set()
    candidate = build_output_name(original_name, config.randomize_names, config.name_bytes)

    handle, temporary_name = tempfile.mkstemp(prefix=STAGING_PREFIX, dir=config.clean_dir)
    temporary = Path(temporary_name)
    try:
        with open(handle, "wb") as target, open(work_file, "rb") as source:
            shutil.copyfileobj(source, target)
            target.flush()
            os.fsync(target.fileno())  # the original is shredded after this
        os.chmod(temporary, OWNER_ONLY)
        wipe_timestamps(temporary)

        for _ in range(MAX_NAME_ATTEMPTS):
            candidate = next_available_name(attempted, candidate)
            attempted.add(candidate)
            destination = config.clean_dir / candidate
            try:
                _link_exclusive(temporary, destination)
            except FileExistsError:
                continue
            return destination
    finally:
        temporary.unlink(missing_ok=True)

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


def _scrub_original(path: Path, staging: Path, config: Config) -> ScrubResult:
    """Runs every step after the claim."""
    _validate_input(path, config)

    kind = classify(path.name)
    if kind is FileKind.UNKNOWN:
        raise ValidationError(f"{path.name}: unsupported file type")

    work_file = staging / WORK_NAME / f"work{path.suffix.lower()}"

    try:
        work_file.parent.mkdir(mode=0o700)
        shutil.copyfile(path, work_file)
        os.chmod(work_file, OWNER_ONLY)

        steps = _scrub_in_place(work_file, kind, config)
        output_path = _publish(work_file, path.name, config)
    except OSError as exc:
        raise ScrubError(f"{path.name}: {exc}") from exc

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
    staging = _create_staging(config)
    try:
        # An original that is kept is never written to, so it needs no claim. Moving
        # it out and back would also make the watcher pick it up again.
        original = _claim(path, staging) if config.shred_original else path
        try:
            result = _scrub_original(original, staging, config)
        except Exception:
            _quarantine(original, config)
            raise
    finally:
        staging_removed = _remove_staging(staging)
    return replace(result, working_copy_removed=staging_removed)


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
