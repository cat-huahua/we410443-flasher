# WE410443 OpenWrt Flasher

A cross-platform (Windows / Linux / macOS) tool to **flash a factory Singtel /
Arcadyan WE410443-ST mesh extender to OpenWrt**, plus a one-command CLI
"flashing pack" that also joins the device to the home network as a
same-subnet relayd mesh node.

**Use only on your own devices.** The tool emulates a local DHCP / DNS / NTP /
TR-069 ACS / HTTP environment, uses the vendor firmware's unauthenticated
configuration CGI to enable SSH, and then writes OpenWrt. Do not use it on
devices you do not own.

> 中文说明见 [README.md](README.md)。  
> 详细模块/Python 包说明（附录）见 [docs/PY-PACK-ANNEX.md](docs/PY-PACK-ANNEX.md)
> ([English](docs/PY-PACK-ANNEX.en.md))。

## What it does (one-click flow)

Open the app → connect the PC Ethernet port to the device LAN port → boot the
device with **vendor firmware** → click **"Write OpenWrt"**. The tool will:

1. Add `192.168.77.1/24`, `8.8.8.8/32`, `1.1.1.1/32`, `192.168.1.100/24`
   temporarily to the selected interface;
2. Start local fake DHCP / DNS / NTP / TR-069 ACS / HTTP file servers;
3. Wait for the device's DHCP request (vendor class `Whole Home` / `KPN`) and
   assign `192.168.77.200`;
4. POST to the device's `set_tr69.cgi` pointing it at the local ACS;
5. Use the fake ACS to set `X_SINGTEL_COM_SSH` (`Enable=1`, `Port=22`,
   `Interface=WAN`, random password) and open SSH;
6. Log in as `admin` (root shell on vendor Linux), verify model, partitions,
   vendor firmware and required tools (`flashcp`, `wget`, `uboot_env`, `dd`,
   `md5sum`);
7. If running from bank A (`bootpartition=0`), safely switch to bank B first;
8. Back up the whole 32 MiB flash over SSH in 1 MiB chunks to
   `~/we410443-backups/we410443_backup_YYYYmmdd-HHMMSS.bin`;
9. Check `downloads.openwrt.org` for the newest stable release (also checked
   when the app starts; falls back to built-in 25.12.6 when offline). Download
   the official sysupgrade image and verify SHA-256, size, TRX / uImage CRC and
   squashfs magic (or use a local `images/` copy / `WE410443_IMAGE`);
10. Write `/dev/mtd4` (bank A) with `flashcp` and verify by reading back the
    md5;
11. Generate and write the `bootpartition=0`, `BootType=3` U-Boot environment
    (recomputing the CRC), verify by reading back;
12. `sync` + `reboot`, wait for OpenWrt at `http://192.168.1.1/`;
13. Optional: SSH into OpenWrt (initial empty root password), enable 2.4G + 5G
    Wi-Fi APs with the SSID/password from the UI (defaults loaded from
    `~/.config/we410443-flasher/wifi.json` or `local_wifi.json`), save
    `/etc/wireless.factory`, and override `/etc/rc.button/reset`: **long-press
    reset ≥5 s** restores this saved Wi-Fi setting (like the vendor's factory
    Wi-Fi reset), short press still reboots. Use `firstboot` in LuCI/SSH to
    fully wipe the overlay.

After success the app keeps `192.168.1.100/24` so you can open
**http://192.168.1.1/** in a browser (root initially has an empty password —
set one under System → Administration → Router Password or SSH `passwd`).

## Usage tips

- **Device must be running vendor firmware and boot normally** (red / yellow /
  purple LED are all fine). If nothing happens for 30 s: **replug the cable /
  press WPS / reboot the device** (the vendor sends the KPN probe only on
  Ethernet link-up).
- **Windows**: run the exe; UAC will prompt for administrator rights.
- **Linux**: needs root (bind ports 67/53/123 and change IPs). Run
  `sudo ./WE410443-Flasher` or `sudo python3 app.py`. On NetworkManager
  desktops the app temporarily unmanages the flashing NIC to avoid NM flushing
  the static IPs when its DHCP lease disappears.
- **macOS**: run from Terminal:
  `sudo /Applications/WE410443-Flasher.app/Contents/MacOS/WE410443-Flasher`
  (or `sudo python3 app.py`).
- On exit/cancel the app removes `192.168.77.1`, `8.8.8.8`, `1.1.1.1`; after
  success it keeps `192.168.1.100` for LuCI ("Clean temporary IPs" button can
  remove it).
- Backups are saved to `~/we410443-backups/`.

## ⚠️ About the vendor fallback

The official OpenWrt image's `rootfs` (`0x490000..0x1fb0000`) overlaps the
vendor bank B (`0x1000000..0x1fa0000`). **On first boot OpenWrt formats the
overlay and erases vendor bank B**, so after flashing there is no vendor
dual-boot fallback in flash; recovery relies on the full 32 MiB backup saved
before flashing (or SPI/UART reflashing). The tool always backs up first.

## ✅ Status: all done and frozen (2026-12-21)

The 802.11s mesh plan has been deployed, tested and frozen on **R7800 +
3× WE410443**:

- **Every radio is active**: 5G radio = `5G AP + 802.11s SAE mesh`, 2.4G
  radio = `2.4G AP`; all interfaces bridged in `br-lan` (no relayd, no STA
  uplink)
- **Mesh verified**: all 4 devices have `mesh plink: ESTAB` peers; 5G links
  run at 585–1560 Mbps
