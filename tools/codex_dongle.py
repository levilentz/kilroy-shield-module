"""Send a local Codex Stop event to the Kilroy dongle's USB serial port."""

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
import unicodedata

import serial
from serial.tools import list_ports


MAX_LABEL = 96  # Printable bytes accepted by the dongle.


def ascii_text(value):
    text = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    return " ".join(re.sub(r"[^ -~]", " ", text).split())


def fit_label(text):
    if len(text) <= MAX_LABEL:
        return text
    return text[:MAX_LABEL - 3].rstrip() + "..."


def thread_metadata(database, thread_id):
    # Read through SQLite so committed names in the live WAL are visible.
    uri = database.absolute().as_uri() + "?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=0.1)) as conn:
            columns = {row[1] for row in conn.execute("PRAGMA table_info(threads)")}
            fields = [field for field in ("name", "title", "history_mode", "first_user_message")
                      if field in columns]
            if fields:
                row = conn.execute(f"SELECT {', '.join(fields)} FROM threads WHERE id = ?",
                                   (thread_id,)).fetchone()
                if row:
                    return dict(zip(fields, row))
    except sqlite3.Error:
        pass
    return {}


def sidebar_title(thread_id):
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    db_dir = Path(os.environ.get("CODEX_SQLITE_HOME") or home)
    row = thread_metadata(db_dir / "state_5.sqlite", thread_id)
    paginated = row.get("history_mode") == "paginated"
    if paginated and row.get("name"):
        # This schema stores the current name independently of legacy titles.
        return row["name"]

    try:
        with (home / ".codex-global-state.json").open(encoding="utf-8") as stream:
            state = json.load(stream)
        title = state["thread-titles"]["titles"][thread_id]
        if isinstance(title, str) and title.strip():
            return title
    except (OSError, ValueError, KeyError, TypeError):
        pass

    if paginated:
        return ""

    title = (row.get("title") or "").strip()
    if title and title != (row.get("first_user_message") or "").strip():
        return title

    # The legacy index is append-only. The last matching rename wins.
    indexed = ""
    try:
        with (home / "session_index.jsonl").open("rb") as stream:
            for line in stream:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if isinstance(entry, dict) and entry.get("id") == thread_id:
                    name = entry.get("thread_name")
                    if isinstance(name, str) and name.strip():
                        indexed = name
    except OSError:
        pass
    return indexed


def session_label(event):
    thread_id = event.get("session_id")
    if thread_id:
        title = ascii_text(sidebar_title(thread_id))
        if title:
            return fit_label(title)
    directory = re.split(r"[/\\]", event.get("cwd", "").rstrip("/\\"))[-1]
    project = ascii_text(directory) or "Session"
    session = re.sub("[^a-zA-Z0-9]", "", event.get("session_id", ""))[-6:]
    if session:
        return f"{project[:15 - len(session)]}#{session}"
    return project[:16]


def find_dongle():
    matches = [
        port.device for port in list_ports.comports()
        if (port.vid, port.pid) == (0x1D50, 0x615E)
        and (port.product or "").casefold() == "kilroy keyboard"
    ]
    if len(matches) != 1:
        raise OSError(f"Found {len(matches)} Kilroy ports. Specify --port to select one.")
    return matches[0]


def send(port, seconds, label):
    packet = f"\nCDX1 {seconds:03d} {label}\n".encode("ascii")
    # Two local sessions can finish together. A port held briefly by another
    # sender (especially on Windows) should be available on the next attempt.
    for attempt in range(5):
        try:
            with serial.Serial(port, baudrate=115200, write_timeout=0.5) as dongle:
                dongle.write(packet)
                dongle.flush()
            return
        except serial.SerialException:
            if attempt == 4:
                raise
            time.sleep(0.08)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", help="serial device or COM port (default: detect Kilroy)")
    parser.add_argument("--seconds", type=int, default=15, help="display time, 1–300 (default: 15)")
    parser.add_argument("--test", metavar="LABEL", help="display a sample without starting Codex")
    args = parser.parse_args()
    if not 1 <= args.seconds <= 300:
        parser.error("--seconds must be between 1 and 300")

    try:
        if args.test is None:
            event = json.load(sys.stdin)
            if event.get("hook_event_name") != "Stop":
                print("{}")
                return 0
            label = session_label(event)
        else:
            label = fit_label(ascii_text(args.test)) or "Test session"
        send(args.port or find_dongle(), args.seconds, label)
    except (OSError, ValueError) as exc:
        print(f"Kilroy notification: {exc}", file=sys.stderr)
        if args.test is not None:
            return 1

    if args.test is None:
        # A missing USB device must never ask Codex to continue the turn.
        print("{}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
