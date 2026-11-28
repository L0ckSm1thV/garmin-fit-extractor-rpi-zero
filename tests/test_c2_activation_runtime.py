import json
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).parents[1]


def test_network_monitor_maps_states_to_red_led_patterns_on_gpio27(tmp_path):
    from garmin_node import netmon

    assert netmon.RED_LINE_NAME == "GPIO27"
    assert netmon.evaluate("ap", None, lambda: True) == "ap"
    assert netmon.evaluate("hotspot", None, lambda: True) == "offline"
    assert netmon.evaluate("hotspot", "garmin-wifi-1", lambda: False) == "no-internet"
    assert netmon.evaluate("hotspot", "garmin-wifi-1", lambda: True) == "online"
    assert netmon.PATTERNS["offline"] == ((True, 5.0),)
    assert netmon.PATTERNS["no-internet"] == ((True, 1.0), (False, 1.0))
    assert sum(1 for state, _ in netmon.PATTERNS["online"] if state) == 1
    assert sum(1 for state, _ in netmon.PATTERNS["ap"] if state) == 2
    for pattern in ("online", "ap"):
        assert sum(seconds for _state, seconds in netmon.PATTERNS[pattern]) == pytest.approx(5.0)

    mode = tmp_path / "mode"
    assert netmon.selector_mode(mode) == "hotspot"
    mode.write_text("ap\n")
    assert netmon.selector_mode(mode) == "ap"
    mode.write_text("anything\n")
    assert netmon.selector_mode(mode) == "hotspot"


def test_network_monitor_reads_only_wlan0_hotspot_profiles():
    from garmin_node import netmon

    class Result:
        returncode = 0
        stdout = "usb0:connected:garmin-usb\nwlan0:connected:garmin-wifi-1\n"

    calls = []
    assert netmon.hotspot_connection(lambda args, **kw: calls.append(args) or Result()) == "garmin-wifi-1"
    assert calls[0][:2] == [netmon.NMCLI, "--terse"]
    Result.stdout = "wlan0:connected:SomeOtherWifi\n"
    assert netmon.hotspot_connection(lambda args, **kw: Result()) is None
    Result.stdout = "wlan0:connecting:garmin-wifi-1\n"
    assert netmon.hotspot_connection(lambda args, **kw: Result()) is None


def test_network_monitor_loop_publishes_state_and_changes_led_only_on_change(tmp_path):
    import threading
    from garmin_node import netmon

    sequences = []

    class Led:
        def sequence(self, steps):
            sequences.append(steps)

    stop = threading.Event()
    states = iter([None, "garmin-wifi-1", "garmin-wifi-1"])

    def connection():
        try:
            return next(states)
        except StopIteration:
            stop.set()
            return "garmin-wifi-1"

    original = stop.wait
    stop.wait = lambda _timeout: original(0)
    state_file = tmp_path / "state.json"
    netmon.run_monitor(Led(), stop, mode_reader=lambda: "hotspot", connection_reader=connection,
                       reachable=lambda: True, clock=lambda: 1000, state_file=state_file,
                       details_reader=lambda: {"ssid": "Hotspot", "signal": 70, "address": "10.0.0.5"})
    assert sequences == [netmon.PATTERNS["offline"], netmon.PATTERNS["online"]]
    state = json.loads(state_file.read_text())
    assert state["state"] == "online" and state["ssid"] == "Hotspot" and state["signal"] == 70


def test_wifi_details_parse_nmcli_terse_output():
    from garmin_node import netmon

    class Result:
        def __init__(self, stdout):
            self.returncode, self.stdout = 0, stdout

    def fake(args, **_kw):
        if "wifi" in args:
            return Result("no:Other:40\nyes:My\\:Hotspot:72\n")
        return Result("IP4.ADDRESS[1]:10.207.57.174/24\n")

    assert netmon.wifi_details(fake) == {"ssid": "My:Hotspot", "signal": 72, "address": "10.207.57.174"}


def test_blinking_led_runs_sequences_and_turns_off_on_close():
    import time
    from garmin_node.status_led import BlinkingLed

    writes = []
    led = BlinkingLed(writes.append)
    led.sequence(((True, 0.01), (False, 0.01)))
    time.sleep(0.08)
    led.close()
    assert True in writes and writes[-1] is False
    with pytest.raises(ValueError):
        led.sequence(((True, 0),))


def test_importer_has_no_remote_upload_or_red_led_path_and_queues_local_events():
    script = (ROOT / "scripts/garmin-node-importer.py").read_text().lower()
    for forbidden in ("wireguard", "wg-quick", "rsync", "subprocess", "network_led", "gpio27"):
        assert forbidden not in script
    source = (ROOT / "garmin_node/importer.py").read_text()
    lowered = source.lower()
    for forbidden in ("wireguard", "wg-quick", "rsync", "urllib", "socket", "requests", "network_led", "gpio27"):
        assert forbidden not in lowered
    # The only subprocess is the polkit-scoped "systemctl stop <watch mount>".
    assert source.count("subprocess.run(") == 1
    assert '[SYSTEMCTL, "--no-ask-password", "stop", mount_unit_name(mount_point)]' in source
    assert 'queue.enqueue("import_success"' in source
    assert 'queue.enqueue("import_failure"' in source
    importer_unit = (ROOT / "systemd/garmin-node-importer.service").read_text()
    network_unit = (ROOT / "systemd/garmin-node-network.service").read_text()
    assert "Environment=PYTHONPATH=/opt/garmin-node" in importer_unit
    assert "Environment=PYTHONPATH=/opt/garmin-node" in network_unit
    assert "User=garmin-node" in network_unit and "SupplementaryGroups=gpio" in network_unit
    monitor = (ROOT / "garmin_node/netmon.py").read_text()
    assert '"connection", "up"' not in monitor and "modify" not in monitor
