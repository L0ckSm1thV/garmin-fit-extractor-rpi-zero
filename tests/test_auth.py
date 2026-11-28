from datetime import timedelta
from garmin_node.database import Database
from garmin_node.auth import AuthManager, PinError


def test_pin_requires_six_numeric_digits(tmp_path):
    auth = AuthManager(Database(tmp_path / "db.sqlite"))
    auth.initialize()
    for value in ("12345", "abcdef", "123456x"):
        try:
            auth.set_pin(value)
        except PinError:
            pass
        else:
            raise AssertionError("invalid PIN accepted")


def test_login_and_pin_change_invalidate_old_session(tmp_path):
    auth = AuthManager(Database(tmp_path / "db.sqlite"))
    auth.initialize()
    auth.set_pin("123456")
    session = auth.login("127.0.0.1", "123456")
    assert auth.session(session.token) is not None
    auth.set_pin("654321")
    assert auth.session(session.token) is None
    assert auth.login("127.0.0.1", "654321").csrf_token


def test_five_bad_logins_persist_global_lock(tmp_path):
    db = Database(tmp_path / "db.sqlite")
    auth = AuthManager(db)
    auth.initialize(); auth.set_pin("123456")
    for _ in range(5):
        assert auth.login("192.0.2.9", "000000") is None
    assert auth.locked_until() is not None
    restarted = AuthManager(db); restarted.initialize()
    assert restarted.login("192.0.2.10", "123456") is None


def test_admin_cli_sets_the_pin_in_the_configured_production_database(tmp_path, monkeypatch):
    import pytest
    from garmin_node import admin_cli
    from garmin_node.auth import AuthManager
    from garmin_node.database import Database

    database = tmp_path / "runtime" / "garmin-node.db"
    monkeypatch.setenv("GARMIN_NODE_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("GARMIN_NODE_DATABASE", str(database))
    answers = iter(["246813", "246813"])
    assert admin_cli.main(["set-pin"], ask=lambda _prompt: next(answers)) == 0
    assert AuthManager(Database(database)).login("127.0.0.1", "246813") is not None
    assert not (tmp_path / "runtime" / "garmin-node-test.db").exists()
    answers = iter(["12", "12"])
    with pytest.raises(SystemExit):
        admin_cli.main(["set-pin"], ask=lambda _prompt: next(answers))
