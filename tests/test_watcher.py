import threading
import time
from pathlib import Path

import pytest

from src.fim.watcher import RealtimeMonitor


def wait_for(predicate, timeout: float = 5.0, interval: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


class Collector:

    def __init__(self):
        self._lock = threading.Lock()
        self.events: list[tuple[Path, str, str]] = []

    def __call__(self, path, status, timestamp):
        with self._lock:
            self.events.append((Path(path), status, timestamp))

    def statuses_for(self, path: Path) -> list[str]:
        with self._lock:
            return [status for p, status, _ in self.events if p == path]


@pytest.fixture
def watched(tmp_path: Path):
    root = tmp_path / "watched"
    root.mkdir()
    collector = Collector()
    monitor = RealtimeMonitor(
        [root],
        ["*.tmp"],
        tmp_path / "watcher.db",
        on_event=collector,
        debounce=0.1,
    )
    monitor.start()
    try:
        yield root, monitor, collector
    finally:
        monitor.stop()


def test_detects_new_modified_and_deleted(watched):
    root, monitor, collector = watched
    target = root / "note.txt"

    target.write_text("one")
    assert wait_for(lambda: "new" in collector.statuses_for(target))

    target.write_text("two, now a longer text")
    assert wait_for(lambda: "modified" in collector.statuses_for(target))

    target.unlink()
    assert wait_for(lambda: "deleted" in collector.statuses_for(target))

    status = monitor.status()
    assert status["running"] is True
    assert status["events_seen"] >= 3
    assert status["last_event"]["path"] == str(target)
    assert status["last_event"]["status"] == "deleted"


def test_excluded_files_are_ignored(watched):
    root, monitor, collector = watched
    ignored = root / "ignored.tmp"
    seen = root / "seen.txt"

    ignored.write_text("temporary")
    seen.write_text("real")

    assert wait_for(lambda: "new" in collector.statuses_for(seen))
    time.sleep(0.4)
    assert collector.statuses_for(ignored) == []


def test_burst_of_writes_is_coalesced(watched):
    root, monitor, collector = watched
    target = root / "burst.txt"

    for index in range(5):
        target.write_text("x" * (index + 1))

    assert wait_for(lambda: "new" in collector.statuses_for(target))
    time.sleep(0.4)
    assert collector.statuses_for(target).count("new") == 1


def test_files_in_new_subdirectory_are_found(watched):
    root, monitor, collector = watched
    sub = root / "sub"
    sub.mkdir()
    time.sleep(0.2)
    nested = sub / "inner.txt"
    nested.write_text("inside")

    assert wait_for(lambda: "new" in collector.statuses_for(nested))


def test_stop_is_idempotent(tmp_path: Path):
    root = tmp_path / "watched"
    root.mkdir()
    monitor = RealtimeMonitor([root], [], tmp_path / "watcher.db")

    assert monitor.is_running is False
    monitor.start()
    assert monitor.is_running is True

    monitor.stop()
    monitor.stop()

    assert monitor.is_running is False
    assert monitor.status()["running"] is False


def test_start_twice_does_not_duplicate_threads(tmp_path: Path):
    root = tmp_path / "watched"
    root.mkdir()
    monitor = RealtimeMonitor([root], [], tmp_path / "watcher.db")

    try:
        monitor.start()
        worker = monitor._worker
        monitor.start()
        assert monitor._worker is worker
    finally:
        monitor.stop()


def test_missing_root_does_not_crash(tmp_path: Path):
    monitor = RealtimeMonitor(
        [tmp_path / "does_not_exist"], [], tmp_path / "watcher.db"
    )
    monitor.start()
    try:
        assert monitor.is_running is True
        assert monitor.status()["events_seen"] == 0
    finally:
        monitor.stop()


def test_failing_callback_does_not_kill_worker(tmp_path: Path):
    root = tmp_path / "watched"
    root.mkdir()
    calls = []

    def broken(path, status, timestamp):
        calls.append(path)
        raise RuntimeError("callback failure")

    monitor = RealtimeMonitor(
        [root], [], tmp_path / "watcher.db", on_event=broken, debounce=0.1
    )
    monitor.start()
    try:
        first = root / "a.txt"
        first.write_text("a")
        assert wait_for(lambda: first in calls)

        second = root / "b.txt"
        second.write_text("b")
        assert wait_for(lambda: second in calls)
    finally:
        monitor.stop()

