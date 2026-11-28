"""v2.0 F5: real node status, warnings and the PWA shell."""
import json
from pathlib import Path

from fastapi.testclient import TestClient

from garmin_node.api import create_app
from garmin_node.database import Database
from garmin_node.node_status import build_status
from garmin_node.storage import Storage

ROOT = Path(__file__).parents[1]


def status_for(tmp_path, network, *, synced=True, delete=False):
    db = Database(tmp_path / "db.sqlite")
    storage = Storage(db, tmp_path / "data")
    storage.initialize()
    state = tmp_path / "state.json"
    if network is not None:
        state.write_text(json.dumps({"checked_at": 1000, **network}))
    marker = tmp_path / "synced"
    if synced:
        marker.write_text("")
    if delete:
        (tmp_path / "data" / "runtime" / "watch-delete.enabled").write_text("enabled\n")
    uptime = tmp_path / "uptime"
    uptime.write_text("3725.5 100.0\n")
    return build_status(db, storage, tmp_path / "data", local_address="127.0.0.1", network_file=state,
                        time_marker=marker, uptime_file=uptime, clock=lambda: 1030)


def codes(status):
    return [warning["code"] for warning in status["warnings"]]


def test_online_hotspot_has_no_warnings_and_reports_details(tmp_path):
    status = status_for(tmp_path, {"mode": "hotspot", "state": "online", "ssid": "Hotspot", "signal": 70})
    assert codes(status) == []
    assert status["access"] == "tailscale" and status["network"]["ssid"] == "Hotspot"
    assert status["system"]["uptime_seconds"] == 3725
    assert {"sessions", "files", "trash"} <= status.keys()


def test_warnings_cover_offline_no_internet_ap_unknown_time_and_delete(tmp_path):
    assert codes(status_for(tmp_path / "a", {"mode": "hotspot", "state": "offline"})) == ["no-hotspot"]
    assert codes(status_for(tmp_path / "b", {"mode": "hotspot", "state": "no-internet"})) == ["no-internet"]
    assert codes(status_for(tmp_path / "c", {"mode": "ap", "state": "ap"})) == ["ap-mode"]
    assert codes(status_for(tmp_path / "d", None)) == ["network-unknown"]
    assert codes(status_for(tmp_path / "e", {"mode": "hotspot", "state": "online"}, synced=False, delete=True)) == ["time", "delete-on"]


def test_stale_network_state_is_reported_as_unknown(tmp_path):
    db_status = status_for(tmp_path, {"mode": "hotspot", "state": "online"})
    assert db_status["network"]["stale"] is False
    stale = tmp_path / "stale"
    stale.mkdir()
    (stale / "state.json").write_text(json.dumps({"checked_at": 1, "mode": "hotspot", "state": "online"}))
    db = Database(stale / "db.sqlite"); storage = Storage(db, stale / "data"); storage.initialize()
    status = build_status(db, storage, stale / "data", network_file=stale / "state.json", clock=lambda: 1000)
    assert status["network"]["stale"] is True and "network-unknown" in codes(status)


def test_pwa_shell_service_worker_and_installable_manifest(tmp_path):
    client = TestClient(create_app(tmp_path / "data", tmp_path / "db.sqlite"))
    worker = client.get("/sw.js")
    assert worker.status_code == 200 and worker.headers["service-worker-allowed"] == "/"
    assert "/api/" in worker.text and "caches.match" in worker.text
    manifest = client.get("/static/manifest.json").json()
    assert manifest["display"] == "standalone" and {icon["sizes"] for icon in manifest["icons"]} == {"192x192", "512x512"}
    for icon in manifest["icons"]:
        assert client.get(icon["src"]).content[:8] == b"\x89PNG\r\n\x1a\n"
    page = client.get("/").text
    assert 'id="offline"' in page and 'id="warnings"' in page


def test_sessions_list_reports_file_counts_and_folders(tmp_path):
    app = create_app(tmp_path / "data", tmp_path / "db.sqlite")
    client = TestClient(app)
    app.state.auth.set_pin("246813")
    client.post("/api/auth/login", json={"pin": "246813"})
    storage = app.state.storage
    source = storage.root / "sessions" / "a.fit"
    source.write_bytes(b"x")
    session_id = storage.add_session("Hodinky")
    file_id = storage.register_file(session_id, source)
    with app.state.storage.db.connect() as connection:
        connection.execute("UPDATE files SET source_relative_path='Activity/a.fit' WHERE id=?", (file_id,))
    row = client.get("/api/sessions").json()[0]
    assert row["file_count"] == 1 and row["folders"] == ["Activity"]
