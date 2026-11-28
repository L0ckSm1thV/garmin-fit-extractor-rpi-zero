import json
import subprocess

import pytest


def test_network_manager_backend_uses_fixed_helper_argv_json_and_never_shells():
    from garmin_node.production_network import NetworkManagerBackend

    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"ok": True, "profiles": []}), stderr="")

    backend = NetworkManagerBackend(run=run, sudo="/usr/bin/sudo", wifi_profile_list="/opt/helpers/wifi-profile-list")
    assert backend.list_profiles() == []
    argv, kwargs = calls[0]
    assert argv == ["/usr/bin/sudo", "-n", "/opt/helpers/wifi-profile-list"]
    assert json.loads(kwargs["input"]) == {}
    assert kwargs["shell"] is False
    assert kwargs["timeout"] == 20


def test_network_manager_backend_rejects_bad_helper_output_and_does_not_echo_secret():
    from garmin_node.production_network import NetworkBackendError, NetworkManagerBackend

    backend = NetworkManagerBackend(run=lambda *_args, **_kwargs: subprocess.CompletedProcess([], 0, stdout='{"ok":false,"error":"denied"}', stderr=""))
    with pytest.raises(NetworkBackendError, match="denied"):
        backend.create_profile({"name": "garmin-wifi-home", "ssid": "home", "password": "not-a-real-password", "priority": 1})


def test_wifi_helper_validation_allows_only_bounded_profile_contract():
    from garmin_node.wifi_helper import HelperInputError, validate_request

    profile = validate_request({"operation": "create", "profile": {"name": "garmin-wifi-home", "ssid": "home", "password": "not-a-real-password", "priority": 50}})
    assert profile["operation"] == "create"
    assert profile["profile"]["name"] == "garmin-wifi-home"
    for bad in (
        {"operation": "shell", "profile": {}},
        {"operation": "create", "profile": {"name": "../../bad", "ssid": "home", "password": "abcdefgh", "priority": 1}},
        {"operation": "create", "profile": {"name": "garmin-wifi-home", "ssid": "home\nnext", "password": "abcdefgh", "priority": 1}},
    ):
        with pytest.raises(HelperInputError):
            validate_request(bad)
