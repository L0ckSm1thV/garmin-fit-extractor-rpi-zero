"""Garmin Node v2.0 watch importer.

Long-running worker that owns the yellow LED and copies FIT files from a
Garmin watch mounted (read-only) at ``/media/garmin`` into the local data root.

Per connection:
- yellow slow blink while waiting, steady when the watch is recognised,
  fast blink while copying, steady ~1 s when done (safe to disconnect);
- only files not seen before are read (``watch_seen``); each copy is streamed
  to a private ``.part`` file, hashed (SHA-256), fsynced, validated as FIT and
  atomically renamed into ``sessions/<id>/<Activity|...>/<name>``;
- identical content already stored is not duplicated;
- the watch is unmounted through its systemd mount unit when finished.

The importer never performs any network operation and never writes the red
network LED; the only subprocess it runs is ``systemctl stop <mount unit>``.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from .audit import write_audit

LOG = logging.getLogger("garmin_node.importer")

DEFAULT_MOUNT_POINT = Path("/media/garmin")
# Every FIT file below GARMIN/ is copied (activities, health/Monitor, Sleep,
# HRVStatus, Metrics, settings, sports, records, Firstbeat backups ...), except
# these system folders: firmware, apps, text resources, files queued *to* the
# watch and its scratch space. Compared case-insensitively.
# v2.0 F4: with the web toggle on, the whole Activity and Location folders are
# emptied right after the import of the same connection - but only files whose
# verified copy is on the SD card; anything not safely copied stays.
DELETE_DIRS = frozenset({"activity", "location"})
WATCH_DELETE_FLAG = "watch-delete.enabled"
EXCLUDED_DIRS = frozenset({"remotesw", "apps", "text", "extdata", "newfiles", "tempfit", "debug"})
MAX_FILE_BYTES = 64 * 1024 * 1024
DISK_RESERVE_BYTES = 64 * 1024 * 1024
STABLE_WAIT_SECONDS = 2.0
POLL_SECONDS = 2.0
LEGACY_STATE_KEY = "legacy_v1_import"
TMP_PREFIX = ".import-"
DEVICE_ID_RE = re.compile(rb"<Id>\s*(\d{1,20})\s*</Id>")
SYSTEMCTL = "/usr/bin/systemctl"


class ImportErrorSafe(ValueError):
    """An expected, non-fatal import problem (bad FIT, no Garmin directory...)."""


class LowDiskSpace(RuntimeError):
    pass


@dataclass(frozen=True)
class FitMetadata:
    header_size: int
    protocol_version: int
    profile_version: int
    data_size: int


def parse_fit_header(header: bytes) -> FitMetadata:
    if len(header) < 12 or header[0] not in (12, 14) or header[8:12] != b".FIT":
        raise ImportErrorSafe("not a valid FIT header")
    if len(header) < header[0]:
        raise ImportErrorSafe("truncated FIT header")
    return FitMetadata(
        header[0], header[1],
        int.from_bytes(header[2:4], "little"),
        int.from_bytes(header[4:8], "little"),
    )


def fit_metadata(path: Path) -> FitMetadata:
    """Validate a FIT file by reading only its first 14 bytes."""
    with Path(path).open("rb") as stream:
        return parse_fit_header(stream.read(14))


FIT_EPOCH_OFFSET = 631065600          # 1989-12-31T00:00:00Z
PLAUSIBLE_AFTER = 1420070400          # 2015-01-01: older values mean "unset"
_NAME_STAMP = re.compile(r"(\d{4})-(\d{2})-(\d{2})-(\d{2})-(\d{2})-(\d{2})")


def _fit_time_created(data: bytes) -> int | None:
    """Return file_id.time_created (unix seconds) from a FIT byte prefix."""
    try:
        header = parse_fit_header(data[:14])
    except ImportErrorSafe:
        return None
    offset, end = header.header_size, min(len(data), header.header_size + header.data_size)
    definitions: dict[int, tuple[int, bool, list[tuple[int, int]], int]] = {}
    for _record in range(64):
        if offset >= end:
            return None
        record = data[offset]; offset += 1
        if record & 0x80:                                  # compressed timestamp data
            local = (record >> 5) & 0x03
        elif record & 0x40:                                # definition message
            local = record & 0x0F
            if offset + 5 > end:
                return None
            big = data[offset + 1] == 1
            number = int.from_bytes(data[offset + 2:offset + 4], "big" if big else "little")
            count = data[offset + 4]; offset += 5
            fields = [(data[offset + 3 * i], data[offset + 3 * i + 1]) for i in range(count)]
            offset += 3 * count
            developer = 0
            if record & 0x20:
                dev_count = data[offset]; offset += 1
                developer = sum(data[offset + 3 * i + 1] for i in range(dev_count))
                offset += 3 * dev_count
            definitions[local] = (number, big, fields, developer)
            continue
        else:
            local = record & 0x0F
        if local not in definitions:
            return None
        number, big, fields, developer = definitions[local]
        position = offset
        for field, size in fields:
            if number == 0 and field == 4 and size == 4 and position + 4 <= end:
                value = int.from_bytes(data[position:position + 4], "big" if big else "little")
                if value in (0, 0xFFFFFFFF):
                    return None
                stamp = value + FIT_EPOCH_OFFSET
                return stamp if stamp >= PLAUSIBLE_AFTER else None
            position += size
        offset = position + developer
    return None


def fit_time(path: Path) -> int | None:
    """Creation time of a FIT file: file_id.time_created, else its Garmin name."""
    try:
        with Path(path).open("rb") as stream:
            stamp = _fit_time_created(stream.read(4096))
    except (OSError, IndexError):   # truncated or unusual record layout
        stamp = None
    if stamp is not None:
        return stamp
    match = _NAME_STAMP.search(Path(path).name)
    if match:
        try:
            stamp = int(time.mktime(time.strptime("-".join(match.groups()), "%Y-%m-%d-%H-%M-%S")))
        except (ValueError, OverflowError):
            return None
        return stamp if stamp >= PLAUSIBLE_AFTER else None
    return None


def _child(parent: Path, name: str, *, directory: bool) -> Path | None:
    """Case-insensitive lookup of a real (non-symlink) child; FAT is case-insensitive."""
    try:
        with os.scandir(parent) as entries:
            for entry in entries:
                if entry.name.lower() != name.lower() or entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False) if directory else entry.is_file(follow_symlinks=False):
                    return Path(entry.path)
    except OSError:
        return None
    return None


def garmin_root(mount: Path) -> Path | None:
    return _child(Path(mount), "Garmin", directory=True)


def read_device_id(garmin: Path) -> str:
    """Unit ID from GarminDevice.xml (regex on a bounded read; no XML parser)."""
    xml = _child(garmin, "GarminDevice.xml", directory=False)
    if xml is None:
        return "unknown"
    try:
        with xml.open("rb") as stream:
            match = DEVICE_ID_RE.search(stream.read(64 * 1024))
    except OSError:
        return "unknown"
    return match.group(1).decode() if match else "unknown"


@dataclass(frozen=True)
class Candidate:
    path: Path
    relative: str
    size: int
    mtime_ns: int


def scan_candidates(garmin: Path, excluded=EXCLUDED_DIRS) -> list[Candidate]:
    found: list[Candidate] = []
    try:
        with os.scandir(garmin) as entries:
            folders = sorted(Path(entry.path) for entry in entries
                             if entry.is_dir(follow_symlinks=False) and entry.name.lower() not in excluded)
    except OSError:
        return found
    for directory in folders:
        for current, _dirs, files in os.walk(directory, followlinks=False):
            for filename in files:
                if not filename.lower().endswith(".fit"):
                    continue
                path = Path(current) / filename
                try:
                    info = os.lstat(path)
                except OSError:
                    continue
                if not stat.S_ISREG(info.st_mode):
                    continue
                found.append(Candidate(path, path.relative_to(garmin).as_posix(), info.st_size, info.st_mtime_ns))
    found.sort(key=lambda item: item.mtime_ns, reverse=True)
    return found


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


class WatchImporter:
    def __init__(self, db, data_root: Path, *, excluded_dirs=EXCLUDED_DIRS, stable_wait=STABLE_WAIT_SECONDS,
                 max_file_bytes=MAX_FILE_BYTES, disk_reserve=DISK_RESERVE_BYTES, clock=time.time, sleep=time.sleep):
        self.db = db
        self.data_root = Path(data_root).resolve()
        self.sessions_dir = self.data_root / "sessions"
        self.tmp_dir = self.data_root / "tmp"
        self.excluded_dirs = frozenset(name.lower() for name in excluded_dirs)
        self.stable_wait, self.max_file_bytes, self.disk_reserve = stable_wait, max_file_bytes, disk_reserve
        self.clock, self.sleep = clock, sleep

    # -- setup -----------------------------------------------------------
    def initialize(self) -> None:
        self.db.migrate()
        for directory in (self.sessions_dir, self.tmp_dir):
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        for leftover in self.tmp_dir.glob(TMP_PREFIX + "*.part"):
            leftover.unlink(missing_ok=True)
        with self.db.connect() as connection:
            connection.execute("UPDATE import_sessions SET status='interrupted' WHERE status='importing'")

    # -- database helpers ------------------------------------------------
    def _known(self, device_id: str, candidate: Candidate) -> bool:
        with self.db.connect() as connection:
            row = connection.execute(
                "SELECT 1 FROM watch_seen WHERE device_id=? AND source_relative_path=? AND size=? AND mtime_ns=?",
                (device_id, candidate.relative, candidate.size, candidate.mtime_ns),
            ).fetchone()
            if row:
                connection.execute(
                    "UPDATE watch_seen SET last_seen_at=? WHERE device_id=? AND source_relative_path=? AND size=? AND mtime_ns=?",
                    (int(self.clock()), device_id, candidate.relative, candidate.size, candidate.mtime_ns),
                )
        return row is not None

    def _remember(self, connection, device_id: str, candidate: Candidate, digest: str | None,
                  file_id: str | None, outcome: str) -> None:
        now = int(self.clock())
        connection.execute(
            "INSERT INTO watch_seen(device_id,source_relative_path,size,mtime_ns,sha256,file_id,outcome,first_seen_at,last_seen_at) "
            "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(device_id,source_relative_path,size,mtime_ns) DO UPDATE SET last_seen_at=excluded.last_seen_at",
            (device_id, candidate.relative, candidate.size, candidate.mtime_ns, digest, file_id, outcome, now, now),
        )

    def _remember_invalid(self, device_id: str, candidate: Candidate, digest: str | None = None) -> None:
        with self.db.connect() as connection:
            self._remember(connection, device_id, candidate, digest, None, "invalid")

    def _existing_file_id(self, digest: str) -> str | None:
        with self.db.connect() as connection:
            row = connection.execute("SELECT id FROM files WHERE sha256=? ORDER BY created_at LIMIT 1", (digest,)).fetchone()
        return row["id"] if row else None

    def _create_session(self, label: str, created_at: int | None = None) -> str:
        session_id = uuid.uuid4().hex
        with self.db.connect() as connection:
            connection.execute(
                "INSERT INTO import_sessions(id,label,created_at,status) VALUES(?,?,?,'importing')",
                (session_id, label, int(self.clock()) if created_at is None else created_at),
            )
        return session_id

    def _date_session(self, session_id: str, newest_fit: int | None, device_id: str, *, keep_label: bool) -> None:
        """The Pi has no RTC: when its clock is behind the newest FIT file, date
        the session from the FIT data instead of the wrong system clock."""
        if newest_fit is None or int(self.clock()) >= newest_fit - 60:
            return
        stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(newest_fit))
        with self.db.connect() as connection:
            if keep_label:
                connection.execute("UPDATE import_sessions SET created_at=? WHERE id=?", (newest_fit, session_id))
            else:
                connection.execute("UPDATE import_sessions SET created_at=?, label=? WHERE id=?",
                                   (newest_fit, f"Hodinky {device_id} · {stamp} (čas z FIT)", session_id))

    def _finish_session(self, session_id: str) -> None:
        with self.db.connect() as connection:
            connection.execute("UPDATE import_sessions SET status='completed' WHERE id=?", (session_id,))

    # -- copying ---------------------------------------------------------
    def _check_space(self, size: int) -> None:
        if shutil.disk_usage(self.data_root).free < size + self.disk_reserve:
            raise LowDiskSpace("not enough free space on the data volume")

    def _copy_to_tmp(self, source: Path) -> tuple[Path, str]:
        descriptor, name = tempfile.mkstemp(prefix=TMP_PREFIX, suffix=".part", dir=self.tmp_dir)
        temporary, digest, copied = Path(name), hashlib.sha256(), 0
        try:
            with os.fdopen(descriptor, "wb") as output, source.open("rb") as stream:
                while chunk := stream.read(1024 * 1024):
                    copied += len(chunk)
                    if copied > self.max_file_bytes:
                        raise ImportErrorSafe("file exceeds the size limit")
                    digest.update(chunk)
                    output.write(chunk)
                output.flush()
                os.fsync(output.fileno())
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
        return temporary, digest.hexdigest()

    def _stable(self, candidates: list[Candidate]) -> tuple[list[Candidate], int]:
        """One shared settle period for all new files instead of one per file."""
        if not candidates or self.stable_wait <= 0:
            return candidates, 0
        self.sleep(self.stable_wait)
        stable = []
        for candidate in candidates:
            try:
                info = os.lstat(candidate.path)
            except OSError:
                continue
            if info.st_size == candidate.size and info.st_mtime_ns == candidate.mtime_ns:
                stable.append(candidate)
        return stable, len(candidates) - len(stable)

    def import_mount(self, mount: Path, label: str | None = None) -> dict[str, object]:
        garmin = garmin_root(mount)
        if garmin is None:
            raise ImportErrorSafe("no Garmin directory on the device")
        device_id = read_device_id(garmin)
        new, known = [], []
        for candidate in scan_candidates(garmin, self.excluded_dirs):
            (known if self._known(device_id, candidate) else new).append(candidate)
        stable, unstable = self._stable(new)
        result: dict[str, object] = {
            "session_id": None, "device_id": device_id, "files": 0, "duplicates": 0,
            "invalid": 0, "failed": 0, "unstable": unstable, "low_disk": False, "deleted": 0,
        }
        session_id = None
        newest_fit = None
        for candidate in stable:
            if candidate.size > self.max_file_bytes:
                self._remember_invalid(device_id, candidate)
                result["invalid"] += 1
                continue
            try:
                self._check_space(candidate.size)
            except LowDiskSpace:
                result["low_disk"] = True
                LOG.error("low disk space; import stopped")
                break
            try:
                temporary, digest = self._copy_to_tmp(candidate.path)
            except ImportErrorSafe:
                self._remember_invalid(device_id, candidate)
                result["invalid"] += 1
                continue
            except OSError as exc:
                LOG.warning("copy failed for %s: %s", candidate.relative, exc)
                result["failed"] += 1
                continue
            try:
                try:
                    fit_metadata(temporary)
                except ImportErrorSafe:
                    temporary.unlink(missing_ok=True)
                    self._remember_invalid(device_id, candidate, digest)
                    result["invalid"] += 1
                    continue
                existing = self._existing_file_id(digest)
                if existing is not None:
                    temporary.unlink()
                    with self.db.connect() as connection:
                        self._remember(connection, device_id, candidate, digest, existing, "duplicate")
                    result["duplicates"] += 1
                    continue
                if session_id is None:
                    stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(self.clock()))
                    session_id = self._create_session(label or f"Hodinky {device_id} · {stamp}")
                target = self.sessions_dir / session_id / candidate.relative
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                os.replace(temporary, target)
                os.chmod(target, 0o600)
                _fsync_directory(target.parent)
                stamp_created = fit_time(target)
                if stamp_created is not None and (newest_fit is None or stamp_created > newest_fit):
                    newest_fit = stamp_created
                file_id = uuid.uuid4().hex
                with self.db.connect() as connection:
                    connection.execute(
                        "INSERT INTO files(id,session_id,relative_path,original_relative_path,name,size,sha256,state,created_at,device_id,source_relative_path,source_mtime) "
                        "VALUES(?,?,?,?,?,?,?,'active',?,?,?,?)",
                        (file_id, session_id, str(target.relative_to(self.data_root)), str(target.relative_to(self.data_root)),
                         target.name, candidate.size, digest, int(self.clock()), device_id, candidate.relative,
                         candidate.mtime_ns // 1_000_000_000),
                    )
                    self._remember(connection, device_id, candidate, digest, file_id, "stored")
                result["files"] += 1
            except Exception as exc:  # keep going with the remaining files
                temporary.unlink(missing_ok=True)
                LOG.warning("import failed for %s: %s", candidate.relative, exc)
                result["failed"] += 1
        if session_id is not None:
            self._date_session(session_id, newest_fit, device_id, keep_label=label is not None)
            self._finish_session(session_id)
            write_audit(self.db, "fit_import", "success", object_type="session", object_id=session_id,
                        detail=f"device={device_id} files={result['files']} duplicates={result['duplicates']}")
        result["session_id"] = session_id
        if self.watch_delete_enabled():
            result["deleted"] = self.delete_from_watch(mount, device_id, known + stable)
            result["kept"] = sum(1 for path in scan_candidates(garmin, self.excluded_dirs)
                                 if path.relative.split("/", 1)[0].lower() in DELETE_DIRS)
        return result

    # -- F4: delete from the watch ---------------------------------------
    def watch_delete_enabled(self) -> bool:
        flag = self.data_root / "runtime" / WATCH_DELETE_FLAG
        return flag.is_file() and not flag.is_symlink()

    def _local_copy_ok(self, digest: str) -> bool:
        with self.db.connect() as connection:
            rows = connection.execute("SELECT relative_path FROM files WHERE sha256=?", (digest,)).fetchall()
        for row in rows:
            path = self.data_root / row["relative_path"]
            if path.is_file() and not path.is_symlink():
                with path.open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() == digest:
                        return True
        return False

    def delete_from_watch(self, mount: Path, device_id: str, known: list[Candidate]) -> int:
        """Delete Activity/Location files whose verified copy is on the SD card.

        Only DELETE_DIRS, only outcomes stored/duplicate, only when the watch
        file is byte-identical (re-hashed now) to a verified copy on the SD card.
        Requires a writable mount; otherwise nothing happens.
        """
        try:
            if os.statvfs(mount).f_flag & os.ST_RDONLY:
                LOG.warning("watch delete enabled but the watch is mounted read-only")
                return 0
        except OSError:
            return 0
        deleted, names, directories = 0, [], set()
        for candidate in known:
            if candidate.relative.split("/", 1)[0].lower() not in DELETE_DIRS:
                continue
            with self.db.connect() as connection:
                row = connection.execute(
                    "SELECT sha256, outcome, deleted_at FROM watch_seen WHERE device_id=? AND source_relative_path=? AND size=? AND mtime_ns=?",
                    (device_id, candidate.relative, candidate.size, candidate.mtime_ns)).fetchone()
            if row is None or row["outcome"] not in ("stored", "duplicate") or not row["sha256"] or row["deleted_at"]:
                continue
            try:
                info = os.lstat(candidate.path)
                if not stat.S_ISREG(info.st_mode) or info.st_size != candidate.size or info.st_mtime_ns != candidate.mtime_ns:
                    continue
                with candidate.path.open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() != row["sha256"]:
                        continue
                if not self._local_copy_ok(row["sha256"]):
                    continue
                os.unlink(candidate.path)
            except OSError as exc:
                LOG.warning("could not delete %s from the watch: %s", candidate.relative, exc)
                continue
            directories.add(candidate.path.parent)
            with self.db.connect() as connection:
                connection.execute(
                    "UPDATE watch_seen SET deleted_at=? WHERE device_id=? AND source_relative_path=? AND size=? AND mtime_ns=?",
                    (int(self.clock()), device_id, candidate.relative, candidate.size, candidate.mtime_ns))
            deleted += 1
            names.append(candidate.relative)
        for directory in directories:
            try:
                _fsync_directory(directory)
            except OSError:
                pass
        if deleted:
            os.sync()
            write_audit(self.db, "watch_delete", "success", object_type="device", object_id=device_id,
                        detail=f"{deleted} files: " + ", ".join(names)[:900])
        return deleted

    # -- v1 data ---------------------------------------------------------
    def import_legacy_v1(self) -> dict[str, object]:
        """Register v1 ``garmin_*`` session folders once, in place, without moving them.

        v1 re-copied the newest files on every connection, so content seen
        before is skipped (it stays on disk untouched).
        """
        with self.db.connect() as connection:
            if connection.execute("SELECT 1 FROM runtime_state WHERE key=?", (LEGACY_STATE_KEY,)).fetchone():
                return {"skipped": True}
        summary = {"sessions": 0, "files": 0, "duplicates": 0, "invalid": 0}
        for folder in sorted(self.data_root.glob("garmin_*"), key=lambda item: item.name):
            if folder.is_symlink() or not folder.is_dir():
                continue
            session_id = None
            fits = sorted(path for path in folder.rglob("*") if path.suffix.lower() == ".fit" and path.is_file() and not path.is_symlink())
            for path in fits:
                try:
                    fit_metadata(path)
                    data = path.read_bytes()
                except (OSError, ImportErrorSafe):
                    summary["invalid"] += 1
                    continue
                digest = hashlib.sha256(data).hexdigest()
                if self._existing_file_id(digest) is not None:
                    summary["duplicates"] += 1
                    continue
                if session_id is None:
                    session_id = self._create_session(f"v1 · {folder.name}", int(folder.stat().st_mtime))
                    summary["sessions"] += 1
                relative = str(path.relative_to(self.data_root))
                garmin = garmin_root(folder)
                source_relative = path.relative_to(garmin).as_posix() if garmin and garmin in path.parents else path.name
                with self.db.connect() as connection:
                    connection.execute(
                        "INSERT INTO files(id,session_id,relative_path,original_relative_path,name,size,sha256,state,created_at,device_id,source_relative_path,source_mtime) "
                        "VALUES(?,?,?,?,?,?,?,'active',?,NULL,?,?)",
                        (uuid.uuid4().hex, session_id, relative, relative, path.name, len(data), digest,
                         int(self.clock()), source_relative, int(path.stat().st_mtime)),
                    )
                summary["files"] += 1
            if session_id is not None:
                self._finish_session(session_id)
        with self.db.connect() as connection:
            connection.execute(
                "INSERT INTO runtime_state(key,value,updated_at) VALUES(?,?,?)",
                (LEGACY_STATE_KEY, json.dumps(summary), int(self.clock())),
            )
        write_audit(self.db, "legacy_v1_import", "success", detail=json.dumps(summary))
        return summary


# -- mount handling -------------------------------------------------------
def mount_unit_name(mount_point: Path) -> str:
    text = str(mount_point)
    if not re.fullmatch(r"(/[a-z0-9_]+)+", text):
        raise ValueError("mount point must be a simple absolute path")
    return text.strip("/").replace("/", "-") + ".mount"


def watch_present(mount_point: Path) -> bool:
    return os.path.ismount(mount_point) and garmin_root(mount_point) is not None


def unmount_watch(mount_point: Path) -> bool:
    """Ask systemd to stop the transient mount unit (polkit allows only this unit)."""
    try:
        completed = subprocess.run(
            [SYSTEMCTL, "--no-ask-password", "stop", mount_unit_name(mount_point)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        LOG.warning("unmount failed: %s", exc)
        return False
    return completed.returncode == 0


def handle_connection(importer: WatchImporter, queue, mount_point: Path, led, sleep=time.sleep) -> dict[str, object] | None:
    led.on()
    sleep(0.5)
    led.blink(0.1, 0.1)
    result = None
    try:
        result = importer.import_mount(mount_point)
        LOG.info("import finished: %s", result)
        if result["files"]:
            queue.enqueue("import_success", {"session_id": result["session_id"], "files": result["files"]})
        if result["failed"] or result["invalid"]:
            queue.enqueue("import_failure", {"failed": result["failed"], "invalid": result["invalid"]})
        if result["low_disk"]:
            queue.enqueue("low_disk", {"source": "importer"})
    except Exception as exc:
        LOG.error("import failed: %s", exc)
        queue.enqueue("import_failure", {"error_class": type(exc).__name__})
    led.on()
    sleep(1.0)
    return result


def serve(importer: WatchImporter, queue, mount_point: Path, led, stop: threading.Event,
          *, poll=POLL_SECONDS, unmount=unmount_watch, sleep=time.sleep) -> None:
    while not stop.is_set():
        led.blink(0.5, 0.5)
        while not stop.is_set() and not watch_present(mount_point):
            stop.wait(poll)
        if stop.is_set():
            break
        device = os.stat(mount_point).st_dev
        handle_connection(importer, queue, mount_point, led, sleep)
        led.blink(0.5, 0.5)
        if not unmount(mount_point):
            LOG.warning("watch still mounted; waiting for it to be unplugged")
        # Never re-import the same mount: wait until it is gone or replaced.
        while not stop.is_set() and os.path.ismount(mount_point) and os.stat(mount_point).st_dev == device:
            stop.wait(poll)


def main(argv=None) -> int:
    from .config import Settings
    from .database import Database
    from .notifications import NotificationQueue, TestProvider
    from .status_led import NullLed, open_yellow_led

    parser = argparse.ArgumentParser(description="Garmin Node watch importer")
    parser.add_argument("--once", action="store_true", help="import the mounted watch once and exit (no LED, no unmount)")
    parser.add_argument("--source", help="mount point to read (default GARMIN_NODE_IMPORT_SOURCE)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    settings = Settings.from_env()
    mount_point = Path(args.source) if args.source else settings.import_source
    database = Database(settings.database_path)
    importer = WatchImporter(database, settings.data_root)
    importer.initialize()
    queue = NotificationQueue(database, TestProvider())
    queue.initialize()
    LOG.info("legacy v1 data: %s", importer.import_legacy_v1())

    if args.once:
        result = handle_connection(importer, queue, mount_point, NullLed(), sleep=lambda _s: None)
        return 0 if result is not None and not result["failed"] else 1

    stop = threading.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_args: stop.set())
    led = open_yellow_led()
    try:
        serve(importer, queue, mount_point, led, stop)
    finally:
        led.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
