# File Integrity Monitor

A file integrity monitor written in Python, developed and tested on Windows. It watches your folders and tells you when a file is added, changed or deleted, either after a scan or the moment it happens.

Every file gets a SHA-256 fingerprint. If a file stops matching its fingerprint, you see it. This is the same idea behind tools like Tripwire, AIDE and OSSEC, built as a small, readable Python project with a command line, real-time monitoring and a local web interface.

![Overview page of the web interface](docs/screenshots/overview.png)

## Features

- **Multiple folders:** monitor any number of folders, including subfolders
- **Real-time monitoring:** changes show up as they happen
- **Web interface:** dark pixel/terminal look, integrity bar, status cards and a "check now" button
- **Folder picker:** choose folders in the normal folder dialog instead of typing paths
- **Exclusions:** ignore files and folders with patterns like `*.log` or `.git`
- **History:** every change is logged and can be exported as JSON or CSV
- **Review workflow:** confirm changes per file or all at once
- **Command line:** scan, watch and report from scripts or a terminal

## Requirements

- Python 3.14 or newer

## Installation

```
git clone https://github.com/Aman-Sgh/FileMonitor.git
cd FileMonitor
python -m pip install -r requirements.txt
```

## Usage

### Web interface

```
python -m src.fim.cli ui
```

Open http://127.0.0.1:5000. The page is only reachable from your own computer. If port 5000 is already taken, the next free port is used and shown in the terminal. Pick one yourself with `python -m src.fim.cli ui --port 8080`.

1. **Ordner:** click "Ordner auswählen" and choose a folder to monitor
2. **Übersicht:** click "Jetzt prüfen" for the first scan. All files start as new; confirm them on the **Dateien** page
3. Turn on real-time monitoring to see changes immediately
4. **Verlauf** shows what changed and when

### Command line

```
python -m src.fim.cli add-path C:\Documents
python -m src.fim.cli scan
python -m src.fim.cli watch
python -m src.fim.cli status
python -m src.fim.cli list --status modified
python -m src.fim.cli history --limit 20
python -m src.fim.cli paths
python -m src.fim.cli remove-path C:\Documents
```

`scan --full` re-reads every file, even if its size and modification time are unchanged.

## Configuration

Settings are saved in `config.yaml` by the web interface and the `add-path` command. You can also edit the file by hand:

```yaml
paths:
  - "C:\\FIM\\important"
  - "D:\\Documents"

excludes:
  - "*.log"
  - ".git"

database: fim.db
full_hash: false
workers: 4
interval: 60
```

## How it works

- Every file is hashed with SHA-256 and stored with its size and modification time in a local SQLite database (WAL mode).
- A scan compares the current files with the stored state. Files with unchanged size and modification time are skipped, the rest is hashed in parallel by a thread pool. All results are written in a single transaction.
- Real-time monitoring uses the operating system's file events (watchdog). Bursts of events are debounced, so a single save is reported once.
- The command line and the web interface share the same database and settings.

## Engineering notes

- **Correct change tracking:** each change is logged exactly once and the stored hash is updated, so the next scan does not report it again. A deleted file is reported once; if it returns, it counts as new.
- **No self-monitoring:** the database files are never tracked, even inside a monitored folder. This avoids an endless change loop.
- **Safe scope:** deletion detection only covers files below the scanned folders, so scanning one folder never marks files from another as deleted.
- **Secure local web interface:** binds to `127.0.0.1` only, checks the Host header, uses CSRF tokens on every form and a strict Content-Security-Policy with no JavaScript. CSV exports are protected against spreadsheet formula injection.
- **Tested:** 77 automated tests (pytest) cover scanning, change detection, exclusions, multiple and overlapping folders, the real-time watcher with real file events, and the web interface.

## Good to know

- With `full_hash: false`, files with unchanged size and modification time are skipped to keep scans fast. Someone who changes a file and restores its modification time would not be noticed. Set `full_hash: true` for the strictest check.
- A file that was deleted and comes back is reported as new.
