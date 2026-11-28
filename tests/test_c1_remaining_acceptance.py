import hashlib

import pytest
from fastapi.testclient import TestClient

from garmin_node.api import create_app
from garmin_node.auth import AuthManager
from garmin_node.database import Database, SCHEMA_VERSION
from garmin_node.notifications import EVENT_TYPES, NotificationQueue, TestProvider, TestSecretStore
from garmin_node.storage import Storage

ORIGIN = "http://127.0.0.1:8088"


def authenticated(tmp_path):
    app = create_app(tmp_path / "data", tmp_path / "db.sqlite")
    app.state.auth.set_pin("123456")
    client = TestClient(app)
    response = client.post("/api/auth/login", json={"pin": "123456"})
    return app, client, response.json()["csrf_token"]


def test_auth_uses_injected_clock_for_activity_idle_absolute_and_logout(tmp_path):
    clock = [100]
    auth = AuthManager(Database(tmp_path / "db.sqlite"), idle=10, maximum=30, now=lambda: clock[0])
    auth.initialize()
    auth.set_pin("123456")
    session = auth.login("local", "123456")
    clock[0] = 109
    assert auth.session(session.token) is not None  # activity extends the idle window
    clock[0] = 119
    assert auth.session(session.token) is None
    session = auth.login("local", "123456")
    clock[0] = 149
    assert auth.session(session.token) is None  # absolute expiry cannot be extended
    session = auth.login("local", "123456")
    auth.logout(session.token)
    assert auth.session(session.token) is None


def test_notification_event_preferences_persist_and_gate_enqueue(tmp_path):
    database = Database(tmp_path / "db.sqlite")
    queue = NotificationQueue(database, TestProvider(), TestSecretStore())
    queue.initialize()
    assert queue.settings()["events"] == {event: True for event in EVENT_TYPES}
    saved = queue.update_settings(True, events={"import_success": False, "low_disk": False})
    assert saved["events"]["import_success"] is False
    restarted = NotificationQueue(database, TestProvider(), TestSecretStore())
    assert restarted.settings()["events"]["low_disk"] is False
    assert restarted.enqueue("import_success", {"id": 1}) is None
    assert restarted.enqueue("system_error", {"id": 2})
    with pytest.raises(ValueError):
        restarted.enqueue("unknown", {})


def test_notification_api_masks_webhook_and_requires_pin_for_webhook_change_or_remove(tmp_path):
    _app, client, csrf = authenticated(tmp_path)
    headers = {"X-CSRF-Token": csrf, "Origin": ORIGIN}
    assert client.get("/api/settings/notifications").json() == {"enabled": True, "configured": False, "events": {event: True for event in EVENT_TYPES}}
    denied = client.put("/api/settings/notifications", json={"enabled": True, "webhook_secret": "not-a-real-url"}, headers=headers)
    assert denied.status_code == 422
    saved = client.put("/api/settings/notifications", json={"enabled": True, "webhook_secret": "not-a-real-url", "current_pin": "123456"}, headers=headers)
    assert saved.status_code == 200 and saved.json()["configured"] is True
    assert "not-a-real-url" not in saved.text
    removed = client.put("/api/settings/notifications", json={"enabled": True, "remove_webhook": True, "current_pin": "123456"}, headers=headers)
    assert removed.status_code == 200 and removed.json()["configured"] is False


def test_api_supports_session_detail_file_actions_trash_restore_audit_and_mock_notification(tmp_path):
    app, client, csrf = authenticated(tmp_path)
    storage = app.state.storage
    source = storage.root / "sessions" / "ride.fit"
    source.write_bytes(b"ride")
    session_id = storage.add_session("Morning ride")
    file_id = storage.register_file(session_id, source)
    headers = {"X-CSRF-Token": csrf, "Origin": ORIGIN}
    assert client.get(f"/api/sessions/{session_id}").json()["files"][0]["id"] == file_id
    metrics = client.get("/api/status").json()
    assert metrics["sessions"] == 1 and metrics["files"] == 1 and metrics["trash"] == 0
    assert client.get(f"/api/files/{file_id}/download").content == b"ride"
    assert client.post(f"/api/files/{file_id}/export", headers=headers).status_code == 200
    assert client.post(f"/api/sessions/{session_id}/archive", headers=headers).status_code == 200
    assert client.post(f"/api/files/{file_id}/trash", headers=headers).status_code == 200
    assert client.get(f"/api/sessions/{session_id}").json()["files"][0]["state"] == "trash"
    assert client.post(f"/api/files/{file_id}/restore", headers=headers).status_code == 200
    assert client.post("/api/settings/notifications/test", headers=headers).json()["mock"] is True
    assert any(row["action"] == "file_restore" for row in client.get("/api/audit").json())


def test_csrf_is_bound_to_session_and_logout_and_pin_change_refuse_cross_session_tokens(tmp_path):
    app, first, csrf1 = authenticated(tmp_path)
    second = TestClient(app)
    login2 = second.post("/api/auth/login", json={"pin": "123456"})
    csrf2 = login2.json()["csrf_token"]
    assert second.post("/api/auth/logout", headers={"Origin": ORIGIN, "X-CSRF-Token": csrf1}).status_code == 403
    assert first.post("/api/auth/pin", headers={"Origin": ORIGIN, "X-CSRF-Token": csrf2}, json={"current_pin":"123456","new_pin":"654321","confirm_pin":"654321"}).status_code == 403


def test_migration_rolls_back_failed_version_without_recording_it(tmp_path):
    migrations = {1: ("CREATE TABLE only_first (id INTEGER PRIMARY KEY)",), 2: ("CREATE TABLE partial (id INTEGER PRIMARY KEY)", "THIS IS INVALID SQL")}
    database = Database(tmp_path / "db.sqlite", migrations=migrations)
    with pytest.raises(Exception):
        database.migrate()
    with database.connect() as connection:
        assert connection.execute("SELECT name FROM sqlite_master WHERE name='only_first'").fetchone() is None
        assert connection.execute("SELECT name FROM sqlite_master WHERE name='partial'").fetchone() is None


def test_storage_cleanup_removes_stale_temporary_files_and_concurrent_trash_has_one_winner(tmp_path):
    storage = Storage(Database(tmp_path / "db.sqlite"), tmp_path / "data")
    storage.initialize()
    stale = storage.root / "tmp" / ".archive-stale.tmp"
    stale.write_bytes(b"x")
    stale.touch()
    import os
    os.utime(stale, (0, 0))
    storage.cleanup_temporary_files(now=100, max_age=10)
    assert not stale.exists()
    source = storage.root / "sessions" / "x.fit"
    source.write_bytes(b"x")
    sid = storage.add_session("x")
    fid = storage.register_file(sid, source)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(storage.trash_file, fid) for _ in range(2)]
    outcomes = [future.exception() for future in futures]
    assert sum(error is None for error in outcomes) == 1
    assert storage._row(fid)["state"] == "trash"
