#!/bin/sh
# Self-contained C2 rollback. Offline-root operation removes only staged files;
# live recovery restores the reviewed normal Wi-Fi profile and SSH.
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
# Installed recovery carries c2-manifest.sh beside this script; source-tree
# recovery uses the deployment copy so its offline-root tests remain runnable.
if [ -f "$SCRIPT_DIR/c2-manifest.sh" ]; then
    . "$SCRIPT_DIR/c2-manifest.sh"
else
    . "$SCRIPT_DIR/../deployment/c2-manifest.sh"
fi

MODE=${1:-check}
case "$MODE" in --check) MODE=check;; --dry-run) MODE=dry-run;; --recover) MODE=recover;; esac
ROOT=/
ENABLE_GARMIN_SYNC=0
ENABLE_WIREGUARD=0
[ "$#" -ge 1 ] && shift || true
while [ "$#" -gt 0 ]; do
    case "$1" in
        --root) ROOT=${2:?--root requires a directory}; shift 2 ;;
        --enable-garmin-sync) ENABLE_GARMIN_SYNC=1; shift ;;
        --enable-wireguard) ENABLE_WIREGUARD=1; shift ;;
        *) echo "usage: $0 {check|dry-run|recover} [--root DIR] [--enable-garmin-sync] [--enable-wireguard]" >&2; exit 2 ;;
    esac
done
case "$MODE" in check|dry-run|recover) ;; *) echo "unknown mode: $MODE" >&2; exit 2;; esac
case "$ROOT" in /*) ;; *) echo "--root must be absolute" >&2; exit 2;; esac

present=0
for path in "$ROOT$C2_APP_DIR" "$ROOT$C2_HELPER_DIR" "$ROOT$C2_SUDOERS_FILE"; do
    [ -e "$path" ] && present=1
done
for unit in $C2_UNIT_FILES; do
    [ -e "$ROOT$C2_UNIT_DIR/$unit" ] && present=1
done
if [ "$MODE" = check ]; then
    [ "$present" = 1 ] || { echo "No staged C2 artifacts found under $ROOT." >&2; exit 1; }
    echo "C2 recovery check passed for $ROOT; no files or system state changed."
    exit 0
fi
if [ "$MODE" = dry-run ]; then
    echo "Would remove only the staged C2 application (including its venv), every manifest unit, and sudoers artifact under $ROOT."
    if [ "$ROOT" = / ]; then
        echo "Would disable and stop the C2 units, activate $C2_RECOVERY_WIFI_PROFILE, and enable SSH."
        [ "$ENABLE_GARMIN_SYNC" = 0 ] || echo "Would enable garmin-sync.service for the next boot."
        [ "$ENABLE_WIREGUARD" = 0 ] || echo "Would enable wg-quick@wg0.service for the next boot."
    else
        echo "Would not invoke systemd or NetworkManager for an offline root."
    fi
    exit 0
fi
if [ "$ROOT" = / ]; then
    [ "$(id -u)" -eq 0 ] || { echo "live recovery must run as root" >&2; exit 1; }
    SYSTEMCTL=${GARMIN_NODE_SYSTEMCTL:-/usr/bin/systemctl}
    NMCLI=${GARMIN_NODE_NMCLI:-/usr/bin/nmcli}
    $SYSTEMCTL disable $C2_ENABLE_UNITS
    $SYSTEMCTL stop $C2_STOP_UNITS
    $NMCLI connection up id "$C2_RECOVERY_WIFI_PROFILE"
    $SYSTEMCTL unmask --runtime ssh.service
    $SYSTEMCTL unmask ssh.service
    $SYSTEMCTL enable --now ssh.service
    if [ "$ENABLE_GARMIN_SYNC" = 1 ]; then
        $SYSTEMCTL unmask garmin-sync.service
        $SYSTEMCTL enable garmin-sync.service
    fi
    if [ "$ENABLE_WIREGUARD" = 1 ]; then
        $SYSTEMCTL unmask wg-quick@wg0.service
        $SYSTEMCTL enable wg-quick@wg0.service
    fi
fi
rm -rf "$ROOT$C2_APP_DIR" "$ROOT$C2_HELPER_DIR"
rm -f "$ROOT$C2_SUDOERS_FILE"
rm -f "$ROOT$C2_UDEV_RULE_DIR/$C2_UDEV_RULE" "$ROOT$C2_POLKIT_RULE_DIR/$C2_POLKIT_RULE"
for unit in $C2_UNIT_FILES; do
    rm -f "$ROOT$C2_UNIT_DIR/$unit"
done
[ "$ROOT" != / ] || /usr/bin/systemctl daemon-reload
printf '%s\n' "C2 artifacts removed from $ROOT. FIT data was not changed and no boot transition was requested."
