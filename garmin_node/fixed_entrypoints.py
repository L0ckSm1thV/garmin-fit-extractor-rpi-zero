"""Adapters for root-owned, single-purpose Wi-Fi and AP password commands.

The executable name chooses the operation.  JSON callers cannot select or
override it, so the sudo boundary exposes no general command dispatcher.
"""
from __future__ import annotations

import configparser
import json
import sys
from typing import Any

from .ap_helper import APSecretHelper
from .wifi_helper import HelperInputError, WifiProfileHelper


_WIFI_OPERATIONS = {
    "wifi-profile-list": ("list", frozenset()),
    "wifi-profile-create": ("create", frozenset({"profile"})),
    "wifi-profile-update": ("update", frozenset({"profile"})),
    "wifi-profile-delete": ("delete", frozenset({"name"})),
    "wifi-profile-reveal": ("reveal", frozenset({"name"})),
}
_AP_OPERATIONS = {
    "ap-password-set": ("set", frozenset({"password"})),
    "ap-password-reveal": ("reveal", frozenset()),
}


def dispatch(name: str, payload: object, *, wifi_helper: WifiProfileHelper | None = None,
             ap_helper: APSecretHelper | None = None) -> dict[str, Any]:
    """Validate the small request shape for *name* and invoke its fixed helper."""
    if not isinstance(payload, dict):
        raise HelperInputError("invalid fixed helper request")
    if name in _WIFI_OPERATIONS:
        operation, allowed = _WIFI_OPERATIONS[name]
        if frozenset(payload) != allowed:
            raise HelperInputError("invalid fixed helper request")
        request = {"operation": operation, **payload}
        return (wifi_helper or WifiProfileHelper()).handle(request)
    if name in _AP_OPERATIONS:
        operation, allowed = _AP_OPERATIONS[name]
        if frozenset(payload) != allowed:
            raise HelperInputError("invalid fixed helper request")
        request = {"operation": operation, **payload}
        return (ap_helper or APSecretHelper()).handle(request)
    raise HelperInputError("unknown fixed helper")


def main(name: str) -> int:
    try:
        reply = dispatch(name, json.load(sys.stdin))
    except (HelperInputError, RuntimeError, OSError, configparser.Error, json.JSONDecodeError):
        reply = {"ok": False, "error": "invalid or refused request"}
    print(json.dumps(reply, separators=(",", ":")))
    return 0 if reply.get("ok") else 1
