import os
from pathlib import Path

import pytest

from src.fim.database import add_file, create_database
from src.fim.monitor import (
    accept_change,
    check_file,
    find_deleted_files,
    get_event_history,
    get_file_statuses,
    get_status_counts,
    mark_deleted_files,
    process_path,
    scan_integrity,
)


@pytest.fixture
def connection(tmp_path: Path):
    conn = create_database(tmp_path / "test.db")
    yield conn
    conn.close()


@pytest.fixture
def watched(tmp_path: Path) -> Path:
    folder = tmp_path / "watched"
    folder.mkdir()
    return folder


def status_of(connection, file_path: Path):
    row = connection.execute(
        "SELECT status FROM files WHERE path = ?", (str(file_path),)
    ).fetchone()
    return row[0] if row else None


def events_for(connection, file_path: Path):
    return [event for path, event, _ in get_event_history(connection) if path == str(file_path)]


def touch_content(file_path: Path, text: str):
    file_path.write_text(text)
    stat = file_path.stat()
    os.utime(file_path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))


def test_check_file_modified(tmp_path: Path, connection):
    test_file = tmp_path / "test.txt"
    test_file.write_text("Original")
    add_file(connection, test_file)

    test_file.write_text("Modified")

    assert check_file(connection, test_file) == "modified"


def test_find_deleted_files(tmp_path: Path, connection):
    test_file = tmp_path / "test.txt"
    test_file.write_text("Hello FIM!")
    add_file(connection, test_file)

    test_file.unlink()

    assert test_file in find_deleted_files(connection, tmp_path)


def test_mark_deleted_files(tmp_path: Path, connection):
    test_file = tmp_path / "test.txt"
    test_file.write_text("Hello FIM!")
    add_file(connection, test_file)

    test_file.unlink()
    mark_deleted_files(connection, tmp_path)

    assert status_of(connection, test_file) == "deleted"


def test_scan_integrity_modified(tmp_path: Path, connection):
    test_file = tmp_path / "test.txt"
    test_file.write_text("Original")
    add_file(connection, test_file)

    touch_content(test_file, "Modified")
    scan_integrity(connection, tmp_path)

    assert status_of(connection, test_file) == "modified"


def test_scan_integrity_new_file(tmp_path: Path, connection):
    old_file = tmp_path / "old.txt"
    old_file.write_text("Old")
    add_file(connection, old_file)

    new_file = tmp_path / "new.txt"
    new_file.write_text("New")

    stats = scan_integrity(connection, tmp_path)

    assert status_of(connection, new_file) == "new"
    assert stats["new"] == 1
    assert stats["unchanged"] == 1


def test_modification_is_reported_only_once(watched: Path, connection):
    test_file = watched / "a.txt"
    test_file.write_text("v1")
    scan_integrity(connection, watched)

    touch_content(test_file, "v2")
    first = scan_integrity(connection, watched)
    second = scan_integrity(connection, watched)

    assert first["modified"] == 1
    assert second["modified"] == 0
    assert second["unchanged"] == 1
    assert events_for(connection, test_file).count("modified") == 1
    assert status_of(connection, test_file) == "unchanged"


def test_deletion_is_reported_only_once(watched: Path, connection):
    test_file = watched / "a.txt"
    test_file.write_text("v1")
    scan_integrity(connection, watched)

    test_file.unlink()
    first = scan_integrity(connection, watched)
    second = scan_integrity(connection, watched)

    assert first["deleted"] == 1
    assert second["deleted"] == 0
    assert events_for(connection, test_file).count("deleted") == 1
    assert status_of(connection, test_file) == "deleted"


def test_restored_file_counts_as_new(watched: Path, connection):
    test_file = watched / "a.txt"
    test_file.write_text("v1")
    scan_integrity(connection, watched)
    test_file.unlink()
    scan_integrity(connection, watched)

    test_file.write_text("v1")
    stats = scan_integrity(connection, watched)

    assert stats["new"] == 1
    assert status_of(connection, test_file) == "new"


def test_deleted_check_ignores_files_outside_scanned_folder(tmp_path: Path, connection):
    folder_a = tmp_path / "a"
    folder_b = tmp_path / "b"
    folder_a.mkdir()
    folder_b.mkdir()
    (folder_a / "x.txt").write_text("x")
    (folder_b / "y.txt").write_text("y")
    scan_integrity(connection, [folder_a, folder_b])

    stats = scan_integrity(connection, folder_a)

    assert stats["deleted"] == 0
    assert status_of(connection, folder_b / "y.txt") != "deleted"


