#!/bin/sh
# Idempotent C2 source installer. It stages files only: it never calls nmcli,
# creates a connection profile, enables/masks/starts units, or restarts anything.
set -eu

SCRIPT_DIR=$(CDPATH= cd -P -- "$(dirname -- "$0")" && pwd)
SOURCE=$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)
# shellcheck source=deployment/c2-manifest.sh
. "$SCRIPT_DIR/c2-manifest.sh"

MODE=${1:-check}
case "$MODE" in --check) MODE=check;; --dry-run) MODE=dry-run;; --install) MODE=install;; esac
ROOT=/
[ "$#" -ge 1 ] && shift || true
while [ "$#" -gt 0 ]; do
    case "$1" in
        --root) ROOT=${2:?--root requires a directory}; shift 2 ;;
        *) echo "usage: $0 {check|dry-run|install} [--root DIR]" >&2; exit 2 ;;
    esac
done
case "$MODE" in check|dry-run|install) ;; *) echo "unknown mode: $MODE" >&2; exit 2;; esac
case "$ROOT" in /*) ;; *) echo "--root must be absolute" >&2; exit 2;; esac

required="garmin_node/fixed_entrypoints.py config/garmin-node.env.example deployment/c2-manifest.sh deployment/sudoers/garmin-node-wifi deployment/udev/$C2_UDEV_RULE deployment/polkit/$C2_POLKIT_RULE recovery/README.md recovery/recover-c2.sh requirements.production.lock"
for relative in $required; do
    [ -f "$SOURCE/$relative" ] || { echo "missing source: $relative" >&2; exit 1; }
done
for name in $C2_FIXED_ENTRYPOINTS; do
    [ -f "$SOURCE/entrypoints/$name" ] || { echo "missing entrypoint: $name" >&2; exit 1; }
done
for name in $C2_RUNTIME_EXECUTABLES; do
    [ -f "$SOURCE/scripts/$name" ] || { echo "missing runtime executable: $name" >&2; exit 1; }
done
for unit in $C2_UNIT_FILES; do
    [ -f "$SOURCE/systemd/$unit" ] || { echo "missing unit: $unit" >&2; exit 1; }
done

say() { printf '%s\n' "$*"; }
if [ "$MODE" = check ]; then
    say "C2 installer check passed; no files or service/network state changed."
    exit 0
fi
if [ "$MODE" = dry-run ]; then
    say "Would stage Garmin Node application under $ROOT$C2_APP_DIR and build its hash-locked production venv."
    say "Would install reviewed fixed commands, every manifest unit, and ExecStart runtime files."
    say "Would not create NetworkManager profiles or invoke systemctl/nmcli."
    exit 0
fi

PYTHON=${GARMIN_NODE_PYTHON:-python3}
WHEELHOUSE=${GARMIN_NODE_WHEELHOUSE:-$SOURCE/wheels}
[ -d "$WHEELHOUSE" ] || { echo "production wheelhouse is missing: $WHEELHOUSE" >&2; exit 1; }
command -v "$PYTHON" >/dev/null 2>&1 || { echo "production Python is unavailable: $PYTHON" >&2; exit 1; }
"$PYTHON" -c 'import gpiod' || { echo "system Python is missing the required gpiod binding" >&2; exit 1; }

APP="$ROOT$C2_APP_DIR"
HELPERS="$ROOT$C2_HELPER_DIR"
install -d -m 0755 "$APP" "$HELPERS" "$ROOT/etc/garmin-node" "$ROOT$C2_UNIT_DIR" "$ROOT/etc/sudoers.d"
RUNTIME_ENV="$ROOT/etc/garmin-node/garmin-node.env"
if [ ! -e "$RUNTIME_ENV" ]; then
    if [ "$ROOT" = / ]; then
        install -o root -g garmin-node -m 0640 "$SOURCE/config/garmin-node.env.example" "$RUNTIME_ENV"
    else
        install -m 0640 "$SOURCE/config/garmin-node.env.example" "$RUNTIME_ENV"
    fi
fi
RECOVERY_DIR="$ROOT/root/garmin-node-recovery"
install -d -m 0700 "$RECOVERY_DIR"
# Copy source only. Existing runtime, credentials, and NetworkManager profiles
# are intentionally outside this manifest.
for item in garmin_node config scripts systemd deployment requirements.txt requirements.lock requirements.production.lock pyproject.toml README.md DEPLOYMENT.md SECURITY.md ARCHITECTURE.md; do
    [ -e "$SOURCE/$item" ] && cp -a "$SOURCE/$item" "$APP/"
done
for name in $C2_FIXED_ENTRYPOINTS; do
    install -m 0750 "$SOURCE/entrypoints/$name" "$HELPERS/$name"
done
for name in $C2_RUNTIME_EXECUTABLES; do
    # These files stay root-owned. Mode 0755 lets systemd execute the importer
    # after it drops privileges to the garmin-node account.
    install -m 0755 "$SOURCE/scripts/$name" "$HELPERS/$name"
done
install -m 0440 "$SOURCE/deployment/sudoers/garmin-node-wifi" "$ROOT$C2_SUDOERS_FILE"
install -d -m 0755 "$ROOT$C2_UDEV_RULE_DIR" "$ROOT$C2_POLKIT_RULE_DIR"
install -m 0644 "$SOURCE/deployment/udev/$C2_UDEV_RULE" "$ROOT$C2_UDEV_RULE_DIR/$C2_UDEV_RULE"
install -m 0644 "$SOURCE/deployment/polkit/$C2_POLKIT_RULE" "$ROOT$C2_POLKIT_RULE_DIR/$C2_POLKIT_RULE"
for unit in $C2_UNIT_FILES; do
    install -m 0644 "$SOURCE/systemd/$unit" "$ROOT$C2_UNIT_DIR/$unit"
done
# Recovery is deliberately copied as a small explicit manifest. Unmanaged
# root-only files in the recovery directory are never removed.
install -m 0600 "$SOURCE/recovery/README.md" "$RECOVERY_DIR/README.md"
install -m 0700 "$SOURCE/recovery/recover-c2.sh" "$RECOVERY_DIR/recover-c2.sh"
install -m 0600 "$SOURCE/deployment/c2-manifest.sh" "$RECOVERY_DIR/c2-manifest.sh"

# Build the dependency tree off to the side.  The old venv remains usable until
# pip and the import smoke test succeed; only then is the path switched.
VENV="$APP/.venv"
BUILD_VENV="$APP/.venv.build.$$"
BACKUP_VENV="$APP/.venv.previous.$$"
cleanup() { rm -rf "$BUILD_VENV" "$BACKUP_VENV"; }
trap cleanup EXIT HUP INT TERM
rm -rf "$BUILD_VENV"
"$PYTHON" -m venv "$BUILD_VENV"
"$BUILD_VENV/bin/python" -m pip install --disable-pip-version-check --no-index --find-links "$WHEELHOUSE" --require-hashes -r "$APP/requirements.production.lock"
"$BUILD_VENV/bin/python" -c 'import fastapi, uvicorn; import garmin_node.api'
[ -x "$BUILD_VENV/bin/uvicorn" ] || { echo "production venv is missing uvicorn executable" >&2; exit 1; }
if [ -e "$VENV" ]; then
    mv "$VENV" "$BACKUP_VENV"
fi
mv "$BUILD_VENV" "$VENV"
rm -rf "$BACKUP_VENV"
trap - EXIT HUP INT TERM

say "C2 staged under $ROOT with a tested hash-locked production venv. No NetworkManager profile, service enablement, service start, restart, or reboot was requested."
