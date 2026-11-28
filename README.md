# Garmin Node – offline FIT extractor for Raspberry Pi Zero 2 W

Garmin Node copies every `.fit` file from a Garmin watch onto a Raspberry Pi
SD card, without Garmin Connect, a vendor cloud or a phone app. You plug the
watch into the Pi, the yellow LED shows the copy, and later you download the
files to any phone or computer from a small web app.

- **Autonomous import:** plug the watch in and the Pi copies everything, with no
  phone or PC needed.
- **No cloud:** the data stays on the SD card until your own devices download it.
- **Web app (PWA):** status, sessions, downloads and settings. It runs in any
  browser and installs as an app. The UI is in Czech.
- **Per-device downloads:** each phone or notebook gets every file exactly once,
  as a ZIP or synced straight into a folder.
- **Optional clean-up of the watch:** after a verified copy, the Activity and
  Location folders can be emptied automatically.

```text
Garmin watch ──USB OTG──▶ Raspberry Pi Zero 2 W ──▶ SD card (verified copies)
                                  │
                                  ├── phone hotspot ──▶ Tailscale (HTTPS)
                                  ├── USB service cable ──▶ notebook
                                  └── jumper AP (fallback)
                                              ▼
                                web app: status · download · settings
```

---

## Hardware

| Part | Purpose |
|---|---|
| Raspberry Pi Zero 2 W (Debian/Raspberry Pi OS, arm64) | the node |
| micro-USB OTG adapter | watch on the **data** port; the Pi becomes the USB host |
| power from the **PWR** port | phone, notebook or power bank |
| yellow LED on BCM GPIO17 | import status |
| red LED on BCM GPIO27 | network status |
| jumper GPIO5 (pin 29) → GND (pin 30) | forces the fallback access point at boot |

Any Garmin watch that shows up as USB mass storage (vendor ID `091e`) works.

## LEDs

**Yellow (import):**

| State | Meaning |
|---|---|
| slow blink | waiting for the watch |
| steady | watch recognised |
| fast blink | copying |
| steady for 1 s | done, safe to disconnect |

![Yellow LED while the watch is copied](download.gif)

**Red (network):**

| State | Meaning |
|---|---|
| steady | not connected to the phone hotspot |
| slow blink (1 s / 1 s) | on the hotspot, but no internet |
| short pulse every 5 s | online |
| double pulse every 5 s | fallback AP (jumper) |

![Node booting with the red network LED](connect.gif)

*Recorded with v1, where a steady red LED meant "online". In v2 the red LED
follows the table above: steady means "not on the hotspot".*

---

## How it works

### Watch import

1. A udev rule (`deployment/udev/70-garmin-node-watch.rules`) recognises the
   watch and asks systemd for a mount at `/media/garmin`. The mount is
   **read-only** unless watch clean-up is switched on.
2. The importer (`garmin_node/importer.py`) copies every FIT file below
   `GARMIN/`: Activity, Monitor (health), Sleep, HRVStatus, Metrics, Settings,
   Sports, Records, Location and so on. System folders (REMOTESW, Apps, TEXT,
   EXTDATA, NewFiles, TempFIT, Debug) are skipped.
3. Each file is streamed to a `.part` file, SHA-256 hashed, fsynced,
   FIT-validated and atomically renamed. Identical content is stored only once,
   and files already seen are not read again.
4. The Pi has no RTC. When its clock is behind the newest FIT file, the session
   is dated from the FIT `time_created` field.
5. When it finishes, the watch is unmounted and the yellow LED confirms.

### Network

The node **never radiates its own Wi-Fi by default**.

- **Without the jumper:** NetworkManager keeps retrying the designated phone
  hotspot (`garmin-wifi-1`, 2.4 GHz, WPA2) for as long as the Pi runs.
- **With the jumper at boot:** hotspot auto-connect is paused and the access
  point `GARMIN-NODE` comes up on `192.168.50.1`.
- A network monitor (`garmin_node/netmon.py`, unprivileged) drives the red LED
  and publishes the state (mode, SSID, signal, address) for the web app. It only
  observes and never changes the network.

### Ways to reach the node

| Path | Address | Use |
|---|---|---|
| Tailscale | `https://<node-name>.<tailnet>.ts.net` | everyday access from the phone and notebooks (HTTPS) |
| USB service cable | `http://10.55.0.1:<WEB_PORT>`, `ssh garmin-node@10.55.0.1` | first setup and maintenance from a notebook |
| fallback AP | `http://192.168.50.1:<WEB_PORT>` | when no hotspot is available (jumper) |

The web app answers only on these local addresses and never on the hotspot
network itself (Android does not show client IPs, and they change).

**USB service link:** the data port runs in OTG mode. With the watch on an OTG
adapter the Pi is the USB host. With a plain cable to a notebook it becomes a
USB Ethernet gadget (`usb0`, `10.55.0.1`), and the notebook gets `10.55.0.2`
without a route or DNS.

---

## Web app

