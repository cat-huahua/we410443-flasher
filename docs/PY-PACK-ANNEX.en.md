# Appendix: The Python Flashing Pack

This appendix describes the Python implementation in this repository: how the
GUI flasher, the fake network services, the image verifier and the mesh
provisioning scripts work together, and which device/OS quirks they handle.

## 1. Overview

The pack has two entry points:

| Entry point | Purpose |
| --- | --- |
| `app.py` | Tkinter GUI: pick a wired NIC, press “Write OpenWrt”, follow logs/progress |
| `scripts/flash_and_provision.py` | Headless one-shot pack: flash OpenWrt **and** join the home network as a relayd mesh node |
| `scripts/provision_mesh_node.py` | Stand-alone provisioning for a device already running OpenWrt at `192.168.1.1` |

All core logic lives in the `flasher/` package so GUI and CLI share the same
verified workflow.

## 2. Module map

| File | Role |
| --- | --- |
| `flasher/constants.py` | Fake-network addresses (`192.168.77.0/24`, device `192.168.77.200`), ports (DHCP 67, DNS 53, NTP 123, ACS 18080, HTTP 18081), OpenWrt release URL/version/sha256, flash layout, default Wi-Fi values |
| `flasher/platform_net.py` | Cross-platform interface listing, IP alias add/remove, `AddedIPs` tracking/cleanup, privilege checks, NetworkManager unmanage/restore on Linux |
| `flasher/dhcp.py` | Minimal DHCP server bound to the flashing NIC. Answers the vendor's synthetic KPN probe (`chaddr d0:05:2a:22:22:22`, vendor class `KPN Mesh DHCP Detect`) with `192.168.77.3`, and real vendor DHCP requests (`vendor` contains `Whole Home` or `KPN`) with `192.168.77.200` plus gateway/DNS/NTP `192.168.77.1` |
| `flasher/dns.py` | Fake DNS at `192.168.77.1:53`; answers A queries with `192.168.77.1` |
| `flasher/ntp.py` | Fake NTP server at `192.168.77.1:123` so the vendor clock checks pass |
| `flasher/acs.py` | Fake TR-069 ACS (`/acs`): on `Inform` sends `GetParameterValues` for `Device.X_SINGTEL_COM_SSH.*`, then `SetParameterValues` setting `Enable=1`, `Port=22`, `Interface=WAN`, random 16-char password; waits for `SetParameterValuesResponse Status=0` |
| `flasher/httpfiles.py` | Tiny HTTP file server at `192.168.77.1:18081` used by the device's `wget` to fetch env/image |
| `flasher/image.py` | OpenWrt release check (`downloads.openwrt.org/.versions.json` + `sha256sums`), download/cache/local-image lookup, SHA-256 and size check, Arcadyan `]Cot` TRX + uImage CRC check, squashfs magic, U-Boot env CRC parse/patch for `BootType`/`bootpartition`, full-backup validation |
| `flasher/sshdev.py` | Paramiko SSH wrapper with legacy KEX/cipher compatibility for vendor dropbear, command exec/timeout/retry, port-open probe |
| `flasher/workflow.py` | `FlasherWorkflow`: IP setup, services, wait for device, `set_tr69.cgi` POST loop, SSH login, device checks, bank-B switch, 32 MiB flash backup, `flashcp` write + readback md5, U-Boot env patch/write/readback, reboot, wait OpenWrt, optional Wi-Fi provisioning + `/etc/wireless.factory` + reset-button script, cleanup |
| `scripts/provision_mesh_node.py` | Relayd mesh provisioning over SSH (2.4G STA uplink + 2.4G/5G AP, relayd, br-lan IP scheme, `arp_ignore`, return `ip rule`, root password, wireless factory/reset script) |
| `scripts/flash_and_provision.py` | Runs `FlasherWorkflow` (`provision_wifi=False`, `restore_interface=False`) then `provision_mesh_node.main()`; restores NetworkManager in `finally` |
| `tests/test_core.py` | Unit tests for DHCP packet parsing/building, DNS/NTP, ACS XML, TRX/uImage/env validation, version comparison/release check |

## 3. Flashing sequence (wire protocol)

1. PC adds `192.168.77.1/24`, `8.8.8.8/32`, `1.1.1.1/32`, `192.168.1.100/24`
   to the flashing NIC (on Linux, NetworkManager is first told to stop
   managing that NIC).
2. The vendor device, on Ethernet link-up, sends:
   - a synthetic KPN probe (`KPN Mesh DHCP Detect`, fixed probe MAC) — answered
     with `192.168.77.3` so the vendor upstream-detection logic is satisfied;
   - normal DHCP `DISCOVER` with vendor class `Whole Home ...` or `KPN ...` —
     answered `192.168.77.200`, gateway/DNS/NTP `192.168.77.1`, 120 s lease.
