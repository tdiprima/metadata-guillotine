"""Folder watching and the worker queue.

The watcher only enqueues paths. All real work happens on worker threads, so a
burst of dropped files cannot block the filesystem event loop.
"""

import logging
import os
import queue
import threading
import time
from pathlib import Path
from typing import NamedTuple

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from .config import Config
from .pipeline import handle_file, interrupted_files, is_staged

logger = logging.getLogger(__name__)

QUEUE_MAX_SIZE = 10000
POLL_INTERVAL_SECONDS = 0.25
SHUTDOWN_SENTINEL = None


class QueuedFile(NamedTuple):
    """One unit of work: a path, and which file it named when it was queued."""

    path: Path
    identity: tuple[int, int] | None


class WorkQueue(queue.Queue):
    """A queue that refuses a file that is already waiting or being processed.

    The path is part of the key on purpose. A rename from a.tmp to a.jpg keeps the
    inode but must be queued; a new file under an old name must be queued too.
    """

    def __init__(self, maxsize: int = 0):
        super().__init__(maxsize)
        self._pending: set[QueuedFile] = set()
        self._pending_lock = threading.Lock()

    def offer(self, path: Path, block: bool = False) -> bool:
        """Queues `path` unless it is a duplicate. Raises queue.Full if full."""
        try:
            info = path.lstat()
            item = QueuedFile(path, (info.st_dev, info.st_ino))
        except OSError:
            item = QueuedFile(path, None)  # the worker reports or skips it

        with self._pending_lock:
            if item in self._pending:
                return False
            self._pending.add(item)
        try:
            self.put(item, block=block)
        except queue.Full:
            self.finish(item)
            raise
        return True

    def finish(self, item: QueuedFile) -> None:
        """Allows the same file to be queued again."""
        with self._pending_lock:
            self._pending.discard(item)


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


def _offer_or_log(work_queue: WorkQueue, path: Path) -> None:
    """Queues a path without blocking."""
    try:
        work_queue.offer(path)
    except queue.Full:
        logger.error(
            "queue full; file will be picked up on the next restart",
            extra={"event": "enqueue", "status": "dropped", "path": str(path)},
        )


class DirtyFolderHandler(FileSystemEventHandler):
    """Turns filesystem events into queue entries. Does no work itself."""

    def __init__(self, work_queue: WorkQueue):
        super().__init__()
        self._queue = work_queue

    def _enqueue(self, raw_path: str) -> None:
        path = Path(raw_path)
        if path.name.startswith(".") or is_staged(path):
            return
        _offer_or_log(self._queue, path)

    def on_created(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._enqueue(str(event.src_path))

    def on_moved(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._enqueue(str(event.dest_path))


def _worker_loop(
    work_queue: WorkQueue,
    config: Config,
    stop_event: threading.Event,
) -> None:
    """Pops paths, waits for them to settle, scrubs them. Runs until stopped."""
    while True:
        item = work_queue.get()
        if item is SHUTDOWN_SENTINEL:
            work_queue.task_done()
            return
        path = item.path
        result = None
        try:
            if not wait_until_stable(path, config.settle_seconds, stop_event):
                continue
            result = handle_file(path, config)
        except Exception:  # noqa: BLE001 - a worker must never die silently
            logger.exception(
                "unexpected worker failure",
                extra={"event": "worker", "status": "error", "path": str(path)},
            )
        finally:
            work_queue.finish(item)
            if result and config.shred_original and os.path.lexists(path):
                # A new file took the name. If it also got the freed inode, its
                # event was dropped as a duplicate, so offer it again.
                _offer_or_log(work_queue, path)
            work_queue.task_done()


def enqueue_existing_files(work_queue: WorkQueue, config: Config) -> int:
    """Queues files already sitting in the watched folder at startup."""
    count = 0
    for entry in sorted(config.dirty_dir.iterdir()):
        if entry.is_file() and not entry.name.startswith("."):
            count += work_queue.offer(entry, block=True)
    return count


class Guillotine:
    """Owns the observer, the queue, and the worker threads."""

    def __init__(self, config: Config):
        self._config = config
        self._queue = WorkQueue(maxsize=QUEUE_MAX_SIZE)
        self._stop_event = threading.Event()
        self._stop_requested = False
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
            self._queue.offer(entry, block=True)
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
        """Blocks the calling thread until request_stop() is called."""
        while not self._stop_requested:
            time.sleep(POLL_INTERVAL_SECONDS)

    def request_stop(self) -> None:
        """Ends wait_forever(). Safe in a signal handler, because it takes no lock."""
        self._stop_requested = True

    def stop(self) -> None:
        """Stops accepting work and waits for the files being scrubbed right now.

        The wait has no limit of its own: every external tool has a timeout, and
        leaving early would cut a scrub or a shred in half. Files that are still
        queued stay in the dirty folder for the next start.
        """
        logger.info("waiting for active files", extra={"event": "stop"})
        self._stop_event.set()
        if self._observer.is_alive():  # false if start() failed early
            self._observer.stop()
            self._observer.join(timeout=5)

        for _ in self._workers:
            self._queue.put(SHUTDOWN_SENTINEL)
        for worker in self._workers:
            worker.join()

        logger.info("guillotine stopped", extra={"event": "stop", "status": "ok"})
