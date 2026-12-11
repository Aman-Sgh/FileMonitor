import fnmatch
import os
from collections.abc import Iterable, Iterator
from pathlib import Path


def _clean(excludes: Iterable[str]) -> list[str]:
    return [p.strip() for p in excludes if p and p.strip()]


def _matches(name: str, posix_path: str, patterns: list[str]) -> bool:
    return any(
        fnmatch.fnmatch(name, pattern) or fnmatch.fnmatch(posix_path, pattern)
        for pattern in patterns
    )


def is_excluded(path: Path, excludes: Iterable[str]) -> bool:
    patterns = _clean(excludes)
    if not patterns:
        return False

    path = Path(path)
    posix = path.as_posix()

    if any(fnmatch.fnmatch(part, pattern) for part in path.parts for pattern in patterns):
        return True

    return _matches(path.name, posix, patterns)


def walk_files(directory: Path, excludes: Iterable[str] = ()) -> Iterator[tuple[Path, os.stat_result]]:
    patterns = _clean(excludes)
    stack = [Path(directory)]

    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    path = Path(entry.path)
                    if patterns and _matches(entry.name, path.as_posix(), patterns):
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(path)
                        elif entry.is_file():
                            yield path, entry.stat()
                    except OSError:
                        continue
        except OSError:
            continue


def find_files(directory: Path, excludes: Iterable[str] = ()) -> list[Path]:
    return [path for path, _ in walk_files(directory, excludes)]


def scan_directory(directory: Path, connection, excludes: Iterable[str] = ()):
    from src.fim.database import add_file

    for file_path in find_files(directory, excludes):
        add_file(connection, file_path)

