"""Bluetooth status/control adapter; no PIN is passed on command lines or logged."""
from __future__ import annotations
import subprocess

class BluetoothController:
    def status(self) -> dict[str, bool]:
        result = subprocess.run(["/usr/bin/bluetoothctl", "show"], capture_output=True, text=True, timeout=5, check=False)
        text = result.stdout
        return {"available": result.returncode == 0, "powered": "Powered: yes" in text, "discoverable": "Discoverable: yes" in text}

    def set_powered(self, enabled: bool) -> None:
        # Boolean is controlled internally; no external device identifier/PIN reaches argv.
        subprocess.run(["/usr/bin/bluetoothctl", "power", "on" if enabled else "off"], check=True, timeout=10, capture_output=True)
