"""SQLite persistence for C1's mock-only future network configuration."""

from __future__ import annotations

import time
from typing import Iterable

from .network import WifiProfile, validate_profiles


class NetworkSettingsStore:
    """Persist desired profiles only; this class cannot invoke system networking."""

    def __init__(self, database):
        self.database = database

    def profiles(self) -> tuple[WifiProfile, ...]:
        with self.database.connect() as connection:
            rows = connection.execute("SELECT name, ssid, password, priority FROM wifi_profiles ORDER BY priority DESC, name ASC").fetchall()
        return validate_profiles(WifiProfile(row["name"], row["ssid"], row["password"], row["priority"]) for row in rows)

    def public_profiles(self) -> list[dict[str, object]]:
        return [profile.public() for profile in self.profiles()]

    def replace(self, profiles: Iterable[WifiProfile]) -> dict[str, object]:
        profiles = validate_profiles(profiles)
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                connection.execute("DELETE FROM wifi_profiles")
                connection.executemany(
                    "INSERT INTO wifi_profiles(name, ssid, password, priority, updated_at) VALUES (?, ?, ?, ?, ?)",
                    [(profile.name, profile.ssid, profile.password, profile.priority, int(time.time())) for profile in profiles],
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return self._queued(profiles)

    def save(self, profile: WifiProfile) -> dict[str, object]:
        profiles = [item for item in self.profiles() if item.name != profile.name]
        profiles.append(profile)
        return self.replace(profiles)

    def remove(self, name: str) -> dict[str, object]:
        profiles = [item for item in self.profiles() if item.name != name]
        if len(profiles) == len(self.profiles()):
            raise KeyError(name)
        return self.replace(profiles)

    @staticmethod
    def _queued(profiles: tuple[WifiProfile, ...] | list[WifiProfile]) -> dict[str, object]:
        return {"profiles": [profile.public() for profile in profiles], "queued_on_reboot": True, "mock_only": True}
