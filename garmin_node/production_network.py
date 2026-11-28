"""Unprivileged client for seven root-owned fixed-purpose commands."""
from __future__ import annotations

import json
import subprocess
from typing import Callable


class NetworkBackendError(RuntimeError):
    pass


class NetworkManagerBackend:
    """Use one reviewed sudo command per operation with JSON stdin/stdout only."""

    def __init__(
        self,
        *,
        run: Callable = subprocess.run,
        sudo: str = "/usr/bin/sudo",
        wifi_profile_list: str = "/usr/local/lib/garmin-node/wifi-profile-list",
        wifi_profile_create: str = "/usr/local/lib/garmin-node/wifi-profile-create",
        wifi_profile_update: str = "/usr/local/lib/garmin-node/wifi-profile-update",
        wifi_profile_delete: str = "/usr/local/lib/garmin-node/wifi-profile-delete",
        wifi_profile_reveal: str = "/usr/local/lib/garmin-node/wifi-profile-reveal",
        ap_password_set: str = "/usr/local/lib/garmin-node/ap-password-set",
        ap_password_reveal: str = "/usr/local/lib/garmin-node/ap-password-reveal",
        timeout: int = 20,
    ):
        self.run, self.sudo, self.timeout = run, sudo, timeout
        self.commands = {
            "list": wifi_profile_list,
            "create": wifi_profile_create,
            "update": wifi_profile_update,
            "delete": wifi_profile_delete,
            "reveal": wifi_profile_reveal,
            "ap-set": ap_password_set,
            "ap-reveal": ap_password_reveal,
        }

    def _call(self, command: str, payload: dict) -> dict:
        try:
            result = self.run(
                [self.sudo, "-n", self.commands[command]],
                input=json.dumps(payload, separators=(",", ":")),
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                check=False,
                shell=False,
                timeout=self.timeout,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise NetworkBackendError("NetworkManager command unavailable") from exc
        try:
            reply = json.loads(result.stdout)
        except (TypeError, json.JSONDecodeError) as exc:
            raise NetworkBackendError("NetworkManager command returned invalid JSON") from exc
        if result.returncode != 0 or not isinstance(reply, dict) or reply.get("ok") is not True:
            message = reply.get("error") if isinstance(reply, dict) else None
            raise NetworkBackendError(message if isinstance(message, str) and message else "NetworkManager command refused request")
        return reply

    def list_profiles(self) -> list[dict]:
        profiles = self._call("list", {}).get("profiles")
        if not isinstance(profiles, list) or not all(isinstance(profile, dict) for profile in profiles):
            raise NetworkBackendError("NetworkManager command returned invalid profile list")
        return profiles

    def create_profile(self, profile: dict) -> dict:
        return self._call("create", {"profile": profile}).get("profile", {})

    def update_profile(self, profile: dict) -> dict:
        return self._call("update", {"profile": profile}).get("profile", {})

    def delete_profile(self, name: str) -> None:
        self._call("delete", {"name": name})

    def reveal_profile(self, name: str) -> dict:
        value = self._call("reveal", {"name": name}).get("profile")
        if not isinstance(value, dict):
            raise NetworkBackendError("NetworkManager command returned invalid secret response")
        return value

    def reveal_ap_secret(self) -> dict:
        value = self._call("ap-reveal", {}).get("secret")
        if not isinstance(value, dict):
            raise NetworkBackendError("AP command returned invalid secret response")
        return value

    def set_ap_secret(self, password: str) -> dict:
        value = self._call("ap-set", {"password": password}).get("secret")
        if not isinstance(value, dict):
            raise NetworkBackendError("AP command returned invalid secret response")
        return value
