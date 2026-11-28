#!/bin/sh
# C2B console-only rollback template. This script is not run by C2A staging.
set -eu

[ "${GARMIN_NODE_C2B_APPROVED:-}" = "YES" ] || {
    echo "Set GARMIN_NODE_C2B_APPROVED=YES after console review." >&2
    exit 2
}

for unit in \
    garmin-node-boot-selector.service \
    garmin-node-web.service \
    garmin-node-importer.service \
    garmin-node-notify.service \
    garmin-node-notify.timer \
    garmin-node-network.service
do
    /usr/bin/systemctl disable "$unit" 2>/dev/null || true
    /usr/bin/systemctl mask "$unit"
done
# Restore the separately verified network/configuration backup through the console
# recovery procedure documented in DEPLOYMENT.md; do not attempt a live mode switch.
echo "C2B units masked. Continue with the approved console backup restore."
