import json
import os
import stat
import subprocess
from pathlib import Path


ROOT = Path(__file__).parents[1]
INSTALLER = ROOT / "deployment" / "install-c2.sh"
ACTIVATOR = ROOT / "deployment" / "activate-c2-next-boot.sh"
RECOVERY = ROOT / "recovery" / "recover-c2.sh"
ENTRYPOINTS = (
    "wifi-profile-list",
    "wifi-profile-create",
    "wifi-profile-update",
    "wifi-profile-delete",
    "wifi-profile-reveal",
    "ap-password-set",
    "ap-password-reveal",
)


def run(script, *args, **kwargs):
    return subprocess.run([str(script), *args], text=True, capture_output=True, **kwargs)


def manifest_value(name):
    manifest = ROOT / "deployment/c2-manifest.sh"
    command = f'. "$1"; printf "%s" "${{{name}}}"'
    result = subprocess.run(
        ["/bin/sh", "-c", command, "manifest-value", str(manifest)],
        text=True,
        capture_output=True,
        check=True,
    )
    return result.stdout.split()


def test_fixed_entrypoints_are_executable_and_bind_one_operation_only():
    for name in ENTRYPOINTS:
        path = ROOT / "entrypoints" / name
        assert path.is_file(), name
        assert path.stat().st_mode & stat.S_IXUSR, name
        source = path.read_text()
        assert "fixed_entrypoints" in source
        assert "sys.argv" not in source


def test_fixed_operation_adapter_rejects_operation_override_and_uses_existing_helpers(tmp_path):
    from garmin_node.fixed_entrypoints import dispatch
    from garmin_node.wifi_helper import HelperInputError

    calls = []

    class AP:
        def handle(self, request):
            calls.append(request)
            return {"ok": True}

    assert dispatch("ap-password-set", {"password": "not-a-real-password"}, ap_helper=AP()) == {"ok": True}
    assert calls == [{"operation": "set", "password": "not-a-real-password"}]
    with __import__("pytest").raises(HelperInputError):
        dispatch("wifi-profile-list", {"operation": "delete"})


def test_fixed_wifi_entrypoint_uses_constrained_helper_with_fake_nmcli(tmp_path):
    from garmin_node.fixed_entrypoints import dispatch
    from garmin_node.wifi_helper import WifiProfileHelper

    commands = []

    def fake_nmcli(argv, **kwargs):
        commands.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0)

    helper = WifiProfileHelper(connections=tmp_path / "connections", nmcli="/fake/nmcli", run=fake_nmcli)
    profile = {"name": "garmin-wifi-lab", "ssid": "lab", "password": "not-a-real-password", "priority": 50}
    assert dispatch("wifi-profile-create", {"profile": profile}, wifi_helper=helper)["profile"] == {
        "name": "garmin-wifi-lab", "ssid": "lab", "priority": 50
    }
    assert commands[0][0] == ["/fake/nmcli", "connection", "load", str(tmp_path / "connections/garmin-wifi-lab.nmconnection")]
    assert "not-a-real-password" not in commands[0][0]


