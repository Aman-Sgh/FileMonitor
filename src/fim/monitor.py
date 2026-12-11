import os
import sqlite3
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from src.fim.database import (
    add_event,
    add_file,
    get_all_files,
    get_file,
    update_file,
    update_file_status,
)
from src.fim.hasher import calc_hash
from src.fim.scanner import find_files, is_excluded, walk_files

STATUSES = ("new", "modified", "deleted", "unchanged")


def _normalize_roots(roots) -> list[Path]:
    if isinstance(roots, (str, Path)):
        roots = [roots]
    return [Path(root).resolve() for root in roots]


def _is_under(path: Path, roots: list[Path]) -> bool:
    return any(path.is_relative_to(root) for root in roots)


def _own_database_files(connection: sqlite3.Connection) -> set[str]:
    own: set[str] = set()

    for _, _, db_file in connection.execute("PRAGMA database_list").fetchall():
        if not db_file:
            continue
        base = str(Path(db_file).resolve())
        for suffix in ("", "-wal", "-shm", "-journal"):
            own.add(os.path.normcase(base + suffix))

    return own


def check_file(connection: sqlite3.Connection, file_path: Path) -> str:
    record = get_file(connection, file_path)

    if record is None or record.status == "deleted":
        return "new"

    if calc_hash(file_path) != record.hash:
        return "modified"

    return "unchanged"


def get_tracked_files(connection: sqlite3.Connection) -> set[Path]:
    result = connection.execute(
        "SELECT path FROM files WHERE status != 'deleted'"
    ).fetchall()

    return {Path(row[0]) for row in result}


def get_current_files(roots, excludes: Iterable[str] = ()) -> set[Path]:
    files = set()
    for root in _normalize_roots(roots):
        files.update(find_files(root, excludes))
    return files


def find_deleted_files(connection: sqlite3.Connection, roots, excludes: Iterable[str] = ()) -> set[Path]:
    roots = _normalize_roots(roots)

    return {
        path
        for path in get_tracked_files(connection)
        if _is_under(path, roots) and not path.exists()
    }


def mark_deleted_files(connection: sqlite3.Connection, roots, excludes: Iterable[str] = ()) -> int:
    deleted_files = find_deleted_files(connection, roots, excludes)

    for file_path in deleted_files:
        _record_deleted(connection, file_path, get_file(connection, file_path), commit=False)

    connection.commit()
    return len(deleted_files)


def _record_deleted(connection, file_path: Path, record, commit: bool = True):
    add_event(connection, file_path, "deleted", record.hash, None, commit=False)
    update_file_status(connection, file_path, "deleted", commit=False)
    if commit:
        connection.commit()


def _hash_item(item):
    path, file_stat = item
    try:
        return path, file_stat, calc_hash(path)
    except OSError:
        return path, file_stat, None


def scan_integrity(
    connection: sqlite3.Connection,
    roots,
    excludes: Iterable[str] = (),
    full_hash: bool = False,
    workers: int = 4,
) -> dict:
    roots = _normalize_roots(roots)
    known = get_all_files(connection)
    own_files = _own_database_files(connection)
    seen: set[str] = set()
    stats = {"new": 0, "modified": 0, "deleted": 0, "unchanged": 0, "errors": 0}
    to_hash = []

    for root in roots:
        for path, file_stat in walk_files(root, excludes):
            key = str(path)
            if key in seen or os.path.normcase(key) in own_files:
                continue

            seen.add(key)

            record = known.get(key)
            unchanged_metadata = (
                record is not None
                and record.status != "deleted"
                and not full_hash
                and record.size == file_stat.st_size
                and record.mtime_ns == file_stat.st_mtime_ns
            )

            if unchanged_metadata:
                stats["unchanged"] += 1
                if record.status != "unchanged":
                    update_file_status(connection, path, "unchanged", commit=False)
            else:
                to_hash.append((path, file_stat))

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        hashed = list(pool.map(_hash_item, to_hash))

    for path, file_stat, new_hash in hashed:
        if new_hash is None:
            stats["errors"] += 1
            continue

        record = known.get(str(path))

        if record is None:
            add_file(connection, path, new_hash, file_stat, "new", commit=False)
            add_event(connection, path, "new", None, new_hash, commit=False)
            stats["new"] += 1

        elif record.status == "deleted":
            update_file(connection, path, new_hash, file_stat, "new", commit=False)
            add_event(connection, path, "new", record.hash, new_hash, commit=False)
            stats["new"] += 1

        elif new_hash != record.hash:
            add_event(connection, path, "modified", record.hash, new_hash, commit=False)
            update_file(connection, path, new_hash, file_stat, "modified", commit=False)
            stats["modified"] += 1

        else:
            update_file(connection, path, new_hash, file_stat, "unchanged", commit=False)
            stats["unchanged"] += 1

    for key, record in known.items():
        if key in seen or record.status == "deleted":
            continue
        path = Path(key)
        if not _is_under(path, roots) or path.exists():
            continue
        _record_deleted(connection, path, record, commit=False)
        stats["deleted"] += 1

    connection.commit()

    return stats


def process_path(connection: sqlite3.Connection, file_path: Path, excludes: Iterable[str] = ()) -> str | None:
    path = Path(file_path).resolve()

    if is_excluded(path, excludes) or os.path.normcase(str(path)) in _own_database_files(connection):
        return None

    record = get_file(connection, path)

    if not path.exists():
        if record is None or record.status == "deleted":
            return None
        _record_deleted(connection, path, record)
        return "deleted"

    if path.is_dir():
        return None

    try:
        file_stat = path.stat()
        new_hash = calc_hash(path)
    except OSError:
        return None

    if record is None:
        add_file(connection, path, new_hash, file_stat, "new", commit=False)
        add_event(connection, path, "new", None, new_hash, commit=False)
        connection.commit()
        return "new"

    if record.status == "deleted":
        update_file(connection, path, new_hash, file_stat, "new", commit=False)
        add_event(connection, path, "new", record.hash, new_hash, commit=False)
        connection.commit()
        return "new"

    if new_hash != record.hash:
        add_event(connection, path, "modified", record.hash, new_hash, commit=False)
        update_file(connection, path, new_hash, file_stat, "modified", commit=False)
        connection.commit()
        return "modified"

    update_file(connection, path, new_hash, file_stat, record.status, commit=True)
    return "unchanged"


def accept_change(connection: sqlite3.Connection, file_path: Path) -> bool:
    path = Path(file_path).resolve()
    record = get_file(connection, path)

    if record is None or record.status == "deleted":
        return False

    update_file_status(connection, path, "unchanged")
    return True


def get_status_counts(connection: sqlite3.Connection) -> dict:
    result = connection.execute(
        """
        SELECT status, COUNT(*)
        FROM files
        GROUP BY status
        """
    ).fetchall()

    counts = {status: 0 for status in STATUSES}

    for status, count in result:
        counts[status] = count

    return counts


def get_file_statuses(connection: sqlite3.Connection) -> list[tuple[str, str]]:
    return connection.execute(
        """
        SELECT path, status
        FROM files
        ORDER BY path
        """
    ).fetchall()


def get_event_history(connection: sqlite3.Connection, limit: int | None = None) -> list[tuple[str, str, str]]:
    query = """
        SELECT files.path, events.event_type, events.timestamp
        FROM events
        JOIN files ON events.file_id = files.id
        ORDER BY events.timestamp DESC, events.id DESC
    """
    params: tuple = ()

    if limit is not None:
        query += " LIMIT ?"
        params = (int(limit),)

    return connection.execute(query, params).fetchall()

