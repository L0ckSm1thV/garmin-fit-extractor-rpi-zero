"""Offline SD card update: backs up, replaces source artifacts, keeps venv/config/data."""
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).parents[1]
SCRIPT = ROOT / "deployment/update-sd-card.sh"


def fake_card(tmp_path: Path) -> Path:
    card = tmp_path / "rootfs"
    app = card / "opt/garmin-node"
    (app / "garmin_node").mkdir(parents=True)
    (app / "garmin_node/indexer.py").write_text("# stale C2 module\n")
    (app / "deployment").mkdir()
    (app / ".venv/bin").mkdir(parents=True)
    (app / ".venv/bin/python").write_text("")
    os.chmod(app / ".venv/bin/python", 0o755)
    (card / "etc/garmin-node").mkdir(parents=True)
    (card / "etc/garmin-node/garmin-node.env").write_text("GARMIN_NODE_APP_MODE=production\n")
    (card / "etc/passwd").write_text("garmin-node:x:1000:1000::/home/garmin-node:/bin/bash\n")
    (card / "etc/group").write_text("gpio:x:986:garmin-node\n")
    (card / "etc/systemd/system").mkdir(parents=True)
    (card / "etc/systemd/system/garmin-node-importer.service").write_text("[Service]\nType=oneshot\n")
    (card / "usr/local/lib/garmin-node").mkdir(parents=True)
    for tool in ("usr/sbin/dnsmasq", "usr/sbin/sshd", "usr/bin/nmcli"):
        (card / tool).parent.mkdir(parents=True, exist_ok=True)
        (card / tool).write_text("")
    nm = card / "etc/NetworkManager/system-connections"
    nm.mkdir(parents=True)
    (nm / "garmin-wifi-1.nmconnection").write_text("[connection]\nid=garmin-wifi-1\n")
    (nm / "garmin-work-ap.nmconnection").write_text("[connection]\nid=garmin-work-ap\nautoconnect=true\n")
    (nm / "Home WiFi.nmconnection").write_text("[connection]\nid=Home WiFi\n")
    (nm / "UPC_1.nmconnection").write_text("[connection]\nid=UPC_1\n")
    netplan = card / "etc/netplan"
    netplan.mkdir(parents=True)
    (netplan / "90-NM-1111.yaml").write_text('network:\n  wifis:\n    wlan0:\n      networkmanager:\n        uuid: "1111"\n        name: "Other WiFi"\n')
    (netplan / "90-NM-2222.yaml").write_text('network:\n  wifis:\n    wlan0:\n      networkmanager:\n        uuid: "2222"\n        name: "garmin-wifi-2"\n')
    (netplan / "50-cloud-init.yaml").write_text("network: {}\n")
    (card / "etc/wireguard").mkdir(parents=True)
    (card / "etc/wireguard/wg0.conf").write_text("[Interface]\nPrivateKey=secret\n")
    ssh = card / "home/garmin-node/.ssh"
    ssh.mkdir(parents=True)
    for name in ("id_ed25519", "id_ed25519.pub", "authorized_keys", "known_hosts"):
        (ssh / name).write_text(name)
    wants = card / "etc/systemd/system/multi-user.target.wants"
    wants.mkdir(parents=True)
    os.symlink("/lib/systemd/system/wg-quick@.service", wants / "wg-quick@wg0.service")
    os.symlink("/etc/systemd/system/garmin-node-led@.service", wants / "garmin-node-led@network.service")
    (card / "etc/systemd/system/garmin-node-led@.service").write_text("[Service]\n")
    data = card / "home/garmin-node/data/garmin_092349BMAY2026"
    data.mkdir(parents=True)
    (data / "a.fit").write_bytes(b"keep")
    boot = tmp_path / "bootfs"
    boot.mkdir()
    (boot / "config.txt").write_text("[all]\nenable_uart=1\n")
    return card


def run(*args):
    return subprocess.run(["sh", str(SCRIPT), *args], capture_output=True, text=True)


def test_refuses_live_root_and_relative_paths(tmp_path):
    card = fake_card(tmp_path)
    boot = str(tmp_path / "bootfs")
    assert run("check", "--root", "/", "--boot", boot).returncode == 2
    assert run("check", "--root", "rootfs", "--boot", boot).returncode == 2
    assert run("check", "--root", str(card), "--boot", "/boot/firmware").returncode == 2
    assert run("check", "--root", str(card)).returncode == 2


def test_check_and_dry_run_change_nothing(tmp_path):
    card = fake_card(tmp_path)
    boot = str(tmp_path / "bootfs")
    before = sorted(str(p) for p in tmp_path.rglob("*"))
    assert run("check", "--root", str(card), "--boot", boot).returncode == 0
    dry = run("dry-run", "--root", str(card), "--boot", boot)
    assert dry.returncode == 0 and "Would install" in dry.stdout
    assert "Would DELETE Wi-Fi profile: Home WiFi.nmconnection" in dry.stdout
    assert "Would DELETE Wi-Fi profile: 90-NM-1111.yaml" in dry.stdout
    assert "90-NM-2222.yaml" not in dry.stdout
    assert "Would DELETE WireGuard/v1 key material: /etc/wireguard/wg0.conf" in dry.stdout
    assert "garmin-wifi-1" not in dry.stdout.split("Would DELETE", 1)[1]
    assert sorted(str(p) for p in tmp_path.rglob("*")) == before


