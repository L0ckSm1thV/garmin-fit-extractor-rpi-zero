#!/usr/bin/env python3
"""Root-only, boot-latched network selector for Garmin Node (v2.0).

The selector is the only component permitted to choose between the two network
roles. It finds a single exact GPIO5 kernel line name, waits 500 ms and samples
the pull-up input three times:

* no jumper (stable HIGH), unstable input or any GPIO error -> ``hotspot``:
  the node never radiates its own AP; NetworkManager keeps autoconnecting the
  saved ``garmin-wifi-*`` hotspot profile for as long as it takes;
* jumper to ground (stable LOW) -> ``ap``: wlan0 autoconnect is switched off
  for this boot only and the ``garmin-work-ap`` profile is brought up.

It writes a boot-latched state contract below /run, never accepts requests and
executes only fixed argument-vector commands.
"""
from __future__ import annotations

import glob
import grp
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Callable

GPIO5_LINE_NAME = "GPIO5"
NMCLI = "/usr/bin/nmcli"
NM_TIMEOUT_SECONDS = 45
RUNTIME_DIR = Path("/run/garmin-node")
RUNTIME_GROUP = "garmin-node"
AP_PROFILE = "garmin-work-ap"
WIFI_DEVICE = "wlan0"
WEB_PORT = 8088
# Addresses on which the web UI may be reached: loopback (tailscale serve),
# the USB service link and the jumper AP. The app enforces the same list.
WEB_LOCAL_ADDRESSES = ("127.0.0.1", "10.55.0.1", "192.168.50.1")
WIFI_PROFILE_PATTERN = re.compile(r"garmin-wifi-[A-Za-z0-9_-]+\Z")


def gpiochip_paths() -> list[str]:
    """Return every gpiochip path in stable order without opening a line."""
    return sorted(glob.glob("/dev/gpiochip*"))


def _line_count(chip) -> int:
    """Support both libgpiod v2 information objects and v1 chip methods."""
    get_info = getattr(chip, "get_info", None)
    if get_info is not None:
        return int(get_info().num_lines)
    count = getattr(chip, "num_lines")
    return int(count() if callable(count) else count)


def _line_name(chip, offset: int) -> str | None:
    get_line_info = getattr(chip, "get_line_info", None)
    if get_line_info is not None:
        return get_line_info(offset).name
    line = chip.get_line(offset)
    name = getattr(line, "name", None)
    return name() if callable(name) else name


def find_gpio5_line() -> tuple[str, int] | None:
    """Return the sole exact GPIO5 match; ambiguity and errors fail closed."""
    import gpiod

    found: list[tuple[str, int]] = []
    for path in gpiochip_paths():
        chip = None
        try:
            chip = gpiod.Chip(path)
            for offset in range(_line_count(chip)):
                if _line_name(chip, offset) == GPIO5_LINE_NAME:
                    found.append((path, offset))
        except (OSError, AttributeError):
            continue
        finally:
            if chip is not None:
                close = getattr(chip, "close", None)
                if close is not None:
                    close()
    return found[0] if len(found) == 1 else None


def _read_v2(gpiod, chip_path: str, offset: int) -> bool:
    settings = gpiod.LineSettings(
        direction=gpiod.line.Direction.INPUT,
        bias=gpiod.line.Bias.PULL_UP,
    )
    with gpiod.request_lines(
        chip_path,
        consumer="garmin-node-boot-selector",
        config={offset: settings},
    ) as request:
        value = request.get_value(offset)
    return value == gpiod.line.Value.ACTIVE


def _read_v1(gpiod, chip_path: str, offset: int) -> bool:
    chip = gpiod.Chip(chip_path)
    line = None
    try:
        line = chip.get_line(offset)
        line.request(
            consumer="garmin-node-boot-selector",
            type=gpiod.LINE_REQ_DIR_IN,
            flags=gpiod.LINE_REQ_FLAG_BIAS_PULL_UP,
        )
        return bool(line.get_value())
    finally:
        if line is not None:
            line.release()
        close = getattr(chip, "close", None)
        if close is not None:
            close()


def read_gpio5() -> bool:
    """Read the uniquely named input using the installed libgpiod API version."""
    import gpiod

    location = find_gpio5_line()
    if location is None:
        raise RuntimeError("GPIO5 line name unavailable or ambiguous")
    if hasattr(gpiod, "request_lines"):
        return _read_v2(gpiod, *location)
    return _read_v1(gpiod, *location)