def test_same_content_new_mtime_is_not_a_modification(watched: Path, connection):
    test_file = watched / "a.txt"
    test_file.write_text("same")
    scan_integrity(connection, watched)

    touch_content(test_file, "same")
    stats = scan_integrity(connection, watched)

    assert stats["modified"] == 0
    assert stats["unchanged"] == 1


def test_multiple_folders(tmp_path: Path, connection):
    folders = []
    for name in ("one", "two", "three"):
        folder = tmp_path / name
        folder.mkdir()
        (folder / f"{name}.txt").write_text(name)
        folders.append(folder)

    stats = scan_integrity(connection, folders)

    assert stats["new"] == 3
    assert len(get_file_statuses(connection)) == 3


def test_overlapping_folders_do_not_double_count(watched: Path, connection):
    (watched / "sub").mkdir()
    (watched / "sub" / "f.txt").write_text("f")

    stats = scan_integrity(connection, [watched, watched / "sub"])

    assert stats["new"] == 1


def test_excluded_files_are_ignored(watched: Path, connection):
    (watched / "keep.txt").write_text("keep")
    (watched / "noise.log").write_text("noise")
    (watched / "cache").mkdir()
    (watched / "cache" / "inner.txt").write_text("inner")

    stats = scan_integrity(connection, watched, excludes=["*.log", "cache"])

    assert stats["new"] == 1
    assert [Path(p).name for p, _ in get_file_statuses(connection)] == ["keep.txt"]


def test_newly_excluded_file_is_not_reported_deleted(watched: Path, connection):
    (watched / "noise.log").write_text("noise")
    scan_integrity(connection, watched)

    stats = scan_integrity(connection, watched, excludes=["*.log"])

    assert stats["deleted"] == 0


def test_unchanged_files_are_not_read_again(watched: Path, connection, monkeypatch):
    for i in range(5):
        (watched / f"{i}.txt").write_text(str(i))
    scan_integrity(connection, watched)

    calls = []
    import src.fim.monitor as monitor

    real = monitor.calc_hash
    monkeypatch.setattr(monitor, "calc_hash", lambda p: calls.append(p) or real(p))

    scan_integrity(connection, watched)
    assert calls == []

    scan_integrity(connection, watched, full_hash=True)
    assert len(calls) == 5


def test_database_inside_watched_folder_is_ignored(tmp_path: Path, connection):
    (tmp_path / "real.txt").write_text("data")

    stats = scan_integrity(connection, tmp_path)

    assert stats["new"] == 1
    assert process_path(connection, tmp_path / "test.db") is None
    assert process_path(connection, tmp_path / "test.db-wal") is None


def test_process_path_new_modified_deleted(watched: Path, connection):
    test_file = watched / "live.txt"
    test_file.write_text("1")

    assert process_path(connection, test_file) == "new"
    assert process_path(connection, test_file) == "unchanged"

    test_file.write_text("22")
    assert process_path(connection, test_file) == "modified"

    test_file.unlink()
    assert process_path(connection, test_file) == "deleted"
    assert process_path(connection, test_file) is None
    assert events_for(connection, test_file) == ["deleted", "modified", "new"]


def test_process_path_ignores_excluded_folders_and_unknown(watched: Path, connection):
    (watched / "a.log").write_text("x")

    assert process_path(connection, watched / "a.log", excludes=["*.log"]) is None
    assert process_path(connection, watched) is None
    assert process_path(connection, watched / "never-existed.txt") is None


def test_accept_change(watched: Path, connection):
    test_file = watched / "a.txt"
    test_file.write_text("1")
    scan_integrity(connection, watched)
    touch_content(test_file, "2")
    scan_integrity(connection, watched)
    assert status_of(connection, test_file) == "modified"

    assert accept_change(connection, test_file) is True
    assert status_of(connection, test_file) == "unchanged"
    assert accept_change(connection, watched / "unknown.txt") is False

    test_file.unlink()
    scan_integrity(connection, watched)
    assert accept_change(connection, test_file) is False


def test_status_counts_and_history_order(watched: Path, connection):
    first = watched / "first.txt"
    first.write_text("1")
    scan_integrity(connection, watched)
    touch_content(first, "2")
    scan_integrity(connection, watched)

    counts = get_status_counts(connection)
    history = get_event_history(connection)

    assert set(counts) == {"new", "modified", "deleted", "unchanged"}
    assert counts["modified"] == 1
    assert [event for _, event, _ in history] == ["modified", "new"]
    assert len(get_event_history(connection, limit=1)) == 1

