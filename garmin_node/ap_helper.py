"""Root-side fixed AP PSK helper with JSON-only input and output."""
from __future__ import annotations

import configparser
import json
import os
import sys
import tempfile
from pathlib import Path

from .wifi_helper import HelperInputError, _text

AP_CONNECTION = Path("/etc/NetworkManager/system-connections/garmin-work-ap.nmconnection")


def validate_ap_request(request: object) -> dict:
    if not isinstance(request, dict):
        raise HelperInputError("invalid AP request")
    if request == {"operation": "reveal"}:
        return request
    if set(request) == {"operation", "password"} and request["operation"] == "set":
        password = _text(request["password"], "AP password", 63)
        if len(password) < 8:
            raise HelperInputError("invalid AP password")
        return {"operation": "set", "password": password}
    raise HelperInputError("invalid AP request")


class APSecretHelper:
    def __init__(self, path: Path = AP_CONNECTION):
        self.path = Path(path)

    def handle(self, request: object) -> dict:
        request = validate_ap_request(request)
        parser = configparser.ConfigParser(interpolation=None)
        if not parser.read(self.path, encoding="utf-8") or parser.get("connection", "id", fallback=None) != "garmin-work-ap":
            return {"ok": False, "error": "AP profile unavailable"}
        if request["operation"] == "reveal":
            password = parser.get("wifi-security", "psk", fallback=None)
            return {"ok": bool(password), "secret": {"password": password} if password else None, "error": None if password else "AP secret unavailable"}
        parser["wifi-security"] = {**dict(parser["wifi-security"]), "psk": request["password"]}
        fd, temporary_name = tempfile.mkstemp(prefix=".garmin-ap-", dir=self.path.parent)
        temporary = Path(temporary_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                parser.write(handle)
                handle.flush(); os.fsync(handle.fileno())
            os.chmod(temporary, 0o600)
            os.replace(temporary, self.path)
        finally:
            temporary.unlink(missing_ok=True)
        return {"ok": True, "secret": {"configured": True}}


def main() -> int:
    try:
        reply = APSecretHelper().handle(json.load(sys.stdin))
    except (HelperInputError, configparser.Error, json.JSONDecodeError, OSError):
        reply = {"ok": False, "error": "invalid or refused AP request"}
    print(json.dumps(reply, separators=(",", ":")))
    return 0 if reply.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
