import argparse
import sys
from pathlib import Path

from src.fim.config import DEFAULT_CONFIG_PATH, load_config, save_config
from src.fim.database import create_database
from src.fim.monitor import (
    STATUSES,
    get_event_history,
    get_file_statuses,
    get_status_counts,
    scan_integrity,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="fim", description="File Integrity Monitor")
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG_PATH,
        help="Path to config.yaml (default: ./config.yaml)",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    scan = sub.add_parser("scan", help="Scan all configured folders now")
    scan.add_argument("--full", action="store_true", help="Hash every file, even if size and time are unchanged")

    sub.add_parser("status", help="Show how many files are new/modified/deleted/unchanged")

    list_cmd = sub.add_parser("list", help="List tracked files")
    list_cmd.add_argument("--status", choices=STATUSES, help="Only show files with this status")

    history = sub.add_parser("history", help="Show the change history (newest first)")
    history.add_argument("--limit", type=int, default=None, help="Only show the latest N events")

    sub.add_parser("paths", help="Show the monitored folders")

    add_path = sub.add_parser("add-path", help="Add a folder to monitor")
    add_path.add_argument("path", type=Path)

    remove_path = sub.add_parser("remove-path", help="Stop monitoring a folder")
    remove_path.add_argument("path", type=Path)

    sub.add_parser("watch", help="Monitor all folders in real time (Ctrl+C to stop)")
    ui = sub.add_parser("ui", help="Start the web interface (default: http://127.0.0.1:5000)")
    ui.add_argument("--port", type=int, default=5000, help="Port for the web interface (default: 5000)")

    return parser


def _print_counts(stats: dict):
    print(f"Modified:  {stats['modified']}")
    print(f"Deleted:   {stats['deleted']}")
    print(f"New:       {stats['new']}")
    print(f"Unchanged: {stats['unchanged']}")


def _require_paths(config: dict) -> bool:
    if config["paths"]:
        return True
    print("No folders are configured yet.")
    print("Add one with:  python -m src.fim.cli add-path <folder>")
    return False


def _same_path(a: Path, b: Path) -> bool:
    return a.resolve() == b.resolve()


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    config = load_config(args.config)

    if args.command == "paths":
        if not config["paths"]:
            print("No folders configured.")
        for path in config["paths"]:
            print(path)
        return 0

    if args.command == "add-path":
        folder = args.path.expanduser()
        if not folder.is_dir():
            print(f"Not a folder: {folder}")
            return 1
        if any(_same_path(folder, existing) for existing in config["paths"]):
            print(f"Already monitored: {folder}")
            return 0
        config["paths"].append(folder.resolve())
        save_config(args.config, config)
        print(f"Added: {folder.resolve()}")
        return 0

    if args.command == "remove-path":
        remaining = [p for p in config["paths"] if not _same_path(p, args.path)]
        if len(remaining) == len(config["paths"]):
            print(f"Not in the list: {args.path}")
            return 1
        config["paths"] = remaining
        save_config(args.config, config)
        print(f"Removed: {args.path}")
        return 0

    if args.command == "ui":
        from src.fim.web.app import main as run_ui

        run_ui(["--config", str(args.config), "--port", str(args.port)])
        return 0

    if args.command == "watch":
        if not _require_paths(config):
            return 1
        from src.fim.watcher import run_forever

        def show(path, status, timestamp):
            print(f"[{timestamp}] [{status}] {path}")

        print("Real-time monitoring started. Press Ctrl+C to stop.")
        for path in config["paths"]:
            print(f"  watching: {path}")
        run_forever(config["paths"], config["excludes"], config["database"], on_event=show)
        return 0

    connection = create_database(config["database"])

    try:
        if args.command == "scan":
            if not _require_paths(config):
                return 1

            stats = scan_integrity(
                connection,
                config["paths"],
                config["excludes"],
                full_hash=args.full or config["full_hash"],
                workers=config["workers"],
            )

            print("Scan completed.")
            for path in config["paths"]:
                print(f"Folder: {path}")
            print()
            _print_counts(stats)
            if stats.get("errors"):
                print(f"Unreadable: {stats['errors']} (skipped)")

        elif args.command == "status":
            print("FIM Status")
            print()
            _print_counts(get_status_counts(connection))

        elif args.command == "list":
            print("FIM Files")
            print()
            for path, status in get_file_statuses(connection):
                if args.status is None or status == args.status:
                    print(f"[{status}] {path}")

        elif args.command == "history":
            print("FIM History")
            print()
            for path, event_type, timestamp in get_event_history(connection, args.limit):
                print(f"[{timestamp}] [{event_type}] {path}")
    finally:
        connection.close()

    return 0


if __name__ == "__main__":
    sys.exit(main())

