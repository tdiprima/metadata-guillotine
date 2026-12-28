"""Queue behaviour, settle detection, and a live watch of the dirty folder."""

import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest
from PIL import Image

from guillotine.tools import EXIFTOOL, MAT2, find_tool
from guillotine.watcher import (
    DirtyFolderHandler,
    Guillotine,
    WorkQueue,
    enqueue_existing_files,
    wait_until_stable,
)

needs_stripper = pytest.mark.skipif(
    find_tool(EXIFTOOL) is None and find_tool(MAT2) is None,
    reason="needs exiftool or mat2 installed",
)

WATCH_TIMEOUT_SECONDS = 20


class _Event:
    """Minimal stand-in for a watchdog event."""

    def __init__(self, src_path="", dest_path="", is_directory=False):
        self.src_path = src_path
        self.dest_path = dest_path
        self.is_directory = is_directory


class TestWaitUntilStable:
    def test_a_finished_file_is_stable_immediately(self, tmp_path):
        target = tmp_path / "a.bin"
        target.write_bytes(b"done")
        assert wait_until_stable(target, 0.01, threading.Event()) is True

    def test_a_growing_file_is_waited_out(self, tmp_path):
        target = tmp_path / "growing.bin"
        target.write_bytes(b"start")

        def keep_writing():
            for _ in range(3):
                time.sleep(0.02)
                with open(target, "ab") as handle:
                    handle.write(b"more")

        writer = threading.Thread(target=keep_writing)
        writer.start()
        try:
            assert wait_until_stable(target, 0.05, threading.Event()) is True
        finally:
            writer.join()

        assert target.stat().st_size == len(b"start") + 3 * len(b"more")

    def test_a_vanished_file_is_not_stable(self, tmp_path):
        assert wait_until_stable(tmp_path / "gone.bin", 0.01, threading.Event()) is False

    def test_a_set_stop_event_returns_immediately(self, tmp_path):
        target = tmp_path / "a.bin"
        target.write_bytes(b"x")
        stop = threading.Event()
        stop.set()
        assert wait_until_stable(target, 60.0, stop) is False


class TestHandler:
    def test_created_files_are_queued(self):
        work_queue = WorkQueue()
        DirtyFolderHandler(work_queue).on_created(_Event(src_path="/dirty/a.jpg"))
        assert work_queue.get_nowait().path == Path("/dirty/a.jpg")

    def test_directories_are_ignored(self):
        work_queue = WorkQueue()
        DirtyFolderHandler(work_queue).on_created(
            _Event(src_path="/dirty/sub", is_directory=True)
        )
        assert work_queue.empty()

    def test_hidden_files_are_ignored(self):
        work_queue = WorkQueue()
        DirtyFolderHandler(work_queue).on_created(_Event(src_path="/dirty/.partial.jpg"))
        assert work_queue.empty()

    def test_claimed_files_are_ignored(self):
        work_queue = WorkQueue()
        DirtyFolderHandler(work_queue).on_moved(
            _Event(src_path="/dirty/a.jpg", dest_path="/dirty/.guillotine-x/a.jpg")
        )
        assert work_queue.empty()

    def test_a_move_queues_the_destination(self):
        work_queue = WorkQueue()
        DirtyFolderHandler(work_queue).on_moved(
            _Event(src_path="/dirty/a.tmp", dest_path="/dirty/a.jpg")
        )
        assert work_queue.get_nowait().path == Path("/dirty/a.jpg")

    def test_a_full_queue_drops_instead_of_blocking(self):
        work_queue = WorkQueue(maxsize=1)
        handler = DirtyFolderHandler(work_queue)
        handler.on_created(_Event(src_path="/dirty/a.jpg"))
        handler.on_created(_Event(src_path="/dirty/b.jpg"))  # must not hang
        assert work_queue.qsize() == 1


def test_backlog_is_picked_up_at_startup(config):
    (config.dirty_dir / "a.jpg").write_bytes(b"x")
    (config.dirty_dir / ".hidden.jpg").write_bytes(b"x")
    (config.dirty_dir / "sub").mkdir()

    work_queue = WorkQueue()
    assert enqueue_existing_files(work_queue, config) == 1


class TestWorkQueue:
    def test_a_waiting_or_active_file_is_not_queued_twice(self, tmp_path):
        target = tmp_path / "a.jpg"
        target.write_bytes(b"x")
        work_queue = WorkQueue()

        assert work_queue.offer(target) is True
        assert work_queue.offer(target) is False
        item = work_queue.get_nowait()
        assert work_queue.offer(target) is False
        work_queue.finish(item)
        assert work_queue.offer(target) is True

    def test_a_replacement_and_a_rename_are_both_queued(self, tmp_path):
        target = tmp_path / "a.jpg"
        target.write_bytes(b"old")
        work_queue = WorkQueue()
        work_queue.offer(target)

        renamed = target.rename(tmp_path / "b.jpg")
        target.write_bytes(b"new")

        assert work_queue.offer(renamed) is True
        assert work_queue.offer(target) is True


def test_stop_waits_for_the_active_file(config, monkeypatch):
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def slow_handle(path, seen_config):
        started.set()
        release.wait(10)
        finished.set()

    monkeypatch.setattr("guillotine.watcher.handle_file", slow_handle)
    (config.dirty_dir / "a.jpg").write_bytes(b"x")
    guillotine = Guillotine(config)
    guillotine.start()
    assert started.wait(10)

    stopper = threading.Thread(target=guillotine.stop)
    stopper.start()
    stopper.join(0.3)
    assert stopper.is_alive(), "stop() must not abandon an active file"

    release.set()
    stopper.join(10)
    assert not stopper.is_alive() and finished.is_set()


def test_observer_is_started_before_backlog_scan(config, monkeypatch):
    events: list[str] = []

    class FakeObserver:
        def schedule(self, handler, path, recursive):  # noqa: ANN001
            events.append("schedule")

        def start(self):
            events.append("start")

        def stop(self):
            events.append("stop")

        def join(self, timeout=None):  # noqa: ANN001
            events.append("join")

    def fake_enqueue_existing_files(work_queue, seen_config):  # noqa: ANN001
        assert seen_config.dirty_dir == config.dirty_dir
        events.append("scan")
        return 0

    monkeypatch.setattr(
        "guillotine.watcher.enqueue_existing_files", fake_enqueue_existing_files
    )

    guillotine = Guillotine(replace(config, workers=0))
    guillotine._observer = FakeObserver()
    guillotine.start()

    assert events == ["schedule", "start", "scan"]


@needs_stripper
def test_a_dropped_file_is_scrubbed_end_to_end(config):
    """The real observer, real workers, real exiftool. The whole machine."""
    guillotine = Guillotine(replace(config, workers=2))
    guillotine.start()
    try:
        Image.new("RGB", (32, 32), (5, 5, 5)).save(
            config.dirty_dir / "IMG_0001.jpg", format="JPEG"
        )

        deadline = time.monotonic() + WATCH_TIMEOUT_SECONDS
        outputs: list[Path] = []
        while time.monotonic() < deadline and not outputs:
            outputs = [entry for entry in config.clean_dir.iterdir() 
                       if not entry.name.startswith(".")]
            time.sleep(0.1)
    finally:
        guillotine.stop()

    assert len(outputs) == 1
    assert not (config.dirty_dir / "IMG_0001.jpg").exists()
