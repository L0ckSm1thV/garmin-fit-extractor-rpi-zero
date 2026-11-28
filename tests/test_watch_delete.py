"""v2.0 F4: delete verified files from the watch on the next connection."""
import os
from pathlib import Path

from fastapi.testclient import TestClient

from garmin_node.api import create_app
from garmin_node.database import Database
from garmin_node.importer import WatchImporter

ROOT = Path(__file__).parents[1]


def fit_bytes(payload):
    return bytes([14, 0x20]) + (2190).to_bytes(2, "little") + len(payload).to_bytes(4, "little") + b".FIT" + b"\0\0" + payload


def make_watch(base):
    garmin = base / "mount" / "GARMIN"
    files = {
        "Activity/2026-11-01-07-22-43.fit": b"RUN",
        "Location/Lctns.fit": b"PLACES",
        "Totals/Totals.fit": b"TOTALS",
        "Monitor/MBSB3900.FIT": b"HEALTH",
        "Settings/Settings.fit": b"SETTINGS",
        "Sports/Sport1.fit": b"SPORT",
    }
    for relative, payload in files.items():
        (garmin / relative).parent.mkdir(parents=True, exist_ok=True)
        (garmin / relative).write_bytes(fit_bytes(payload))
    (garmin / "Activity" / "broken.fit").write_bytes(b"not a fit")
    (garmin / "GarminDevice.xml").write_text("<Device><Id>1234567890</Id></Device>")
    return base / "mount", garmin


def importer_for(tmp_path, enabled):
    importer = WatchImporter(Database(tmp_path / "db.sqlite"), tmp_path / "data", stable_wait=0)
    importer.initialize()
    flag = tmp_path / "data" / "runtime" / "watch-delete.enabled"
    flag.parent.mkdir(parents=True, exist_ok=True)
    if enabled:
        flag.write_text("enabled\n")
    return importer


def remaining(garmin):
    return sorted(p.relative_to(garmin).as_posix() for p in garmin.rglob("*") if p.suffix.lower() == ".fit")


def test_nothing_is_deleted_while_the_toggle_is_off(tmp_path):
    mount, garmin = make_watch(tmp_path)
    importer = importer_for(tmp_path, enabled=False)
    before = remaining(garmin)
    importer.import_mount(mount)
    assert importer.import_mount(mount)["deleted"] == 0
    assert remaining(garmin) == before


def test_same_connection_copies_everything_then_empties_activity_and_location(tmp_path):
    mount, garmin = make_watch(tmp_path)
    importer = importer_for(tmp_path, enabled=True)
    result = importer.import_mount(mount)
    assert result["files"] == 6 and result["deleted"] == 2
    # broken.fit was never copied (invalid), so it stays and is reported.
    assert result["kept"] == 1
    assert remaining(garmin) == ["Activity/broken.fit", "Monitor/MBSB3900.FIT", "Settings/Settings.fit",
                                 "Sports/Sport1.fit", "Totals/Totals.fit"]
    assert len([p for p in (tmp_path / "data" / "sessions").rglob("*") if p.suffix.lower() == ".fit"]) == 6
    with importer.db.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM watch_seen WHERE deleted_at IS NOT NULL").fetchone()[0] == 2
        audit = connection.execute("SELECT detail FROM audit_log WHERE action='watch_delete'").fetchone()["detail"]
    assert "Activity/2026-11-01-07-22-43.fit" in audit and "Location/Lctns.fit" in audit
    # Next connection: nothing left to copy or delete.
    again = importer.import_mount(mount)
    assert again["files"] == 0 and again["deleted"] == 0


def test_files_without_a_verified_copy_stay_on_the_watch(tmp_path, monkeypatch):
    mount, garmin = make_watch(tmp_path)
    importer = importer_for(tmp_path, enabled=True)
    monkeypatch.setattr(importer, "_local_copy_ok", lambda digest: False)
    assert importer.import_mount(mount)["deleted"] == 0
    assert "Activity/2026-11-01-07-22-43.fit" in remaining(garmin) and "Location/Lctns.fit" in remaining(garmin)


def test_a_file_changed_after_the_copy_is_not_deleted(tmp_path):
    mount, garmin = make_watch(tmp_path)
    importer = importer_for(tmp_path, enabled=False)
    importer.import_mount(mount)
    (tmp_path / "data" / "runtime" / "watch-delete.enabled").write_text("enabled\n")
    activity = garmin / "Activity" / "2026-11-01-07-22-43.fit"
    original_open = Path.open

    def tampered(self, mode="r", *args, **kwargs):
        if self == activity and "b" in mode:
            import io
            return io.BytesIO(fit_bytes(b"CHANGED"))  # same size/mtime, different bytes
        return original_open(self, mode, *args, **kwargs)

    import pytest
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Path, "open", tampered)
        result = importer.import_mount(mount)
    assert result["deleted"] == 1  # Location only; the activity hash no longer matches
    assert activity.exists()


def test_read_only_mount_deletes_nothing(tmp_path, monkeypatch):
    mount, garmin = make_watch(tmp_path)
    importer = importer_for(tmp_path, enabled=True)

    class ReadOnly:
        f_flag = os.ST_RDONLY

    real = os.statvfs
    monkeypatch.setattr("garmin_node.importer.os.statvfs",
                        lambda path: ReadOnly() if Path(path) == mount else real(path))
    result = importer.import_mount(mount)
    assert result["files"] == 6 and result["deleted"] == 0
    assert "Activity/2026-11-01-07-22-43.fit" in remaining(garmin)


def test_web_toggle_writes_the_mount_flag_and_audits(tmp_path):
    app = create_app(tmp_path / "data", tmp_path / "db.sqlite")
    client = TestClient(app)
    app.state.auth.set_pin("246813")
    csrf = client.post("/api/auth/login", json={"pin": "246813"}).json()["csrf_token"]
    headers = {"Origin": "http://127.0.0.1:8088", "X-CSRF-Token": csrf}
    flag = tmp_path / "data" / "runtime" / "watch-delete.enabled"
    assert client.get("/api/settings/watch-delete").json()["enabled"] is False
    assert client.put("/api/settings/watch-delete", json={"enabled": True}, headers={"Origin": "http://127.0.0.1:8088"}).status_code == 403
    state = client.put("/api/settings/watch-delete", json={"enabled": True}, headers=headers).json()
    assert state["enabled"] is True and flag.is_file() and oct(flag.stat().st_mode & 0o777) == "0o600"
    assert state["folders"] == ["Activity", "Location"]
    assert client.put("/api/settings/watch-delete", json={"enabled": False}, headers=headers).json()["enabled"] is False
    assert not flag.exists()
    actions = [row["action"] for row in client.get("/api/audit").json()]
    assert actions.count("watch_delete_toggle") == 2


def test_mount_helper_goes_rw_only_with_the_flag_and_importer_may_write_media():
    helper = (ROOT / "scripts/garmin-node-watch-mount").read_text()
    assert "DELETE_FLAG=/home/garmin-node/data/runtime/watch-delete.enabled" in helper
    assert '[ -f "$DELETE_FLAG" ] && [ ! -L "$DELETE_FLAG" ]' in helper
    assert "MODE=ro\n" in helper
    assert "ReadWritePaths=/media" in (ROOT / "systemd/garmin-node-importer.service").read_text()
