from pathlib import Path

from src.fim.database import create_database
from src.fim.scanner import find_files, is_excluded, scan_directory, walk_files


def test_find_files(tmp_path: Path):
    (tmp_path / "file1.txt").write_text("File 1")
    (tmp_path / "file2.txt").write_text("File 2")

    subfolder = tmp_path / "subfolder"
    subfolder.mkdir()
    (subfolder / "file3.txt").write_text("File 3")

    assert len(find_files(tmp_path)) == 3


def test_find_files_with_excludes(tmp_path: Path):
    (tmp_path / "keep.txt").write_text("k")
    (tmp_path / "skip.log").write_text("s")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("c")

    found = {p.name for p in find_files(tmp_path, ["*.log", ".git"])}

    assert found == {"keep.txt"}


def test_walk_files_returns_stat(tmp_path: Path):
    (tmp_path / "a.txt").write_text("hello")

    ((path, stat),) = list(walk_files(tmp_path))

    assert path.name == "a.txt"
    assert stat.st_size == 5


def test_walk_files_missing_folder_is_empty(tmp_path: Path):
    assert list(walk_files(tmp_path / "nope")) == []


def test_is_excluded():
    assert is_excluded(Path("/data/app/debug.log"), ["*.log"])
    assert is_excluded(Path("/data/node_modules/x/index.js"), ["node_modules"])
    assert not is_excluded(Path("/data/app/main.py"), ["*.log", "node_modules"])
    assert not is_excluded(Path("/data/app/main.py"), [])
    assert not is_excluded(Path("/data/app/main.py"), ["", "  "])


def test_file_metadata(tmp_path: Path):
    test_file = tmp_path / "test_file.txt"
    test_file.write_text("Hello, World!")

    stat = test_file.stat()

    assert stat.st_size > 0
    assert stat.st_mtime > 0


def test_scan_directory(tmp_path: Path):
    scan_dir = tmp_path / "scan"
    scan_dir.mkdir()
    file_1 = scan_dir / "file1.txt"
    file_2 = scan_dir / "file2.txt"
    file_1.write_text("File 1")
    file_2.write_text("File 2")

    connection = create_database(tmp_path / "test.db")

    scan_directory(scan_dir, connection)

    result = connection.execute("SELECT path FROM files").fetchall()

    assert len(result) == 2
    assert (str(file_1),) in result
    assert (str(file_2),) in result

    connection.close()

