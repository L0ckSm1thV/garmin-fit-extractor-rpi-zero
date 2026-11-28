#!/bin/sh
# C2B console-only activation template. This script is not run by C2A staging.
set -eu

[ "${GARMIN_NODE_C2B_APPROVED:-}" = "YES" ] || {
    echo "Set GARMIN_NODE_C2B_APPROVED=YES after console review." >&2
    exit 2
}

/usr/local/lib/garmin-node/garmin-node-preflight.py
for unit in \
    garmin-node-boot-selector.service \
    garmin-node-web.service \
    garmin-node-importer.service \
    garmin-node-notify.service \
    garmin-node-notify.timer \
    garmin-node-network.service
do
    /usr/bin/systemctl unmask "$unit"
done
# The selector conditionally starts web and notification work only after it has
# published the boot-latched state.  The importer is deliberately independent.
/usr/bin/systemctl enable garmin-node-boot-selector.service garmin-node-importer.service
# Deliberately no --now and no start: first execution is an approved reboot.
echo "C2B activation prepared. Reboot only through the approved console plan."
