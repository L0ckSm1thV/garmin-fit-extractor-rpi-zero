import pytest

from garmin_node.database import Database
from garmin_node.storage import Storage


def registered_file(tmp_path):
    root = tmp_path / "data"
    storage = Storage(Database(tmp_path / "db.sqlite"), root)
    storage.initialize()
    source = root / "sessions" / "source.fit"
    source.write_bytes(b"safe-data")
    session_id = storage.add_session("session")
    return storage, source, storage.register_file(session_id, source)


def test_trash_rolls_back_file_move_when_database_update_fails(tmp_path, monkeypatch):
    storage, source, file_id = registered_file(tmp_path)

    def fail(*_args, **_kwargs):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(storage, "_set_file_location", fail)
    with pytest.raises(RuntimeError):
        storage.trash_file(file_id)

    assert source.read_bytes() == b"safe-data"
    assert storage._row(file_id)["state"] == "active"


def test_export_is_atomic_and_never_leaves_temporary_file(tmp_path):
    storage, _source, file_id = registered_file(tmp_path)

    exported = storage.export_file(file_id)

    assert exported.read_bytes() == b"safe-data"
    assert not list((storage.root / "export").glob("*.tmp"))


def test_restore_collision_keeps_file_safely_in_trash(tmp_path):
    storage, source, file_id = registered_file(tmp_path)
    storage.trash_file(file_id)
    source.write_bytes(b"replacement")

    with pytest.raises(FileExistsError):
        storage.restore_file(file_id)

    assert storage._row(file_id)["state"] == "trash"
    assert storage.open_file(file_id).read_bytes() == b"safe-data"
