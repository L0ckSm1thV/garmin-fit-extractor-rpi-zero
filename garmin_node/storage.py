import hashlib
import os
import shutil
import stat
import tempfile
import time
import threading
import uuid
import zipfile
from pathlib import Path

from .audit import write_audit


class UnsafePath(ValueError):
    pass


class Storage:
    def __init__(self, db, root, max_zip_bytes=32 * 1024 * 1024):
        self.db, self.root, self.max_zip_bytes = db, Path(root).resolve(), max_zip_bytes
        self._mutation_lock = threading.RLock()

    def initialize(self):
        self.db.migrate()
        for name in ("sessions", "export", "trash", "runtime", "tmp", "fixtures"):
            (self.root / name).mkdir(mode=0o700, parents=True, exist_ok=True)

    def _safe(self, path):
        path = Path(path)
        if path.is_symlink():
            raise UnsafePath("symlink refused")
        resolved = path.resolve(strict=True)
        try:
            resolved.relative_to(self.root)
        except ValueError as exc:
            raise UnsafePath("outside data root") from exc
        if not stat.S_ISREG(resolved.stat().st_mode):
            raise UnsafePath("not a regular file")
        return resolved

    def _destination(self, path):
        path = Path(path)
        parent = path.parent.resolve(strict=True)
        try:
            parent.relative_to(self.root)
        except ValueError as exc:
            raise UnsafePath("destination outside data root") from exc
        if parent.is_symlink() or path.is_symlink():
            raise UnsafePath("symlink destination refused")
        return parent / path.name

    def _set_file_location(self, file_id, destination, state):
        with self.db.connect() as connection:
            connection.execute(
                "UPDATE files SET relative_path=?,state=? WHERE id=?",
                (str(destination.relative_to(self.root)), state, file_id),
            )

    def add_session(self, label):
        session_id = uuid.uuid4().hex
        with self.db.connect() as connection:
            connection.execute("INSERT INTO import_sessions(id,label,created_at,status) VALUES(?,?,?,'completed')", (session_id, label, int(time.time())))
        return session_id

    def register_file(self, session_id, path):
        source = self._safe(path)
        relative = str(source.relative_to(self.root))
        file_id = uuid.uuid4().hex
        data = source.read_bytes()
        with self.db.connect() as connection:
            connection.execute(
                "INSERT INTO files(id,session_id,relative_path,original_relative_path,name,size,sha256,state,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (file_id, session_id, relative, relative, source.name, len(data), hashlib.sha256(data).hexdigest(), "active", int(time.time())),
            )
        return file_id

    def _row(self, file_id):
        with self.db.connect() as connection:
            row = connection.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
        if not row:
            raise FileNotFoundError(file_id)
        return row

    def open_file(self, file_id):
        return self._safe(self.root / self._row(file_id)["relative_path"])

    def list_sessions(self):
        with self.db.connect() as connection:
            return [dict(row) for row in connection.execute("SELECT * FROM import_sessions ORDER BY created_at DESC")]

    def files_for_session(self, session_id):
        with self.db.connect() as connection:
            return [dict(row) for row in connection.execute("SELECT id,name,size,state FROM files WHERE session_id=? ORDER BY name", (session_id,))]

    def metrics(self):
        with self.db.connect() as connection:
            sessions = connection.execute("SELECT COUNT(*) FROM import_sessions").fetchone()[0]
            files = connection.execute("SELECT COUNT(*) FROM files WHERE state='active'").fetchone()[0]
            trash = connection.execute("SELECT COUNT(*) FROM files WHERE state='trash'").fetchone()[0]
        return {"sessions": sessions, "files": files, "trash": trash}

    def create_zip(self, session_id):
        rows = self.files_for_session(session_id)
        total = sum(row["size"] for row in rows if row["state"] == "active")
        if total > self.max_zip_bytes:
            raise ValueError("export size limit")
        output = self._destination(self.root / "tmp" / f"session-{session_id}.zip")
        descriptor, temporary_name = tempfile.mkstemp(prefix=".archive-", suffix=".tmp", dir=output.parent)
        os.close(descriptor)
        temporary = Path(temporary_name)
        try:
            with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as archive:
                for row in rows:
                    if row["state"] == "active":
                        source = self.open_file(row["id"])
                        archive.write(source, arcname=source.name)
            os.replace(temporary, output)
            return output
        except Exception:
            temporary.unlink(missing_ok=True)
            raise

    def export_file(self, file_id):
        source = self.open_file(file_id)
        destination = self._destination(self.root / "export" / f"{file_id}-{source.name}")
        descriptor, temporary_name = tempfile.mkstemp(prefix=".export-", suffix=".tmp", dir=destination.parent)
        os.close(descriptor)
        temporary = Path(temporary_name)
        try:
            shutil.copyfile(source, temporary)
            os.chmod(temporary, stat.S_IRUSR | stat.S_IWUSR)
            os.replace(temporary, destination)
            return destination
        except Exception:
            temporary.unlink(missing_ok=True)
            raise

    def cleanup_temporary_files(self, now=None, max_age=3600):
        """Remove only aged private temporary artifacts left by interrupted exports."""
        now = time.time() if now is None else now
        removed = 0
        for directory, prefix in ((self.root / "tmp", ".archive-"), (self.root / "export", ".export-")):
            for candidate in directory.iterdir():
                if candidate.is_file() and candidate.name.startswith(prefix) and candidate.name.endswith(".tmp") and candidate.stat().st_mtime <= now - max_age:
                    candidate.unlink()
                    removed += 1
        return removed

    def trash_file(self, file_id):
        with self._mutation_lock:
            row = self._row(file_id)
            if row["state"] != "active":
                raise ValueError("file is not active")
            source = self.open_file(file_id)
            destination = self._destination(self.root / "trash" / f"{file_id}-{source.name}")
            if destination.exists():
                raise FileExistsError(destination.name)
            os.replace(source, destination)
            try:
                self._set_file_location(file_id, destination, "trash")
            except Exception:
                os.replace(destination, source)
                raise
            write_audit(self.db, "file_trash", "success", object_type="file", object_id=file_id)

    def restore_file(self, file_id):
        with self._mutation_lock:
            row = self._row(file_id)
            if row["state"] != "trash":
                raise ValueError("file is not in trash")
            source = self.open_file(file_id)
            destination = self._destination(self.root / row["original_relative_path"])
            if destination.exists():
                raise FileExistsError(destination.name)
            os.replace(source, destination)
            try:
                self._set_file_location(file_id, destination, "active")
            except Exception:
                os.replace(destination, source)
                raise
            write_audit(self.db, "file_restore", "success", object_type="file", object_id=file_id)
