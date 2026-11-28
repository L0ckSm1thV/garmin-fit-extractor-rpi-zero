"""Production file-backed secret storage with fail-closed filesystem checks."""
from __future__ import annotations

import hashlib
import os
import stat
import tempfile
from pathlib import Path


class SecretStoreSecurityError(RuntimeError):
    """A secret storage path did not meet the production security contract."""


class ProductionSecretStore:
    """Store opaque references below a pre-provisioned, trusted secrets directory.

    Deployment creates ``/etc/garmin-node/secrets`` as root:root 0700.  References
    are SHA-256 filenames, so labels are never exposed in the directory layout.
    Every operation uses lstat checks and refuses symlinks, unexpected ownership,
    or permissive modes before reading or replacing a value.
    """

    def __init__(self, root: Path = Path("/etc/garmin-node/secrets"), *, owner_uid: int = 0, owner_gid: int = 0):
        self.root = Path(root)
        self.owner_uid, self.owner_gid = owner_uid, owner_gid

    @staticmethod
    def _reference_name(reference: str) -> str:
        if not isinstance(reference, str) or not reference or len(reference) > 200:
            raise ValueError("secret reference must be a non-empty bounded string")
        return hashlib.sha256(reference.encode("utf-8")).hexdigest()

    def _check(self, path: Path, *, directory: bool, missing_ok: bool = False) -> os.stat_result | None:
        try:
            result = path.lstat()
        except FileNotFoundError:
            if missing_ok:
                return None
            raise SecretStoreSecurityError(f"required secret path is missing: {path}") from None
        if stat.S_ISLNK(result.st_mode) or not (stat.S_ISDIR(result.st_mode) if directory else stat.S_ISREG(result.st_mode)):
            raise SecretStoreSecurityError(f"unsafe secret path: {path}")
        if result.st_uid != self.owner_uid or result.st_gid != self.owner_gid:
            raise SecretStoreSecurityError(f"unexpected secret path ownership: {path}")
        expected_mode = 0o700 if directory else 0o600
        if stat.S_IMODE(result.st_mode) != expected_mode:
            raise SecretStoreSecurityError(f"unexpected secret path mode: {path}")
        return result

    def _path(self, reference: str) -> Path:
        self._check(self.root, directory=True)
        return self.root / self._reference_name(reference)

    def get(self, reference: str) -> str | None:
        path = self._path(reference)
        if self._check(path, directory=False, missing_ok=True) is None:
            return None
        # The lstat check above rejects a replacement symlink; O_NOFOLLOW closes
        # the remaining race on platforms that support it.
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(path, flags)
        except OSError as exc:
            raise SecretStoreSecurityError(f"unable to safely open secret: {path}") from exc
        with os.fdopen(descriptor, "r", encoding="utf-8") as handle:
            return handle.read()

    def set(self, reference: str, value: str) -> None:
        if not isinstance(value, str) or not value:
            raise ValueError("secret value must be a non-empty string")
        path = self._path(reference)
        self._check(path, directory=False, missing_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(prefix=".secret-", dir=self.root)
        temporary = Path(temporary_name)
        try:
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(value)
                handle.flush()
                os.fsync(handle.fileno())
            os.chown(temporary, self.owner_uid, self.owner_gid)
            self._check(temporary, directory=False)
            os.replace(temporary, path)
            self._check(path, directory=False)
        finally:
            temporary.unlink(missing_ok=True)

    def remove(self, reference: str) -> None:
        path = self._path(reference)
        if self._check(path, directory=False, missing_ok=True) is not None:
            path.unlink()