- **All 8 APs verified** (4 devices × 5G/2.4G): per-AP L2 client tests passed
  for DHCP, DNS, HTTP and LAN access
- **ESP32 / 2.4G-only compatible**: every 2.4G AP is `802.11b/g/n HT20`,
  WPA2-PSK/CCMP, PMF disabled, SSID broadcast, channels 1/6; 2.4G clients are
  already connected
- **Frozen**: canonical config is `scripts/provision_mesh_80211s.py` and
  `docs/MESH-80211S.en.md` / `MESH-80211S.md`; real SSID/PSK/mesh key stay
  in the local config file and never enter git
- Caveat: AP and mesh share the same 5G radio; after config changes do a full
  reboot (or bounce radio0 on R7800) instead of only `wifi reload`

## Recommended: 802.11s wireless mesh (all radios AP + mesh)

A cleaner Layer-2 mesh: on each R7800 (OpenWrt root) and WE410443 node the 5G
radio runs `5G AP + 802.11s mesh` simultaneously and the 2.4G radio runs
`2.4G AP`; all interfaces are bridged into `br-lan` (no relayd / STA uplink).
Every node broadcasts both SSIDs and clients get DHCP/DNS/NAT from the main
router through the mesh.

See [docs/MESH-80211S.en.md](docs/MESH-80211S.en.md) (中文:
[docs/MESH-80211S.md](docs/MESH-80211S.md)) for topology and commands.

```sh
# WE410443 node (use --role root for the R7800; see docs)
python3 scripts/provision_mesh_80211s.py --role node \
  --host 192.168.1.1 --lan-ip 192.168.1.25/24 --gateway 192.168.1.1 \
  --ssid MyHome --ssid5g MyHome_5G --key 'wifi-password' \
  --mesh-id mesh-backhaul --mesh-key '<same-mesh-key>'
```

## Alternative: one-shot flashing pack (flash + relayd mesh provisioning)

With a factory-firmware device cabled to the PC, a single command flashes
OpenWrt and configures it as a same-subnet relayd mesh node:

```sh
sudo python3 scripts/flash_and_provision.py --ip 192.168.1.20
# optional: --iface enx... --ssid ... --ssid5g ... --key ... --hostname ...
#           --brlan-ip ... --uplink-bssid ... --image ...
```

The script runs the full flash workflow, then calls
`scripts/provision_mesh_node.py` to configure:
- 2.4G AP (ch1, same SSID/password) + 2.4G STA uplink pinned to the home
  router's 2.4G BSSID (optional `--uplink-bssid aa:bb:cc:dd:ee:ff`; not
  pinned if omitted; better wall penetration);
- 5G AP (ch36, SSID `<ssid>_5G` by default), 5G STA disabled;
- `wwan` DHCP, `lan`/`br-lan` static at `--brlan-ip` (derived: `.20` →
  `192.168.1.201`, `.21` → `192.168.1.211`), DHCP server off;
- `relayd` bridge (`lan` + `wwan`, `forward_dhcp=1`, `forward_bcast=1`),
  `ip-full`, per-interface `arp_ignore=0`, and `ip rule ... lookup 16800
  pref 3` return rules so clients behind this node can reach the management
  IP / local DNS;
- root password = Wi-Fi password, `/etc/wireless.factory` + reset-button
  restore script;
- reboots into the mesh node and prints the derived STA MAC; bind `--ip` to
  that STA MAC on the main router (e.g. `192.168.1.20` → STA MAC).

SSID/password default to `~/.config/we410443-flasher/wifi.json`
(`{"ssid": "...", "key": "..."}`; never committed).

## Provision an already-flashed OpenWrt node

Connect the flashed WE410443 to the PC (default OpenWrt LAN `192.168.1.1`)
and run:

```sh
python3 scripts/provision_mesh_node.py --ip 192.168.1.20
```

## Run from source / build

Requires Python 3.10+ with Tk.

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
python3 app.py                     # GUI (use sudo on Linux/macOS)
python3 -m unittest discover -s tests -v
pyinstaller --noconfirm --clean --onefile --windowed --name WE410443-Flasher app.py
```

GitHub Actions (`.github/workflows/build.yml`) builds Windows x64, Linux
x86_64 and macOS artifacts on push/manual dispatch.

## Repository layout

- `app.py` — Tkinter GUI entry point
- `flasher/` — core Python package (`dhcp.py`, `dns.py`, `ntp.py`, `acs.py`,
  `httpfiles.py`, `platform_net.py`, `sshdev.py`, `image.py`, `workflow.py`)
- `scripts/flash_and_provision.py` — one-shot flashing pack CLI
- `scripts/provision_mesh_node.py` — mesh relayd provisioning (alternative)
- `scripts/provision_mesh_80211s.py` — 802.11s mesh provisioning (5G AP+mesh, 2.4G AP)
- `examples/mesh-80211s/` — sanitized final config examples (R7800 + node)
- `tests/` — unit tests (DHCP / DNS / NTP / ACS / env / image validation)
- `docs/` — appendices and detailed documentation

## Documentation

- [802.11s Mesh plan (English)](docs/MESH-80211S.en.md)
- [802.11s Mesh 方案（中文）](docs/MESH-80211S.md)
- [Python pack appendix (English)](docs/PY-PACK-ANNEX.en.md)
- [Python 刷机包附录（中文）](docs/PY-PACK-ANNEX.md)
- [scripts README (English/中文)](scripts/README.md)

## License

MIT (see `LICENSE`). Dependencies: Paramiko (LGPL), psutil (BSD), Tk.
