#!/bin/sh
# Fixed post-reboot C2B verification template; read-only except journal access.
set -eu

for unit in garmin-node-boot-selector.service garmin-node-web.service garmin-node-notify.timer; do
    /usr/bin/systemctl is-enabled "$unit" >/dev/null
done
/usr/bin/systemctl --no-pager --full status garmin-node-boot-selector.service
/usr/bin/systemctl --no-pager --full status garmin-node-web.service
/usr/local/lib/garmin-node/garmin-node-gpio-detect.py
printf '%s\n' "Verify the selected mode, AP address, PIN, SSH policy, and rollback console path using DEPLOYMENT.md."
