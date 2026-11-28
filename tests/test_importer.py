"""v2.0 watch importer: copy, dedup, legacy v1 data, service loop and artifacts."""
import os
import subprocess
import threading
import time
from pathlib import Path

import pytest

from garmin_node import importer as importer_module
from garmin_node.database import MIGRATIONS, Database
from garmin_node.importer import ImportErrorSafe, WatchImporter, fit_metadata, mount_unit_name
from garmin_node.status_led import BlinkingLed
from garmin_node.storage import Storage

ROOT = Path(__file__).parents[1]


def fit_bytes(payload=b"DATA"):
    return bytes([14, 0x20]) + (2190).to_bytes(2, "little") + len(payload).to_bytes(4, "little") + b".FIT" + b"\0\0" + payload


def make_watch(base: Path) -> Path:
    mount = base / "mount"
    garmin = mount / "GARMIN"  # FAT is case-insensitive; the importer must not care
    (garmin / "ACTIVITY").mkdir(parents=True)
    (garmin / "Metrics").mkdir()
    (garmin / "Settings").mkdir()
    (garmin / "Apps").mkdir()
    (garmin / "GarminDevice.xml").write_text("<Device><Id>3456789012</Id></Device>")
    (garmin / "ACTIVITY" / "2026-11-01-08-00-00.fit").write_bytes(fit_bytes(b"RUN1"))
    (garmin / "ACTIVITY" / "2026-11-02-08-00-00.FIT").write_bytes(fit_bytes(b"RUN2"))
    (garmin / "ACTIVITY" / "broken.fit").write_bytes(b"not a fit file")
    (garmin / "ACTIVITY" / "notes.txt").write_text("ignored")
    (garmin / "Metrics" / "G5A01208.fit").write_bytes(fit_bytes(b"METRIC"))
    (garmin / "Settings" / "Settings.fit").write_bytes(fit_bytes(b"SETTINGS"))
    (garmin / "Apps" / "app.fit").write_bytes(fit_bytes(b"APP"))  # system folder: skipped
    (garmin / "NewFiles").mkdir()
    (garmin / "NewFiles" / "queued.fit").write_bytes(fit_bytes(b"QUEUED"))  # waiting to go TO the watch
    (garmin / "Monitor").mkdir()
    (garmin / "Monitor" / "MBSB3900.FIT").write_bytes(fit_bytes(b"HEALTH"))  # wellness/health data
    (garmin / "device.fit").write_bytes(fit_bytes(b"TOPLEVEL"))  # top level: skipped
    os.symlink(garmin / "ACTIVITY" / "2026-11-01-08-00-00.fit", garmin / "ACTIVITY" / "link.fit")
    return mount


@pytest.fixture
def setup(tmp_path):
    database = Database(tmp_path / "runtime" / "garmin-node.db")
    data_root = tmp_path / "data"
    importer = WatchImporter(database, data_root, stable_wait=0)
    importer.initialize()
    return importer, database, data_root, make_watch(tmp_path)


def test_first_import_copies_valid_fit_from_all_data_folders_and_ui_can_see_them(setup):
    importer, database, data_root, mount = setup
    result = importer.import_mount(mount)
    assert result["device_id"] == "3456789012"
    assert result["files"] == 5
    assert result["invalid"] == 1
    assert result["failed"] == 0
    session = result["session_id"]
    storage = Storage(database, data_root)
    names = sorted(row["name"] for row in storage.files_for_session(session))
    assert names == ["2026-11-01-08-00-00.fit", "2026-11-02-08-00-00.FIT", "G5A01208.fit", "MBSB3900.FIT", "Settings.fit"]
    for row in storage.files_for_session(session):
        path = storage.open_file(row["id"])
        assert path.read_bytes()[8:12] == b".FIT"
        assert oct(path.stat().st_mode & 0o777) == "0o600"
    assert (data_root / "sessions" / session / "ACTIVITY" / "2026-11-01-08-00-00.fit").is_file()
    assert [s["status"] for s in storage.list_sessions()] == ["completed"]
    assert storage.metrics()["files"] == 5
    assert not list((data_root / "tmp").iterdir())


