import importlib.util
from pathlib import Path


ROOT = Path(__file__).parents[1]
SELECTOR = ROOT / "scripts" / "garmin-node-boot-selector.py"


def load_selector():
    spec = importlib.util.spec_from_file_location("selector_artifact_test", SELECTOR)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_gpio5_lookup_scans_all_chips_by_exact_line_name(monkeypatch):
    selector = load_selector()

    class Info:
        def __init__(self, name):
            self.name = name

    class Chip:
        def __init__(self, path):
            self.path = path
            self.info = type("ChipInfo", (), {"num_lines": 3})()

        def get_info(self):
            return self.info

        def get_line_info(self, offset):
            names = {
                "/dev/gpiochip0": ["GPIO4", "GPIO17", None],
                "/dev/gpiochip7": [None, "GPIO5", "GPIO6"],
            }
            return Info(names[self.path][offset])

        def close(self):
            pass

    FakeGpiod = type("FakeGpiod", (), {"Chip": Chip})

    monkeypatch.setattr(selector, "gpiochip_paths", lambda: ["/dev/gpiochip0", "/dev/gpiochip7"])
    monkeypatch.setitem(__import__("sys").modules, "gpiod", FakeGpiod)
    assert selector.find_gpio5_line() == ("/dev/gpiochip7", 1)


def test_gpio5_lookup_refuses_missing_or_nonexact_line_names(monkeypatch):
    selector = load_selector()

    class Info:
        def __init__(self, name):
            self.name = name

    class Chip:
        def __init__(self, path):
            self.info = type("ChipInfo", (), {"num_lines": 2})()

        def get_info(self):
            return self.info

        def get_line_info(self, offset):
            return Info(["gpio5", "GPIO05"][offset])

        def close(self):
            pass

    FakeGpiod = type("FakeGpiod", (), {"Chip": Chip})

    monkeypatch.setattr(selector, "gpiochip_paths", lambda: ["/dev/gpiochip0"])
    monkeypatch.setitem(__import__("sys").modules, "gpiod", FakeGpiod)
    assert selector.find_gpio5_line() is None


def test_production_layout_and_c2b_artifacts_are_explicit_and_staged_safe():
    config = (ROOT / "garmin_node/config.py").read_text()
    env = (ROOT / "config/garmin-node.env.example").read_text()
    deploy = (ROOT / "deploy/deploy-c2-template.sh").read_text()
    ap = (ROOT / "config/garmin-node-ap.nmconnection.example").read_text()
    readme = (ROOT / "README.md").read_text()

    expected_db = "/home/garmin-node/data/runtime/garmin-node.db"
    assert expected_db in config
    assert expected_db in env
    assert "/var/lib/garmin-node" not in config + env + deploy
    assert "id=garmin-work-ap" in ap
    assert "systemctl mask" in deploy
    assert "systemctl enable" not in deploy
    assert "C2B activation" in readme

    gpio_detect = (ROOT / "scripts/garmin-node-gpio-detect.py").read_text()
    assert "GPIO5" in gpio_detect
    assert "request_lines" not in gpio_detect
    assert "glob.glob(\"/dev/gpiochip*\")" in gpio_detect

    for name in (
        "garmin-node-gpio-detect.py",
        "garmin-node-preflight.py",
        "garmin-node-activate-c2b.sh",
        "garmin-node-rollback-c2b.sh",
        "garmin-node-verify-c2b.sh",
    ):
        assert (ROOT / "scripts" / name).is_file(), name

    for unit in (ROOT / "systemd").glob("*"):
        text = unit.read_text()
        assert "network-online.target" not in text
        assert "Wants=NetworkManager.service" not in text


def test_no_generic_privileged_json_helper_remains():
    assert not (ROOT / "scripts/garmin-node-privileged.py").exists()
    sudoers = (ROOT / "sudoers/garmin-node").read_text()
    assert "privileged.py" not in sudoers
