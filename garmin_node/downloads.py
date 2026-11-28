"""v2.0 F3: per-device downloads through the web UI (no extra apps).

Every browser that downloads files registers once as a named *download
client* (e.g. "Telefon", "Notebook"). The server remembers which active files
each client has confirmed, so "download new" hands every device each file
exactly once. Files are presented in a readable layout by watch folder::

    Activity/2026-11-01-07-22-43.fit
    Monitor/2026-11-28_113112_MBSB3900.FIT
    Settings/2026-11-28_121500_Settings.fit

Names that do not already start with a date get the watch file time (or the
import time) as prefix, so repeating names such as Settings.fit never collide.
"""
from __future__ import annotations

import os
import re
import tempfile
import time
import uuid
import zipfile
from pathlib import Path, PurePosixPath

from .audit import write_audit

_DATED = re.compile(r"^\d{4}-\d{2}-\d{2}")
_SAFE = re.compile(r"[^A-Za-z0-9._-]+")
_CLIENT_ID = re.compile(r"^[0-9a-f]{32}$")
OTHER_FOLDER = "Other"


class DownloadError(ValueError):
    pass


def _safe_component(value: str, fallback: str) -> str:
    cleaned = _SAFE.sub("_", value).strip("._") or fallback
    return cleaned[:96]


def export_path(row) -> str:
    """Readable, deterministic path of a stored file inside a download."""
    source = PurePosixPath(row["source_relative_path"] or row["original_relative_path"] or row["name"])
    parts = [part for part in source.parts[:-1] if part not in ("", ".", "..")]
    lowered = [part.lower() for part in parts]
    if "garmin" in lowered:
        parts = parts[lowered.index("garmin") + 1:]
    folder = _safe_component(parts[0], OTHER_FOLDER) if parts else OTHER_FOLDER
    name = _safe_component(row["name"], "file.fit")
    if not _DATED.match(name):
        stamp = row["source_mtime"] or row["created_at"] or 0
        name = time.strftime("%Y-%m-%d_%H%M%S_", time.localtime(int(stamp))) + name
    return f"{folder}/{name}"


class DownloadTracker:
    def __init__(self, db, storage, *, clock=time.time):
        self.db, self.storage, self.clock = db, storage, clock

    # -- clients -----------------------------------------------------------
    def register_client(self, name: str) -> dict:
        name = (name or "").strip()
        if not 1 <= len(name) <= 40 or any(ord(ch) < 32 for ch in name):
            raise DownloadError("device name must have 1-40 characters")
        client_id, now = uuid.uuid4().hex, int(self.clock())
        with self.db.connect() as connection:
            connection.execute("INSERT INTO download_clients(id,name,created_at,last_seen_at) VALUES(?,?,?,?)",
                                (client_id, name, now, now))
        write_audit(self.db, "download_client_added", "success", object_type="download_client", object_id=client_id, detail=name)
        return {"id": client_id, "name": name}

    def client(self, client_id: str) -> dict:
        if not _CLIENT_ID.fullmatch(client_id or ""):
            raise DownloadError("unknown device")
        with self.db.connect() as connection:
            row = connection.execute("SELECT id,name FROM download_clients WHERE id=?", (client_id,)).fetchone()
            if row is None:
                raise DownloadError("unknown device")
            connection.execute("UPDATE download_clients SET last_seen_at=? WHERE id=?", (int(self.clock()), client_id))
        return dict(row)

    def clients(self) -> list[dict]:
        with self.db.connect() as connection:
            rows = connection.execute(
                "SELECT c.id, c.name, c.last_seen_at, COUNT(d.file_id) AS downloaded FROM download_clients c "
                "LEFT JOIN file_downloads d ON d.client_id=c.id GROUP BY c.id ORDER BY c.name").fetchall()
        return [dict(row) for row in rows]

    # -- files -------------------------------------------------------------
    def pending(self, client_id: str) -> list[dict]:
        self.client(client_id)
        with self.db.connect() as connection:
            rows = connection.execute(
                "SELECT f.* FROM files f WHERE f.state='active' AND NOT EXISTS "
                "(SELECT 1 FROM file_downloads d WHERE d.client_id=? AND d.file_id=f.id) "
                "ORDER BY COALESCE(f.source_mtime, f.created_at), f.name", (client_id,)).fetchall()
        return [{"id": row["id"], "path": export_path(row), "size": row["size"], "sha256": row["sha256"]} for row in rows]

    def _selected(self, client_id: str, file_ids) -> list[dict]:
        wanted = list(dict.fromkeys(file_ids or []))
        if not wanted:
            raise DownloadError("no files selected")
        available = {item["id"]: item for item in self.pending(client_id)}
        missing = [file_id for file_id in wanted if file_id not in available]
        if missing:
            raise DownloadError("some files are not pending for this device")
        return [available[file_id] for file_id in wanted]

    def build_zip(self, client_id: str, file_ids) -> Path:
        items = self._selected(client_id, file_ids)
        if sum(item["size"] for item in items) > self.storage.max_zip_bytes:
            raise DownloadError("download exceeds the ZIP size limit")
        tmp = self.storage.root / "tmp"
        descriptor, name = tempfile.mkstemp(prefix=".archive-", suffix=".tmp", dir=tmp)
        os.close(descriptor)
        temporary = Path(name)
        target = tmp / f"download-{client_id}.zip"
        try:
            with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as archive:
                for item in items:
                    archive.write(self.storage.open_file(item["id"]), arcname=item["path"])
            os.chmod(temporary, 0o600)
            os.replace(temporary, target)
        except Exception:
            temporary.unlink(missing_ok=True)
            raise
        return target

    def acknowledge(self, client_id: str, file_ids) -> int:
        client = self.client(client_id)
        items = self._selected(client_id, file_ids)
        now = int(self.clock())
        with self.db.connect() as connection:
            connection.executemany("INSERT OR IGNORE INTO file_downloads(client_id,file_id,downloaded_at) VALUES(?,?,?)",
                                   [(client_id, item["id"], now) for item in items])
        write_audit(self.db, "download", "success", object_type="download_client", object_id=client_id,
                    detail=f"{client['name']}: {len(items)} files")
        return len(items)

    def downloaded_anywhere(self, file_id: str) -> bool:
        """For F4: has at least one device confirmed this file?"""
        with self.db.connect() as connection:
            return connection.execute("SELECT 1 FROM file_downloads WHERE file_id=? LIMIT 1", (file_id,)).fetchone() is not None
