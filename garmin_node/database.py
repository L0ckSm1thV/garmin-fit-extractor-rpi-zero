import os
import sqlite3
import time
from pathlib import Path

SCHEMA_VERSION = 8


class SchemaVersionError(RuntimeError):
    pass


MIGRATIONS = {
    1: (
        "CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at INTEGER NOT NULL)",
        "CREATE TABLE auth_config (id INTEGER PRIMARY KEY CHECK(id=1), salt BLOB NOT NULL, pin_hash BLOB NOT NULL, n INTEGER NOT NULL, r INTEGER NOT NULL, p INTEGER NOT NULL, changed_at INTEGER NOT NULL, generation INTEGER NOT NULL)",
        "CREATE TABLE auth_sessions (token_hash TEXT PRIMARY KEY, csrf_hash TEXT NOT NULL, ip TEXT NOT NULL, created_at INTEGER NOT NULL, last_seen_at INTEGER NOT NULL, expires_at INTEGER NOT NULL, generation INTEGER NOT NULL)",
        "CREATE TABLE login_failures (id INTEGER PRIMARY KEY, ip TEXT NOT NULL, attempted_at INTEGER NOT NULL, success INTEGER NOT NULL, delay_seconds INTEGER NOT NULL)",
        "CREATE TABLE import_sessions (id TEXT PRIMARY KEY, label TEXT NOT NULL, created_at INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'completed')",
        "CREATE TABLE files (id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES import_sessions(id), relative_path TEXT NOT NULL, original_relative_path TEXT, name TEXT NOT NULL, size INTEGER NOT NULL, sha256 TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'active', created_at INTEGER NOT NULL)",
        "CREATE TABLE notification_events (id TEXT PRIMARY KEY, event_type TEXT NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, next_attempt_at INTEGER NOT NULL, created_at INTEGER NOT NULL, sent_at INTEGER)",
        "CREATE TABLE notification_attempts (id INTEGER PRIMARY KEY, event_id TEXT NOT NULL REFERENCES notification_events(id), attempted_at INTEGER NOT NULL, success INTEGER NOT NULL, error_class TEXT, detail TEXT)",
        "CREATE TABLE audit_log (id INTEGER PRIMARY KEY, occurred_at INTEGER NOT NULL, action TEXT NOT NULL, source_ip TEXT, object_type TEXT, object_id TEXT, result TEXT NOT NULL, detail TEXT)",
    ),
    2: (
        "CREATE TABLE notification_settings (id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL CHECK(enabled IN (0,1)), secret_ref TEXT, updated_at INTEGER NOT NULL)",
        "INSERT INTO notification_settings(id, enabled, secret_ref, updated_at) VALUES (1, 1, NULL, strftime('%s','now'))",
    ),
    3: (
        "CREATE TABLE notification_event_settings (event_type TEXT PRIMARY KEY, enabled INTEGER NOT NULL CHECK(enabled IN (0,1)), updated_at INTEGER NOT NULL)",
        "INSERT INTO notification_event_settings(event_type, enabled, updated_at) VALUES ('import_success',1,strftime('%s','now')),('import_failure',1,strftime('%s','now')),('remote_upload_failure',1,strftime('%s','now')),('low_disk',1,strftime('%s','now')),('system_error',1,strftime('%s','now'))",
    ),
    4: (
        "CREATE TABLE wifi_profiles (name TEXT PRIMARY KEY, ssid TEXT NOT NULL, password TEXT NOT NULL, priority INTEGER NOT NULL, updated_at INTEGER NOT NULL)",
    ),
    5: (
        "CREATE TABLE fit_index_files (id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES import_sessions(id), relative_path TEXT NOT NULL, name TEXT NOT NULL, size INTEGER NOT NULL, fit_header_size INTEGER NOT NULL, fit_protocol_version INTEGER NOT NULL, fit_profile_version INTEGER NOT NULL, fit_data_size INTEGER NOT NULL, source_mtime INTEGER NOT NULL, created_at INTEGER NOT NULL)",
        "CREATE INDEX fit_index_files_session_idx ON fit_index_files(session_id)",
        "CREATE TABLE runtime_state (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at INTEGER NOT NULL)",
    ),
    # v2.0: one file table for the importer and the UI. The C2 metadata-only
    # index was never populated in production, so it is dropped rather than
    # migrated. watch_seen remembers which watch files already have a verified
    # local copy, so reconnecting does not re-read them; it is also the basis
    # for a later delete-from-watch policy.
    6: (
        "DROP INDEX IF EXISTS fit_index_files_session_idx",
        "DROP TABLE IF EXISTS fit_index_files",
        "ALTER TABLE files ADD COLUMN device_id TEXT",
        "ALTER TABLE files ADD COLUMN source_relative_path TEXT",
        "ALTER TABLE files ADD COLUMN source_mtime INTEGER",
        "CREATE INDEX files_sha256_idx ON files(sha256)",
        # outcome: stored | duplicate (verified local copy exists) | invalid
        # (never copied; must never be deleted from the watch).
        "CREATE TABLE watch_seen (device_id TEXT NOT NULL, source_relative_path TEXT NOT NULL, size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL, sha256 TEXT, file_id TEXT REFERENCES files(id), outcome TEXT NOT NULL CHECK(outcome IN ('stored','duplicate','invalid')), first_seen_at INTEGER NOT NULL, last_seen_at INTEGER NOT NULL, PRIMARY KEY(device_id, source_relative_path, size, mtime_ns))",
    ),
    # v2.0 F3: downloads through the web UI, tracked per browser/device.
    7: (
        "CREATE TABLE download_clients (id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at INTEGER NOT NULL, last_seen_at INTEGER NOT NULL)",
        "CREATE TABLE file_downloads (client_id TEXT NOT NULL REFERENCES download_clients(id) ON DELETE CASCADE, file_id TEXT NOT NULL REFERENCES files(id) ON DELETE CASCADE, downloaded_at INTEGER NOT NULL, PRIMARY KEY(client_id, file_id))",
        "CREATE INDEX file_downloads_file_idx ON file_downloads(file_id)",
    ),
    # v2.0 F4: when a verified file was deleted from the watch.
    8: (
        "ALTER TABLE watch_seen ADD COLUMN deleted_at INTEGER",
    ),
}


class Database:
    def __init__(self, path: Path, migrations=None):
        self.path = Path(path)
        self.migrations = MIGRATIONS if migrations is None else migrations
        self.schema_version = max(self.migrations, default=0)

    def connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def migrate(self):
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                connection.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, applied_at INTEGER NOT NULL)")
                current = connection.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()[0]
                if current > self.schema_version:
                    raise SchemaVersionError(f"database schema {current} is newer than supported schema {self.schema_version}")
                for version in range(current + 1, self.schema_version + 1):
                    for statement in self.migrations[version]:
                        connection.execute(statement)
                    connection.execute("INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)", (version, int(time.time())))
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    def backup(self, backup_dir: Path) -> Path:
        if not self.path.exists():
            raise FileNotFoundError(self.path)
        backup_dir = Path(backup_dir)
        backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        target = backup_dir / f"{self.path.stem}-{time.time_ns()}{self.path.suffix}.bak"
        temporary = target.with_suffix(target.suffix + ".tmp")
        try:
            with self.connect() as source, sqlite3.connect(temporary) as destination:
                source.backup(destination)
            os.replace(temporary, target)
            os.chmod(target, 0o600)
            return target
        except Exception:
            temporary.unlink(missing_ok=True)
            raise