3. The flasher POSTs to `https://192.168.77.200/cgi-bin/set_tr69.cgi` with
   `url_value=http://192.168.77.1:18080/acs` (unauthenticated vendor CGI).
4. The vendor TR-069 client contacts the fake ACS. The ACS reads
   `Device.X_SINGTEL_COM_SSH.Enable/Port/Interface/Password` and sets them to
   `1 / 22 / WAN / <random>`; status 0 completes the session.
5. SSH opens on `192.168.77.200:22`; the flasher logs in as `admin` (vendor
   root shell) and verifies `/proc/mtd` partition names/sizes, vendor firmware
   marker (no `/etc/openwrt_release`, has `/usr/sbin/flashcp`), and tools
   (`flashcp wget uboot_env dd md5sum` checked one by one because BusyBox
   `command -v` only handles its first argument).
6. If `bootpartition != 1`, the flasher reads `/dev/mtd2`, patches
   `BootType=3`, `bootpartition=1`, writes it and reboots to bank B, then
   reconnects.
7. Full flash backup: 32 × 1 MiB reads of `/dev/mtd0` over SSH, saved to
   `~/we410443-backups/we410443_backup_YYYYmmdd-HHMMSS.bin` with structural
   validation (env CRC, bank A/B TRX).
8. Image check: `.versions.json` → stable version → `sha256sums` → HEAD size;
   local `WE410443_IMAGE` / `images/` / cache accepted only if SHA-256 matches;
   TRX/uImage CRC and `hsqs` at `0x440000` must be valid.
9. `wget` image to `/tmp/ow.bin` via the fake HTTP server with md5 + size
   check; `flashcp /tmp/ow.bin /dev/mtd4`; read back md5.
10. Patch U-Boot env to `bootpartition=0`, `BootType=3`; write `/dev/mtd2`
    with `flashcp`; verify readbacks (`uboot_env --get`) and md5.
11. `sync; reboot`; poll `http://192.168.1.1/` until OpenWrt answers.
12. Optional Wi-Fi provisioning (GUI / default): SSH `root@192.168.1.1` (empty
    password), set both radios to the configured SSID/PSK, save
    `/etc/wireless.factory` (0600), and write `/etc/rc.button/reset` via
    heredoc (OpenWrt BusyBox has no `base64`).

### Reset button semantics

- Short press: reboot.
- Long press (≥ 5 s, while `/overlay` mounted and `/etc/wireless.factory`
  exists): copy `/etc/wireless.factory` back to `/etc/config/wireless`,
  `wifi reload`, reboot.
- This restores the Wi-Fi configured at flash time (like the vendor factory
  Wi-Fi reset); it does **not** wipe the OpenWrt overlay. Use `firstboot` for a
  full reset.

## 4. Mesh provisioning (`provision_mesh_node.py`)

Phase 1 (still on `192.168.1.1`):
- `radio0` ch1 HT20 country SG: 2.4G AP (same SSID/PSK) + 2.4G STA
  (`sta_radio0`, `wwan`) optionally pinned to an upstream 2.4G BSSID (`--uplink-bssid`; not pinned
  if omitted), with a deterministic local-admin STA MAC derived from
  the LAN MAC (local bit set, last octet +2) so the main router binding can be
  created;
- `radio1` ch36 VHT80: 5G AP `<ssid>_5G`; 5G STA
  disabled;
- `wwan` DHCP with public DNS `1.1.1.1`/`8.8.8.8`; LAN DHCP server disabled
  (`ignore=1`, dhcpv4/dhcpv6/ra/ndp disabled); `wwan` moved into the LAN
  firewall zone (no NAT); timezone `SGT-8`, NTP via `wwan`;
- waits until the device can ping `8.8.8.8` through the 2.4G uplink;
- installs `relayd`, `luci-proto-relay`, `ip-full`.

Phase 2:
- `lan` becomes static at `--brlan-ip` (default derived from `--ip`:
  `.20 → 192.168.1.201`, `.21 → 192.168.1.211`), no gateway/DNS;
- `network.relay` proto `relay`, networks `lan` + `wwan`,
  `forward_dhcp=1`, `forward_bcast=1`; `relayd` enabled;
