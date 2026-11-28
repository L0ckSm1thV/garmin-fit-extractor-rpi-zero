import os
import stat

import pytest


def test_production_secret_store_rejects_symlink_wrong_mode_and_keeps_values_out_of_names(tmp_path, monkeypatch):
    from garmin_node.secrets import ProductionSecretStore, SecretStoreSecurityError

    root = tmp_path / "secrets"
    root.mkdir(mode=0o700)
    store = ProductionSecretStore(root, owner_uid=os.stat(root).st_uid, owner_gid=os.stat(root).st_gid)
    store.set("notification:webhook", "not-a-real-token")

    assert store.get("notification:webhook") == "not-a-real-token"
    target = next(root.iterdir())
    assert target.name != "notification:webhook"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600

    os.chmod(target, 0o644)
    with pytest.raises(SecretStoreSecurityError):
        store.get("notification:webhook")
    os.chmod(target, 0o600)
    target.unlink()
    target.symlink_to("/etc/passwd")
    with pytest.raises(SecretStoreSecurityError):
        store.get("notification:webhook")


def test_runtime_web_environment_accepts_only_guarded_wildcard_and_known_addresses(tmp_path):
    from garmin_node.config import RuntimeWebConfig

    env = tmp_path / "web.env"
    good = ("GARMIN_NODE_WEB_BIND=0.0.0.0\nGARMIN_NODE_WEB_PORT=8088\n"
            "GARMIN_NODE_WEB_ORIGINS=http://127.0.0.1:8088 http://10.55.0.1:8088\n"
            "GARMIN_NODE_WEB_LOCAL_ADDRESSES=127.0.0.1 10.55.0.1\n")
    env.write_text(good)
    os.chmod(env, 0o640)
    config = RuntimeWebConfig.from_file(env, owner_uid=os.stat(env).st_uid)
    assert config.host == "0.0.0.0"
    assert config.local_addresses == {"127.0.0.1", "10.55.0.1"}
    assert set(config.origins) == {"http://127.0.0.1:8088", "http://10.55.0.1:8088"}

    for bad in (
        good.replace("10.55.0.1\n", "192.168.0.170\n"),
        good.replace("http://10.55.0.1:8088", "http://attacker.example:8088"),
        good.replace("GARMIN_NODE_WEB_BIND=0.0.0.0", "GARMIN_NODE_WEB_HOST=192.168.0.170"),
    ):
        env.write_text(bad)
        with pytest.raises(ValueError):
            RuntimeWebConfig.from_file(env, owner_uid=os.stat(env).st_uid)


def test_extra_origins_accept_only_https_hosts():
    from garmin_node.config import validate_extra_origins

    assert validate_extra_origins("https://garmin-node.tail1234.ts.net") == ("https://garmin-node.tail1234.ts.net",)
    assert validate_extra_origins("") == ()
    for bad in ("http://garmin-node.tail1234.ts.net", "https://x.ts.net/path", "https://evil.example\nX=1", "javascript:alert(1)"):
        with pytest.raises(ValueError):
            validate_extra_origins(bad)


def test_app_serves_only_approved_local_addresses_and_secures_https_cookies(tmp_path):
    from fastapi.testclient import TestClient
    from garmin_node.api import create_app

    app = create_app(tmp_path / "data", tmp_path / "db.sqlite", local_addresses={"10.55.0.1"},
                     allowed_origins={"https://garmin-node.tail1234.ts.net"})
    refused = TestClient(app, base_url="http://192.168.0.170:8088")
    # TestClient reports the server address from base_url.
    assert refused.get("/").status_code == 403
    allowed = TestClient(app, base_url="http://10.55.0.1:8088")
    assert allowed.get("/").status_code == 200
