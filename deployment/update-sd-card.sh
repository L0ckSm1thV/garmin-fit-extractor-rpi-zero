#!/bin/sh
# Offline update of an already-installed Garmin Node SD card (mounted rootfs
# and boot partition).
#
# Replaces the garmin_node package, runtime helpers, unit files, udev/polkit
# rules and the recovery copy, and applies the v2.0 F2 network layout:
#   * network monitor and USB service-link units are enabled,
#   * the USB gadget (dwc2 OTG + g_ether) and its NetworkManager profile,
#   * SSH: password only for garmin-node, keys disabled,
#   * persistent journal capped at 20 MB,
#   * every NetworkManager profile that is not garmin-* is deleted,
#   * WireGuard configuration/keys and the v1 SSH key pair are deleted.
# It keeps the production venv, /etc/garmin-node/garmin-node.env, the
# garmin-* Wi-Fi/AP profiles and all FIT data. Everything replaced (except the
# deleted secrets) is backed up first under
# <root>/root/garmin-node-recovery/backup-<stamp>/.
#
# usage: update-sd-card.sh {check|dry-run|install} --root ROOTFS --boot BOOTFS
set -eu

SCRIPT_DIR=$(CDPATH= cd -P -- "$(dirname -- "$0")" && pwd)
SOURCE=$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)
# shellcheck source=deployment/c2-manifest.sh
. "$SCRIPT_DIR/c2-manifest.sh"

MODE=${1:-check}
ROOT=
BOOT=
[ "$#" -ge 1 ] && shift || true
while [ "$#" -gt 0 ]; do
    case "$1" in
        --root) ROOT=${2:?--root requires a directory}; shift 2 ;;
        --boot) BOOT=${2:?--boot requires a directory}; shift 2 ;;
        *) echo "usage: $0 {check|dry-run|install} --root ROOTFS --boot BOOTFS" >&2; exit 2 ;;
    esac
done
case "$MODE" in check|dry-run|install) ;; *) echo "unknown mode: $MODE" >&2; exit 2 ;; esac
case "$ROOT" in /?*) ;; *) echo "--root must be an absolute path to the mounted SD card rootfs (not /)" >&2; exit 2 ;; esac
[ "$ROOT" != / ] || { echo "this script is for an offline SD card only" >&2; exit 2; }
case "$BOOT" in /?*) ;; *) echo "--boot must be an absolute path to the mounted SD card boot partition" >&2; exit 2 ;; esac
[ "$BOOT" != / ] && [ "$BOOT" != /boot ] && [ "$BOOT" != /boot/firmware ] || { echo "--boot must be the offline card, not this computer" >&2; exit 2; }

NM_DIR="$ROOT/etc/NetworkManager/system-connections"
WANTS="$ROOT$C2_UNIT_DIR/multi-user.target.wants"
USER_SSH="$ROOT/home/garmin-node/.ssh"

fail() { echo "check failed: $*" >&2; exit 1; }
[ -d "$ROOT$C2_APP_DIR/garmin_node" ] || fail "no installed application at $ROOT$C2_APP_DIR"
[ -x "$ROOT$C2_APP_DIR/.venv/bin/python" ] || [ -L "$ROOT$C2_APP_DIR/.venv/bin/python" ] || fail "no production venv at $ROOT$C2_APP_DIR/.venv"
[ -f "$ROOT/etc/garmin-node/garmin-node.env" ] || fail "missing $ROOT/etc/garmin-node/garmin-node.env"
grep -q '^garmin-node:' "$ROOT/etc/passwd" || fail "user garmin-node does not exist on the card"
grep -q '^gpio:' "$ROOT/etc/group" || fail "group gpio does not exist on the card"
[ -f "$BOOT/config.txt" ] || fail "no config.txt in $BOOT (is it the boot partition?)"
for tool in usr/sbin/dnsmasq usr/sbin/sshd usr/bin/nmcli; do
    [ -e "$ROOT/$tool" ] || fail "the card has no /$tool"
done
for name in $C2_RUNTIME_EXECUTABLES; do [ -f "$SOURCE/scripts/$name" ] || fail "missing source scripts/$name"; done
for unit in $C2_UNIT_FILES; do [ -f "$SOURCE/systemd/$unit" ] || fail "missing source systemd/$unit"; done
for file in udev/$C2_UDEV_RULE polkit/$C2_POLKIT_RULE ssh/01-garmin-node.conf \
            journald/garmin-node.conf usb/garmin-node-usb-modules.conf usb/garmin-node-usb-modprobe.conf \
            networkmanager/$C2_USB_PROFILE.nmconnection; do
    [ -f "$SOURCE/deployment/$file" ] || fail "missing source deployment/$file"
done

