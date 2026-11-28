from pathlib import Path
from garmin_node.database import Database
from garmin_node.storage import Storage, UnsafePath


def test_file_lifecycle_and_zip_is_confined_to_test_root(tmp_path):
    root = tmp_path / "test-data"
    storage = Storage(Database(tmp_path / "db.sqlite"), root)
    storage.initialize()
    source = root / "sessions" / "s1" / "activity.fit"
    source.parent.mkdir(parents=True); source.write_bytes(b"FAKE-FIT")
    session_id = storage.add_session("test session")
    file_id = storage.register_file(session_id, source)
    assert storage.open_file(file_id).read_bytes() == b"FAKE-FIT"
    archive = storage.create_zip(session_id)
    assert archive.parent == root / "tmp"
    assert archive.exists()
    exported = storage.export_file(file_id)
    assert exported.parent == root / "export"
    storage.trash_file(file_id)
    assert not source.exists()
    storage.restore_file(file_id)
    assert source.exists()


def test_symlink_outside_root_is_rejected(tmp_path):
    root = tmp_path / "test-data"
    storage = Storage(Database(tmp_path / "db.sqlite"), root)
    storage.initialize()
    outside = tmp_path / "outside.fit"; outside.write_bytes(b"no")
    link = root / "sessions" / "s1" / "bad.fit"; link.parent.mkdir(parents=True)
    link.symlink_to(outside)
    session_id = storage.add_session("s")
    try:
        storage.register_file(session_id, link)
    except UnsafePath:
        pass
    else:
        raise AssertionError("outside symlink accepted")
