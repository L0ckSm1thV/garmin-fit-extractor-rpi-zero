#!/bin/sh
# Console-approved next-boot activation. No command here starts/restarts a unit
# or changes NetworkManager connectivity; selected units are enabled for boot.
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
# shellcheck source=deployment/c2-manifest.sh
. "$SCRIPT_DIR/c2-manifest.sh"

MODE=${1:-check}
case "$MODE" in --check) MODE=check;; --dry-run) MODE=dry-run;; --activate) MODE=activate;; esac
ROOT=/
[ "$#" -ge 1 ] && shift || true
while [ "$#" -gt 0 ]; do
    case "$1" in
        --root) ROOT=${2:?--root requires a directory}; shift 2 ;;
        *) echo "usage: $0 {check|dry-run|activate} [--root DIR]" >&2; exit 2 ;;
    esac
done
case "$MODE" in check|dry-run|activate) ;; *) echo "unknown mode: $MODE" >&2; exit 2;; esac
case "$ROOT" in /*) ;; *) echo "--root must be absolute" >&2; exit 2;; esac

check_staged() {
    for file in \
        opt/garmin-node/garmin_node/fixed_entrypoints.py \
        opt/garmin-node/.venv/bin/python \
        opt/garmin-node/.venv/bin/uvicorn \
        etc/garmin-node/garmin-node.env \
        etc/sudoers.d/garmin-node-wifi
    do
        [ -f "$ROOT/$file" ] || { echo "C2 activation check failed: missing $ROOT/$file" >&2; return 1; }
    done
    grep -qx 'GARMIN_NODE_APP_MODE=production' "$ROOT/etc/garmin-node/garmin-node.env" || {
        echo "C2 activation check failed: runtime environment is not in production mode" >&2; return 1;
    }
    if [ "$ROOT" = / ]; then
        [ "$(stat -c '%a:%U:%G' /etc/garmin-node/garmin-node.env)" = 640:root:garmin-node ] || {
            echo "C2 activation check failed: runtime environment ownership or mode is unsafe" >&2; return 1;
        }
    fi
    for name in $C2_FIXED_ENTRYPOINTS $C2_RUNTIME_EXECUTABLES; do
        [ -x "$ROOT$C2_HELPER_DIR/$name" ] || {
            echo "C2 activation check failed: missing executable $ROOT$C2_HELPER_DIR/$name" >&2; return 1;
        }
    done
    for unit in $C2_UNIT_FILES; do
        [ -f "$ROOT$C2_UNIT_DIR/$unit" ] || { echo "C2 activation check failed: missing $ROOT$C2_UNIT_DIR/$unit" >&2; return 1; }
    done
}
check_staged
if [ "$MODE" = check ]; then
    echo "C2 activation check passed; no service, network, or boot state changed."
    exit 0
fi
if [ "$MODE" = dry-run ]; then
    echo "Would unmask the staged C2 units."
    echo "Would enable for next boot: $C2_ENABLE_UNITS"
    echo "Would disable for next boot: $C2_DISABLE_UNITS"
    echo "Would not change any running unit, NetworkManager connection, or boot state."
    exit 0
fi
[ "$ROOT" = / ] || [ "${GARMIN_NODE_ACTIVATION_TEST:-}" = YES ] || {
    echo "activate is unavailable with --root outside the fake-systemctl test harness" >&2; exit 2;
}
[ "${GARMIN_NODE_C2_APPROVED:-}" = YES ] || { echo "Set GARMIN_NODE_C2_APPROVED=YES after console review." >&2; exit 2; }
[ -f "$ROOT/etc/NetworkManager/system-connections/garmin-work-ap.nmconnection" ] || {
    echo "missing provisioned AP profile; activation refused" >&2; exit 1;
}
SYSTEMCTL=${GARMIN_NODE_SYSTEMCTL:-/usr/bin/systemctl}
$SYSTEMCTL daemon-reload
for unit in $C2_UNIT_FILES $C2_ENABLE_UNITS; do
    $SYSTEMCTL unmask "$unit"
done
$SYSTEMCTL enable $C2_ENABLE_UNITS
$SYSTEMCTL disable $C2_DISABLE_UNITS
printf '%s\n' 'C2 activation prepared for the next approved boot; no unit was started or restarted.'
