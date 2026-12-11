import csv
import io
import json
import re
from pathlib import Path

import pytest
import yaml

from src.fim.config import load_config
from src.fim.database import create_database
from src.fim.monitor import get_status_counts
from src.fim.web.app import create_app


class FakeMonitor:

    instances: list["FakeMonitor"] = []

    def __init__(self, roots, excludes, db_path):
        self.roots = list(roots)
        self.excludes = list(excludes)
        self.db_path = db_path
        self.running = False
        FakeMonitor.instances.append(self)

    def start(self):
        self.running = True

    def stop(self):
        self.running = False

    @property
    def is_running(self):
        return self.running

    def status(self):
        return {
            "running": self.running,
            "roots": [str(root) for root in self.roots],
            "events_seen": 3,
            "last_event": None,
        }


@pytest.fixture
def setup(tmp_path: Path):
    FakeMonitor.instances.clear()
    watched = tmp_path / "watched"
    watched.mkdir()
    (watched / "a.txt").write_text("alpha")
    (watched / "b.txt").write_text("beta")

    config_path = tmp_path / "config.yaml"
    db_path = tmp_path / "fim.db"
    config_path.write_text(
        yaml.safe_dump(
            {"paths": [str(watched)], "excludes": [], "database": str(db_path)}
        ),
        encoding="utf-8",
    )
    app = create_app(config_path, monitor_factory=FakeMonitor)
    app.config["TESTING"] = True
    return app, app.test_client(), config_path, watched, db_path


def token(client, url="/"):
    html = client.get(url).get_data(as_text=True)
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert match, "kein CSRF-Token im Formular gefunden"
    return match.group(1)


def post(client, url, data=None, page="/", **kwargs):
    payload = dict(data or {})
    payload["csrf_token"] = token(client, page)
    return client.post(url, data=payload, **kwargs)


def counts(db_path: Path) -> dict:
    connection = create_database(db_path)
    try:
        return get_status_counts(connection)
    finally:
        connection.close()


def test_pages_render(setup):
    _, client, *_ = setup

    for url, heading in [
        ("/", "Übersicht"),
        ("/folders", "Ordner"),
        ("/files", "Dateien"),
        ("/history", "Verlauf"),
    ]:
        response = client.get(url)
        assert response.status_code == 200
        assert f"<h1>{heading}</h1>" in response.get_data(as_text=True)


def test_index_explains_what_to_do_without_folders(tmp_path: Path):
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.safe_dump({"paths": [], "database": str(tmp_path / "fim.db")}),
        encoding="utf-8",
    )
    client = create_app(config_path, monitor_factory=FakeMonitor).test_client()

    html = client.get("/").get_data(as_text=True)

    assert "Ordner hinzufügen" in html


def test_add_and_remove_folder(setup, tmp_path: Path):
    _, client, config_path, watched, _ = setup
    other = tmp_path / "other"
    other.mkdir()

    response = post(client, "/folders/add", {"path": str(other)}, "/folders", follow_redirects=True)

    assert "wird jetzt überwacht" in response.get_data(as_text=True)
    assert other.resolve() in load_config(config_path)["paths"]

    response = post(
        client, "/folders/remove", {"path": str(other.resolve())}, "/folders", follow_redirects=True
    )

    assert "nicht mehr überwacht" in response.get_data(as_text=True)
    assert load_config(config_path)["paths"] == [watched.resolve()]
    assert other.exists()


def test_invalid_folder_is_rejected(setup, tmp_path: Path):
    _, client, config_path, watched, _ = setup
    before = load_config(config_path)["paths"]
    a_file = watched / "a.txt"

    for bad in [str(tmp_path / "gibt-es-nicht"), str(a_file), "relativ/pfad", "   "]:
        response = post(client, "/folders/add", {"path": bad}, "/folders", follow_redirects=True)
        assert 'class="flash flash-danger"' in response.get_data(as_text=True)

    assert load_config(config_path)["paths"] == before