def test_install_backs_up_and_replaces_only_source_artifacts(tmp_path):
    card = fake_card(tmp_path)
    boot = tmp_path / "bootfs"
    result = run("install", "--root", str(card), "--boot", str(boot))
    assert result.returncode == 0, result.stderr
    app = card / "opt/garmin-node"
    assert (app / "garmin_node/importer.py").is_file()
    assert not (app / "garmin_node/indexer.py").exists()
    assert (app / ".venv/bin/python").exists()
    helper = card / "usr/local/lib/garmin-node/garmin-node-watch-mount"
    assert helper.is_file() and oct(helper.stat().st_mode & 0o777) == "0o755"
    assert "Type=simple" in (card / "etc/systemd/system/garmin-node-importer.service").read_text()
    assert (card / "etc/udev/rules.d/70-garmin-node-watch.rules").is_file()
    assert (card / "etc/polkit-1/rules.d/50-garmin-node-watch.rules").is_file()
    assert (card / "etc/garmin-node/garmin-node.env").read_text() == "GARMIN_NODE_APP_MODE=production\n"
    assert (card / "home/garmin-node/data/garmin_092349BMAY2026/a.fit").read_bytes() == b"keep"
    backups = list((card / "root/garmin-node-recovery").glob("backup-*"))
    assert len(backups) == 1
    assert (backups[0] / "garmin_node/indexer.py").is_file()
    assert "Type=oneshot" in (backups[0] / "units/garmin-node-importer.service").read_text()
    assert not list(app.glob(".garmin_node.new.*"))


def test_install_applies_the_f2_network_layout(tmp_path):
    card = fake_card(tmp_path)
    boot = tmp_path / "bootfs"
    assert run("install", "--root", str(card), "--boot", str(boot)).returncode == 0
    nm = card / "etc/NetworkManager/system-connections"
    assert sorted(p.name for p in nm.iterdir()) == ["garmin-usb.nmconnection", "garmin-wifi-1.nmconnection", "garmin-work-ap.nmconnection"]
    assert oct((nm / "garmin-usb.nmconnection").stat().st_mode & 0o777) == "0o600"
    assert "autoconnect=false" in (nm / "garmin-work-ap.nmconnection").read_text()
    assert sorted(p.name for p in (card / "etc/netplan").iterdir()) == ["50-cloud-init.yaml", "90-NM-2222.yaml"]
    assert not list((card / "etc/wireguard").iterdir())
    ssh = card / "home/garmin-node/.ssh"
    assert sorted(p.name for p in ssh.iterdir()) == ["known_hosts"]
    backup = next((card / "root/garmin-node-recovery").glob("backup-*"))
    assert (backup / "authorized_keys").is_file() and (backup / "boot/config.txt").is_file()
    wants = card / "etc/systemd/system/multi-user.target.wants"
    for unit in ("garmin-node-network.service", "garmin-node-usb-dhcp.service",
                 "garmin-node-boot-selector.service", "garmin-node-importer.service", "garmin-node-web.service"):
        assert os.readlink(wants / unit) == f"/etc/systemd/system/{unit}"
    assert not (wants / "garmin-node-led@network.service").exists()
    assert not os.path.lexists(wants / "wg-quick@wg0.service")
    assert not (card / "etc/systemd/system/garmin-node-led@.service").exists()
    assert "PasswordAuthentication yes" in (card / "etc/ssh/sshd_config.d/01-garmin-node.conf").read_text()
    assert "Storage=persistent" in (card / "etc/systemd/journald.conf.d/garmin-node.conf").read_text()
    assert "g_ether" in (card / "etc/modules-load.d/garmin-node-usb.conf").read_text()
    config = (boot / "config.txt").read_text()
    assert config.count("dtoverlay=dwc2,dr_mode=otg") == 1
    # Idempotent: a second run adds nothing twice.
    assert run("install", "--root", str(card), "--boot", str(boot)).returncode == 0
    assert (boot / "config.txt").read_text().count("dtoverlay=dwc2,dr_mode=otg") == 1


def test_card_secrets_write_a_root_only_hotspot_profile_and_a_shadow_hash(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("card_secrets", ROOT / "deployment/set-card-secrets.py")
    secrets = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(secrets)

    profile = secrets.hotspot_profile("ExampleHotspot_0000", "pa\\ss word", "11111111-2222-3333-4444-555555555555")
    assert "ssid=ExampleHotspot_0000" in profile and "psk=pa\\\\ss word" in profile
    assert "autoconnect-retries=0" in profile and "autoconnect-priority=100" in profile
    for bad in ("short", "x" * 64, "tab\there"):
        try:
            secrets.validate_psk(bad)
        except ValueError:
            continue
        raise AssertionError(bad)

    root = tmp_path / "rootfs"
    (root / "etc").mkdir(parents=True)
    shadow = root / "etc/shadow"
    shadow.write_text("root:*:20000:0:99999:7:::\ngarmin-node:$y$old:20000:0:99999:7:::\n")
    os.chmod(shadow, 0o640)
    uid, gid = os.getuid(), os.getgid()
    original = secrets.atomic_write
    secrets.atomic_write = lambda path, text, mode, _uid, _gid: original(path, text, mode, uid, gid)
    secrets.set_shadow_password(root, "garmin-node", "$6$salt$hash", today=20500)
    lines = shadow.read_text().splitlines()
    assert lines[0] == "root:*:20000:0:99999:7:::"
    assert lines[1] == "garmin-node:$6$salt$hash:20500:0:99999:7:::"
    assert oct(shadow.stat().st_mode & 0o777) == "0o640"
    digest = secrets.sha512_crypt("correct horse battery")
    assert digest.startswith("$6$") and "correct" not in digest
