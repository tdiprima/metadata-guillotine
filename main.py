#!/usr/bin/env python3
"""Metadata Guillotine entry point.

Orchestration only: load config, wire logging, run the requested mode.

Modes:
  watch (default)  keep watching the dirty folder until interrupted
  once             scrub everything currently in the dirty folder, then exit
"""

import argparse
import logging
import signal
import sys
from types import FrameType

from guillotine import __version__
from guillotine.config import Config, ensure_directories, load_config
from guillotine.errors import ConfigError
from guillotine.logging_setup import configure_logging
from guillotine.pipeline import handle_file, interrupted_files
from guillotine.tools import available_tools
from guillotine.watcher import Guillotine

logger = logging.getLogger("guillotine.main")

EXIT_OK = 0
EXIT_FILES_FAILED = 1
EXIT_CONFIG_ERROR = 2
EXIT_NO_TOOLS = 3
EXIT_INTERRUPTED = 130


def parse_arguments(argv: list[str]) -> argparse.Namespace:
    """Parses command line arguments."""
    parser = argparse.ArgumentParser(
        prog="metadata-guillotine",
        description="Watch a folder, strip metadata from what lands in it.",
    )
    parser.add_argument(
        "mode",
        nargs="?",
        default="watch",
        choices=("watch", "once"),
        help="watch the folder continuously (default), or drain it once and exit",
    )
    parser.add_argument(
        "--config",
        dest="config_file",
        default=None,
        help="path to a KEY=VALUE config file (default: ./guillotine.conf if present)",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser.parse_args(argv)


def check_tools() -> bool:
    """Logs which strippers are present. False if none of them are."""
    tools = available_tools()
    logger.info("external tools detected", extra={"event": "tools", **tools})

    if tools["mat2"] is None and tools["exiftool"] is None:
        logger.error(
            "no metadata stripper found; install mat2 (preferred) or exiftool",
            extra={"event": "tools", "status": "error"},
        )
        return False

    if tools["mat2"] is None:
        logger.warning(
            "mat2 is missing; PDFs, office documents and ebooks will be refused",
            extra={"event": "tools", "status": "degraded"},
        )
    if tools["ffmpeg"] is None:
        logger.warning(
            "ffmpeg is missing; audio and video will be refused",
            extra={"event": "tools", "status": "degraded"},
        )
    return True


def run_once(config: Config) -> int:
    """Scrubs every file currently in the dirty folder. Nonzero if any failed."""
    processed = 0
    failed = 0
    for entry in interrupted_files(config) + sorted(config.dirty_dir.iterdir()):
        if entry.is_file() and not entry.name.startswith("."):
            result = handle_file(entry, config)
            processed += 1
            if result is None or not result.working_copy_removed:
                failed += 1

    logger.info(
        "drain complete",
        extra={"event": "drain", "status": "error" if failed else "ok",
               "files": processed, "failed": failed},
    )
    return EXIT_FILES_FAILED if failed else EXIT_OK


def run_watch(config: Config) -> int:
    """Runs the watcher until SIGINT or SIGTERM arrives."""
    guillotine = Guillotine(config)

    def request_shutdown(signal_number: int, _frame: FrameType | None) -> None:
        logger.info(
            "shutdown requested",
            extra={"event": "signal", "signal": signal.Signals(signal_number).name},
        )
        guillotine.request_stop()

    signal.signal(signal.SIGINT, request_shutdown)
    signal.signal(signal.SIGTERM, request_shutdown)

    try:
        guillotine.start()
        guillotine.wait_forever()
    finally:
        guillotine.stop()
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    """Wires everything together and returns a process exit code."""
    arguments = parse_arguments(sys.argv[1:] if argv is None else argv)

    try:
        config = load_config(arguments.config_file)
        ensure_directories(config)
    except ConfigError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_CONFIG_ERROR

    configure_logging(config.log_level, config.log_format)

    if not check_tools():
        return EXIT_NO_TOOLS

    try:
        if arguments.mode == "once":
            return run_once(config)
        return run_watch(config)
    except KeyboardInterrupt:
        return EXIT_INTERRUPTED


if __name__ == "__main__":
    sys.exit(main())
