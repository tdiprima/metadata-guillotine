"""Concurrent publishing must never let two files claim one destination."""

import threading
from dataclasses import replace

from guillotine.pipeline import _publish

WORKER_COUNT = 32


def _publish_from_worker(config, results, errors, index):
    work_file = config.clean_dir / f"work-{index}.tmp"
    work_file.write_bytes(f"payload-{index}".encode())
    try:
        results.append(_publish(work_file, "photo.jpg", config))
    except Exception as exc:  # noqa: BLE001 - the test asserts on collected errors
        errors.append(exc)


def _run_workers(config):
    results: list = []
    errors: list = []
    barrier = threading.Barrier(WORKER_COUNT)

    def worker(index: int) -> None:
        barrier.wait()  # release every thread into _publish at once
        _publish_from_worker(config, results, errors, index)

    threads = [
        threading.Thread(target=worker, args=(index,)) for index in range(WORKER_COUNT)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    return results, errors


def test_identical_names_published_at_once_never_collide(config):
    plain = replace(config, randomize_names=False)

    results, errors = _run_workers(plain)

    assert errors == []
    assert len(results) == WORKER_COUNT
    assert len({path.name for path in results}) == WORKER_COUNT
    assert all(path.is_file() for path in results)


def test_every_payload_survives(config):
    plain = replace(config, randomize_names=False)

    results, errors = _run_workers(plain)

    assert errors == []
    payloads = {path.read_bytes() for path in results}
    assert payloads == {f"payload-{index}".encode() for index in range(WORKER_COUNT)}


def test_random_names_are_unique_under_load(config):
    results, errors = _run_workers(config)

    assert errors == []
    assert len({path.name for path in results}) == WORKER_COUNT
