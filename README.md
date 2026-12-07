# Codex notifications on the Kilroy dongle

When a local Codex turn finishes, the OLED wakes and a little Codex cloud dances above the chat name from the sidebar. After 15 seconds the overlay closes and ZMK resumes its usual display and idle behavior. A newer completion shows the next chat name and restarts the timer.

The hook looks up the finishing session’s saved title on every completion, so renames appear on the next turn. The OLED scrolls long names and can show up to 96 printable ASCII characters. The helper folds accents for the pixel font. If the local title is unavailable or contains no displayable text, it uses the project and a short session ID.

## Flash the dongle

If you installed the earlier notification build, flash the updated dongle UF2 and replace your installed copy of `codex_dongle.py`. Your existing hook registration works with the update.

Use the `kilroy_dongle_oled.uf2` built for the nice!nano v2 with the `kilroy_dongle dongle_display` shields. Double-tap reset on the dongle and copy the UF2 onto its bootloader drive. The keyboard halves can keep their current firmware. The dongle needs power while in use. For a wireless test, power it separately and connect it to the Codex computer as a Bluetooth keyboard.

The repository's **Build ZMK firmware** workflow also produces this UF2 in its `firmware` artifact when run on a branch containing the notification code.

## Set up the computer

Choose USB or Bluetooth on each computer. USB is the default for existing hooks.

### USB

Save `tools/codex_dongle.py` in a permanent location. On macOS or Linux, these commands install the helper and its serial driver library in a user-owned directory. Run them from the repository root.

```sh
mkdir -p "$HOME/.local/share/kilroy"
cp tools/codex_dongle.py "$HOME/.local/share/kilroy/"
python3 -m venv "$HOME/.local/share/kilroy/venv"
"$HOME/.local/share/kilroy/venv/bin/python" -m pip install pyserial==3.5
"$HOME/.local/share/kilroy/venv/bin/python" "$HOME/.local/share/kilroy/codex_dongle.py" --test "Hello Kilroy"
```

The test should wake the display and show the mascot. If detection fails, run the following command with the same Python interpreter and identify the port that appears when you plug in the dongle. Add `--port /dev/cu.usbmodem…`, `--port /dev/serial/by-id/…`, or `--port COM5` to both the test and the hook, using the actual device name. On Linux your user needs write access to that serial device.

```sh
"$HOME/.local/share/kilroy/venv/bin/python" -m serial.tools.list_ports -v
```

On Windows, create the virtual environment with `py -m venv`, use its `Scripts/python.exe` for the install and test commands, and specify the COM port if needed.

### Bluetooth

Flash the Bluetooth-capable dongle UF2 and install the matching helper. Select the target computer's ZMK Bluetooth profile, then pair or reconnect **kilroy keyboard** in that computer's Bluetooth settings. Before testing the hook, confirm you can type over Bluetooth. An existing pairing can be reused.

On macOS or Linux, run these commands from the repository root. Use Python 3.10 or newer for Bleak. An existing Kilroy virtual environment with that Python version can be reused.

```sh
mkdir -p "$HOME/.local/share/kilroy"
cp tools/codex_dongle.py "$HOME/.local/share/kilroy/"
python3 -m venv "$HOME/.local/share/kilroy/venv"
"$HOME/.local/share/kilroy/venv/bin/python" -m pip install bleak==3.1.0
"$HOME/.local/share/kilroy/venv/bin/python" "$HOME/.local/share/kilroy/codex_dongle.py" --bluetooth --test "Wireless Kilroy"
```

On Windows use the virtual environment's `Scripts/python.exe` for the same install and test. On macOS grant Bluetooth access to the app running the test or hook if prompted. On Linux the helper uses the connected keyboard's BlueZ GATT characteristic over the system D-Bus.

If the dongle types but the notification service is missing after flashing, reconnect the keyboard in OS Bluetooth settings and repeat the test. If multiple Kilroy dongles are connected, the helper prints their device IDs. Use `--bluetooth DEVICE_ID` to select one.

In the hook example below, append `--bluetooth` to the command and set `"timeout": 15` to allow time for Bluetooth access. Review the updated command in Codex. The `--seconds` option controls how long the notification stays on screen.

## Connect local Codex sessions

Register the command once as a user-level `Stop` hook in `~/.codex/hooks.json` (or `$CODEX_HOME/hooks.json`). Merge the entry into any existing hook groups. This example uses the macOS/Linux install location above.

```json
{
  "hooks": {
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "\"$HOME/.local/share/kilroy/venv/bin/python\" \"$HOME/.local/share/kilroy/codex_dongle.py\" --seconds 15",
            "timeout": 5
          }
        ]
      }
    ]
  }
}
```

On Windows use the two absolute Windows paths to the interpreter and script in the hook command. Set `--seconds` to any integer from 1 to 300. The setting takes effect on the host without reflashing the dongle.

Open `/hooks` in the CLI or **Settings → Hooks** in the desktop app and review and trust the command. Start a local turn in either client to test it. The hook sends only the display duration and the display label over the selected connection. A disconnected dongle skips the notification. A remotely hosted session needs a relay to the computer connected to the dongle. [Codex hook reference](https://developers.openai.com/codex/hooks)
