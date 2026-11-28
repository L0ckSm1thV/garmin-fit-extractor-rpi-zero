import importlib.util
from pathlib import Path
import pytest
from garmin_node.config import Settings

SELECTOR = Path(__file__).parents[1] / "scripts" / "garmin-node-boot-selector.py"
spec = importlib.util.spec_from_file_location("selector", SELECTOR)
selector = importlib.util.module_from_spec(spec); spec.loader.exec_module(selector)

def test_boot_sampling_latches_only_stable_value():
    values = iter([False, False, False])
    assert selector.sample_gpio(lambda: next(values)) is False
    values = iter([False, True, False])
    assert selector.sample_gpio(lambda: next(values)) is None

def test_runtime_host_is_explicitly_constrained(monkeypatch, tmp_path):
    monkeypatch.setenv("GARMIN_NODE_WEB_HOST", "192.168.50.1")
    monkeypatch.setenv("GARMIN_NODE_DATA_ROOT", str(tmp_path / "data"))
    assert Settings.from_env().host == "192.168.50.1"
    monkeypatch.setenv("GARMIN_NODE_WEB_HOST", "0.0.0.0")
    with pytest.raises(ValueError): Settings.from_env()

def test_settings_host_accepts_a_concrete_address(monkeypatch, tmp_path):
    monkeypatch.setenv("GARMIN_NODE_WEB_HOST", "192.168.0.170")
    monkeypatch.setenv("GARMIN_NODE_DATA_ROOT", str(tmp_path / "data"))
    assert Settings.from_env().host == "192.168.0.170"
