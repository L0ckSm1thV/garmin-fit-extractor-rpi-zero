"""v2.0 F5: the real node status shown by the web UI.

Read-only: the network part comes from the network monitor's state file, the
rest from the database, the data volume and a few /proc and /run markers.
The web UI never changes the network; it only reports and warns.
"""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

NETWORK_STATE = Path("/run/garmin-node-network/state.json")
TIME_SYNCED_MARKER = Path("/run/systemd/timesync/synchronized")
UPTIME = Path("/proc/uptime")
STALE_AFTER = 120
LOW_DISK_BYTES = 256 * 1024 * 1024
LOW_DISK_RATIO = 0.05

ACCESS = {"127.0.0.1": "tailscale", "10.55.0.1": "usb", "192.168.50.1": "ap"}


def _network(path: Path, now: int) -> dict | None:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(state, dict):
        return None
    state["stale"] = now - int(state.get("checked_at") or 0) > STALE_AFTER
    return state


def _last_audit(connection, action: str):
    row = connection.execute("SELECT occurred_at, detail FROM audit_log WHERE action=? ORDER BY id DESC LIMIT 1", (action,)).fetchone()
    return {"at": row["occurred_at"], "detail": row["detail"]} if row else None


def build_status(db, storage, data_root: Path, *, local_address: str | None = None, network_file: Path = NETWORK_STATE,
                 time_marker: Path = TIME_SYNCED_MARKER, uptime_file: Path = UPTIME, clock=time.time) -> dict:
    now = int(clock())
    network = _network(network_file, now)
    with db.connect() as connection:
        fit = connection.execute("SELECT COUNT(*), COALESCE(SUM(size),0) FROM files WHERE state='active'").fetchone()
        last_import = _last_audit(connection, "fit_import")
        last_delete = _last_audit(connection, "watch_delete")
        deleted_total = connection.execute("SELECT COUNT(*) FROM watch_seen WHERE deleted_at IS NOT NULL").fetchone()[0]
    usage = shutil.disk_usage(data_root)
    flag = Path(data_root) / "runtime" / "watch-delete.enabled"
    try:
        uptime = int(float(uptime_file.read_text().split()[0]))
    except (OSError, ValueError, IndexError):
        uptime = None
    status = {
        **storage.metrics(),
        "access": ACCESS.get(local_address or "", "local"),
        "network": network,
        "watch": {"last_import": last_import, "last_delete": last_delete, "deleted_total": deleted_total,
                  "delete_enabled": flag.is_file() and not flag.is_symlink()},
        "storage": {"free_bytes": usage.free, "total_bytes": usage.total, "fit_files": fit[0], "fit_bytes": fit[1]},
        "system": {"time_synced": time_marker.exists(), "uptime_seconds": uptime, "now": now},
    }
    status["warnings"] = warnings(status)
    return status


def warnings(status: dict) -> list[dict]:
    """Ordered, human-readable warnings (Czech) with a stable code."""
    found: list[dict] = []
    network = status.get("network")
    if network is None or network.get("stale"):
        found.append({"code": "network-unknown", "level": "warn", "text": "Stav sítě není k dispozici (hlídání sítě neběží)."})
    elif network.get("mode") == "ap":
        found.append({"code": "ap-mode", "level": "info",
                      "text": "Pi běží v záložním režimu AP (jumper) — není připojené k hotspotu."})
    elif network.get("state") == "offline":
        found.append({"code": "no-hotspot", "level": "warn",
                      "text": "Pi není připojené k hotspotu. Zapněte hotspot v telefonu (2,4 GHz, WPA2)."})
    elif network.get("state") == "no-internet":
        found.append({"code": "no-internet", "level": "warn", "text": "Pi je na hotspotu, ale hotspot nemá internet."})
    storage = status["storage"]
    if storage["free_bytes"] < max(LOW_DISK_BYTES, storage["total_bytes"] * LOW_DISK_RATIO):
        found.append({"code": "low-disk", "level": "warn", "text": "Na SD kartě dochází místo."})
    if not status["system"]["time_synced"]:
        found.append({"code": "time", "level": "info", "text": "Čas Pi zatím není seřízený (bez internetu); relace se datují podle FIT."})
    if status["watch"]["delete_enabled"]:
        found.append({"code": "delete-on", "level": "info",
                      "text": "Mazání z hodinek je zapnuté: po stažení se smažou Activity a Location."})
    return found
