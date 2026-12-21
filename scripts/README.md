# scripts/ — CLI tools / 命令行脚本

## `provision_mesh_80211s.py` — 802.11s mesh (recommended / 推荐)

**English:** Configure an OpenWrt R7800 (`--role root`) or WE410443
(`--role node`) for the 802.11s SAE mesh plan: 5G radio runs 5G AP + mesh point
simultaneously, 2.4G radio runs 2.4G AP, everything bridged into `br-lan` (no
relayd/STA). The node is rebooted so AP+mesh start cleanly. See
[../docs/MESH-80211S.en.md](../docs/MESH-80211S.en.md).

```sh
python3 scripts/provision_mesh_80211s.py --role node \
  --host 192.168.1.1 --lan-ip 192.168.1.25/24 --gateway 192.168.1.1 \
  --ssid MyHome --ssid5g MyHome_5G --key 'wifi-password' \
  --mesh-id mesh-backhaul --mesh-key '<same-mesh-key>'
# R7800 root: --role root (same mesh-id/mesh-key on all devices)
# SSID/PSK/mesh settings may also come from ~/.config/we410443-flasher/wifi.json
```

**中文：** 把 OpenWrt R7800（`--role root`）或 WE410443（`--role node`）配成
802.11s SAE Mesh：5G 射频同时做 5G AP 和 mesh 点，2.4G 射频做 2.4G AP，全部
桥接进 `br-lan`（不用 relayd/STA）。脚本写入配置后重启节点。详见
[../docs/MESH-80211S.md](../docs/MESH-80211S.md)。

## `flash_and_provision.py` — one-shot flashing pack (flash + mesh)

**English:** Flash a factory WE410443 to OpenWrt and configure it as a
same-subnet relayd mesh node in one command. Run as root/sudo with the device
cabled to the PC Ethernet port.

```sh
sudo python3 scripts/flash_and_provision.py --ip 192.168.1.20
# options: --iface enx... --brlan-ip 192.168.1.201 --hostname NAME
#          --ssid ... --ssid5g ... --key ... --uplink-bssid ...
#          --image /path/to/sysupgrade.bin --no-check-updates
#          --no-root-password --no-reboot
```

Wi-Fi defaults come from `~/.config/we410443-flasher/wifi.json`
(`{"ssid": "...", "key": "..."}`), never from git. After flashing, the script
runs `provision_mesh_node.py`, prints the derived STA MAC, and restores
NetworkManager (Linux) at the end.

**中文：** 一键把原厂 WE410443 刷成 OpenWrt 并配成同网段 relayd mesh 节点。
需要 root/sudo，设备用网线接电脑有线口；设备须为原厂固件并正常启动。

```sh
sudo python3 scripts/flash_and_provision.py --ip 192.168.1.20
```

`--ip` 是节点在家庭网段的管理 IP，br-lan 默认按 `.20 → 192.168.1.201`、
`.21 → 192.168.1.211` 推导（可用 `--brlan-ip` 覆盖）。运行结束会打印 STA
MAC，需要在主路由（如华为 3.1）把该 `--ip` 绑定到该 STA MAC。默认 SSID/密码
读取 `~/.config/we410443-flasher/wifi.json`（不在 git 里）。

## `provision_mesh_node.py` — provision an OpenWrt node

**English:** Use on a device already running OpenWrt with default LAN
`192.168.1.1` (root empty password). Connects via SSH, configures 2.4G AP +
2.4G STA uplink + 5G AP, relayd, br-lan IP, `ip-full`, `arp_ignore=0`,
return `ip rule`, root password = Wi-Fi key, `/etc/wireless.factory` and the
reset-button restore script, then reboots.

```sh
python3 scripts/provision_mesh_node.py --ip 192.168.1.20
# optional: --host 192.168.1.1 --brlan-ip ... --uplink-bssid ... --ssid ...
#           --ssid5g ... --key ... --hostname ... --no-root-password --no-reboot
```

**中文：** 用于已经刷好 OpenWrt、默认 LAN `192.168.1.1` 的设备（root 空密码）。
通过 SSH 配 2.4G AP + 2.4G STA 上行 + 5G AP、relayd、br-lan 静态 IP、安装
`ip-full`、设置 `arp_ignore=0` 与返回 `ip rule`、root 密码=Wi-Fi 密码、保存
`/etc/wireless.factory` 和 reset 键恢复脚本，然后重启。

## Notes / 注意

- Keep `wifi.json` out of git; use CLI flags or your local config file.
- Relayd tables 16800/16801 require `ip-full`; BusyBox `ip` rejects table
  16800. AP-client reachability also needs per-interface `arp_ignore=0`.
- See `docs/PY-PACK-ANNEX.en.md` / `docs/PY-PACK-ANNEX.md` for details.
