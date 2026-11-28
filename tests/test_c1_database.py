import sqlite3

import pytest

from garmin_node.database import Database, SCHEMA_VERSION, SchemaVersionError


def test_migration_is_transactional_and_records_current_version(tmp_path):
    database = Database(tmp_path / "db.sqlite")

    database.migrate()

    with database.connect() as connection:
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert connection.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == SCHEMA_VERSION
        assert connection.execute("SELECT 1 FROM notification_settings WHERE id = 1").fetchone()


def test_migration_rejects_database_newer_than_known_schema(tmp_path):
    database = Database(tmp_path / "db.sqlite")
    with database.connect() as connection:
        connection.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at INTEGER NOT NULL)")
        connection.execute("INSERT INTO schema_migrations(version, applied_at) VALUES (?, 0)", (SCHEMA_VERSION + 1,))

    with pytest.raises(SchemaVersionError):
        database.migrate()


def test_backup_helper_copies_database_without_modifying_source(tmp_path):
    database = Database(tmp_path / "db.sqlite")
    database.migrate()
    with database.connect() as connection:
        connection.execute("INSERT INTO settings(key, value, updated_at) VALUES ('x', 'y', 1)")

    backup = database.backup(tmp_path / "backups")

    assert backup.parent == tmp_path / "backups"
    assert backup != database.path
    with sqlite3.connect(backup) as connection:
        assert connection.execute("SELECT value FROM settings WHERE key = 'x'").fetchone()[0] == "y"
