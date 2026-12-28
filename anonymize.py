#!/usr/bin/env python3
"""Secondary tool: rename files to random hashes and flatten their dates.

Use it on files that are already clean, or on a folder the guillotine wrote
with GUILLOTINE_RANDOMIZE_NAMES=false. IMG_4929.jpg tells a story: a camera
model, a shot count, a moment. f7a9c2e1a90b4d13.jpg tells nothing.

  ./anonymize.py ./clean --dry-run
  ./anonymize.py ./clean
"""

import argparse
import logging
import sys
from pathlib import Path

from guillotine.errors import GuillotineError
from guillotine.logging_setup import configure_logging
from guillotine.naming import build_output_name, next_available_name
from guillotine.timestamps import wipe_timestamps

logger = logging.getLogger("guillotine.anonymize")

EXIT_OK = 0
EXIT_FILES_FAILED = 1
EXIT_BAD_TARGET = 2
DEFAULT_NAME_BYTES = 8


def plan_renames(existing_names: list[str], name_bytes: int) -> dict[str, str]:
    """Maps each current name to its new random name. Pure: no disk access.

    Names already claimed inside the plan are respected, so two files cannot be
    assigned the same hash even on an unlucky draw.
    """
    claimed: set[str] = set()
    plan: dict[str, str] = {}

    for name in existing_names:
        candidate = build_output_name(name, randomize=True, name_bytes=name_bytes)
        candidate = next_available_name(claimed, candidate)
        claimed.add(candidate)
        plan[name] = candidate

    return plan


def _collect_files(directory: Path) -> list[Path]:
    """Regular, non-hidden files directly inside `directory`."""
    return sorted(
        entry
        for entry in directory.iterdir()
        if entry.is_file() and not entry.is_symlink() and not entry.name.startswith(".")
    )


def anonymize_directory(directory: Path, name_bytes: int, dry_run: bool) -> tuple[int, int]:
    """Renames every file in `directory` and flattens its dates.

    Returns how many files were changed and how many failed. Existing names are read first, so a
    rename cannot collide with a file that has not been processed yet.
    """
    files = _collect_files(directory)
    plan = plan_renames([entry.name for entry in files], name_bytes)
    taken = {entry.name for entry in files}

    changed = 0
    failed = 0
    for entry in files:
        new_name = next_available_name(taken, plan[entry.name])
        taken.add(new_name)
        destination = directory / new_name

        if dry_run:
            logger.info(
                "would rename",
                extra={"event": "rename", "status": "dry-run",
                       "source": entry.name, "target": new_name},
            )
            changed += 1
            continue

        try:
            entry.rename(destination)
            wipe_timestamps(destination)
        except (OSError, GuillotineError) as exc:
            logger.error(
                "rename failed",
                extra={"event": "rename", "status": "error",
                       "source": entry.name, "error": str(exc)},
            )
            failed += 1
            continue

        changed += 1
        logger.info(
            "renamed",
            extra={"event": "rename", "status": "ok",
                   "source": entry.name, "target": new_name},
        )

    return changed, failed


def parse_arguments(argv: list[str]) -> argparse.Namespace:
    """Parses command line arguments."""
    parser = argparse.ArgumentParser(
        prog="anonymize",
        description="Rename files to random hashes and wipe their timestamps.",
    )
    parser.add_argument("directory", help="folder whose files should be renamed")
    parser.add_argument(
        "--name-bytes",
        type=int,
        default=DEFAULT_NAME_BYTES,
        help=f"bytes of randomness per name (default: {DEFAULT_NAME_BYTES})",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print what would change without touching anything",
    )
    parser.add_argument(
        "--log-format", choices=("json", "text"), default="text", help="log output format"
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Validates the target folder and runs the rename pass."""
    arguments = parse_arguments(sys.argv[1:] if argv is None else argv)
    configure_logging("INFO", arguments.log_format)

    if not 1 <= arguments.name_bytes <= 32:
        print("ERROR: --name-bytes must be between 1 and 32", file=sys.stderr)
        return EXIT_BAD_TARGET

    directory = Path(arguments.directory).expanduser().resolve()
    if not directory.is_dir():
        print(f"ERROR: not a directory: {directory}", file=sys.stderr)
        return EXIT_BAD_TARGET

    changed, failed = anonymize_directory(
        directory, arguments.name_bytes, arguments.dry_run
    )
    logger.info(
        "anonymize complete",
        extra={"event": "anonymize", "status": "error" if failed else "ok",
               "files": changed, "failed": failed, "dry_run": arguments.dry_run},
    )
    return EXIT_FILES_FAILED if failed else EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
