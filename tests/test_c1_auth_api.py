from fastapi.testclient import TestClient

from garmin_node.api import create_app


ALLOWED = "http://127.0.0.1:8088"


def logged_in_client(tmp_path):
    app = create_app(tmp_path / "data", tmp_path / "db.sqlite", secure_cookie=False)
    app.state.auth.set_pin("123456")
    client = TestClient(app)
    login = client.post("/api/auth/login", json={"pin": "123456"})
    assert login.status_code == 200
    return app, client, login.json()["csrf_token"]


def test_pin_change_requires_csrf_allowed_origin_and_invalidates_session(tmp_path):
    app, client, csrf = logged_in_client(tmp_path)

    denied = client.post(
        "/api/auth/pin",
        json={"current_pin": "123456", "new_pin": "654321", "confirm_pin": "654321"},
        headers={"X-CSRF-Token": csrf, "Origin": "http://evil.example"},
    )
    assert denied.status_code == 403

    changed = client.post(
        "/api/auth/pin",
        json={"current_pin": "123456", "new_pin": "654321", "confirm_pin": "654321"},
        headers={"X-CSRF-Token": csrf, "Origin": ALLOWED},
    )
    assert changed.status_code == 200
    assert client.get("/api/auth/session").status_code == 401
    assert client.post("/api/auth/login", json={"pin": "654321"}).status_code == 200


def test_pin_change_rejects_confirmation_and_current_pin_reuse(tmp_path):
    _app, client, csrf = logged_in_client(tmp_path)
    headers = {"X-CSRF-Token": csrf, "Origin": ALLOWED}
    mismatch = client.post("/api/auth/pin", json={"current_pin": "123456", "new_pin": "654321", "confirm_pin": "111111"}, headers=headers)
    assert mismatch.status_code == 400
    same = client.post("/api/auth/pin", json={"current_pin": "123456", "new_pin": "123456", "confirm_pin": "123456"}, headers=headers)
    assert same.status_code == 400
    assert client.post("/api/auth/login", json={"pin": "123456"}).status_code == 200


def test_state_change_requires_one_of_the_exact_local_origins(tmp_path):
    _app, client, csrf = logged_in_client(tmp_path)
    payload = {"enabled": False}

    assert client.put("/api/settings/notifications", json=payload, headers={"X-CSRF-Token": csrf}).status_code == 403
    assert client.put("/api/settings/notifications", json=payload, headers={"X-CSRF-Token": csrf, "Origin": "http://localhost:8088"}).status_code == 200
    assert client.put("/api/settings/notifications", json=payload, headers={"X-CSRF-Token": csrf, "Origin": "http://localhost:8089"}).status_code == 403


def test_expired_session_is_rejected_and_removed(tmp_path):
    app, client, _csrf = logged_in_client(tmp_path)
    token = client.cookies.get("gn_session")
    token_hash = __import__("hashlib").sha256(token.encode()).hexdigest()
    with app.state.auth.db.connect() as connection:
        connection.execute("UPDATE auth_sessions SET expires_at = 0 WHERE token_hash = ?", (token_hash,))

    assert client.get("/api/auth/session").status_code == 401
    with app.state.auth.db.connect() as connection:
        assert connection.execute("SELECT 1 FROM auth_sessions WHERE token_hash = ?", (token_hash,)).fetchone() is None


def test_security_headers_and_offline_ui_use_no_external_or_inline_javascript(tmp_path):
    _app, client, _csrf = logged_in_client(tmp_path)
    response = client.get("/")

    assert response.status_code == 200
    assert "Content-Security-Policy" in response.headers
    assert "default-src 'self'" in response.headers["Content-Security-Policy"]
    assert "X-Content-Type-Options" in response.headers
    assert "Stahování FIT z hodinek Garmin" in response.text
    assert "<script src=\"/static/app.js\"></script>" in response.text
    assert "id=\"session-detail\"" in response.text
    assert "id=\"warnings\"" in response.text and "id=\"downloads\"" in response.text and "id=\"watch-delete\"" in response.text
    assert "id=\"audit\"" in response.text
    assert "id=\"change-pin\"" in response.text
    assert "<script>" not in response.text
    assert "http://" not in response.text and "https://" not in response.text
