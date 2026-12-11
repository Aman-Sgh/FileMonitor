import hashlib
from pathlib import Path

CHUNK_SIZE = 1024 * 1024


def calc_hash(file_path: Path) -> str:
    sha256_hash = hashlib.sha256()

    with Path(file_path).open("rb") as f:
        for block in iter(lambda: f.read(CHUNK_SIZE), b""):
            sha256_hash.update(block)

    return sha256_hash.hexdigest()

