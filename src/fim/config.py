from pathlib import Path

import yaml

DEFAULT_CONFIG_PATH = Path("config.yaml")

DEFAULT_DATABASE = "fim.db"
DEFAULT_INTERVAL = 60
DEFAULT_WORKERS = 4


def _as_list(value) -> list:
    if value is None:
        return []
    if isinstance(value, (str, Path)):
        return [value]
    return list(value)


def load_config(config_path: Path = DEFAULT_CONFIG_PATH) -> dict:
    config_path = Path(config_path)
    raw = {}

    if config_path.exists():
        with config_path.open("r", encoding="utf-8") as file:
            raw = yaml.safe_load(file) or {}

    if not isinstance(raw, dict):
        raise ValueError(f"{config_path} must contain a YAML mapping")

    base_dir = config_path.resolve().parent

    database = Path(str(raw.get("database") or DEFAULT_DATABASE))
    if not database.is_absolute():
        database = base_dir / database

    try:
        interval = max(1, int(raw.get("interval", DEFAULT_INTERVAL)))
        workers = max(1, int(raw.get("workers", DEFAULT_WORKERS)))
    except (TypeError, ValueError) as error:
        raise ValueError(f"Invalid number in {config_path}: {error}") from error

    return {
        "paths": [Path(str(p)) for p in _as_list(raw.get("paths")) if str(p).strip()],
        "excludes": [str(p).strip() for p in _as_list(raw.get("excludes")) if str(p).strip()],
        "database": database,
        "interval": interval,
        "full_hash": bool(raw.get("full_hash", False)),
        "workers": workers,
    }


def save_config(config_path: Path, config: dict) -> None:
    data = {
        "paths": [str(p) for p in config.get("paths", [])],
        "excludes": [str(p) for p in config.get("excludes", [])],
        "database": str(config.get("database", DEFAULT_DATABASE)),
        "interval": int(config.get("interval", DEFAULT_INTERVAL)),
        "full_hash": bool(config.get("full_hash", False)),
        "workers": int(config.get("workers", DEFAULT_WORKERS)),
    }

    with Path(config_path).open("w", encoding="utf-8") as file:
        yaml.safe_dump(data, file, sort_keys=False, allow_unicode=True)