def test_pick_folder_adds_the_chosen_folder(setup, tmp_path: Path):
    app, client, config_path, _, _ = setup
    chosen = tmp_path / "chosen"
    chosen.mkdir()
    app.config["FOLDER_PICKER"] = lambda: str(chosen)

    response = post(client, "/folders/pick", page="/folders", follow_redirects=True)

    assert "wird jetzt überwacht" in response.get_data(as_text=True)
    assert chosen.resolve() in load_config(config_path)["paths"]


def test_pick_folder_cancelled_changes_nothing(setup):
    app, client, config_path, _, _ = setup
    before = load_config(config_path)["paths"]
    app.config["FOLDER_PICKER"] = lambda: ""

    response = post(client, "/folders/pick", page="/folders", follow_redirects=True)

    assert "kein Ordner ausgewählt" in response.get_data(as_text=True)
    assert load_config(config_path)["paths"] == before


def test_pick_folder_dialog_failure_points_to_typing(setup):
    app, client, *_ = setup

    def broken():
        raise RuntimeError("no display")

    app.config["FOLDER_PICKER"] = broken

    response = post(client, "/folders/pick", page="/folders", follow_redirects=True)

    html = response.get_data(as_text=True)
    assert 'class="flash flash-danger"' in html
    assert "Pfad stattdessen" in html or "Tippe den Pfad" in html


def test_pick_folder_requires_csrf_token(setup):
    _, client, *_ = setup

    response = client.post("/folders/pick", data={})

    assert response.status_code == 400


def test_index_shows_integrity_bar(setup):
    _, client, *_ = setup
    post(client, "/scan")

    html = client.get("/").get_data(as_text=True)

    assert html.count('class="seg') == 24
    assert "integrity-warn" in html


def test_duplicate_and_nested_folder_is_not_added_twice(setup):
    _, client, config_path, watched, _ = setup
    nested = watched / "sub"
    nested.mkdir()

    post(client, "/folders/add", {"path": str(watched)}, "/folders")
    post(client, "/folders/add", {"path": str(nested)}, "/folders")

    assert len(load_config(config_path)["paths"]) == 1


def test_excludes_are_saved(setup):
    _, client, config_path, *_ = setup

    post(client, "/folders/excludes", {"excludes": "*.log\n\n *.tmp \n*.log"}, "/folders")

    assert load_config(config_path)["excludes"] == ["*.log", "*.tmp"]
    assert "*.tmp" in client.get("/folders").get_data(as_text=True)


def test_scan_updates_counts(setup):
    _, client, _, watched, db_path = setup

    response = post(client, "/scan", follow_redirects=True)
    html = response.get_data(as_text=True)

    assert "Prüfung abgeschlossen" in html
    assert counts(db_path)["new"] == 2

    (watched / "a.txt").write_text("changed")
    (watched / "b.txt").unlink()
    post(client, "/scan")

    after = counts(db_path)
    assert after["modified"] == 1
    assert after["deleted"] == 1
    assert 'card-modified' in client.get("/").get_data(as_text=True)


def test_scan_without_folders_points_to_folders_page(tmp_path: Path):
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.safe_dump({"paths": [], "database": str(tmp_path / "fim.db")}),
        encoding="utf-8",
    )
    client = create_app(config_path, monitor_factory=FakeMonitor).test_client()

    response = post(client, "/scan", follow_redirects=True)

    assert "Bitte trage zuerst einen Ordner ein" in response.get_data(as_text=True)


def test_files_page_filters_and_accepts(setup):
    _, client, _, watched, db_path = setup
    post(client, "/scan")
    (watched / "a.txt").write_text("changed")
    post(client, "/scan")

    html = client.get("/files?status=modified").get_data(as_text=True)
    assert "a.txt" in html
    assert "b.txt" not in html

    post(client, "/files/accept", {"path": str(watched / "a.txt"), "status": "modified"}, "/files")
    post(client, "/scan")

    assert counts(db_path)["modified"] == 0


def test_unknown_filter_is_ignored(setup):
    _, client, *_ = setup

    assert client.get("/files?status=<script>").status_code == 200
    assert client.get("/history?type=<script>").status_code == 200


