"""Pure planning model for the future Garmin Node network design.

This module deliberately contains no GPIO, NetworkManager, subprocess, socket, or
service calls.  C1 uses it only to model a future reboot-time decision.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import re
from typing import Callable, Iterable

GPIO5_BCM = 5
GPIO5_PHYSICAL = 29
GPIO_GROUND_PHYSICAL = 30
AP_SSID = "GARMIN-NODE"
AP_ADDRESS = "192.168.50.1/24"
MAX_WIFI_PROFILES = 3


class NetworkMode(str, Enum):
    SAVED_WIFI = "saved-wifi"
    ACCESS_POINT = "access-point"


class LedPattern(str, Enum):
    OFF = "off"
    STEADY = "steady"
    BLINK = "blink"
    PULSE = "pulse"


class LedOwner(str, Enum):
    IMPORTER = "garmin-importer"
    NETWORK_CONTROLLER = "network-controller"


@dataclass(frozen=True)
class LedStates:
    """Future ownership boundary: importer controls yellow; network controls red."""

    yellow_owner: LedOwner = LedOwner.IMPORTER
    red: LedPattern = LedPattern.OFF
    red_owner: LedOwner = LedOwner.NETWORK_CONTROLLER


@dataclass(frozen=True)
class WifiProfile:
    name: str
    ssid: str
    password: str
    priority: int

    def public(self) -> dict[str, object]:
        """Return the API-safe representation; Wi-Fi credentials never leave C1."""
        return {"name": self.name, "ssid": self.ssid, "priority": self.priority}


@dataclass(frozen=True)
class NetworkStatus:
    mode: NetworkMode
    reason: str
    selected_profile: str | None
    attempted_profiles: tuple[str, ...]
    access_pin_required: bool
    ssh_allowed: bool
    ssh_keys_only: bool
    ap_ssid: str | None
    ap_address: str | None
    leds: LedStates

    def public(self) -> dict[str, object]:
        return {
            "mode": self.mode.value,
            "reason": self.reason,
            "selected_profile": self.selected_profile,
            "attempted_profiles": list(self.attempted_profiles),
            "access_pin_required": self.access_pin_required,
            "ssh_allowed": self.ssh_allowed,
            "ssh_keys_only": self.ssh_keys_only,
            "access_point": {"ssid": self.ap_ssid, "address": self.ap_address} if self.ap_ssid else None,
            "leds": {
                "yellow_owner": self.leds.yellow_owner.value,
                "red": self.leds.red.value,
                "red_owner": self.leds.red_owner.value,
            },
        }


class ProfileValidationError(ValueError):
    pass


class BootGPIO:
    """Deterministic test double for the pull-up GPIO5 input.

    ``False`` represents a stable LOW jumper request to use saved Wi-Fi and
    ``True`` represents HIGH/no jumper. Values are consumed only by ``sample``.
    """

    def __init__(self, levels: Iterable[bool] = (True,)):
        self._levels = list(levels)
        if not self._levels:
            raise ValueError("at least one GPIO level is required")
        self.read_count = 0

    def sample(self) -> bool:
        index = min(self.read_count, len(self._levels) - 1)
        self.read_count += 1
        return self._levels[index]

    def set_level(self, level: bool) -> None:
        self._levels = [level]


def validate_profiles(profiles: Iterable[WifiProfile]) -> tuple[WifiProfile, ...]:
    profiles = tuple(profiles)
    if len(profiles) > MAX_WIFI_PROFILES:
        raise ProfileValidationError("at most three saved Wi-Fi profiles are allowed")
    names = set()
    for profile in profiles:
        if not re.fullmatch(r"garmin-wifi-[a-z0-9-]{1,48}", profile.name):
            raise ProfileValidationError("profile name must start with garmin-wifi-")
        if profile.name in names:
            raise ProfileValidationError("profile names must be unique")
        names.add(profile.name)
        if not profile.ssid or len(profile.ssid.encode("utf-8")) > 32:
            raise ProfileValidationError("SSID must contain 1 to 32 bytes")
        if not 8 <= len(profile.password) <= 63:
            raise ProfileValidationError("Wi-Fi password must contain 8 to 63 characters")
        if not isinstance(profile.priority, int) or isinstance(profile.priority, bool):
            raise ProfileValidationError("priority must be an integer")
    return tuple(sorted(profiles, key=lambda profile: (-profile.priority, profile.name)))


class NetworkController:
    """A reboot-only network decision planner with deterministic AP fallback."""

    def __init__(self, profiles: Iterable[WifiProfile] = (), gpio: BootGPIO | None = None, sample_count: int = 3):
        if sample_count < 2:
            raise ValueError("sample_count must be at least two")
        self._pending_profiles = validate_profiles(profiles)
        self._active_profiles: tuple[WifiProfile, ...] = ()
        self.gpio = gpio or BootGPIO()
        self.sample_count = sample_count
        self._status: NetworkStatus | None = None

    @property
    def pending_profiles(self) -> tuple[WifiProfile, ...]:
        return self._pending_profiles

    def queue_profiles(self, profiles: Iterable[WifiProfile]) -> tuple[WifiProfile, ...]:
        """Validate and queue profiles. It never changes an already booted mode."""
        self._pending_profiles = validate_profiles(profiles)
        return self._pending_profiles

    def boot(self, available_ssids: Iterable[str] = (), connect: Callable[[WifiProfile], bool] | None = None) -> NetworkStatus:
        try:
            samples = tuple(self.gpio.sample() for _ in range(self.sample_count))
        except Exception:
            self._active_profiles = self._pending_profiles
            self._status = self._ap_status("gpio-read-error", (), LedPattern.PULSE)
            return self._status
        self._active_profiles = self._pending_profiles
        available = set(available_ssids)
        if len(set(samples)) != 1:
            self._status = self._ap_status("unstable-gpio", (), LedPattern.PULSE)
            return self._status
        if samples[0]:
            self._status = self._ap_status("jumper-not-requested", (), LedPattern.PULSE)
            return self._status
        attempted: list[str] = []
        connector = connect or (lambda _profile: True)
        for profile in self._active_profiles:
            if profile.ssid not in available:
                continue
            attempted.append(profile.name)
            if connector(profile):
                self._status = NetworkStatus(NetworkMode.SAVED_WIFI, "saved-wifi-connected", profile.name, tuple(attempted), True, True, True, None, None, LedStates(red=LedPattern.STEADY))
                return self._status
        self._status = self._ap_status("saved-wifi-unavailable", tuple(attempted), LedPattern.PULSE)
        return self._status

    def _ap_status(self, reason: str, attempted: tuple[str, ...], red: LedPattern) -> NetworkStatus:
        return NetworkStatus(NetworkMode.ACCESS_POINT, reason, None, attempted, True, False, False, AP_SSID, AP_ADDRESS, LedStates(red=red))

    def status(self) -> NetworkStatus:
        if self._status is None:
            raise RuntimeError("network plan is not available until boot")
        return self._status
