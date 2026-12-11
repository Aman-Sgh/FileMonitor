import logging
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from src.fim.database import create_database
from src.fim.monitor import process_path
from src.fim.scanner import is_excluded

logger = logging.getLogger(__name__)

EventCallback = Callable[[Path, str, str], None]

_POLL_INTERVAL = 0.1


class _Handler(FileSystemEventHandler):

    def __init__(self, monitor: "RealtimeMonitor"):
        super().__init__()
        self._monitor = monitor

    def on_created(self, event):
        self._monitor._queue(event.src_path, event.is_directory)

    def on_modified(self, event):
        if not event.is_directory:
            self._monitor._queue(event.src_path, False)

    def on_deleted(self, event):
        self._monitor._queue(event.src_path, event.is_directory)

    def on_moved(self, event):
        self._monitor._queue(event.src_path, event.is_directory)
        self._monitor._queue(event.dest_path, event.is_directory)


class RealtimeMonitor:
    def __init__(
        self,
        roots: Iterable[Path],
        excludes: Iterable[str],
        db_path: Path,
        on_event: EventCallback | None = None,
        debounce: float = 0.5,
    ):
        self.roots = [Path(root) for root in roots]
        self.excludes = list(excludes)
        self.db_path = Path(db_path)
        self.on_event = on_event
        self.debounce = debounce

        self._observer: Observer | None = None
        self._worker: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._cond = threading.Condition()
        self._pending: dict[Path, tuple[float, bool]] = {}
        self._lock = threading.Lock()
        self._events_seen = 0
        self._last_event: dict | None = None
        self._running = False


    @property
    def is_running(self) -> bool:
        return self._running

    def start(self) -> None:
        with self._lock:
            if self._running:
                return
            self._stop_event.clear()
            self._pending.clear()

            self._worker = threading.Thread(
                target=self._work, name="fim-watcher-worker", daemon=True
            )
            self._worker.start()

            observer = Observer()
            handler = _Handler(self)
            for root in self.roots:
                if root.is_dir():
                    observer.schedule(handler, str(root), recursive=True)
                else:
                    logger.warning("Not watching %s: directory does not exist", root)
            observer.start()
            self._observer = observer
            self._running = True

    def stop(self) -> None:
        with self._lock:
            if not self._running:
                return
            self._running = False
            observer, worker = self._observer, self._worker
            self._observer = None
            self._worker = None

        self._stop_event.set()
        with self._cond:
            self._cond.notify_all()

        if observer is not None:
            observer.stop()
            observer.join(timeout=5)
        if worker is not None:
            worker.join(timeout=5)

    def status(self) -> dict:
        with self._lock:
            return {
                "running": self._running,
                "roots": [str(root) for root in self.roots],
                "events_seen": self._events_seen,
                "last_event": dict(self._last_event) if self._last_event else None,
            }


    def _queue(self, raw_path, is_directory: bool) -> None:
        try:
            path = Path(raw_path)
            if is_excluded(path, self.excludes):
                return
            with self._cond:
                self._pending[path] = (time.monotonic(), is_directory)
                self._cond.notify()
        except Exception:
            logger.exception("Could not queue event for %s", raw_path)

    def _take_due(self) -> list[tuple[Path, bool]]:
        now = time.monotonic()
        due = []
        for path, (stamp, is_dir) in list(self._pending.items()):
            if now - stamp >= self.debounce:
                due.append((path, is_dir))
                del self._pending[path]
        return due

    def _work(self) -> None:
        try:
            connection = create_database(self.db_path)
        except Exception:
            logger.exception("Watcher could not open the database")
            return

        try:
            while not self._stop_event.is_set():
                with self._cond:
                    due = self._take_due()
                    if not due:
                        self._cond.wait(timeout=_POLL_INTERVAL)
                        continue

                for path, is_dir in due:
                    if self._stop_event.is_set():
                        break
                    self._handle(connection, path, is_dir)
        finally:
            try:
                connection.close()
            except Exception:
                logger.exception("Could not close the watcher connection")

    def _handle(self, connection, path: Path, is_directory: bool) -> None:
        try:
            if is_directory or path.is_dir():
                self._handle_directory(connection, path)
            else:
                self._check(connection, path)
        except Exception:
            logger.exception("Error while handling %s", path)

    def _handle_directory(self, connection, directory: Path) -> None:
        if directory.is_dir():
            for child in directory.rglob("*"):
                if child.is_file() and not is_excluded(child, self.excludes):
                    self._check(connection, child)
            return

        prefix = str(directory)
        rows = connection.execute(
            "SELECT path FROM files WHERE path = ? OR path LIKE ? ESCAPE '\\'",
            (prefix, _like_prefix(prefix)),
        ).fetchall()
        for (tracked,) in rows:
            self._check(connection, Path(tracked))

    def _check(self, connection, path: Path) -> None:
        try:
            status = process_path(connection, path, self.excludes)
        except Exception:
            logger.exception("process_path failed for %s", path)
            return

        if status is None or status == "unchanged":
            return

        timestamp = datetime.now().isoformat()
        with self._lock:
            self._events_seen += 1
            self._last_event = {
                "path": str(path),
                "status": status,
                "timestamp": timestamp,
            }

        if self.on_event is not None:
            try:
                self.on_event(path, status, timestamp)
            except Exception:
                logger.exception("on_event callback failed for %s", path)


def _like_prefix(prefix: str) -> str:
    escaped = (
        prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    )
    separator = "\\\\" if "\\" in prefix else "/"
    return escaped.rstrip("\\/") + separator + "%"


def run_forever(
    roots: Iterable[Path],
    excludes: Iterable[str],
    db_path: Path,
    on_event: EventCallback | None = None,
) -> None:
    monitor = RealtimeMonitor(roots, excludes, db_path, on_event=on_event)
    monitor.start()
    try:
        while monitor.is_running:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        monitor.stop()

