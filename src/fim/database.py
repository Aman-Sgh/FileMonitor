import os
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

from src.fim.hasher import calc_hash


class FileRecord(NamedTuple):
    id: int
    hash: str
    size: int
    mtime_ns: int | None
    status: str


def create_database(db_path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(db_path, timeout=30, check_same_thread=False)
    connection.execute("PRAGMA journal_mode=WAL")

    connection.execute("""
        CREATE TABLE IF NOT EXISTS files (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            path TEXT NOT NULL,
            hash TEXT NOT NULL,
            size INTEGER NOT NULL,
            created_at TEXT,
            modified_at TEXT,
            first_seen TEXT NOT NULL,
            last_checked TEXT NOT NULL,
            status TEXT NOT NULL,
            mtime_ns INTEGER
        )
    """)

    connection.execute("""
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            file_id INTEGER NOT NULL,
            event_type TEXT NOT NULL,
            old_hash TEXT,
            new_hash TEXT,
            timestamp TEXT NOT NULL,
            FOREIGN KEY (file_id) REFERENCES files (id)
        )
    """)

    columns = {row[1] for row in connection.execute("PRAGMA table_info(files)")}
    if "mtime_ns" not in columns:
        connection.execute("ALTER TABLE files ADD COLUMN mtime_ns INTEGER")

    try:
        connection.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_files_path ON files(path)")
    except sqlite3.DatabaseError:
        pass
    connection.execute("CREATE INDEX IF NOT EXISTS idx_events_time ON events(timestamp)")

    connection.commit()

    return connection


def _now() -> str:
    return datetime.now().isoformat()


def get_file(connection: sqlite3.Connection, file_path: Path) -> FileRecord | None:
    row = connection.execute(
        "SELECT id, hash, size, mtime_ns, status FROM files WHERE path = ?",
        (str(file_path),),
    ).fetchone()

    return FileRecord(*row) if row else None


def get_all_files(connection: sqlite3.Connection) -> dict[str, FileRecord]:
    rows = connection.execute(
        "SELECT path, id, hash, size, mtime_ns, status FROM files"
    ).fetchall()

    return {row[0]: FileRecord(*row[1:]) for row in rows}


def add_file(
    connection: sqlite3.Connection,
    file_path: Path,
    file_hash: str | None = None,
    file_stat: os.stat_result | None = None,
    status: str = "unchanged",
    commit: bool = True,
) -> int:
    file_path = Path(file_path)
    file_stat = file_stat or file_path.stat()
    file_hash = file_hash or calc_hash(file_path)

    existing = get_file(connection, file_path)
    if existing is not None:
        update_file(connection, file_path, file_hash, file_stat, status, commit=commit)
        return existing.id

    now = _now()
    created = getattr(file_stat, "st_birthtime", file_stat.st_ctime)

    cursor = connection.execute(
        """
        INSERT INTO files (
            path, hash, size, created_at, modified_at,
            first_seen, last_checked, status, mtime_ns
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            str(file_path),
            file_hash,
            file_stat.st_size,
            datetime.fromtimestamp(created).isoformat(),
            datetime.fromtimestamp(file_stat.st_mtime).isoformat(),
            now,
            now,
            status,
            file_stat.st_mtime_ns,
        ),
    )

    if commit:
        connection.commit()

    return cursor.lastrowid


def update_file(
    connection: sqlite3.Connection,
    file_path: Path,
    file_hash: str,
    file_stat: os.stat_result,
    status: str,
    commit: bool = True,
):
    connection.execute(
        """
        UPDATE files
        SET hash = ?, size = ?, modified_at = ?, mtime_ns = ?,
            last_checked = ?, status = ?
        WHERE path = ?
        """,
        (
            file_hash,
            file_stat.st_size,
            datetime.fromtimestamp(file_stat.st_mtime).isoformat(),
            file_stat.st_mtime_ns,
            _now(),
            status,
            str(file_path),
        ),
    )

    if commit:
        connection.commit()


def update_file_status(
    connection: sqlite3.Connection,
    file_path: Path,
    status: str,
    commit: bool = True,
):
    connection.execute(
        """
        UPDATE files
        SET status = ?, last_checked = ?
        WHERE path = ?
        """,
        (status, _now(), str(file_path)),
    )

    if commit:
        connection.commit()


def add_event(
    connection: sqlite3.Connection,
    file_path: Path,
    event_type: str,
    old_hash: str | None = None,
    new_hash: str | None = None,
    commit: bool = True,
):
    record = get_file(connection, file_path)

    if record is None:
        return

    connection.execute(
        """
        INSERT INTO events (file_id, event_type, old_hash, new_hash, timestamp)
        VALUES (?, ?, ?, ?, ?)
        """,
        (record.id, event_type, old_hash, new_hash, _now()),
    )

    if commit:
        connection.commit()

