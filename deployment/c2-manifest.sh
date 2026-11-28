#!/bin/sh
# Single reviewed C2 artifact manifest.  Consumers source this file; do not
# duplicate these lists in install, activation, or recovery scripts.
C2_APP_DIR=/opt/garmin-node
C2_HELPER_DIR=/usr/local/lib/garmin-node
C2_SUDOERS_FILE=/etc/sudoers.d/garmin-node-wifi
C2_UNIT_DIR=/etc/systemd/system
C2_UNIT_FILES='garmin-node-boot-selector.service garmin-node-web.service garmin-node-importer.service garmin-node-notify.service garmin-node-notify.timer garmin-node-network.service garmin-node-usb-dhcp.service'
C2_ENABLE_UNITS='garmin-node-boot-selector.service garmin-node-importer.service garmin-node-web.service garmin-node-notify.timer garmin-node-network.service garmin-node-usb-dhcp.service'
C2_DISABLE_UNITS='garmin-sync.service wg-quick@wg0.service'
C2_STOP_UNITS="$C2_ENABLE_UNITS garmin-node-notify.service"
C2_RECOVERY_WIFI_PROFILE=garmin-wifi-1
C2_FIXED_ENTRYPOINTS='wifi-profile-list wifi-profile-create wifi-profile-update wifi-profile-delete wifi-profile-reveal ap-password-set ap-password-reveal'
C2_RUNTIME_EXECUTABLES='garmin-node-boot-selector.py garmin-node-importer.py garmin-node-network-monitor.py garmin-node-watch-mount garmin-node-tailscale-setup'
# v2.0 watch import: udev hands the watch to systemd-mount; polkit lets the
# importer stop only that mount unit.
C2_UDEV_RULE='70-garmin-node-watch.rules'
C2_UDEV_RULE_DIR=/etc/udev/rules.d
C2_POLKIT_RULE='50-garmin-node-watch.rules'
C2_POLKIT_RULE_DIR=/etc/polkit-1/rules.d
# v2.0 F2 network: USB service link, SSH, journald, Tailscale.
C2_SSHD_DROPIN='/etc/ssh/sshd_config.d/01-garmin-node.conf'
C2_JOURNALD_DROPIN='/etc/systemd/journald.conf.d/garmin-node.conf'
C2_USB_MODULES='/etc/modules-load.d/garmin-node-usb.conf'
C2_USB_MODPROBE='/etc/modprobe.d/garmin-node-usb.conf'
C2_USB_PROFILE='garmin-usb'
C2_BOOT_OVERLAY='dtoverlay=dwc2,dr_mode=otg'
C2_RETIRED_UNITS='garmin-node-led@network.service'
