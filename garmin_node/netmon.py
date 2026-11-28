"""Network monitor and red network LED (BCM GPIO27), v2.0.

Runs unprivileged. It never changes the network: the boot selector decides
between the saved hotspot and the jumper AP, and NetworkManager keeps
retrying the hotspot. This service only observes and reports:

* ``offline``      - not connected to the hotspot      -> red LED steady
* ``no-internet``  - on the hotspot, internet unreachable -> slow blink
* ``online``       - on the hotspot with internet        -> short pulse / 5 s
* ``ap``           - jumper AP mode                      -> double pulse / 5 s

The state is published to ``/run/garmin-node-network/state.json`` for the web
UI. The internet probe is a plain TCP connect to public anycast resolvers; no
data is sent.
"""
from __future__ import annotations

import json
import logging
import os
import signal
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from .status_led import NullLed, open_led

LOG = logging.getLogger("garmin_node.netmon")
RED_LINE_NAME = "GPIO27"
CONSUMER = "garmin-node-network"
NMCLI = "/usr/bin/nmcli"
WIFI_DEVICE = "wlan0"
SELECTOR_MODE_FILE = Path("/run/garmin-node/active-network-mode")
STATE_FILE = Path("/run/garmin-node-network/state.json")
PROBE_TARGETS = (("1.1.1.1", 443), ("8.8.8.8", 53), ("9.9.9.9", 443))
PROBE_TIMEOUT = 3.0
INTERVAL_ONLINE = 30.0
INTERVAL_OTHER = 10.0

PATTERNS: dict[str, tuple[tuple[bool, float], ...]] = {
    "offline": ((True, 5.0),),
    "no-internet": ((True, 1.0), (False, 1.0)),
    "online": ((True, 0.1), (False, 4.9)),
    "ap": ((True, 0.1), (False, 0.2), (True, 0.1), (False, 4.6)),
}


def selector_mode(path: Path = SELECTOR_MODE_FILE) -> str:
    """Return the boot-latched mode; anything unexpected means hotspot."""
    try:
        value = path.read_text(encoding="utf-8").strip()
    except OSError:
        return "hotspot"
    return "ap" if value == "ap" else "hotspot"


def hotspot_connection(run=subprocess.run) -> str | None:
    """Return the active garmin-wifi-* connection on wlan0, if any."""
    try:
        result = run(
            [NMCLI, "--terse", "--fields", "DEVICE,STATE,CONNECTION", "device", "status"],
            capture_output=True, text=True, timeout=10, check=False, shell=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    for raw in result.stdout.splitlines():
        device, _, rest = raw.partition(":")
        state, _, connection = rest.partition(":")
        if device == WIFI_DEVICE and state == "connected" and connection.startswith("garmin-wifi-"):
            return connection
    return None


def wifi_details(run=subprocess.run) -> dict:
    """SSID, signal (0-100) and IPv4 address of wlan0, read-only via nmcli."""
    details: dict = {"ssid": None, "signal": None, "address": None}
    try:
        wifi = run([NMCLI, "--terse", "--fields", "ACTIVE,SSID,SIGNAL", "device", "wifi", "list", "ifname", WIFI_DEVICE,
                    "--rescan", "no"], capture_output=True, text=True, timeout=10, check=False, shell=False)
        for raw in wifi.stdout.splitlines() if wifi.returncode == 0 else ():
            active, _, rest = raw.partition(":")
            ssid, _, signal = rest.rpartition(":")
            if active == "yes":
                details["ssid"] = ssid.replace("\\:", ":") or None
                details["signal"] = int(signal) if signal.isdigit() else None
                break
        device = run([NMCLI, "--terse", "--fields", "IP4.ADDRESS", "device", "show", WIFI_DEVICE],
                     capture_output=True, text=True, timeout=10, check=False, shell=False)
        for raw in device.stdout.splitlines() if device.returncode == 0 else ():
            _name, _, value = raw.partition(":")
            if value:
                details["address"] = value.split("/", 1)[0]
                break
    except (OSError, subprocess.TimeoutExpired):
        pass
    return details


def internet_reachable(connect=socket.create_connection, targets=PROBE_TARGETS) -> bool:
    for host, port in targets:
        try:
            connect((host, port), timeout=PROBE_TIMEOUT).close()
            return True
        except OSError:
            continue
    return False


def evaluate(mode: str, connection: str | None, reachable) -> str:
    if mode == "ap":
        return "ap"
    if connection is None:
        return "offline"
    return "online" if reachable() else "no-internet"


def publish(state: dict, path: Path = STATE_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".state.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle, sort_keys=True)
            handle.write("\n")
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def run_monitor(led, stop: threading.Event, *, mode_reader=selector_mode, connection_reader=hotspot_connection,
                reachable=internet_reachable, clock=time.time, state_file: Path = STATE_FILE,
                details_reader=wifi_details) -> None:
    current = None
    while not stop.is_set():
        mode = mode_reader()
        connection = None if mode == "ap" else connection_reader()
        status = evaluate(mode, connection, reachable)
        if status != current:
            LOG.info("network state: %s", status)
            led.sequence(PATTERNS[status])
            current = status
        try:
            publish({"mode": mode, "state": status, "connection": connection, "checked_at": int(clock()),
                     **details_reader()}, state_file)
        except OSError as exc:
            LOG.warning("cannot publish network state: %s", exc)
        stop.wait(INTERVAL_ONLINE if status in {"online", "ap"} else INTERVAL_OTHER)


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    stop = threading.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_args: stop.set())
    led = open_led(RED_LINE_NAME, CONSUMER)
    if isinstance(led, NullLed):
        LOG.warning("red LED unavailable; monitoring without LED")
    try:
        run_monitor(led, stop)
    finally:
        led.close()
    return 0
