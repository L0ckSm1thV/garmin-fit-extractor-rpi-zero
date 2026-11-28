import importlib.util
import json
import stat
from pathlib import Path


ROOT = Path(__file__).parents[1]
SELECTOR = ROOT / "scripts" / "garmin-node-boot-selector.py"


def load_selector():
    spec = importlib.util.spec_from_file_location("selector_production_test", SELECTOR)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_latch_waits_500ms_then_accepts_only_three_stable_samples():
    selector = load_selector()
    sleeps = []
    values = iter([False, False, False])

    assert selector.sample_gpio(lambda: next(values), sleep=sleeps.append) is False
    assert sleeps == [0.5]

    assert selector.sample_gpio(iter([False, True, False]).__next__, sleep=lambda _: None) is None


def test_v1_gpiod_compatibility_reads_named_line_with_pull_up(monkeypatch):
    selector = load_selector()
    calls = []

    class Line:
        def name(self):
            return "GPIO5"

        def request(self, **kwargs):
            calls.append(kwargs)

        def get_value(self):
            return 0

        def release(self):
            calls.append("released")

    class Chip:
        def __init__(self, _path):
            pass

        def num_lines(self):
            return 1

        def get_line(self, _offset):
            return Line()

        def close(self):
            calls.append("closed")

    fake_gpiod = type(
        "FakeGpiod",
        (),
        {
            "Chip": Chip,
            "LINE_REQ_DIR_IN": 1,
            "LINE_REQ_FLAG_BIAS_PULL_UP": 2,
        },
    )
    monkeypatch.setattr(selector, "gpiochip_paths", lambda: ["/dev/gpiochip9"])
    monkeypatch.setitem(__import__("sys").modules, "gpiod", fake_gpiod)

    assert selector.read_gpio5() is False
    request = next(call for call in calls if isinstance(call, dict))
    assert request["type"] == 1
    assert request["flags"] == 2
    assert calls[-1] == "closed"


def test_saved_profiles_use_nm_priority_descending_then_name_and_limit_three(monkeypatch):
    selector = load_selector()
    seen = []

    class Result:
        returncode = 0
        stdout = "garmin-wifi-zeta:10\ngarmin-wifi-alpha:10\ngarmin-wifi-low:1\ngarmin-wifi-fourth:0\nother:99\n"

    def fake_run(args, **kwargs):
        seen.append((args, kwargs))
        return Result()

    monkeypatch.setattr(selector.subprocess, "run", fake_run)
    assert selector.profiles() == ["garmin-wifi-alpha", "garmin-wifi-zeta", "garmin-wifi-low"]
    assert seen[0][0] == [
        selector.NMCLI,
        "--terse",
        "--fields",
        "NAME,AUTOCONNECT-PRIORITY",
        "connection",
        "show",
    ]
    assert seen[0][1]["timeout"] == selector.NM_TIMEOUT_SECONDS


def _boot(selector, monkeypatch, tmp_path, level, nm_result=lambda *args: True, profiles=("garmin-wifi-1",)):
    selector.RUNTIME_DIR = tmp_path / "run" / "garmin-node"
    if isinstance(level, Exception):
        def read():
            raise level
        monkeypatch.setattr(selector, "read_gpio5", read)
    else:
        monkeypatch.setattr(selector, "read_gpio5", lambda: level)
    monkeypatch.setattr(selector, "profiles", lambda: list(profiles))
    calls = []
    monkeypatch.setattr(selector, "nm", lambda *args: calls.append(args) or nm_result(*args))
    monkeypatch.setattr(selector.time, "sleep", lambda _: None)
    assert selector.main() == 0
    return calls


def test_no_jumper_never_starts_the_ap_and_lets_nm_retry_the_hotspot(monkeypatch, tmp_path):
    selector = load_selector()
    calls = _boot(selector, monkeypatch, tmp_path, True)
    assert ("connection", "up", "id", "garmin-work-ap") not in calls
    assert calls == [
        ("connection", "down", "id", "garmin-work-ap"),
        ("device", "set", "wlan0", "autoconnect", "yes"),
    ]
    assert (selector.RUNTIME_DIR / "active-network-mode").read_text() == "hotspot\n"
    state = json.loads((selector.RUNTIME_DIR / "network-state.json").read_text())
    assert state == {"active_network_mode": "hotspot", "errors": []}


