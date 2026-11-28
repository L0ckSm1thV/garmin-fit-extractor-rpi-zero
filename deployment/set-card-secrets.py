#!/usr/bin/env python3
"""Set the hotspot Wi-Fi password and the garmin-node login password on an
offline Garmin Node SD card. Run as root on the computer the card is in:

    sudo python3 deployment/set-card-secrets.py --root /run/media/$USER/rootfs --ssid "<hotspot SSID>"

Both passwords are typed at hidden prompts (twice). They are written only to
the card: the hotspot password to the root-only (0600) NetworkManager profile
``garmin-wifi-1``, the login password as a SHA-512 crypt hash in the card's
/etc/shadow. Nothing is printed, logged or passed on a command line.
"""
from __future__ import annotations

import argparse
import getpass
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

PROFILE = "garmin-wifi-1"
USER = "garmin-node"
_UUID = re.compile(r"^uuid=([0-9a-fA-F-]{36})$", re.M)


def keyfile_escape(value: str) -> str:
    """Escape a value for NetworkManager's GKeyFile format."""
    escaped = value.replace("\\", "\\\\")
    if escaped.startswith(" "):
        escaped = "\\s" + escaped[1:]
    return escaped


def validate_ssid(ssid: str) -> str:
    if not ssid or len(ssid.encode("utf-8")) > 32 or any(ch in ssid for ch in "\n\r\0"):
        raise ValueError("SSID must be 1-32 bytes without control characters")
    return ssid


def validate_psk(psk: str) -> str:
    if not 8 <= len(psk) <= 63 or not all(32 <= ord(ch) <= 126 for ch in psk):
        raise ValueError("WPA password must be 8-63 printable ASCII characters")
    return psk


def validate_login(password: str) -> str:
    if len(password) < 8 or any(ch in password for ch in "\n\r\0"):
        raise ValueError("use at least 8 characters, no line breaks")
    return password


def hotspot_profile(ssid: str, psk: str, profile_uuid: str) -> str:
    return (
        "# Garmin Node designated phone hotspot (written by set-card-secrets.py).\n"
        "[connection]\n"
        f"id={PROFILE}\n"
        f"uuid={profile_uuid}\n"
        "type=wifi\n"
        "interface-name=wlan0\n"
        "autoconnect=true\n"
        "autoconnect-priority=100\n"
        "# 0 = retry forever: the node keeps looking for the hotspot.\n"
        "autoconnect-retries=0\n"
        "\n[wifi]\n"
        "mode=infrastructure\n"
        f"ssid={keyfile_escape(ssid)}\n"
        "\n[wifi-security]\n"
        "key-mgmt=wpa-psk\n"
        f"psk={keyfile_escape(psk)}\n"
        "\n[ipv4]\nmethod=auto\n"
        "\n[ipv6]\nmethod=auto\naddr-gen-mode=default\n"
    )


def atomic_write(path: Path, text: str, mode: int, uid: int, gid: int) -> None:
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, mode)
        os.chown(temporary, uid, gid)
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def ask_twice(prompt: str, validate) -> str:
    for _attempt in range(3):
        first = getpass.getpass(f"{prompt}: ")
        try:
            validate(first)
        except ValueError as exc:
            print(f"  {exc}", file=sys.stderr)
            continue
        if getpass.getpass(f"{prompt} (again): ") == first:
            return first
        print("  the two entries differ", file=sys.stderr)
    raise SystemExit("giving up after three attempts")


def write_hotspot(root: Path, ssid: str, psk: str) -> Path:
    directory = root / "etc/NetworkManager/system-connections"
    directory.mkdir(mode=0o755, parents=True, exist_ok=True)
    target = directory / f"{PROFILE}.nmconnection"
    profile_uuid = str(uuid.uuid4())
    if target.is_file():
        found = _UUID.search(target.read_text(encoding="utf-8"))
        if found:
            profile_uuid = found.group(1)
    atomic_write(target, hotspot_profile(ssid, psk, profile_uuid), 0o600, 0, 0)
    return target


def sha512_crypt(password: str, run=subprocess.run) -> str:
    result = run(["openssl", "passwd", "-6", "-stdin"], input=password + "\n", text=True,
                 capture_output=True, check=True)
    digest = result.stdout.strip()
    if not digest.startswith("$6$"):
        raise RuntimeError("openssl did not return a SHA-512 crypt hash")
    return digest


def set_shadow_password(root: Path, user: str, digest: str, today: int | None = None) -> None:
    shadow = root / "etc/shadow"
    info = shadow.stat()
    lines = shadow.read_text(encoding="utf-8").splitlines(keepends=True)
    days = str(int(time.time() // 86400) if today is None else today)
    for index, line in enumerate(lines):
        fields = line.rstrip("\n").split(":")
        if fields[0] == user and len(fields) >= 3:
            fields[1], fields[2] = digest, days
            lines[index] = ":".join(fields) + "\n"
            break
    else:
        raise SystemExit(f"user {user} not found in {shadow}")
    atomic_write(shadow, "".join(lines), info.st_mode & 0o7777, info.st_uid, info.st_gid)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", required=True, type=Path, help="mounted SD card rootfs")
    parser.add_argument("--ssid", help="designated hotspot SSID")
    parser.add_argument("--skip-wifi", action="store_true")
    parser.add_argument("--skip-password", action="store_true")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    if root == Path("/") or not (root / "etc/passwd").is_file() or not (root / "opt/garmin-node").is_dir():
        raise SystemExit("--root must be the mounted Garmin Node card, not this computer")
    if os.geteuid() != 0:
        raise SystemExit("run with sudo (the files belong to root on the card)")
    if not args.skip_wifi:
        if not args.ssid:
            raise SystemExit("--ssid is required unless --skip-wifi")
        ssid = validate_ssid(args.ssid)
        psk = ask_twice(f"Wi-Fi password for {ssid}", validate_psk)
        target = write_hotspot(root, ssid, psk)
        print(f"hotspot profile written: {target.relative_to(root)} (root, 0600)")
    if not args.skip_password:
        password = ask_twice(f"New login password for {USER} (SSH and sudo)", validate_login)
        set_shadow_password(root, USER, sha512_crypt(password))
        print(f"login password set for {USER}")
    os.sync()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
