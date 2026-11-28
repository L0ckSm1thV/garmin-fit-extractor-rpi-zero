#!/usr/bin/env python3
"""Fixed, read-only C2B preflight gate for the staged Garmin Node package."""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys

ENVIRONMENT = Path("/etc/garmin-node/garmin-node.env")
AP_PROFILE = Path("/etc/NetworkManager/system-connections/garmin-work-ap.nmconnection")
RUNTIME = Path("/home/garmin-node/data/runtime")
DATABASE = RUNTIME / "garmin-node.db"
GPIO_DETECT = "/usr/local/lib/garmin-node/garmin-node-gpio-detect.py"
UNITS = (
    "garmin-node-boot-selector.service",
    "garmin-node-web.service",
    "garmin-node-importer.service",
    "garmin-node-notify.service",
    "garmin-node-notify.timer",
    "garmin-node-network.service",
)


def fail(message: str) -> int:
    print(f"C2B preflight failed: {message}", file=sys.stderr)
    return 1


def main() -> int:
    if not ENVIRONMENT.is_file():
        return fail(f"missing {ENVIRONMENT}")
    if not AP_PROFILE.is_file() or "id=garmin-work-ap" not in AP_PROFILE.read_text():
        return fail(f"missing or invalid {AP_PROFILE}")
    if not RUNTIME.is_dir():
        return fail(f"missing {RUNTIME}")
    if DATABASE.parent != RUNTIME:
        return fail("database layout changed")
    probe = subprocess.run([GPIO_DETECT], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if probe.returncode:
        return fail("GPIO5 name discovery did not return one exact line")
    for unit in UNITS:
        state = subprocess.run(
            ["/usr/bin/systemctl", "is-enabled", unit],
            check=False,
            capture_output=True,
            text=True,
        )
        if state.returncode != 0 or not state.stdout.strip().startswith("masked"):
            return fail(f"staging unit is not masked: {unit}")
    print("C2B preflight passed; no network or service state was changed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
