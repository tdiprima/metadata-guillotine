"""Folder watching and the worker queue.

The watcher only enqueues paths. All real work happens on worker threads, so a
burst of dropped files cannot block the filesystem event loop.
"""

import logging
import queue
import threading
from pathlib import Path

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from .config import Config
from .pipeline import handle_file, interrupted_files, is_staged

logger = logging.getLogger(__name__)

QUEUE_MAX_SIZE = 10000
POLL_INTERVAL_SECONDS = 0.25
SHUTDOWN_SENTINEL = None


def wait_until_stable(path: Path, settle_seconds: float, stop_event: threading.Event) -> bool:
    """Blocks until the file's size stops changing. False if it vanished.

    A copy in progress fires an event long before the last byte lands. Scrubbing
    a partial file would produce a corrupt "clean" copy, so we wait it out.
    """
    last_size = -1
    while not stop_event.is_set():
        try:
            current_size = path.stat().st_size
        except FileNotFoundError:
            return False
        except OSError as exc:
            logger.warning(
                "cannot stat queued file",
                extra={"event": "settle", "status": "error", "path": str(path),
                       "error": str(exc)},
            )
            return False

        if current_size == last_size:
            return True

        last_size = current_size
        if stop_event.wait(settle_seconds):
            return False

    return False


class DirtyFolderHandler(FileSystemEventHandler):
    """Turns filesystem events into queue entries. Does no work itself."""

    def __init__(self, work_queue: "queue.Queue[Path | None]"):
        super().__init__()
        self._queue = work_queue

    def _enqueue(self, raw_path: str) -> None:
        path = Path(raw_path)
        if path.name.startswith(".") or is_staged(path):
            return
        try:
            self._queue.put_nowait(path)
        except queue.Full:
            logger.error(
                "queue full; file will be picked up on the next restart",
                extra={"event": "enqueue", "status": "dropped", "path": str(path)},
            )

    def on_created(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._enqueue(str(event.src_path))

    def on_moved(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._enqueue(str(event.dest_path))


def _worker_loop(
    work_queue: "queue.Queue[Path | None]",
    config: Config,
    stop_event: threading.Event,
) -> None:
    """Pops paths, waits for them to settle, scrubs them. Runs until stopped."""
    while True:
        path = work_queue.get()
        try:
            if path is SHUTDOWN_SENTINEL:
                return
            if not wait_until_stable(path, config.settle_seconds, stop_event):
                continue
            handle_file(path, config)
        except Exception:  # noqa: BLE001 - a worker must never die silently
            logger.exception(
                "unexpected worker failure",
                extra={"event": "worker", "status": "error", "path": str(path)},
            )
        finally:
            work_queue.task_done()


def enqueue_existing_files(work_queue: "queue.Queue[Path | None]", config: Config) -> int:
    """Queues files already sitting in the watched folder at startup."""
    count = 0
    for entry in sorted(config.dirty_dir.iterdir()):
        if entry.is_file() and not entry.name.startswith("."):
            work_queue.put(entry)
            count += 1
    return count


class Guillotine:
    """Owns the observer, the queue, and the worker threads."""

    def __init__(self, config: Config):
        self._config = config
        self._queue: "queue.Queue[Path | None]" = queue.Queue(maxsize=QUEUE_MAX_SIZE)
        self._stop_event = threading.Event()
        self._observer = Observer()
        self._workers: list[threading.Thread] = []

    def start(self) -> None:
        """Starts workers and the filesystem observer, then returns."""
        # Before any worker runs, so a live claim is not mistaken for a stale one.
        interrupted = interrupted_files(self._config)

        for index in range(self._config.workers):
            worker = threading.Thread(
                target=_worker_loop,
                args=(self._queue, self._config, self._stop_event),
                name=f"guillotine-worker-{index}",
                daemon=True,
            )
            worker.start()
            self._workers.append(worker)

        self._observer.schedule(
            DirtyFolderHandler(self._queue), str(self._config.dirty_dir), recursive=False
        )
        self._observer.start()

        for entry in interrupted:
            self._queue.put(entry)
        backlog = len(interrupted) + enqueue_existing_files(self._queue, self._config)

        logger.info(
            "guillotine armed",
            extra={
                "event": "start",
                "status": "ok",
                "dirty": str(self._config.dirty_dir),
                "clean": str(self._config.clean_dir),
                "workers": self._config.workers,
                "backlog": backlog,
            },
        )

    def wait_forever(self) -> None:
        """Blocks the calling thread until stop() is called from a signal handler."""
        while not self._stop_event.wait(POLL_INTERVAL_SECONDS):
            pass

    def stop(self) -> None:
        """Stops accepting work and drains what is already in flight."""
        self._stop_event.set()
        self._observer.stop()
        self._observer.join(timeout=5)

        for _ in self._workers:
            self._queue.put(SHUTDOWN_SENTINEL)
        for worker in self._workers:
            worker.join(timeout=10)

        logger.info("guillotine stopped", extra={"event": "stop", "status": "ok"})
