from pathlib import Path

from src.fim.config import load_config, save_config


def test_load_config(tmp_path: Path):
    config_file = tmp_path / "config.yaml"

    config_file.write_text(
        """
paths:
  - "C:\\\\FIM\\\\important"
  - "D:\\\\Other"
excludes:
  - "*.log"
interval: 30
""",
        encoding="utf-8",
    )

    config = load_config(config_file)

    assert config["paths"] == [Path("C:\\FIM\\important"), Path("D:\\Other")]
    assert config["excludes"] == ["*.log"]
    assert config["interval"] == 30
    assert config["full_hash"] is False
    assert config["workers"] == 4
    assert config["database"] == tmp_path.resolve() / "fim.db"


def test_missing_config_gives_defaults(tmp_path: Path):
    config = load_config(tmp_path / "does-not-exist.yaml")

    assert config["paths"] == []
    assert config["excludes"] == []


def test_old_config_format_still_loads(tmp_path: Path):
    config_file = tmp_path / "config.yaml"
    config_file.write_text(
        "paths:\n  - 'C:\\FIM'\nscan:\n  recursive: true\nhash:\n  algorithm: sha256\nlogging:\n  level: INFO\n",
        encoding="utf-8",
    )

    assert load_config(config_file)["paths"] == [Path("C:\\FIM")]


def test_save_and_reload_round_trip(tmp_path: Path):
    config_file = tmp_path / "config.yaml"
    config = load_config(config_file)
    config["paths"] = [tmp_path / "a", tmp_path / "b"]
    config["excludes"] = ["*.tmp"]
    config["full_hash"] = True

    save_config(config_file, config)
    reloaded = load_config(config_file)

    assert reloaded["paths"] == config["paths"]
    assert reloaded["excludes"] == ["*.tmp"]
    assert reloaded["full_hash"] is True