def test_paths_are_escaped(setup):
    _, client, _, watched, _ = setup
    (watched / "x&y.txt").write_text("odd")
    post(client, "/scan")

    html = client.get("/files").get_data(as_text=True)

    assert "x&amp;y.txt" in html
    assert "x&y.txt" not in html


def test_post_without_csrf_token_is_rejected(setup):
    _, client, _, _, db_path = setup
    client.get("/")

    response = client.post("/scan", data={})

    assert response.status_code == 400
    assert counts(db_path)["new"] == 0


def test_post_with_wrong_csrf_token_is_rejected(setup):
    _, client, *_ = setup
    client.get("/")

    assert client.post("/scan", data={"csrf_token": "falsch"}).status_code == 400


def test_cross_origin_post_is_rejected(setup):
    _, client, _, _, db_path = setup

    response = post(client, "/scan", headers={"Origin": "http://evil.example"})

    assert response.status_code == 400
    assert counts(db_path)["new"] == 0


def test_foreign_host_header_is_rejected(setup):
    _, client, *_ = setup

    response = client.get("/", headers={"Host": "evil.example"})

    assert response.status_code == 400


def test_security_headers_are_set(setup):
    _, client, *_ = setup

    response = client.get("/")

    assert "script-src 'none'" in response.headers["Content-Security-Policy"]
    assert response.headers["X-Frame-Options"] == "DENY"


def test_realtime_toggle(setup):
    _, client, *_ = setup

    html = post(client, "/realtime", {"action": "start"}, follow_redirects=True).get_data(as_text=True)

    assert "Echtzeit-Überwachung ist jetzt an" in html
    assert FakeMonitor.instances[-1].running
    assert "pill-on" in html

    html = post(client, "/realtime", {"action": "stop"}, follow_redirects=True).get_data(as_text=True)

    assert "jetzt aus" in html
    assert not FakeMonitor.instances[-1].running


def test_realtime_restarts_when_folders_change(setup, tmp_path: Path):
    _, client, *_ = setup
    other = tmp_path / "other"
    other.mkdir()
    post(client, "/realtime", {"action": "start"})

    post(client, "/folders/add", {"path": str(other)}, "/folders")

    latest = FakeMonitor.instances[-1]
    assert latest.running
    assert other.resolve() in latest.roots


def test_realtime_needs_a_folder(tmp_path: Path):
    FakeMonitor.instances.clear()
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.safe_dump({"paths": [], "database": str(tmp_path / "fim.db")}),
        encoding="utf-8",
    )
    client = create_app(config_path, monitor_factory=FakeMonitor).test_client()

    response = post(client, "/realtime", {"action": "start"}, follow_redirects=True)

    assert "noch kein Ordner" in response.get_data(as_text=True)
    assert not FakeMonitor.instances


def test_history_exports(setup):
    _, client, _, watched, _ = setup
    post(client, "/scan")
    (watched / "a.txt").write_text("changed")
    post(client, "/scan")

    response = client.get("/history/export.json")
    data = json.loads(response.get_data(as_text=True))

    assert response.mimetype == "application/json"
    assert "attachment" in response.headers["Content-Disposition"]
    assert {entry["event"] for entry in data} >= {"new", "modified"}
    assert set(data[0]) == {"timestamp", "event", "path"}

    only_modified = json.loads(client.get("/history/export.json?type=modified").get_data(as_text=True))
    assert only_modified and all(entry["event"] == "modified" for entry in only_modified)

    response = client.get("/history/export.csv")
    rows = list(csv.reader(io.StringIO(response.get_data(as_text=True).lstrip("\ufeff"))))

    assert response.mimetype == "text/csv"
    assert rows[0] == ["timestamp", "event", "path"]
    assert len(rows) == len(data) + 1


def test_csv_export_neutralises_formulas(setup):
    _, client, _, watched, _ = setup
    (watched / "=cmd.txt").write_text("x")
    post(client, "/scan")

    text = client.get("/history/export.csv").get_data(as_text=True)

    assert "=cmd.txt" in text
    assert not re.search(r"(^|,)=cmd", text, re.MULTILINE)

