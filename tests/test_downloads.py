"""v2.0 F3: per-device downloads through the web UI."""
import io
import time
import zipfile

from fastapi.testclient import TestClient

from garmin_node.api import create_app
from garmin_node.database import Database
from garmin_node.importer import WatchImporter
from garmin_node.downloads import export_path

HEADERS = {"Origin": "http://127.0.0.1:8088"}


def fit_bytes(payload):
    return bytes([14, 0x20]) + (2190).to_bytes(2, "little") + len(payload).to_bytes(4, "little") + b".FIT" + b"\0\0" + payload


def watch(base):
    garmin = base / "mount" / "GARMIN"
    for folder in ("Activity", "Monitor", "Settings"):
        (garmin / folder).mkdir(parents=True)
    (garmin / "GarminDevice.xml").write_text("<Device><Id>1234567890</Id></Device>")
    (garmin / "Activity" / "2026-11-01-07-22-43.fit").write_bytes(fit_bytes(b"RUN"))
    (garmin / "Monitor" / "MBSB3900.FIT").write_bytes(fit_bytes(b"HEALTH"))
    (garmin / "Settings" / "Settings.fit").write_bytes(fit_bytes(b"SETTINGS"))
    return base / "mount"


def setup(tmp_path):
    data, database = tmp_path / "data", tmp_path / "runtime" / "garmin-node.db"
    importer = WatchImporter(Database(database), data, stable_wait=0)
    importer.initialize()
    importer.import_mount(watch(tmp_path))
    app = create_app(data, database)
    client = TestClient(app)
    app.state.auth.set_pin("246813")
    csrf = client.post("/api/auth/login", json={"pin": "246813"}).json()["csrf_token"]
    return client, {**HEADERS, "X-CSRF-Token": csrf}


def register(client, headers, name):
    response = client.post("/api/downloads/clients", headers=headers, json={"name": name})
    assert response.status_code == 200
    return response.json()["id"]


def test_each_device_gets_every_file_once_in_a_readable_layout(tmp_path):
    client, headers = setup(tmp_path)
    phone = register(client, headers, "Telefon")
    notebook = register(client, headers, "Notebook")

    pending = client.get(f"/api/downloads/clients/{phone}/pending").json()
    paths = sorted(item["path"] for item in pending["files"])
    assert paths[0] == "Activity/2026-11-01-07-22-43.fit"
    assert paths[1].startswith("Monitor/") and paths[1].endswith("_MBSB3900.FIT")
    assert paths[2].startswith("Settings/") and paths[2].endswith("_Settings.fit")
    ids = [item["id"] for item in pending["files"]]

    archive = client.post(f"/api/downloads/clients/{phone}/zip", headers=headers, json={"file_ids": ids})
    assert archive.status_code == 200 and archive.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(archive.content)) as content:
        assert sorted(content.namelist()) == paths
        assert content.read("Activity/2026-11-01-07-22-43.fit")[8:12] == b".FIT"

    assert client.post(f"/api/downloads/clients/{phone}/ack", headers=headers, json={"file_ids": ids}).json() == {"acknowledged": 3}
    assert client.get(f"/api/downloads/clients/{phone}/pending").json()["files"] == []
    # Another device still gets everything.
    assert len(client.get(f"/api/downloads/clients/{notebook}/pending").json()["files"]) == 3
    clients = {row["name"]: row["downloaded"] for row in client.get("/api/downloads/clients").json()}
    assert clients == {"Notebook": 0, "Telefon": 3}


def test_download_routes_require_csrf_known_devices_and_pending_files(tmp_path):
    client, headers = setup(tmp_path)
    assert client.post("/api/downloads/clients", headers=HEADERS, json={"name": "X"}).status_code == 403
    assert client.post("/api/downloads/clients", headers=headers, json={"name": ""}).status_code == 422
    assert client.get("/api/downloads/clients/" + "0" * 32 + "/pending").status_code == 404
    assert client.get("/api/downloads/clients/../../etc/pending").status_code in {404, 422}
    phone = register(client, headers, "Telefon")
    assert client.post(f"/api/downloads/clients/{phone}/zip", headers=headers, json={"file_ids": ["nope"]}).status_code == 422
    assert client.post(f"/api/downloads/clients/{phone}/zip", headers=headers, json={"file_ids": []}).status_code == 422
    ids = [item["id"] for item in client.get(f"/api/downloads/clients/{phone}/pending").json()["files"]]
    assert client.post(f"/api/downloads/clients/{phone}/ack", headers=HEADERS, json={"file_ids": ids}).status_code == 403
    client.post(f"/api/downloads/clients/{phone}/ack", headers=headers, json={"file_ids": ids})
    # Already downloaded files cannot be zipped again for the same device.
    assert client.post(f"/api/downloads/clients/{phone}/zip", headers=headers, json={"file_ids": ids}).status_code == 422


def test_export_path_is_safe_and_dated():
    row = {"source_relative_path": "../../Monitor/../x/evil name;.fit", "original_relative_path": None,
           "name": "evil name;.fit", "source_mtime": int(time.mktime((2026, 11, 28, 11, 31, 12, 0, 0, -1))), "created_at": 0}
    path = export_path(row)
    folder, name = path.split("/")
    assert ".." not in path and " " not in path and ";" not in path
    assert name.startswith("2026-11-28_113112_")
    legacy = {"source_relative_path": "Garmin/Activity/2026-05-09-08-00-00.fit", "original_relative_path": None,
              "name": "2026-05-09-08-00-00.fit", "source_mtime": None, "created_at": 0}
    assert export_path(legacy) == "Activity/2026-05-09-08-00-00.fit"