# Profiles that are not Garmin Node's own (deleted by install): keyfiles and
# the netplan YAML that NetworkManager writes on Raspberry Pi OS.
foreign_profiles() {
    if [ -d "$NM_DIR" ]; then
        for profile in "$NM_DIR"/*.nmconnection; do
            [ -f "$profile" ] || continue
            case "$(basename "$profile")" in garmin-*) ;; *) echo "$profile" ;; esac
        done
    fi
    if [ -d "$ROOT/etc/netplan" ]; then
        for plan in "$ROOT"/etc/netplan/90-NM-*.yaml; do
            [ -f "$plan" ] || continue
            name=$(sed -n 's/^ *name: *"\{0,1\}\([^"]*\)"\{0,1\} *$/\1/p' "$plan" | head -n 1)
            case "$name" in garmin-*) ;; *) echo "$plan" ;; esac
        done
    fi
}
wireguard_files() {
    if [ -d "$ROOT/etc/wireguard" ]; then find "$ROOT/etc/wireguard" -mindepth 1 -maxdepth 1; fi
    for key in id_ed25519 id_ed25519.pub; do
        if [ -e "$USER_SSH/$key" ]; then echo "$USER_SSH/$key"; fi
    done
    if [ -d "$WANTS" ]; then find "$WANTS" -maxdepth 1 -name 'wg-quick@*'; fi
}

if [ "$MODE" = check ]; then
    echo "SD card update check passed for $ROOT (boot: $BOOT); nothing changed."
    exit 0
fi
if [ "$MODE" = dry-run ]; then
    echo "Would back up the current package, helpers, units, rules, config.txt and authorized_keys under $ROOT/root/garmin-node-recovery/backup-<stamp>/."
    echo "Would replace $ROOT$C2_APP_DIR/garmin_node and install helpers: $C2_RUNTIME_EXECUTABLES"
    echo "Would install and enable units: $C2_ENABLE_UNITS"
    echo "Would retire: $C2_RETIRED_UNITS"
    echo "Would install sshd, journald, USB gadget and $C2_USB_PROFILE profile; add '$C2_BOOT_OVERLAY' to config.txt."
    foreign_profiles | while IFS= read -r profile; do echo "Would DELETE Wi-Fi profile: $(basename "$profile")"; done
    wireguard_files | while IFS= read -r file; do echo "Would DELETE WireGuard/v1 key material: ${file#"$ROOT"}"; done
    echo "Would keep the venv, /etc/garmin-node/garmin-node.env, garmin-* profiles and FIT data."
    exit 0
fi

AS_ROOT=0
[ "$(id -u)" -eq 0 ] && AS_ROOT=1
own() { [ "$AS_ROOT" = 0 ] || chown -R 0:0 "$@"; }

STAMP=$(date +%Y%m%d-%H%M%S)
BACKUP="$ROOT/root/garmin-node-recovery/backup-$STAMP"
install -d -m 0700 "$ROOT/root/garmin-node-recovery" "$BACKUP" "$BACKUP/units" "$BACKUP/rules" "$BACKUP/boot"
cp -a "$ROOT$C2_APP_DIR/garmin_node" "$BACKUP/garmin_node"
if [ -d "$ROOT$C2_HELPER_DIR" ]; then cp -a "$ROOT$C2_HELPER_DIR" "$BACKUP/helpers"; fi
for unit in $C2_UNIT_FILES garmin-node-led@.service; do
    if [ -f "$ROOT$C2_UNIT_DIR/$unit" ]; then cp -a "$ROOT$C2_UNIT_DIR/$unit" "$BACKUP/units/"; fi
done
for rule in "$ROOT$C2_UDEV_RULE_DIR/$C2_UDEV_RULE" "$ROOT$C2_POLKIT_RULE_DIR/$C2_POLKIT_RULE"; do
    if [ -f "$rule" ]; then cp -a "$rule" "$BACKUP/rules/"; fi
done
cp "$BOOT/config.txt" "$BACKUP/boot/config.txt"
if [ -f "$USER_SSH/authorized_keys" ]; then
    mv "$USER_SSH/authorized_keys" "$BACKUP/authorized_keys"
    echo "moved authorized_keys to the backup (key login disabled)"
fi
echo "backup: $BACKUP"

# Package: stage beside the old one, normalise owner/modes, then swap.
STAGE="$ROOT$C2_APP_DIR/.garmin_node.new.$$"
rm -rf "$STAGE"
cp -R "$SOURCE/garmin_node" "$STAGE"
find "$STAGE" -name __pycache__ -prune -exec rm -rf {} +
find "$STAGE" -type d -exec chmod 0755 {} +
find "$STAGE" -type f -exec chmod 0644 {} +
own "$STAGE"
rm -rf "$ROOT$C2_APP_DIR/garmin_node"
mv "$STAGE" "$ROOT$C2_APP_DIR/garmin_node"
if [ -d "$ROOT$C2_APP_DIR/deployment" ]; then
    install -m 0644 "$SOURCE/deployment/c2-manifest.sh" "$ROOT$C2_APP_DIR/deployment/c2-manifest.sh"
fi

install -d -m 0755 "$ROOT$C2_HELPER_DIR" "$ROOT$C2_UNIT_DIR" "$ROOT$C2_UDEV_RULE_DIR" "$ROOT$C2_POLKIT_RULE_DIR" "$WANTS"
rm -f "$ROOT$C2_HELPER_DIR/garmin-node-network-led.py"
for name in $C2_RUNTIME_EXECUTABLES; do
    install -m 0755 "$SOURCE/scripts/$name" "$ROOT$C2_HELPER_DIR/$name"
done
for unit in $C2_UNIT_FILES; do
    install -m 0644 "$SOURCE/systemd/$unit" "$ROOT$C2_UNIT_DIR/$unit"
done
install -m 0644 "$SOURCE/deployment/udev/$C2_UDEV_RULE" "$ROOT$C2_UDEV_RULE_DIR/$C2_UDEV_RULE"
install -m 0644 "$SOURCE/deployment/polkit/$C2_POLKIT_RULE" "$ROOT$C2_POLKIT_RULE_DIR/$C2_POLKIT_RULE"
install -m 0700 "$SOURCE/recovery/recover-c2.sh" "$ROOT/root/garmin-node-recovery/recover-c2.sh"
install -m 0600 "$SOURCE/deployment/c2-manifest.sh" "$ROOT/root/garmin-node-recovery/c2-manifest.sh"

# --- F2 network layout ----------------------------------------------------
install -d -m 0755 "$ROOT/etc/garmin-node" "$ROOT/etc/ssh/sshd_config.d" "$ROOT/etc/systemd/journald.conf.d" \
    "$ROOT/etc/modules-load.d" "$ROOT/etc/modprobe.d"
install -m 0644 "$SOURCE/deployment/ssh/01-garmin-node.conf" "$ROOT$C2_SSHD_DROPIN"
install -m 0644 "$SOURCE/deployment/journald/garmin-node.conf" "$ROOT$C2_JOURNALD_DROPIN"
install -m 0644 "$SOURCE/deployment/usb/garmin-node-usb-modules.conf" "$ROOT$C2_USB_MODULES"
install -m 0644 "$SOURCE/deployment/usb/garmin-node-usb-modprobe.conf" "$ROOT$C2_USB_MODPROBE"
install -d -m 0755 "$NM_DIR"
install -m 0600 "$SOURCE/deployment/networkmanager/$C2_USB_PROFILE.nmconnection" "$NM_DIR/$C2_USB_PROFILE.nmconnection"
own "$ROOT$C2_SSHD_DROPIN" "$ROOT$C2_JOURNALD_DROPIN" \
    "$ROOT$C2_USB_MODULES" "$ROOT$C2_USB_MODPROBE" "$NM_DIR/$C2_USB_PROFILE.nmconnection"

# The AP must never come up on its own: only the jumper starts it.
AP="$NM_DIR/garmin-work-ap.nmconnection"
if [ -f "$AP" ] && grep -q '^autoconnect=true' "$AP"; then
    sed -i 's/^autoconnect=true$/autoconnect=false/' "$AP"
    echo "garmin-work-ap: autoconnect switched off"
fi

foreign_profiles | while IFS= read -r profile; do
    rm -f "$profile"
    echo "deleted Wi-Fi profile: $(basename "$profile")"
done
wireguard_files | while IFS= read -r file; do
    rm -rf "$file"
    echo "deleted: ${file#"$ROOT"}"
done

# Enablement (systemd reads these symlinks on the next boot).
for unit in $C2_RETIRED_UNITS; do rm -f "$WANTS/$unit"; done
rm -f "$ROOT$C2_UNIT_DIR/garmin-node-led@.service"
for unit in $C2_ENABLE_UNITS; do
    ln -sfn "$C2_UNIT_DIR/$unit" "$WANTS/$unit"
done

# USB service link: let the data port switch between host (watch via OTG
# adapter) and gadget (plain cable to a notebook).
if ! grep -qx "$C2_BOOT_OVERLAY" "$BOOT/config.txt"; then
    printf '\n[all]\n# Garmin Node USB service link (OTG: watch = host, notebook = gadget)\n%s\n' "$C2_BOOT_OVERLAY" >> "$BOOT/config.txt"
    echo "config.txt: added $C2_BOOT_OVERLAY"
fi

own "$ROOT$C2_HELPER_DIR"
for unit in $C2_UNIT_FILES; do own "$ROOT$C2_UNIT_DIR/$unit"; done
own "$ROOT$C2_UDEV_RULE_DIR/$C2_UDEV_RULE" "$ROOT$C2_POLKIT_RULE_DIR/$C2_POLKIT_RULE" "$ROOT/root/garmin-node-recovery"

sync
echo "SD card updated. The new network layout takes effect on the next boot."
