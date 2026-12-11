import socket
from pathlib import Path

import pytest

import src.fim.web.app as web_app
from src.fim.cli import main as cli_main


@pytest.fixture
def busy_port():
    holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    holder.bind(("127.0.0.1", 0))
    holder.listen()
    yield holder.getsockname()[1]
    holder.close()


def test_busy_port_is_detected(busy_port):
    assert web_app.port_in_use(busy_port) is True


def test_free_port_is_not_reported_busy():
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()

    assert web_app.port_in_use(port) is False


def test_find_free_port_skips_busy_port(busy_port):
    found = web_app.find_free_port(busy_port)

    assert found is not None
    assert found != busy_port
    assert web_app.port_in_use(found) is False


def test_main_moves_to_next_port_when_busy(busy_port, monkeypatch, tmp_path: Path, capsys):
    started = {}

    class FakeApp:
        def run(self, host, port, debug):
            started["host"] = host
            started["port"] = port

    monkeypatch.setattr(web_app, "create_app", lambda config_path: FakeApp())

    web_app.main(["--config", str(tmp_path / "config.yaml"), "--port", str(busy_port)])

    assert started["host"] == "127.0.0.1"
    assert started["port"] != busy_port
    assert "belegt" in capsys.readouterr().out


def test_main_stops_with_hint_when_no_port_is_free(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(web_app, "find_free_port", lambda start: None)

    with pytest.raises(SystemExit) as error:
        web_app.main(["--config", str(tmp_path / "config.yaml")])

    assert "--port" in str(error.value)


def test_cli_ui_passes_config_and_port(monkeypatch, tmp_path: Path):
    received = {}
    monkeypatch.setattr(web_app, "main", lambda argv=None: received.update(argv=argv))
    config_path = tmp_path / "config.yaml"

    result = cli_main(["--config", str(config_path), "ui", "--port", "8123"])

    assert result == 0
    assert received["argv"] == ["--config", str(config_path), "--port", "8123"]


def test_cli_ui_defaults_to_port_5000(monkeypatch, tmp_path: Path):
    received = {}
    monkeypatch.setattr(web_app, "main", lambda argv=None: received.update(argv=argv))

    cli_main(["--config", str(tmp_path / "config.yaml"), "ui"])

    assert received["argv"][-2:] == ["--port", "5000"]
