from __future__ import annotations

import argparse
import csv
import io
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
from pathlib import Path
from urllib.parse import urlparse

from flask import (
    Flask,
    Response,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from src.fim.config import load_config, save_config
from src.fim.database import create_database
from src.fim.monitor import (
    accept_change,
    get_event_history,
    get_file_statuses,
    get_status_counts,
    scan_integrity,
)

STATUS_ORDER = ["new", "modified", "deleted", "unchanged"]
STATUS_LABELS = {
    "new": "Neu",
    "modified": "Geändert",
    "deleted": "Gelöscht",
    "unchanged": "Unverändert",
}
STATUS_HELP = {
    "new": "Dateien, die dazugekommen sind und noch nicht bestätigt wurden.",
    "modified": "Dateien, deren Inhalt sich verändert hat.",
    "deleted": "Dateien, die nicht mehr vorhanden sind.",
    "unchanged": "Dateien, die genau so sind wie beim letzten Stand.",
}
EVENT_LABELS = {
    "new": "Neu",
    "modified": "Geändert",
    "deleted": "Gelöscht",
}
ALLOWED_HOSTS = {"localhost", "127.0.0.1", "::1"}
MAX_ROWS = 2000
MAX_PATTERN_LENGTH = 200
DEFAULT_PORT = 5000


def _default_monitor_factory(roots, excludes, db_path):
    from src.fim.watcher import RealtimeMonitor

    return RealtimeMonitor(roots, excludes, db_path)


class AppState:

    def __init__(self, config_path: Path, monitor_factory):
        self.config_path = Path(config_path)
        self.monitor_factory = monitor_factory
        self.monitor = None
        self.scan_lock = threading.Lock()
        self.monitor_lock = threading.Lock()

    def load(self) -> dict:
        return load_config(self.config_path)

    def save(self, config: dict) -> None:
        save_config(self.config_path, config)

    def open_db(self, config: dict | None = None):
        config = config or self.load()
        return create_database(Path(config["database"]))

    def realtime_status(self) -> dict:
        status = {"running": False, "roots": [], "events_seen": 0, "last_event": None}
        monitor = self.monitor
        if monitor is None:
            return status
        try:
            status.update(dict(monitor.status()))
        except Exception:
            status["running"] = False
        return status

    def start_realtime(self) -> None:
        config = self.load()
        if not config["paths"]:
            raise ValueError("Es ist noch kein Ordner eingetragen.")
        with self.monitor_lock:
            self._stop_unlocked()
            monitor = self.monitor_factory(
                list(config["paths"]),
                list(config["excludes"]),
                Path(config["database"]),
            )
            monitor.start()
            self.monitor = monitor

    def stop_realtime(self) -> None:
        with self.monitor_lock:
            self._stop_unlocked()

    def _stop_unlocked(self) -> None:
        if self.monitor is not None:
            try:
                self.monitor.stop()
            finally:
                self.monitor = None

    def restart_realtime_if_running(self) -> bool:
        if not self.realtime_status()["running"]:
            return False
        try:
            self.start_realtime()
        except ValueError:
            self.stop_realtime()
            return False
        return True


def _state() -> AppState:
    return current_app.extensions["fim"]


def _same_origin() -> bool:
    origin = request.headers.get("Origin") or request.headers.get("Referer")
    if not origin:
        return True
    return urlparse(origin).netloc == request.host


def _clean_status(value: str | None) -> str | None:
    return value if value in STATUS_LABELS else None


def _csv_safe(value: str) -> str:
    if value and value[0] in "=+-@\t\r":
        return "'" + value
    return value


def _format_time(value: str | None) -> str:
    if not value:
        return ""
    text = str(value).replace("T", " ")
    return text.split(".")[0]


def create_app(
    config_path: Path = Path("config.yaml"),
    monitor_factory=None,
) -> Flask:
    app = Flask(__name__)
    app.config["SECRET_KEY"] = secrets.token_hex(32)
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.extensions["fim"] = AppState(config_path, monitor_factory or _default_monitor_factory)

    app.jinja_env.filters["fmt_time"] = _format_time

    @app.before_request
    def protect():
        host = urlparse("//" + request.host).hostname or ""
        if host.lower() not in ALLOWED_HOSTS:
            return _error("Diese Seite ist nur über localhost erreichbar.")
        if request.method == "POST":
            if not _same_origin():
                return _error("Die Anfrage kommt von einer fremden Seite und wurde abgelehnt.")
            sent = request.form.get("csrf_token", "")
            expected = session.get("csrf", "")
            if not expected or not secrets.compare_digest(sent, expected):
                return _error(
                    "Die Sicherheitsprüfung ist fehlgeschlagen. "
                    "Bitte lade die Seite neu und versuche es noch einmal."
                )
        return None

    @app.after_request
    def secure_headers(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'none'; frame-ancestors 'none'"
        )
        return response

    @app.context_processor
    def inject_globals():
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(32)
        return {
            "csrf_token": lambda: session["csrf"],
            "status_labels": STATUS_LABELS,
            "status_order": STATUS_ORDER,
            "event_labels": EVENT_LABELS,
        }

    def _error(message: str):
        return render_template("error.html", message=message), 400


    @app.get("/")
    def index():
        state = _state()
        config = state.load()
        conn = state.open_db(config)
        try:
            counts = get_status_counts(conn)
        finally:
            conn.close()
        total = sum(counts.get(key, 0) for key in STATUS_ORDER)
        issues = sum(counts.get(key, 0) for key in ("new", "modified", "deleted"))
        return render_template(
            "index.html",
            counts=counts,
            total=total,
            issues=issues,
            help=STATUS_HELP,
            has_paths=bool(config["paths"]),
            realtime=state.realtime_status(),
        )

    @app.post("/scan")
    def scan():
        state = _state()
        config = state.load()
        if not config["paths"]:
            flash("Bitte trage zuerst einen Ordner ein, der überwacht werden soll.", "warning")
            return redirect(url_for("folders"))
        if not state.scan_lock.acquire(blocking=False):
            flash("Es läuft bereits eine Prüfung. Bitte warte einen Moment.", "warning")
            return redirect(url_for("index"))
        try:
            missing = [str(path) for path in config["paths"] if not Path(path).is_dir()]
            conn = state.open_db(config)
            try:
                stats = scan_integrity(
                    conn,
                    list(config["paths"]),
                    config["excludes"],
                    config["full_hash"],
                    config["workers"],
                )
            finally:
                conn.close()
        except Exception as error:
            flash(f"Die Prüfung konnte nicht abgeschlossen werden: {error}", "danger")
            return redirect(url_for("index"))
        finally:
            state.scan_lock.release()
        if missing:
            flash(
                "Diese Ordner wurden nicht gefunden: " + ", ".join(missing),
                "warning",
            )
        found = stats["new"] + stats["modified"] + stats["deleted"]
        message = (
            f"Prüfung abgeschlossen: {stats['new']} neu, {stats['modified']} geändert, "
            f"{stats['deleted']} gelöscht, {stats['unchanged']} unverändert."
        )
        flash(message, "warning" if found else "success")
        return redirect(url_for("index"))

    @app.post("/realtime")
    def realtime():
        state = _state()
        action = request.form.get("action")
        if action == "start":
            try:
                state.start_realtime()
            except ValueError as error:
                flash(str(error), "warning")
                return redirect(url_for("folders"))
            except Exception as error:
                flash(f"Die Echtzeit-Überwachung konnte nicht gestartet werden: {error}", "danger")
            else:
                flash(
                    "Die Echtzeit-Überwachung ist jetzt an. Änderungen werden sofort erkannt.",
                    "success",
                )
        elif action == "stop":
            state.stop_realtime()
            flash("Die Echtzeit-Überwachung ist jetzt aus.", "success")
        else:
            flash("Diese Aktion kenne ich nicht.", "danger")
        return redirect(url_for("index"))


    @app.get("/folders")
    def folders():
        state = _state()
        config = state.load()
        entries = [
            {"path": str(path), "exists": _is_dir(Path(path))} for path in config["paths"]
        ]
        return render_template(
            "folders.html",
            entries=entries,
            excludes="\n".join(config["excludes"]),
        )

    def _register_folder(raw: str):
        state = _state()
        raw = raw.strip().strip('"')
        if not raw:
            flash("Bitte gib den Pfad eines Ordners ein.", "danger")
            return redirect(url_for("folders"))
        try:
            candidate = Path(raw).expanduser()
        except (ValueError, RuntimeError):
            flash("Dieser Pfad ist ungültig.", "danger")
            return redirect(url_for("folders"))
        if not candidate.is_absolute():
            flash(
                "Bitte gib den vollständigen Pfad an, zum Beispiel C:\\Dokumente\\Wichtig.",
                "danger",
            )
            return redirect(url_for("folders"))
        if not _is_dir(candidate):
            flash("Diesen Ordner gibt es nicht. Bitte prüfe den Pfad.", "danger")
            return redirect(url_for("folders"))
        try:
            candidate = candidate.resolve()
        except OSError:
            flash("Dieser Pfad konnte nicht gelesen werden.", "danger")
            return redirect(url_for("folders"))

        config = state.load()
        for existing in config["paths"]:
            existing = Path(existing)
            if existing == candidate:
                flash("Dieser Ordner wird schon überwacht.", "warning")
                return redirect(url_for("folders"))
            if existing in candidate.parents:
                flash(
                    f"Dieser Ordner liegt schon in „{existing}“ und wird dort mitüberwacht.",
                    "warning",
                )
                return redirect(url_for("folders"))
            if candidate in existing.parents:
                flash(
                    f"In diesem Ordner liegt schon „{existing}“. "
                    "Entferne diesen zuerst, wenn du den größeren Ordner überwachen willst.",
                    "warning",
                )
                return redirect(url_for("folders"))

        config["paths"] = list(config["paths"]) + [candidate]
        state.save(config)
        restarted = state.restart_realtime_if_running()
        flash(f"Der Ordner „{candidate}“ wird jetzt überwacht. Klicke auf „Jetzt prüfen“.", "success")
        if restarted:
            flash("Die Echtzeit-Überwachung wurde mit dem neuen Ordner neu gestartet.", "success")
        return redirect(url_for("folders"))

    @app.post("/folders/add")
    def add_folder():
        return _register_folder(request.form.get("path", ""))

    @app.post("/folders/pick")
    def pick_folder():
        picker = current_app.config.get("FOLDER_PICKER") or pick_folder_dialog
        try:
            chosen = picker()
        except Exception:
            flash(
                "Der Ordnerdialog konnte nicht geöffnet werden. Tippe den Pfad stattdessen ein.",
                "danger",
            )
            return redirect(url_for("folders"))
        if not chosen:
            flash("Es wurde kein Ordner ausgewählt.", "warning")
            return redirect(url_for("folders"))
        return _register_folder(chosen)

    @app.post("/folders/remove")
    def remove_folder():
        state = _state()
        target = request.form.get("path", "")
        config = state.load()
        kept = [path for path in config["paths"] if str(path) != target]
        if len(kept) == len(config["paths"]):
            flash("Dieser Ordner steht nicht in der Liste.", "warning")
            return redirect(url_for("folders"))
        config["paths"] = kept
        state.save(config)
        state.restart_realtime_if_running()
        flash(
            f"Der Ordner „{target}“ wird nicht mehr überwacht. Deine Dateien bleiben unverändert.",
            "success",
        )
        return redirect(url_for("folders"))

    @app.post("/folders/excludes")
    def save_excludes():
        state = _state()
        patterns: list[str] = []
        for line in request.form.get("excludes", "").splitlines():
            pattern = line.strip()
            if not pattern or pattern in patterns:
                continue
            if len(pattern) > MAX_PATTERN_LENGTH:
                flash("Ein Muster ist zu lang. Bitte kürze es.", "danger")
                return redirect(url_for("folders"))
            patterns.append(pattern)
        config = state.load()
        config["excludes"] = patterns
        state.save(config)
        state.restart_realtime_if_running()
        if patterns:
            flash(f"{len(patterns)} Ausschluss-Muster gespeichert.", "success")
        else:
            flash("Alle Ausschlüsse wurden entfernt. Es werden wieder alle Dateien geprüft.", "success")
        return redirect(url_for("folders"))


    @app.get("/files")
    def files():
        state = _state()
        status = _clean_status(request.args.get("status"))
        conn = state.open_db()
        try:
            rows = get_file_statuses(conn)
            counts = get_status_counts(conn)
        finally:
            conn.close()
        shown = [row for row in rows if status is None or row[1] == status]
        return render_template(
            "files.html",
            rows=shown[:MAX_ROWS],
            truncated=len(shown) > MAX_ROWS,
            total=len(shown),
            current=status,
            counts=counts,
            all_count=sum(counts.get(key, 0) for key in STATUS_ORDER),
        )

    @app.post("/files/accept")
    def accept_file():
        state = _state()
        status = _clean_status(request.form.get("status"))
        target = request.form.get("path", "")
        conn = state.open_db()
        try:
            ok = bool(target) and accept_change(conn, Path(target))
        finally:
            conn.close()
        if ok:
            flash("Die Datei gilt jetzt als in Ordnung (neuer Stand).", "success")
        else:
            flash("Diese Datei kann nicht übernommen werden (zum Beispiel weil sie gelöscht ist).", "warning")
        return redirect(url_for("files", status=status))

    @app.post("/files/accept-all")
    def accept_all():
        state = _state()
        status = _clean_status(request.form.get("status"))
        if status not in ("new", "modified"):
            flash("Alle übernehmen geht nur bei „Neu“ oder „Geändert“.", "warning")
            return redirect(url_for("files", status=status))
        conn = state.open_db()
        accepted = 0
        try:
            for path, row_status in get_file_statuses(conn):
                if row_status == status and accept_change(conn, Path(path)):
                    accepted += 1
        finally:
            conn.close()
        flash(f"{accepted} Dateien wurden als neuer Stand übernommen.", "success")
        return redirect(url_for("files", status=status))


    def _history(event_type: str | None):
        conn = _state().open_db()
        try:
            events = get_event_history(conn, None)
        finally:
            conn.close()
        return [e for e in events if event_type is None or e[1] == event_type]

    def _clean_event(value: str | None) -> str | None:
        return value if value in EVENT_LABELS else None

    @app.get("/history")
    def history():
        event_type = _clean_event(request.args.get("type"))
        events = _history(event_type)
        return render_template(
            "history.html",
            events=events[:MAX_ROWS],
            truncated=len(events) > MAX_ROWS,
            total=len(events),
            current=event_type,
        )

    @app.get("/history/export.json")
    def export_json():
        events = _history(_clean_event(request.args.get("type")))
        payload = [
            {"timestamp": timestamp, "event": event_type, "path": path}
            for path, event_type, timestamp in events
        ]
        return Response(
            json.dumps(payload, ensure_ascii=False, indent=2),
            mimetype="application/json",
            headers={"Content-Disposition": "attachment; filename=verlauf.json"},
        )

    @app.get("/history/export.csv")
    def export_csv():
        events = _history(_clean_event(request.args.get("type")))
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(["timestamp", "event", "path"])
        for path, event_type, timestamp in events:
            writer.writerow([_csv_safe(str(timestamp)), _csv_safe(str(event_type)), _csv_safe(str(path))])
        return Response(
            "\ufeff" + buffer.getvalue(),
            mimetype="text/csv",
            headers={"Content-Disposition": "attachment; filename=verlauf.csv"},
        )

    return app


FOLDER_DIALOG_SCRIPT = (
    "import tkinter as tk\n"
    "from tkinter import filedialog\n"
    "root = tk.Tk()\n"
    "root.withdraw()\n"
    "root.attributes('-topmost', True)\n"
    "print(filedialog.askdirectory(title='Ordner zum Überwachen auswählen', mustexist=True))\n"
)


def pick_folder_dialog() -> str:
    result = subprocess.run(
        [sys.executable, "-c", FOLDER_DIALOG_SCRIPT],
        capture_output=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        timeout=300,
        check=True,
    )
    return result.stdout.strip()


def _is_dir(path: Path) -> bool:
    try:
        return path.is_dir()
    except (OSError, ValueError):
        return False


def port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.5)
        if probe.connect_ex((host, port)) == 0:
            return True
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind((host, port))
        except OSError:
            return True
    return False


def find_free_port(start: int, attempts: int = 20) -> int | None:
    for port in range(start, min(start + attempts, 65536)):
        if not port_in_use(port):
            return port
    return None


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="python -m src.fim.web",
        description="Startet die Weboberfläche des File Integrity Monitors (nur lokal).",
    )
    parser.add_argument("--config", default="config.yaml", help="Pfad zur config.yaml")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Port (Standard: 5000)")
    args = parser.parse_args(argv)

    port = find_free_port(args.port)
    if port is None:
        raise SystemExit(
            f"Der Port {args.port} und die nächsten Ports sind belegt. "
            "Wähle einen anderen mit --port, zum Beispiel --port 8080."
        )
    if port != args.port:
        print(f"Port {args.port} ist belegt. Es wird Port {port} verwendet.")

    app = create_app(Path(args.config))
    print(f"File Integrity Monitor läuft auf http://127.0.0.1:{port}")
    print("Zum Beenden: Strg+C")
    app.run(host="127.0.0.1", port=port, debug=False)


if __name__ == "__main__":
    main()

