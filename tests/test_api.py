from fastapi.testclient import TestClient
from garmin_node.api import create_app


def test_api_requires_session_and_csrf_for_state_change(tmp_path):
    app = create_app(tmp_path / "test-data", tmp_path / "db.sqlite", secure_cookie=False)
    client = TestClient(app)
    assert client.get("/api/sessions").status_code == 401
    app.state.auth.set_pin("123456")
    login = client.post("/api/auth/login", json={"pin": "123456"})
    assert login.status_code == 200
    csrf = login.json()["csrf_token"]
    assert client.put("/api/settings/notifications", json={"enabled": False}).status_code == 403
    assert client.put("/api/settings/notifications", headers={"X-CSRF-Token": csrf, "Origin": "http://127.0.0.1:8088"}, json={"enabled": False}).status_code == 200


def test_api_download_uses_internal_id_not_client_path(tmp_path):
    app = create_app(tmp_path / "test-data", tmp_path / "db.sqlite", secure_cookie=False)
    client = TestClient(app); app.state.auth.set_pin("123456")
    csrf = client.post("/api/auth/login", json={"pin": "123456"}).json()["csrf_token"]
    source = tmp_path / "test-data" / "sessions" / "s" / "safe.fit"; source.parent.mkdir(parents=True); source.write_bytes(b"FAKE")
    sid = app.state.storage.add_session("s")
    fid = app.state.storage.register_file(sid, source)
    assert client.get(f"/api/files/{fid}/download").status_code == 200
    assert client.get("/api/files/../../etc/passwd/download").status_code in {404, 422}


def test_network_mock_api_persists_queued_profiles_without_password_or_live_change(tmp_path):
    app = create_app(tmp_path / "test-data", tmp_path / "db.sqlite", secure_cookie=False)
    client = TestClient(app)
    app.state.auth.set_pin("123456")
    csrf = client.post("/api/auth/login", json={"pin": "123456"}).json()["csrf_token"]
    headers = {"X-CSRF-Token": csrf, "Origin": "http://127.0.0.1:8088"}

    initial = client.get("/api/network").json()
    assert initial["status"]["mode"] == "access-point"
    assert initial["status"]["access_pin_required"] is True
    assert initial["status"]["ssh_allowed"] is False
    response = client.post("/api/network/profiles", headers=headers, json={"name": "garmin-wifi-home", "ssid": "home", "password": "x" * 8, "priority": 5})

    assert response.status_code == 200
    assert response.json()["queued_on_reboot"] is True
    assert response.json()["mock_only"] is True
    assert "password" not in response.text
    after = client.get("/api/network").json()
    assert after["status"] == initial["status"]
    assert after["profiles"] == [{"name": "garmin-wifi-home", "ssid": "home", "priority": 5}]
    assert "password" not in str(after)
    updated = client.put("/api/network/profiles/garmin-wifi-home", headers=headers, json={"name": "garmin-wifi-home", "ssid": "home-2", "password": "y" * 8, "priority": 7})
    assert updated.status_code == 200
    assert client.delete("/api/network/profiles/garmin-wifi-home", headers=headers).status_code == 200
    assert client.get("/api/network").json()["profiles"] == []
    assert client.post("/api/network/profiles", json={"name": "garmin-wifi-other", "ssid": "other", "password": "x" * 8, "priority": 1}).status_code == 403