def test_reconnect_reads_nothing_and_creates_no_session(setup, monkeypatch):
    importer, database, _data_root, mount = setup
    importer.import_mount(mount)
    monkeypatch.setattr(importer, "_copy_to_tmp", lambda _path: pytest.fail("known file was re-read"))
    second = importer.import_mount(mount)
    assert second["files"] == 0 and second["session_id"] is None
    with database.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM import_sessions").fetchone()[0] == 1


def test_same_content_elsewhere_is_a_duplicate_and_changed_files_are_new(setup):
    importer, database, _data_root, mount = setup
    importer.import_mount(mount)
    activity = mount / "GARMIN" / "ACTIVITY"
    (activity / "copy.fit").write_bytes(fit_bytes(b"RUN1"))
    changed = activity / "2026-11-02-08-00-00.FIT"
    changed.write_bytes(fit_bytes(b"RUN2-EXTENDED"))
    os.utime(changed, ns=(time.time_ns(), time.time_ns() + 5_000_000_000))
    result = importer.import_mount(mount)
    assert result["duplicates"] == 1
    assert result["files"] == 1
    with database.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 6
        outcomes = dict(connection.execute("SELECT outcome, COUNT(*) FROM watch_seen GROUP BY outcome").fetchall())
    # 5 + 1 stored, RUN1 copy is a duplicate, broken.fit stays invalid (never deletable)
    assert outcomes == {"stored": 6, "duplicate": 1, "invalid": 1}


def test_files_still_being_written_are_skipped_until_stable(tmp_path):
    database = Database(tmp_path / "db.sqlite")
    mount = make_watch(tmp_path)
    growing = mount / "GARMIN" / "ACTIVITY" / "2026-11-02-08-00-00.FIT"

    calls = []

    def settle(_seconds):
        if not calls:  # the watch is still writing during the first settle only
            growing.write_bytes(fit_bytes(b"RUN2-STILL-RECORDING"))
        calls.append(_seconds)

    importer = WatchImporter(database, tmp_path / "data", stable_wait=1, sleep=settle)
    importer.initialize()
    result = importer.import_mount(mount)
    assert result["unstable"] == 1
    assert result["files"] == 4
    # Next connection: the finished file is stable and gets imported.
    assert importer.import_mount(mount)["files"] == 1


def test_missing_garmin_directory_is_refused(setup, tmp_path):
    importer, *_ = setup
    empty = tmp_path / "usb"
    empty.mkdir()
    with pytest.raises(ImportErrorSafe):
        importer.import_mount(empty)


def test_size_limit_and_low_disk_space_stop_safely(tmp_path):
    mount = make_watch(tmp_path)
    small = WatchImporter(Database(tmp_path / "a.sqlite"), tmp_path / "a", stable_wait=0, max_file_bytes=10)
    small.initialize()
    assert small.import_mount(mount)["files"] == 0
    full = WatchImporter(Database(tmp_path / "b.sqlite"), tmp_path / "b", stable_wait=0, disk_reserve=10**18)
    full.initialize()
    result = full.import_mount(mount)
    assert result["low_disk"] is True and result["files"] == 0


def test_legacy_v1_sessions_are_registered_once_in_place_without_duplicates(setup):
    importer, database, data_root, mount = setup
    first = data_root / "garmin_092349BMAY2026" / "Garmin" / "Activity"
    second = data_root / "garmin_101138BMAY2026" / "Garmin" / "Activity"
    first.mkdir(parents=True)
    second.mkdir(parents=True)
    (first / "2026-11-01-08-00-00.fit").write_bytes(fit_bytes(b"RUN1"))
    (second / "2026-11-01-08-00-00.fit").write_bytes(fit_bytes(b"RUN1"))  # v1 re-copied it
    (second / "2026-04-05-16-50-12.fit").write_bytes(fit_bytes(b"OLD"))
    summary = importer.import_legacy_v1()
    assert summary == {"sessions": 2, "files": 2, "duplicates": 1, "invalid": 0}
    assert importer.import_legacy_v1() == {"skipped": True}
    assert (second / "2026-11-01-08-00-00.fit").exists()  # nothing deleted
    storage = Storage(database, data_root)
    labels = sorted(s["label"] for s in storage.list_sessions())
    assert labels == ["v1 · garmin_092349BMAY2026", "v1 · garmin_101138BMAY2026"]
    # The watch still holds RUN1: it is recognised by content, not copied again.
    result = importer.import_mount(mount)
    assert result["duplicates"] == 1 and result["files"] == 4