- **AP-client reachability fix**: OpenWrt defaults each interface to
  `arp_ignore=1`, and Linux uses `max(all, iface)`, so only setting `all=0`
  still prevents AP clients from ARPing the `wwan` management IP. The script
  sets `net.ipv4.conf.{all,default,br-lan,phy0-sta0}.arp_ignore=0` in
  `/etc/sysctl.conf` (the net hotplug `00-sysctl` replays per-interface lines
  when interfaces appear). BusyBox `ip` rejects `table 16800` (“invalid
  argument '16800' to 'table'”), so `ip-full` is installed and
  `/etc/rc.local` adds:
  ```sh
  ip rule add from <management-ip> lookup 16800 pref 3 2>/dev/null
  ip rule add from <brlan-ip> lookup 16800 pref 3 2>/dev/null
  ```
  Relayd keeps downstream AP-client host routes in table 16800; these rules
  make local replies (DNS/SSH) from the management IP leave via `br-lan`.
  Rules survive relayd restarts and reboot (via `/etc/rc.local`).
- root password = Wi-Fi key; save `/etc/wireless.factory`; write the reset
  button script; install the LED status script (`/usr/sbin/led-status.sh` +
  `/etc/init.d/led-status`: blue = internet OK, amber = gateway only, red =
  no connection; `/tmp/led-force` overrides); reboot; print LAN MAC and
  derived STA MAC for the main router's static binding.

### Why relayd tables are 16800 / 16801

OpenWrt `relayd` runs with two policy-routing tables: table 16800 holds host
routes for downstream clients learned behind the AP interface(s) (`dev br-lan`)
and table 16801 holds upstream routes/default via the STA interface. Rules
pref 2 select these tables for packets entering `br-lan` or the STA interface.
Local-origin traffic (from the management IP) uses the `main` table, where
`192.168.1.0/24 dev phy0-sta0` can shadow `dev br-lan`; hence the pref 3 rules
added by this pack.

## 5. OS / device quirks handled by the pack

- **NetworkManager competition (Linux)**: when the vendor device gets a
  `192.168.77.200` lease it can stop its own LAN DHCP server; NM loses its
  lease and reactivates, flushing the static IPs the flasher added
  (`192.168.77.1`, ...), causing “Network is unreachable”. `platform_net.
  nm_unmanage_iface()` runs `nmcli device set <iface> managed no` before
  adding IPs; the workflow restores it at cleanup (CLI pack restores after mesh
  provisioning). Do **not** fight this with `ip link set down/up` on USB NICs
  (can hang the adapter).
- **BusyBox `ip` table limit**: BusyBox `ip` only accepts tables it knows
  (rejects 16800). Install `ip-full` before manipulating relayd rules.
- **BusyBox `command -v`**: only checks its first argument; test tools in a
  shell loop.
- **BusyBox `base64`**: absent on OpenWrt; write `/etc/rc.button/reset` with a
  heredoc.
- **Vendor bank A/B**: OpenWrt is written to bank A (`/dev/mtd4`) and booted by
  setting `bootpartition=0`; the old vendor bank B is overwritten by the
  OpenWrt overlay on first boot, so keep the 32 MiB flash backup.
- **Full-board flashing**: never power the board through a CH341A clip
  (overheats/damages); use USB/UART/SPI only as documented, or this network
  exploit path.

## 6. Local files & secrets

- `~/.config/we410443-flasher/wifi.json` (`{"ssid": "...", "key": "..."}`) or
  `local_wifi.json` in the app directory provides default SSID/PSK. Both are
  git-ignored / user-local and never shipped in this repository.
- All CLI parameters can override SSID/PSK (`--ssid`, `--key`, `--ssid5g`).
- Runtime backups go to `~/we410443-backups/`; flashing logs should be kept
  private (they contain MAC/IPs).

## 7. Troubleshooting

| Symptom | Cause / fix |
| --- | --- |
| Waits forever for DHCP probe | Replug cable / press WPS / reboot device; ensure cable is in the device LAN port; make sure NetworkManager isn't flushing IPs |
| `set_tr69.cgi` timeout | Make sure `192.168.77.1` exists on the interface; retry posting; device HTTPS may take a few seconds after DHCP |
| `env 回读不符` | `_get_env` returned bytes in older builds; fixed to decode UTF-8 |
| `设备缺少必要工具` | Vendor BusyBox `command -v` multi-arg bug; fixed to test each tool individually |
| OpenWrt wait timeout | Wait up to 5 min (first boot formats overlay); check `192.168.1.1` ping; verify readback md5 |
| AP clients cannot reach management DNS / IP | Set per-interface `arp_ignore=0` and add `ip rule ... lookup 16800 pref 3`; install `ip-full` |

## 8. Safety

Use only on hardware you own. The vendor firmware is modified (SSH enabled,
U-Boot env patched, bank A overwritten) and bank B is erased by OpenWrt's
overlay — there is no in-flash vendor fallback after flashing. Keep the
pre-flash 32 MiB backup.
