# Garmin Node C2 recovery package

`recover-c2.sh` removes the C2 source-installed application (including its
production virtual environment), fixed-command helper files, unit files, and
fixed-command sudoers policy. Live recovery also disables and stops the C2
units, activates the reviewed `garmin-wifi-1` profile, and enables SSH.

## Safe inspection and offline rehearsal

```sh
./recover-c2.sh check --root /mnt/recovery-root
./recover-c2.sh dry-run --root /mnt/recovery-root
```

`--root` makes every managed pathname relative to an offline mounted root. The
script does not create, modify, or delete NetworkManager profiles and does not
touch `/home/garmin-node` FIT data or `/etc/garmin-node` credentials. Neither
`check` nor `dry-run` invokes systemd or NetworkManager.

## Console recovery

Use `recover` only from the separately approved console plan and only after
capturing the required backup evidence:

```sh
./recover-c2.sh recover
```

To enable either legacy next-boot workload as part of recovery, add its explicit
option:

```sh
./recover-c2.sh recover --enable-garmin-sync --enable-wireguard
```

For the live root the script disables and stops only the reviewed C2 units,
restores normal Wi-Fi and SSH, optionally enables the two legacy units, removes
the C2 source unit files, and runs a systemd daemon reload. It does not alter FIT
data and never reboots automatically.