def sample_gpio(read_level: Callable[[], bool], sleep: Callable[[float], None] = time.sleep) -> bool | None:
    """Wait for pull-up settling and return only a stable three-sample level."""
    sleep(0.5)
    values = [read_level() for _ in range(3)]
    return values[0] if len(set(values)) == 1 else None


def _run(arguments: list[str], *, timeout: int, capture_output: bool = False):
    return subprocess.run(
        arguments,
        check=False,
        shell=False,
        stdout=subprocess.PIPE if capture_output else subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        text=capture_output,
        timeout=timeout,
    )


def nm(*arguments: str) -> bool:
    """Run only a fixed-argument nmcli command with a bounded timeout."""
    try:
        return _run([NMCLI, *arguments], timeout=NM_TIMEOUT_SECONDS).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def profiles() -> list[str]:
    """Get up to three saved Wi-Fi profiles, priority descending then name."""
    try:
        result = _run(
            [NMCLI, "--terse", "--fields", "NAME,AUTOCONNECT-PRIORITY", "connection", "show"],
            timeout=NM_TIMEOUT_SECONDS,
            capture_output=True,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if result.returncode != 0:
        return []

    candidates: list[tuple[int, str]] = []
    for raw in result.stdout.splitlines():
        name, separator, raw_priority = raw.rpartition(":")
        if not separator or not WIFI_PROFILE_PATTERN.fullmatch(name):
            continue
        try:
            priority = int(raw_priority)
        except ValueError:
            continue
        candidates.append((priority, name))
    return [name for _priority, name in sorted(candidates, key=lambda item: (-item[0], item[1]))[:3]]


def _atomic_write(path: Path, contents: str) -> None:
    path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(contents)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o640)
        try:
            os.chown(temporary, -1, grp.getgrnam(RUNTIME_GROUP).gr_gid)
        except (KeyError, PermissionError):
            if os.geteuid() == 0:
                raise
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def write_runtime_state(mode: str, errors: list[str]) -> None:
    """Publish the boot-latched mode for the network monitor, LED and web UI."""
    state_path = RUNTIME_DIR / "network-state.json"
    _atomic_write(RUNTIME_DIR / "requested-network-mode", f"{mode}\n")
    _atomic_write(RUNTIME_DIR / "active-network-mode", f"{mode}\n")
    _atomic_write(
        state_path,
        json.dumps({"active_network_mode": mode, "errors": errors}, sort_keys=True) + "\n",
    )
    origins = " ".join(f"http://{address}:{WEB_PORT}" for address in WEB_LOCAL_ADDRESSES)
    _atomic_write(
        RUNTIME_DIR / "web.env",
        "\n".join(
            (
                "GARMIN_NODE_WEB_BIND=0.0.0.0",
                f"GARMIN_NODE_WEB_PORT={WEB_PORT}",
                f"GARMIN_NODE_WEB_ORIGINS={origins}",
                f"GARMIN_NODE_WEB_LOCAL_ADDRESSES={' '.join(WEB_LOCAL_ADDRESSES)}",
                f"GARMIN_NODE_ACTIVE_NETWORK_MODE={mode}",
                f"GARMIN_NODE_NETWORK_STATE_FILE={state_path}",
                "",
            )
        ),
    )


def select_network(jumper_low: bool | None, errors: list[str]) -> str:
    """Apply the boot decision. Only a stable jumper ever brings up the AP."""
    if jumper_low is True:
        if not nm("device", "set", WIFI_DEVICE, "autoconnect", "no"):
            errors.append("could not pause hotspot autoconnect")
        if nm("connection", "up", "id", AP_PROFILE):
            return "ap"
        errors.append("AP profile activation failed; searching for the hotspot instead")
    # Hotspot role: make sure the AP is down and let NetworkManager retry the
    # saved hotspot profile indefinitely. Nothing here waits for a connection.
    nm("connection", "down", "id", AP_PROFILE)
    if not nm("device", "set", WIFI_DEVICE, "autoconnect", "yes"):
        errors.append("could not enable hotspot autoconnect")
    if not profiles():
        errors.append("no saved garmin-wifi-* hotspot profile")
    return "hotspot"


def main() -> int:
    errors: list[str] = []
    try:
        level = sample_gpio(read_gpio5)
    except Exception as exc:
        level = None
        errors.append(f"GPIO5 sampling failed: {type(exc).__name__}")
    if level is None and not errors:
        errors.append("GPIO5 input was unstable; ignoring the jumper")
    jumper_low = None if level is None else (level is False)
    mode = select_network(jumper_low, errors)
    write_runtime_state(mode, errors)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