Log in with a PIN (stored as an scrypt hash). The overview refreshes every
30 seconds.

- **Status and warnings:** network (mode, SSID, signal, how you reached the
  page), watch (last import, last clean-up), SD card (free space, FIT totals) and
  system (time sync, uptime). It warns when the Pi is not on the hotspot, the
  hotspot has no internet, the AP is active, the network state is unknown, SD
  space is low, the clock is not synced, or watch clean-up is on. The web app
  never switches the network; it only reports.
- **Sessions:** every import with its file count, folders and FIT files.
- **Downloads to this device:** each browser registers once under a name, for
  example "Telefon" or "Notebook". The node remembers which files each device
  has confirmed.
  - **Download new (ZIP):** every file exactly once, in batches of up to 32 MB.
  - **Sync to folder** (desktop Chrome/Edge): pick a folder once and later
    visits write only new files there, each checked against its SHA-256.
  - Files are laid out by watch folder with dated names, for example
    `Activity/2026-11-01-07-22-43.fit` or
    `Monitor/2026-11-28_113112_MBSB3900.FIT`.
- **Watch clean-up** (persistent switch, see below).
- **Audit log:** imports, downloads, deletions and setting changes, with times.
- **Installable app (PWA):** installed over HTTPS, it opens even when the node is
  unreachable and shows a short checklist instead of an error.

### Watch clean-up (Activity and Location)

One persistent switch, **Mazání z hodinek**, stored as
`data/runtime/watch-delete.enabled`. While it is on:

- the watch is mounted read-write;
- each connection first imports every FIT file as usual, and then **empties the
  Activity and Location folders**. Nothing else is touched;
- a file is deleted only if it is re-hashed on the watch now and matches a
  verified copy on the SD card. Files that were not copied (invalid FIT, read
  error, low disk) stay on the watch;
- every deletion is recorded in the audit log.

---

## Installation

The node is installed onto an existing Raspberry Pi OS card, which is updated
offline from a Linux PC with the card's partitions mounted.

```sh
sudo deployment/update-sd-card.sh dry-run --root <ROOTFS_MOUNT> --boot <BOOTFS_MOUNT>
sudo deployment/update-sd-card.sh install --root <ROOTFS_MOUNT> --boot <BOOTFS_MOUNT>
```

The install:

- replaces the application, helpers, systemd units and rules, keeping the venv,
  configuration and data, and backs up everything it replaces;
- sets up the USB gadget, persistent logs (capped at 20 MB) and SSH with password
  login for `garmin-node` only (no keys, no root);
- removes every NetworkManager profile that is not `garmin-*`, plus old VPN
  configuration and keys.

Then set the secrets. The script asks with hidden prompts and writes them only to
the card:

```sh
sudo python3 deployment/set-card-secrets.py --root <ROOTFS_MOUNT> --ssid <HOTSPOT_SSID>
```

After the first boot, connect a notebook to the data port with a USB cable and
do the rest over the service link:

```sh
ssh garmin-node@10.55.0.1
sudo /usr/local/lib/garmin-node/garmin-node-tailscale-setup
PYTHONPATH=/opt/garmin-node /opt/garmin-node/.venv/bin/python -m garmin_node.admin_cli set-pin
```

`garmin-node-tailscale-setup` needs internet through the hotspot. It installs
Tailscale from `pkgs.tailscale.com`, joins your tailnet (open the printed login
URL), publishes the web app over HTTPS with `tailscale serve` and registers that
origin with the web app. Your tailnet policy must allow your devices to reach
the node.

### Upgrading from v1

The `garmin_*` folders of the old `send_fit.py` are registered once, in place
and de-duplicated, so the old files appear in the web app.

---

## Data layout

```text
/home/garmin-node/data/
├── sessions/<session-id>/<watch folder>/*.fit   verified FIT copies
└── runtime/
    ├── garmin-node.db                           SQLite (sessions, files, downloads, audit)
    └── watch-delete.enabled                     present = watch clean-up on
```

## Security notes

- No credentials are stored in this repository. The Wi-Fi password, SSH password
  and web PIN are entered by the owner in hidden prompts on the device or card.
- The web PIN is hashed with scrypt, session and CSRF tokens are stored only as
  hashes, and changes require a session, a CSRF token and an allowed origin.
  Cookies are `Secure` over HTTPS.
- The web app, importer and network monitor run as the unprivileged
  `garmin-node` user under systemd sandboxing. Only the boot-time network
  selector runs as root, and root-only actions go through a few fixed-purpose
  helpers.
- The physical jumper only selects the fallback AP. It never grants web or SSH
  access.

## Development

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt pytest httpx
GARMIN_NODE_DATA_ROOT=/tmp/gn-test/data \
GARMIN_NODE_DATABASE=/tmp/gn-test/runtime/garmin-node.db .venv/bin/python -m pytest -q
```

`scripts/run-localhost.sh` starts the web app locally on `127.0.0.1`.

## License

MIT, see [LICENSE](LICENSE).
