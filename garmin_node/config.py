"""Runtime configuration for the production C2 node; environment only, never secrets."""
from __future__ import annotations

import ipaddress
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

PRODUCTION_DATA_ROOT = Path("/home/garmin-node/data")
PRODUCTION_DATABASE = Path("/home/garmin-node/data/runtime/garmin-node.db")
RUNTIME_WEB_ENV = Path("/run/garmin-node/web.env")


def _path(name: str, default: Path) -> Path:
    return Path(os.environ.get(name, str(default))).expanduser()


def _port(name: str, default: int) -> int:
    value = int(os.environ.get(name, str(default)))
    if not 1 <= value <= 65535:
        raise ValueError(f"{name} must be a TCP port")
    return value


def validate_web_host(host: str) -> str:
    if host == "127.0.0.1":
        return host
    try:
        address = ipaddress.IPv4Address(host)
    except ipaddress.AddressValueError as exc:
        raise ValueError("web host must be a concrete IPv4 address") from exc
    if address.is_unspecified or address.is_loopback or address.is_multicast or address.is_link_local:
        raise ValueError("web host must not be wildcard, loopback, multicast, or link-local")
    return host


# v2.0: the web UI listens on the wildcard address, but only these local
# addresses are served (enforced in the app): loopback for
# ``tailscale serve``, the USB service link and the jumper AP.
WEB_LOCAL_ADDRESSES = frozenset({"127.0.0.1", "10.55.0.1", "192.168.50.1"})
_HTTPS_ORIGIN = re.compile(r"https://[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?)+(?::[0-9]{1,5})?\Z")


def validate_extra_origins(raw: str) -> tuple[str, ...]:
    """Accept only plain https://host[:port] origins (e.g. the tailscale name)."""
    origins = tuple(raw.split())
    for origin in origins:
        if not _HTTPS_ORIGIN.fullmatch(origin):
            raise ValueError("extra web origins must be https://host[:port]")
    return origins


@dataclass(frozen=True)
class RuntimeWebConfig:
    host: str
    port: int
    origins: tuple[str, ...]
    local_addresses: frozenset[str]

    @classmethod
    def from_file(cls, path: Path = RUNTIME_WEB_ENV, *, owner_uid: int = 0) -> "RuntimeWebConfig":
        path = Path(path)
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            raise ValueError("runtime web environment must be a regular file")
        if info.st_uid != owner_uid or stat.S_IMODE(info.st_mode) != 0o640:
            raise ValueError("runtime web environment has unsafe ownership or mode")
        values: dict[str, str] = {}
        required = {"GARMIN_NODE_WEB_BIND", "GARMIN_NODE_WEB_PORT", "GARMIN_NODE_WEB_ORIGINS", "GARMIN_NODE_WEB_LOCAL_ADDRESSES"}
        allowed = required | {"GARMIN_NODE_ACTIVE_NETWORK_MODE", "GARMIN_NODE_NETWORK_STATE_FILE"}
        for raw in path.read_text(encoding="utf-8").splitlines():
            if not raw or raw.startswith("#"):
                continue
            name, separator, value = raw.partition("=")
            if not separator or name not in allowed or name in values or not value or value.strip() != value:
                raise ValueError("runtime web environment contains unsafe syntax")
            values[name] = value
        if not required.issubset(values):
            raise ValueError("runtime web environment is incomplete")
        if values["GARMIN_NODE_WEB_BIND"] != "0.0.0.0":
            raise ValueError("runtime web host must be the guarded wildcard")
        try:
            port = int(values["GARMIN_NODE_WEB_PORT"])
        except ValueError as exc:
            raise ValueError("runtime web port must be numeric") from exc
        if not 1 <= port <= 65535:
            raise ValueError("runtime web port must be valid")
        local = frozenset(values["GARMIN_NODE_WEB_LOCAL_ADDRESSES"].split())
        if not local or not local <= WEB_LOCAL_ADDRESSES:
            raise ValueError("runtime web local addresses are not allowed")
        origins = tuple(values["GARMIN_NODE_WEB_ORIGINS"].split())
        if set(origins) != {f"http://{address}:{port}" for address in local}:
            raise ValueError("runtime web origins must exactly match the local addresses")
        return cls("0.0.0.0", port, origins, local)


@dataclass(frozen=True)
class Settings:
    data_root: Path
    database_path: Path
    host: str
    port: int
    secure_cookie: bool
    mode: str = "production"
    runtime_web_env: Path = RUNTIME_WEB_ENV
    session_idle_seconds: int = 20 * 60
    session_max_seconds: int = 8 * 60 * 60
    max_zip_bytes: int = 32 * 1024 * 1024
    import_source: Path = Path("/media/garmin")
    extra_origins: tuple[str, ...] = ()

    @classmethod
    def from_env(cls) -> "Settings":
        # Production is always explicit in /etc/garmin-node/garmin-node.env.
        # This keeps library imports and the isolated test suite free of a
        # dependency on a boot-generated runtime file.
        mode = os.environ.get("GARMIN_NODE_APP_MODE", "test")
        if mode not in {"production", "test"}:
            raise ValueError("GARMIN_NODE_APP_MODE must be production or test")
        host = validate_web_host(os.environ.get("GARMIN_NODE_WEB_HOST", "127.0.0.1"))
        return cls(
            data_root=_path("GARMIN_NODE_DATA_ROOT", PRODUCTION_DATA_ROOT),
            database_path=_path("GARMIN_NODE_DATABASE", PRODUCTION_DATABASE),
            host=host,
            port=_port("GARMIN_NODE_WEB_PORT", 8088),
            secure_cookie=os.environ.get("GARMIN_NODE_SECURE_COOKIE", "0") == "1",
            mode=mode,
            runtime_web_env=_path("GARMIN_NODE_RUNTIME_WEB_ENV", RUNTIME_WEB_ENV),
            import_source=_path("GARMIN_NODE_IMPORT_SOURCE", Path("/media/garmin")),
            extra_origins=validate_extra_origins(os.environ.get("GARMIN_NODE_WEB_EXTRA_ORIGINS", "")),
        )
