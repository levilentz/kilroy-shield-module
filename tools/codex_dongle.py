"""Send a local Codex Stop event to the Kilroy dongle's display over USB or Bluetooth."""

import argparse
import asyncio
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
import unicodedata

BLE_SERVICE = "ab7ca930-7142-48ae-b15b-a482b571f31c"
BLE_NOTIFICATION = "ab7ca930-7142-48ae-b15b-a482b571f31d"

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
    from serial.tools import list_ports

    matches = [
        port.device for port in list_ports.comports()
        if (port.vid, port.pid) == (0x1D50, 0x615E)
        and (port.product or "").casefold() == "kilroy keyboard"
    ]
    if len(matches) != 1:
        raise OSError(f"Found {len(matches)} Kilroy ports. Specify --port to select one.")
    return matches[0]


def send_usb(port, value):
    import serial

    packet = b"\n" + value + b"\n"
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


async def write_bluez(device_path, value):
    # BlueZ Device1.Disconnect would also drop the keyboard. Write to the
    # already-connected characteristic and close only our own D-Bus client.
    from dbus_fast import BusType, Message, MessageType, Variant
    from dbus_fast.aio import MessageBus

    bus = MessageBus(bus_type=BusType.SYSTEM)
    try:
        await bus.connect()
        reply = await bus.call(Message(destination="org.bluez", path="/",
                                       interface="org.freedesktop.DBus.ObjectManager",
                                       member="GetManagedObjects"))
        if reply.message_type == MessageType.ERROR:
            raise OSError(f"BlueZ discovery failed: {reply.error_name}")
        for path, interfaces in reply.body[0].items():
            char = interfaces.get("org.bluez.GattCharacteristic1")
            if (path.startswith(device_path + "/") and char and
                    char["UUID"].value == BLE_NOTIFICATION):
                break
        else:
            raise OSError("Kilroy notification characteristic missing. Check the dongle firmware.")

        while True:
            reply = await bus.call(Message(
                destination="org.bluez", path=path, interface="org.bluez.GattCharacteristic1",
                member="WriteValue", signature="aya{sv}",
                body=[value, {"type": Variant("s", "reliable")}],
            ))
            if reply.message_type != MessageType.ERROR:
                return
            if reply.error_name != "org.bluez.Error.InProgress":
                raise OSError(f"BlueZ write failed: {reply.error_name} {reply.body}")
            await asyncio.sleep(0.08)
    finally:
        bus.disconnect()


async def send_bluetooth(address, value):
    from bleak import BleakAdapter, BleakClient
    from bleak.exc import BleakError

    try:
        adapter = await BleakAdapter.get()
        if address:
            devices = [d for d in await adapter.get_connected_devices()
                       if d.address.casefold() == address.casefold()]
        else:
            devices = await adapter.get_connected_devices([BLE_SERVICE])
            if not devices:
                # After a reflash the OS may still cache the old service list.
                devices = [d for d in await adapter.get_connected_devices()
                           if (d.name or "").casefold() == "kilroy keyboard"]
        if not devices:
            raise OSError("No connected Kilroy notification service. Check the firmware, "
                          "Bluetooth pairing and selected keyboard profile.")
        if len(devices) > 1:
            choices = ", ".join(d.address for d in devices)
            raise OSError(f"Select one connected dongle with --bluetooth ADDRESS: {choices}")
        device = devices[0]
        if sys.platform == "linux":
            await write_bluez(device.details["path"], value)
        else:
            async with BleakClient(device, services=[BLE_SERVICE]) as client:
                await client.write_gatt_char(BLE_NOTIFICATION, value, response=True)
    except BleakError as exc:
        raise OSError(str(exc)) from exc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    transport = parser.add_mutually_exclusive_group()
    transport.add_argument("--bluetooth", nargs="?", const="", metavar="ADDRESS",
                           help="use the connected Kilroy Bluetooth keyboard (optional device ID)")
    transport.add_argument("--port", help="serial device or COM port (default: detect Kilroy)")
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
        value = f"CDX1 {args.seconds:03d} {label}".encode("ascii")
        if args.bluetooth is None:
            send_usb(args.port or find_dongle(), value)
        else:
            try:
                asyncio.run(asyncio.wait_for(send_bluetooth(args.bluetooth, value), timeout=8))
            except asyncio.TimeoutError as exc:
                raise OSError("Timed out writing to the Bluetooth dongle.") from exc
    except (ImportError, OSError, ValueError) as exc:
        print(f"Kilroy notification: {exc}", file=sys.stderr)
        if args.test is not None:
            return 1

    if args.test is None:
        # A missing USB device must never ask Codex to continue the turn.
        print("{}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
