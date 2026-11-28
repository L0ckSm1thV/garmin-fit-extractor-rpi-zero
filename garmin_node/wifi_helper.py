"""Validation and root-side implementation for the fixed Wi-Fi profile helper."""
from __future__ import annotations

import configparser
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

NAME = re.compile(r"garmin-wifi-[a-z0-9-]{1,48}\Z")
SSID_MAX = 32
PASSWORD_MIN, PASSWORD_MAX = 8, 63
PRIORITY_MIN, PRIORITY_MAX = -999, 999


class HelperInputError(ValueError):
    pass


def _text(value, field: str, maximum: int) -> str:
    if not isinstance(value, str) or not value or len(value) > maximum or "\x00" in value or "\n" in value or "\r" in value:
        raise HelperInputError(f"invalid {field}")
    return value


def _name(value: object) -> str:
    value = _text(value, "profile name", 64)
    if not NAME.fullmatch(value):
        raise HelperInputError("invalid profile name")
    return value


def validate_request(request: object) -> dict:
    if not isinstance(request, dict) or set(request) - {"operation", "profile", "name"}:
        raise HelperInputError("invalid helper request")
    operation = request.get("operation")
    if operation in {"list"} and set(request) == {"operation"}:
        return {"operation": operation}
    if operation in {"delete", "reveal"} and set(request) == {"operation", "name"}:
        return {"operation": operation, "name": _name(request["name"])}
    if operation not in {"create", "update"} or set(request) != {"operation", "profile"} or not isinstance(request["profile"], dict):
        raise HelperInputError("invalid helper operation")
    profile = request["profile"]
    if set(profile) != {"name", "ssid", "password", "priority"}:
        raise HelperInputError("invalid profile fields")
    password = _text(profile["password"], "password", PASSWORD_MAX)
    if len(password) < PASSWORD_MIN:
        raise HelperInputError("invalid password")
    priority = profile["priority"]
    if isinstance(priority, bool) or not isinstance(priority, int) or not PRIORITY_MIN <= priority <= PRIORITY_MAX:
        raise HelperInputError("invalid priority")
    return {"operation": operation, "profile": {"name": _name(profile["name"]), "ssid": _text(profile["ssid"], "SSID", SSID_MAX), "password": password, "priority": priority}}


class WifiProfileHelper:
    """Root-only helper; credentials are written only to 0600 NM profile files."""
    def __init__(self, connections: Path = Path("/etc/NetworkManager/system-connections"), nmcli: str = "/usr/bin/nmcli", run=subprocess.run):
        self.connections, self.nmcli, self.run = Path(connections), nmcli, run

    def _path(self, name: str) -> Path:
        return self.connections / f"{name}.nmconnection"

    @staticmethod
    def _public(profile: dict) -> dict:
        return {key: profile[key] for key in ("name", "ssid", "priority")}

    def _write_profile(self, profile: dict) -> None:
        self.connections.mkdir(mode=0o700, parents=True, exist_ok=True)
        target = self._path(profile["name"])
        parser = configparser.ConfigParser(interpolation=None)
        parser["connection"] = {"id": profile["name"], "type": "wifi", "interface-name": "wlan0", "autoconnect": "false", "autoconnect-priority": str(profile["priority"]) }
        parser["wifi"] = {"mode": "infrastructure", "ssid": profile["ssid"]}
        parser["wifi-security"] = {"key-mgmt": "wpa-psk", "psk": profile["password"]}
        parser["ipv4"] = {"method": "auto"}
        parser["ipv6"] = {"method": "auto"}
        fd, temporary_name = tempfile.mkstemp(prefix=".garmin-wifi-", dir=self.connections)
        temporary = Path(temporary_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                parser.write(handle)
                handle.flush(); os.fsync(handle.fileno())
            os.chmod(temporary, 0o600)
            os.replace(temporary, target)
            result = self.run([self.nmcli, "connection", "load", str(target)], shell=False, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
            if result.returncode:
                raise RuntimeError("NetworkManager rejected profile")
        finally:
            temporary.unlink(missing_ok=True)

    def handle(self, request: dict) -> dict:
        request = validate_request(request)
        operation = request["operation"]
        if operation == "list":
            return {"ok": True, "profiles": self._list()}
        if operation in {"create", "update"}:
            self._write_profile(request["profile"])
            return {"ok": True, "profile": self._public(request["profile"])}
        if operation == "delete":
            name = request["name"]
            result = self.run([self.nmcli, "connection", "delete", "id", name], shell=False, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
            if result.returncode:
                return {"ok": False, "error": "profile not found"}
            self._path(name).unlink(missing_ok=True)
            return {"ok": True}
        return self._reveal(request["name"])

    def _list(self) -> list[dict]:
        profiles = []
        for path in sorted(self.connections.glob("garmin-wifi-*.nmconnection")):
            parser = configparser.ConfigParser(interpolation=None)
            parser.read(path, encoding="utf-8")
            name = parser.get("connection", "id", fallback="")
            try: priority = parser.getint("connection", "autoconnect-priority")
            except ValueError: continue
            if NAME.fullmatch(name): profiles.append({"name": name, "ssid": parser.get("wifi", "ssid", fallback=""), "priority": priority})
        return sorted(profiles, key=lambda item: (-item["priority"], item["name"]))[:3]

    def _reveal(self, name: str) -> dict:
        parser = configparser.ConfigParser(interpolation=None)
        if not parser.read(self._path(name), encoding="utf-8"):
            return {"ok": False, "error": "profile not found"}
        return {"ok": True, "profile": {"name": name, "ssid": parser.get("wifi", "ssid"), "password": parser.get("wifi-security", "psk"), "priority": parser.getint("connection", "autoconnect-priority")}}


def main() -> int:
    try:
        request = json.load(sys.stdin)
        reply = WifiProfileHelper().handle(request)
    except (HelperInputError, RuntimeError, configparser.Error, json.JSONDecodeError):
        reply = {"ok": False, "error": "invalid or refused Wi-Fi request"}
    print(json.dumps(reply, separators=(",", ":")))
    return 0 if reply.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