def test_initialize_marks_interrupted_sessions_and_removes_partial_copies(tmp_path):
    database = Database(tmp_path / "db.sqlite")
    importer = WatchImporter(database, tmp_path / "data", stable_wait=0)
    importer.initialize()
    importer._create_session("crashed")
    leftover = tmp_path / "data" / "tmp" / ".import-abc.part"
    leftover.write_bytes(b"x")
    importer.initialize()
    assert not leftover.exists()
    with database.connect() as connection:
        assert connection.execute("SELECT status FROM import_sessions").fetchone()[0] == "interrupted"


def test_schema_6_migrates_a_v5_database(tmp_path):
    path = tmp_path / "old.sqlite"
    Database(path, {v: MIGRATIONS[v] for v in range(1, 6)}).migrate()
    Database(path).migrate()
    with Database(path).connect() as connection:
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        columns = {row[1] for row in connection.execute("PRAGMA table_info(files)")}
    assert "fit_index_files" not in tables and "watch_seen" in tables
    assert {"device_id", "source_relative_path", "source_mtime"} <= columns


def test_fit_header_validation():
    assert importer_module.parse_fit_header(fit_bytes(b"ab")).data_size == 2
    with pytest.raises(ImportErrorSafe):
        importer_module.parse_fit_header(b"not-fit")


class RecordingLed:
    def __init__(self): self.events = []
    def on(self): self.events.append("on")
    def off(self): self.events.append("off")
    def blink(self, on_time, off_time): self.events.append(("blink", on_time, off_time))
    def close(self): self.events.append("close")


class RecordingQueue:
    def __init__(self): self.events = []
    def enqueue(self, event_type, payload, now=None): self.events.append((event_type, payload))


def test_service_loop_drives_yellow_led_imports_once_and_unmounts(setup, monkeypatch):
    importer, _database, _data_root, mount = setup
    stop = threading.Event()
    led, queue, unmounted = RecordingLed(), RecordingQueue(), []
    present = iter([True])
    monkeypatch.setattr(importer_module, "watch_present", lambda _m: next(present, False))
    monkeypatch.setattr(importer_module.os.path, "ismount", lambda _m: False)

    def unmount(mount_point):
        unmounted.append(mount_point)
        stop.set()
        return True

    importer_module.serve(importer, queue, mount, led, stop, poll=0, unmount=unmount, sleep=lambda _s: None)
    assert unmounted == [mount]
    assert led.events[:5] == [("blink", 0.5, 0.5), "on", ("blink", 0.1, 0.1), "on", ("blink", 0.5, 0.5)]
    assert [event for event, _ in queue.events] == ["import_success", "import_failure"]  # broken.fit is reported


def test_mount_unit_and_unmount_command(monkeypatch):
    assert mount_unit_name(Path("/media/garmin")) == "media-garmin.mount"
    with pytest.raises(ValueError):
        mount_unit_name(Path("/media/../etc"))
    calls = []
    monkeypatch.setattr(importer_module.subprocess, "run",
                        lambda argv, **kwargs: calls.append(argv) or subprocess.CompletedProcess(argv, 0))
    assert importer_module.unmount_watch(Path("/media/garmin")) is True
    assert calls == [["/usr/bin/systemctl", "--no-ask-password", "stop", "media-garmin.mount"]]


def test_blinking_led_thread_stops_and_leaves_line_off():
    writes = []
    led = BlinkingLed(writes.append)
    led.blink(0.005, 0.005)
    time.sleep(0.05)
    led.off()
    assert True in writes and writes[-1] is False
    assert led._thread is None


