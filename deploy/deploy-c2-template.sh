#!/bin/sh
# Console-reviewed C2A staging template. It never enables or starts Garmin Node units.
set -eu
SRC=${1:?usage: deploy-c2-template.sh /path/to/reviewed/garmin-node-source}
DEST=/opt/garmin-node
RUNTIME=/home/garmin-node/data/runtime
LIB=/usr/local/lib/garmin-node
UNITS='garmin-node-boot-selector.service garmin-node-web.service garmin-node-importer.service garmin-node-notify.service garmin-node-notify.timer garmin-node-network.service'

install -d -o root -g root -m 0755 "$DEST" /etc/garmin-node "$LIB"
# Secret references are opaque filenames; the directory is root-only and is never copied from source.
install -d -o root -g root -m 0700 /etc/garmin-node/secrets
install -d -o garmin-node -g garmin-node -m 0700 /home/garmin-node/data "$RUNTIME"
# Review the input tree; this does not copy credentials or untracked runtime data.
rsync -a --delete --exclude .git --exclude .venv --exclude .test-venv --exclude test-data --exclude '*.db' "$SRC/" "$DEST/"
python3 -m venv "$DEST/.venv"
"$DEST/.venv/bin/pip" install --require-hashes -r "$DEST/requirements.lock"
install -o root -g garmin-node -m 0640 "$DEST/config/garmin-node.env.example" /etc/garmin-node/garmin-node.env
install -o root -g root -m 0750 "$DEST/scripts/garmin-node-boot-selector.py" "$LIB/garmin-node-boot-selector.py"
install -o root -g root -m 0750 "$DEST/scripts/garmin-node-gpio-detect.py" "$LIB/garmin-node-gpio-detect.py"
install -o root -g root -m 0750 "$DEST/scripts/garmin-node-wifi-helper.py" "$LIB/garmin-node-wifi-helper.py"
install -o root -g root -m 0750 "$DEST/scripts/garmin-node-ap-secret-helper.py" "$LIB/garmin-node-ap-secret-helper.py"
install -o root -g root -m 0750 "$DEST/scripts/garmin-node-preflight.py" "$LIB/garmin-node-preflight.py"
install -o root -g root -m 0750 "$DEST/scripts/garmin-node-importer.py" "$LIB/garmin-node-importer.py"
install -o root -g root -m 0750 "$DEST/scripts/garmin-node-activate-c2b.sh" "$LIB/garmin-node-activate-c2b.sh"
install -o root -g root -m 0750 "$DEST/scripts/garmin-node-rollback-c2b.sh" "$LIB/garmin-node-rollback-c2b.sh"
install -o root -g root -m 0750 "$DEST/scripts/garmin-node-verify-c2b.sh" "$LIB/garmin-node-verify-c2b.sh"
install -o root -g root -m 0440 "$DEST/sudoers/garmin-node" /etc/sudoers.d/garmin-node
visudo -cf /etc/sudoers.d/garmin-node
install -o root -g root -m 0644 "$DEST/systemd/"*.service "$DEST/systemd/"*.timer /etc/systemd/system/
systemctl daemon-reload
# C2A staging safety: installed units remain masked and no connection profile is copied.
for unit in $UNITS; do systemctl mask "$unit"; done
printf '%s\n' 'C2A staged only: units masked; no service or network action was requested.'