def test_unstable_or_broken_gpio_also_means_hotspot_not_ap(monkeypatch, tmp_path):
    selector = load_selector()
    for level in (None, RuntimeError("no GPIO5")):
        if level is None:
            monkeypatch.setattr(selector, "sample_gpio", lambda _read: None)
        calls = _boot(selector, monkeypatch, tmp_path, level if level is not None else True)
        assert ("connection", "up", "id", "garmin-work-ap") not in calls
        assert (selector.RUNTIME_DIR / "active-network-mode").read_text() == "hotspot\n"
        state = json.loads((selector.RUNTIME_DIR / "network-state.json").read_text())
        assert state["errors"]


def test_jumper_pauses_hotspot_autoconnect_and_brings_up_the_ap(monkeypatch, tmp_path):
    selector = load_selector()
    calls = _boot(selector, monkeypatch, tmp_path, False)
    assert calls == [
        ("device", "set", "wlan0", "autoconnect", "no"),
        ("connection", "up", "id", "garmin-work-ap"),
    ]
    assert (selector.RUNTIME_DIR / "active-network-mode").read_text() == "ap\n"
    web_env = (selector.RUNTIME_DIR / "web.env").read_text()
    assert stat.S_IMODE((selector.RUNTIME_DIR / "web.env").stat().st_mode) == 0o640
    assert "GARMIN_NODE_WEB_BIND=0.0.0.0" in web_env
    assert "GARMIN_NODE_WEB_LOCAL_ADDRESSES=127.0.0.1 10.55.0.1 192.168.50.1" in web_env
    assert "GARMIN_NODE_ACTIVE_NETWORK_MODE=ap" in web_env


def test_failed_ap_falls_back_to_searching_for_the_hotspot(monkeypatch, tmp_path):
    selector = load_selector()
    calls = _boot(selector, monkeypatch, tmp_path, False, nm_result=lambda *args: args[:2] != ("connection", "up"))
    assert calls[-1] == ("device", "set", "wlan0", "autoconnect", "yes")
    assert (selector.RUNTIME_DIR / "active-network-mode").read_text() == "hotspot\n"
    source = SELECTOR.read_text()
    assert "shell=True" not in source and "os.system" not in source and "ssh.service" not in source


def test_units_make_selector_the_boot_gate_and_keep_importer_independent():
    selector_unit = (ROOT / "systemd/garmin-node-boot-selector.service").read_text()
    web_unit = (ROOT / "systemd/garmin-node-web.service").read_text()
    notify_unit = (ROOT / "systemd/garmin-node-notify.service").read_text()
    timer = (ROOT / "systemd/garmin-node-notify.timer").read_text()
    led = (ROOT / "systemd/garmin-node-network.service").read_text()
    importer = (ROOT / "systemd/garmin-node-importer.service").read_text()
    activation = (ROOT / "scripts/garmin-node-activate-c2b.sh").read_text()

    assert "Requires=NetworkManager.service" in selector_unit
    assert "Before=garmin-node-web.service garmin-node-notify.timer garmin-node-network.service" in selector_unit
    assert "Requires=garmin-node-boot-selector.service" in web_unit
    assert "ConditionPathExists=/run/garmin-node/web.env" in web_unit
    assert "EnvironmentFile=/run/garmin-node/web.env" in web_unit
    assert "Requires=garmin-node-boot-selector.service" in notify_unit
    assert "Requires=garmin-node-boot-selector.service" in timer
    assert "After=garmin-node-boot-selector.service" in led
    assert "garmin-node-web.service" not in importer
    assert "garmin-node-boot-selector.service garmin-node-importer.service" in activation
    assert "garmin-node-web.service garmin-node-notify.timer" not in activation.split("systemctl enable", 1)[1]


def test_ap_profile_is_non_autoconnecting_and_restricts_default_route():
    ap = (ROOT / "config/garmin-node-ap.nmconnection.example").read_text()
    assert "autoconnect=false" in ap
    assert "never-default=true" in ap
    assert "may-fail=false" in ap