def test_units_and_rules_give_the_importer_exactly_what_it_needs():
    importer_unit = (ROOT / "systemd/garmin-node-importer.service").read_text()
    web_unit = (ROOT / "systemd/garmin-node-web.service").read_text()
    assert "Type=simple" in importer_unit and "Restart=always" in importer_unit
    assert "ProtectHome=read-only" in importer_unit
    assert "ReadWritePaths=/home/garmin-node/data\n" in importer_unit
    assert "SupplementaryGroups=gpio" in importer_unit
    assert "RestrictAddressFamilies=AF_UNIX\n" in importer_unit
    assert "ReadWritePaths=/home/garmin-node/data\n" in web_unit

    udev = (ROOT / "deployment/udev/70-garmin-node-watch.rules").read_text()
    assert 'ATTRS{idVendor}=="091e"' in udev and 'ENV{UDISKS_IGNORE}="1"' in udev
    assert 'RUN+="/usr/local/lib/garmin-node/garmin-node-watch-mount $devnode"' in udev

    polkit = (ROOT / "deployment/polkit/50-garmin-node-watch.rules").read_text()
    assert 'subject.user == "garmin-node"' in polkit
    assert 'action.lookup("unit") == "media-garmin.mount"' in polkit
    assert 'action.lookup("verb") == "stop"' in polkit

    helper = ROOT / "scripts/garmin-node-watch-mount"
    text = helper.read_text()
    assert "MODE=ro" in text and "/usr/bin/systemd-mount" in text and "nosuid,nodev,noexec" in text
    refused = subprocess.run(["sh", str(helper), "/dev/mmcblk0p2"], capture_output=True, text=True)
    assert refused.returncode == 2


def fit_with_time_created(unix_seconds: int) -> bytes:
    """Minimal FIT: header + definition(file_id: type, time_created) + data record."""
    definition = bytes([0x40, 0, 0]) + (0).to_bytes(2, "little") + bytes([2, 0, 1, 0x00, 4, 4, 0x86])
    data = bytes([0x00, 4]) + (unix_seconds - importer_module.FIT_EPOCH_OFFSET).to_bytes(4, "little")
    body = definition + data
    return bytes([14, 0x20]) + (2190).to_bytes(2, "little") + len(body).to_bytes(4, "little") + b".FIT" + b"\0\0" + body


def test_fit_time_reads_time_created_and_falls_back_to_the_garmin_name(tmp_path):
    stamp = 1793171798
    good = tmp_path / "Activity.fit"
    good.write_bytes(fit_with_time_created(stamp))
    assert importer_module.fit_time(good) == stamp
    named = tmp_path / "2026-11-01-07-22-43.fit"
    named.write_bytes(fit_bytes(b"NO-RECORDS"))
    assert importer_module.fit_time(named) == int(time.mktime((2026, 11, 1, 7, 22, 43, 0, 0, -1)))
    unknown = tmp_path / "Settings.fit"
    unknown.write_bytes(fit_bytes(b"\x40\x00"))
    assert importer_module.fit_time(unknown) is None


def test_session_is_dated_from_fit_when_the_pi_clock_is_behind(tmp_path):
    database = Database(tmp_path / "db.sqlite")
    mount = tmp_path / "mount"
    activity = mount / "GARMIN" / "Activity"
    activity.mkdir(parents=True)
    (mount / "GARMIN" / "GarminDevice.xml").write_text("<Device><Id>1234567890</Id></Device>")
    newest = 1793514164  # 2026-11-01 07:22
    (activity / "a.fit").write_bytes(fit_with_time_created(newest))
    (activity / "b.fit").write_bytes(fit_with_time_created(newest - 86400))
    stale_clock = 1785056380  # the Pi booted without network: 2026-07-26
    importer = WatchImporter(database, tmp_path / "data", stable_wait=0, clock=lambda: stale_clock)
    importer.initialize()
    result = importer.import_mount(mount)
    with database.connect() as connection:
        row = connection.execute("SELECT label, created_at FROM import_sessions WHERE id=?", (result["session_id"],)).fetchone()
    assert row["created_at"] == newest
    assert time.strftime("%Y-%m-%d %H:%M", time.localtime(newest)) in row["label"]
    assert "čas z FIT" in row["label"]

    # With a correct clock the label keeps the import time.
    database2 = Database(tmp_path / "db2.sqlite")
    importer2 = WatchImporter(database2, tmp_path / "data2", stable_wait=0, clock=lambda: newest + 3600)
    importer2.initialize()
    result2 = importer2.import_mount(mount)
    with database2.connect() as connection:
        row2 = connection.execute("SELECT label, created_at FROM import_sessions WHERE id=?", (result2["session_id"],)).fetchone()
    assert row2["created_at"] == newest + 3600 and "čas z FIT" not in row2["label"]