def test_installer_check_and_dry_run_do_not_touch_fake_root(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    for mode in ("check", "dry-run"):
        result = run(INSTALLER, mode, "--root", str(root))
        assert result.returncode == 0, result.stderr
    assert not any(root.iterdir())


def fake_production_python(tmp_path):
    """A hermetic venv/pip fixture: it records the install contract, never downloads."""
    log = tmp_path / "python-commands.log"
    fake_python = tmp_path / "fake-python"
    fake_python.write_text(
        "#!/bin/sh\n"
        "set -eu\n"
        f"printf '%s\\n' \"$*\" >> {log}\n"
        "if [ \"$1\" = -m ] && [ \"$2\" = venv ]; then\n"
        "  mkdir -p \"$3/bin\"\n"
        "  cp \"$0\" \"$3/bin/python\"\n"
        "  chmod 0755 \"$3/bin/python\"\n"
        "  exit 0\n"
        "fi\n"
        "if [ \"$1\" = -m ] && [ \"$2\" = pip ]; then\n"
        "  : > \"$(dirname \"$0\")/uvicorn\"\n"
        "  chmod 0755 \"$(dirname \"$0\")/uvicorn\"\n"
        "  exit 0\n"
        "fi\n"
        "if [ \"$1\" = -c ]; then exit 0; fi\n"
        "exit 99\n"
    )
    fake_python.chmod(0o755)
    wheelhouse = tmp_path / "wheels"
    wheelhouse.mkdir()
    environment = os.environ | {
        "GARMIN_NODE_PYTHON": str(fake_python),
        "GARMIN_NODE_WHEELHOUSE": str(wheelhouse),
    }
    return environment, log


def test_installer_builds_an_atomic_hash_checked_production_venv_and_stages_execstarts(tmp_path):
    root = tmp_path / "root"
    environment, log = fake_production_python(tmp_path)
    result = run(INSTALLER, "install", "--root", str(root), env=environment)
    assert result.returncode == 0, result.stderr

    app = root / "opt/garmin-node"
    venv = app / ".venv"
    assert (venv / "bin/python").is_file()
    assert not list(app.glob(".venv.build.*"))
    commands = log.read_text()
    assert "-m pip install" in commands
    assert "--no-index" in commands
    assert "--require-hashes" in commands
    assert f"--find-links {tmp_path / 'wheels'}" in commands
    assert "-r " + str(app / "requirements.production.lock") in commands
    assert "import fastapi, uvicorn" in commands
    assert "import gpiod" in commands

    for unit_path in (root / "etc/systemd/system").glob("*"):
        for line in unit_path.read_text().splitlines():
            if not line.startswith("ExecStart="):
                continue
            executable = line.removeprefix("ExecStart=").split()[0]
            # Distribution binaries (dnsmasq) are not part of the package.
            if executable.startswith("/") and executable != "/usr/sbin/dnsmasq":
                assert (root / executable.lstrip("/")).is_file(), (unit_path.name, executable)

    assert (app / "garmin_node/wifi_helper.py").is_file()
    assert (root / "usr/local/lib/garmin-node/wifi-profile-list").is_file()
    for name in ("garmin-node-importer.py", "garmin-node-network-monitor.py"):
        runtime = root / "usr/local/lib/garmin-node" / name
        assert runtime.is_file()
        assert stat.S_IMODE(runtime.stat().st_mode) == 0o755
    assert (root / "etc/sudoers.d/garmin-node-wifi").is_file()
    runtime_env = root / "etc/garmin-node/garmin-node.env"
    assert runtime_env.is_file()
    assert stat.S_IMODE(runtime_env.stat().st_mode) == 0o640
    assert "GARMIN_NODE_APP_MODE=production" in runtime_env.read_text()
    assert not (root / "etc/NetworkManager/system-connections/garmin-work-ap.nmconnection").exists()
    assert not (root / "run/garmin-node").exists()


def test_installer_preserves_an_existing_runtime_environment(tmp_path):
    root = tmp_path / "root"
    runtime_env = root / "etc/garmin-node/garmin-node.env"
    runtime_env.parent.mkdir(parents=True)
    existing = "GARMIN_NODE_APP_MODE=production\nGARMIN_NODE_WEB_PORT=9088\n"
    runtime_env.write_text(existing)
    environment, _ = fake_production_python(tmp_path)

    result = run(INSTALLER, "install", "--root", str(root), env=environment)
    assert result.returncode == 0, result.stderr
    assert runtime_env.read_text() == existing


def test_installer_installs_self_contained_recovery_from_any_working_directory(tmp_path):
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    outside.mkdir()
    environment, _ = fake_production_python(tmp_path)
    installer = INSTALLER.resolve()

    for _ in range(2):
        result = run(
            installer,
            "install",
            "--root",
            str(root),
            cwd=outside,
            env=environment,
        )
        assert result.returncode == 0, result.stderr

    recovery = root / "root/garmin-node-recovery"
    expected_modes = {
        "README.md": 0o600,
        "recover-c2.sh": 0o700,
        "c2-manifest.sh": 0o600,
    }
    assert stat.S_IMODE(recovery.stat().st_mode) == 0o700
    for name, mode in expected_modes.items():
        installed = recovery / name
        assert installed.is_file(), name
        assert stat.S_IMODE(installed.stat().st_mode) == mode, name

    installed_recovery = recovery / "recover-c2.sh"
    for mode in ("check", "dry-run"):
        result = run(
            installed_recovery,
            mode,
            "--root",
            str(root),
            cwd=outside,
        )
        assert result.returncode == 0, result.stderr


def test_activation_check_dry_run_and_recovery_support_fake_roots_without_service_calls(tmp_path):
    root = tmp_path / "root"
    environment, _ = fake_production_python(tmp_path)
    assert run(INSTALLER, "install", "--root", str(root), env=environment).returncode == 0
    assert run(ACTIVATOR, "check", "--root", str(root)).returncode == 0
    assert run(ACTIVATOR, "dry-run", "--root", str(root)).returncode == 0
    assert run(RECOVERY, "check", "--root", str(root)).returncode == 0
    assert run(RECOVERY, "dry-run", "--root", str(root)).returncode == 0
    dry_run = run(ACTIVATOR, "dry-run", "--root", str(root))
    assert "garmin-node-network.service" in dry_run.stdout
    assert "wg-quick@wg0.service" in dry_run.stdout


def test_installer_activation_and_recovery_share_the_exact_reviewed_unit_manifest():
    manifest = ROOT / "deployment/c2-manifest.sh"
    assert manifest.is_file()
    expected_files = {
        "garmin-node-boot-selector.service",
        "garmin-node-web.service",
        "garmin-node-importer.service",
        "garmin-node-notify.service",
        "garmin-node-notify.timer",
        "garmin-node-network.service",
        "garmin-node-usb-dhcp.service",
    }
    expected_enabled = [
        "garmin-node-boot-selector.service",
        "garmin-node-importer.service",
        "garmin-node-web.service",
        "garmin-node-notify.timer",
        "garmin-node-network.service",
        "garmin-node-usb-dhcp.service",
    ]
    expected_disabled = ["garmin-sync.service", "wg-quick@wg0.service"]
    assert set(manifest_value("C2_UNIT_FILES")) == expected_files
    assert manifest_value("C2_ENABLE_UNITS") == expected_enabled
    assert manifest_value("C2_DISABLE_UNITS") == expected_disabled
    for script in (INSTALLER, ACTIVATOR, RECOVERY):
        assert "c2-manifest.sh" in script.read_text(), script.name


def test_activation_uses_fake_systemctl_for_exact_next_boot_enablement_only(tmp_path):
    root = tmp_path / "root"
    environment, _ = fake_production_python(tmp_path)
    assert run(INSTALLER, "install", "--root", str(root), env=environment).returncode == 0
    ap_profile = root / "etc/NetworkManager/system-connections/garmin-work-ap.nmconnection"
    ap_profile.parent.mkdir(parents=True)
    ap_profile.write_text("[connection]\nid=garmin-work-ap\n")

    log = tmp_path / "systemctl.log"
    fake_systemctl = tmp_path / "systemctl"
    fake_systemctl.write_text(
        "#!/bin/sh\n"
        'printf "%s\\n" "$*" >> "$GARMIN_NODE_SYSTEMCTL_LOG"\n'
    )
    fake_systemctl.chmod(0o755)
    environment |= {
        "GARMIN_NODE_C2_APPROVED": "YES",
        "GARMIN_NODE_ACTIVATION_TEST": "YES",
        "GARMIN_NODE_SYSTEMCTL": str(fake_systemctl),
        "GARMIN_NODE_SYSTEMCTL_LOG": str(log),
    }

    result = run(ACTIVATOR, "activate", "--root", str(root), env=environment)
    assert result.returncode == 0, result.stderr
    commands = log.read_text().splitlines()
    assert f"enable {' '.join(manifest_value('C2_ENABLE_UNITS'))}" in commands
    assert f"disable {' '.join(manifest_value('C2_DISABLE_UNITS'))}" in commands
    actions = {command.split()[0] for command in commands}
    assert actions <= {"daemon-reload", "unmask", "enable", "disable"}
    assert actions.isdisjoint({"start", "stop", "restart", "try-restart", "reload-or-restart", "reboot", "poweroff"})

    source = ACTIVATOR.read_text()
    for switching in ("nmcli connection up", "nmcli connection down", "connection up", "connection down"):
        assert switching not in source


def test_recovery_removes_every_manifested_unit_and_venv_from_a_staging_root(tmp_path):
    root = tmp_path / "root"
    environment, _ = fake_production_python(tmp_path)
    assert run(INSTALLER, "install", "--root", str(root), env=environment).returncode == 0
    result = run(RECOVERY, "recover", "--root", str(root))
    assert result.returncode == 0, result.stderr
    assert not (root / "opt/garmin-node").exists()
    assert not (root / "usr/local/lib/garmin-node").exists()
    assert not list((root / "etc/systemd/system").glob("garmin-node-*"))
    assert not (root / "etc/sudoers.d/garmin-node-wifi").exists()


def test_deployment_sudoers_names_only_fixed_entrypoints():
    sudoers = (ROOT / "deployment/sudoers/garmin-node-wifi").read_text()
    for name in ENTRYPOINTS:
        assert f"/usr/local/lib/garmin-node/{name}" in sudoers
    assert "*" not in sudoers
    assert "helper.py" not in sudoers
    assert "NOEXEC" in sudoers


def test_recovery_package_documentation_describes_root_and_non_network_scope():
    readme = (ROOT / "recovery/README.md").read_text()
    assert "--root" in readme
    assert "does not create, modify, or delete NetworkManager profiles" in readme
    assert "--enable-garmin-sync" in readme
    assert "--enable-wireguard" in readme
    recovery = RECOVERY.read_text()
    assert "C2_ENABLE_UNITS" in recovery
    assert "C2_RECOVERY_WIFI_PROFILE" in recovery
    assert "/home/garmin-node/data" not in recovery
    assert "reboot" not in recovery.lower()
