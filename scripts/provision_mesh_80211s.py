#!/usr/bin/env python3
"""Provision an OpenWrt router/node for the 802.11s SAE wireless mesh plan.

Topology:
  main router (DHCP/DNS/NAT, unchanged)
      |
  R7800 root (OpenWrt, bridged AP + 802.11s mesh point on 5G, 2.4G AP)
      |
  WE410443 nodes (OpenWrt, 5G AP + 802.11s mesh point on the same 5G radio,
                  plus a 2.4G AP; all interfaces bridged into br-lan)

Every radio is used simultaneously: 5G does AP + mesh backhaul, 2.4G does AP.
No relayd / STA uplink is needed; clients connect to any node's 2.4G or 5G AP
and get DHCP/DNS/NAT from the main router over the L2 mesh bridge.

Examples:
  # WE410443 node (OpenWrt default 192.168.1.1, root empty password)
  python3 scripts/provision_mesh_80211s.py --role node \
    --host 192.168.1.1 --lan-ip 192.168.1.25/24 --gateway 192.168.1.1 \
    --ssid MyHome --ssid5g MyHome_5G --key 'wifi-password' \
    --mesh-id mesh-backhaul --mesh-key "$(openssl rand -hex 32)"

  # R7800 OpenWrt root (use the same mesh id/key on every device)
  python3 scripts/provision_mesh_80211s.py --role root \
    --host 192.168.1.1 --lan-ip 192.168.1.3/24 --gateway 192.168.1.1 \
    --ssid MyHome --ssid5g MyHome_5G --key 'wifi-password' \
    --mesh-id mesh-backhaul --mesh-key 'same-key-as-nodes'

SSID/PSK/mesh settings can also live in ~/.config/we410443-flasher/wifi.json:
  {"ssid": "...", "ssid5g": "...", "key": "...",
   "mesh_id": "...", "mesh_key": "...", "country": "SG"}
The file is local-only and is never committed to git.
"""
from __future__ import annotations

import argparse
import json
import shlex
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from flasher.sshdev import DeviceSSH, SSHError  # noqa: E402

NODE_RADIO0_PATH = "1e140000.pcie/pci0000:00/0000:00:00.0/0000:01:00.0"
NODE_RADIO1_PATH = "1e140000.pcie/pci0000:00/0000:00:01.0/0000:02:00.0"
R7800_RADIO0_PATH = "soc/1b500000.pcie/pci0000:00/0000:00:00.0/0000:01:00.0"
R7800_RADIO1_PATH = "soc/1b700000.pcie/pci0001:00/0001:00:00.0/0001:01:00.0"


def load_local_config() -> dict:
    p = Path.home() / ".config" / "we410443-flasher" / "wifi.json"
    if not p.exists():
        return {}
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return d if isinstance(d, dict) else {}


def run(ssh: DeviceSSH, cmd: str, timeout: float = 30.0) -> str:
    rc, out, err = ssh.exec_text(cmd, timeout=timeout)
    if rc != 0:
        raise RuntimeError(f"command failed ({rc}): {cmd[:100]}\n{out}\n{err}")
    return out


def render_wireless(a, role: str) -> str:
    if role == "root":
        p0, p1 = R7800_RADIO0_PATH, R7800_RADIO1_PATH
        # R7800: radio0 = 5G (AP + mesh), radio1 = 2.4G AP
        r0_band, r1_band = "5g", "2g"
        r0_ch, r1_ch = a.channel_5g, a.channel_24
        r0_ht, r1_ht = a.htmode_5g, a.htmode_24
        ap5_dev, ap24_dev = "radio0", "radio1"
        mesh_dev = "radio0"
    else:
        p0, p1 = NODE_RADIO0_PATH, NODE_RADIO1_PATH
        # WE410443: radio0 = 2.4G AP, radio1 = 5G (AP + mesh)
        r0_band, r1_band = "2g", "5g"
        r0_ch, r1_ch = a.channel_24, a.channel_5g
        r0_ht, r1_ht = a.htmode_24, a.htmode_5g
        ap24_dev, ap5_dev = "radio0", "radio1"
        mesh_dev = "radio1"

    out = []
    out.append("\nconfig wifi-device 'radio0'")
    out.append("\toption type 'mac80211'")
    out.append(f"\toption path '{p0}'")
    out.append(f"\toption band '{r0_band}'")
    out.append(f"\toption channel '{r0_ch}'")
    out.append(f"\toption htmode '{r0_ht}'")
    out.append(f"\toption country '{a.country}'")
    out.append(f"\toption txpower '{a.txpower}'")
    out.append("")
    out.append("config wifi-iface 'default_radio0'")
    out.append("\toption device 'radio0'")
    out.append("\toption network 'lan'")
    out.append("\toption mode 'ap'")
    out.append(f"\toption ssid '{a.ssid if ap24_dev == 'radio0' else a.ssid5g}'")
    out.append("\toption encryption 'psk2'")
    out.append("\toption disabled '0'")
    out.append(f"\toption key '{a.key}'")
    if ap24_dev == "radio0" and a.ap24_mac:
        out.append(f"\toption macaddr '{a.ap24_mac}'")
    if ap5_dev == "radio0" and a.ap5g_mac:
        out.append(f"\toption macaddr '{a.ap5g_mac}'")
    out.append("")
    out.append("config wifi-device 'radio1'")
    out.append("\toption type 'mac80211'")
    out.append(f"\toption path '{p1}'")
    out.append(f"\toption band '{r1_band}'")
    out.append(f"\toption channel '{r1_ch}'")
    out.append(f"\toption htmode '{r1_ht}'")
    out.append(f"\toption country '{a.country}'")
    out.append(f"\toption txpower '{a.txpower}'")
    out.append("")
    out.append("config wifi-iface 'default_radio1'")
    out.append("\toption device 'radio1'")
    out.append("\toption network 'lan'")
    out.append("\toption mode 'ap'")
    out.append(f"\toption ssid '{a.ssid5g if ap5_dev == 'radio1' else a.ssid}'")
    out.append("\toption encryption 'psk2'")
    out.append("\toption disabled '0'")
    out.append(f"\toption key '{a.key}'")
    if ap24_dev == "radio1" and a.ap24_mac:
        out.append(f"\toption macaddr '{a.ap24_mac}'")
    if ap5_dev == "radio1" and a.ap5g_mac:
        out.append(f"\toption macaddr '{a.ap5g_mac}'")
    out.append("")
    out.append("config wifi-iface 'mesh_backhaul'")
    out.append(f"\toption device '{mesh_dev}'")
    out.append("\toption network 'lan'")
    out.append("\toption mode 'mesh'")
    out.append(f"\toption mesh_id '{a.mesh_id}'")
    out.append("\toption encryption 'sae'")
    out.append(f"\toption key '{a.mesh_key}'")
    out.append("\toption mesh_fwding '1'")
    out.append("\toption disabled '0'")
    out.append("")
    return "\n".join(out)


def render_network(a, role: str) -> str:
    ports = "lan1 lan2 lan3 lan4 wan" if role == "root" else "lan"
    out = [
        "config interface 'loopback'",
        "\toption device 'lo'",
        "\toption proto 'static'",
        "\tlist ipaddr '127.0.0.1/8'",
        "",
        "config globals 'globals'",
        "\toption packet_steering '1'",
        "",
        "config device",
        "\toption name 'br-lan'",
        "\toption type 'bridge'",
    ]
    for p in ports.split():
        out.append(f"\tlist ports '{p}'")
    out += [
        "",
        "config interface 'lan'",
        "\toption device 'br-lan'",
        "\toption proto 'static'",
        f"\toption ipaddr '{a.lan_ip}'",
        f"\toption gateway '{a.gateway}'",
    ]
    for d in [x.strip() for x in a.dns.split(",") if x.strip()]:
        out.append(f"\tlist dns '{d}'")
    if role == "root":
        # R7800 qca8k multi-CPU bridge workaround: put wan on conduit eth1 too
        out += [
            "",
            "config device 'wan_conduit'",
            "\toption name 'wan'",
            "\toption conduit 'eth1'",
        ]
    out.append("")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    local = load_local_config()
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--role", choices=["node", "root"], default="node",
                    help="node = WE410443 AP+mesh node, root = R7800 5G/2.4 root AP+mesh")
    ap.add_argument("--host", default="192.168.1.1",
                    help="current SSH IP (OpenWrt default 192.168.1.1)")
    ap.add_argument("--ssh-user", default="root")
    ap.add_argument("--ssh-password", default="",
                    help="current SSH password (default empty, OpenWrt default)")
    ap.add_argument("--lan-ip", required=True,
                    help="new static br-lan IP/CIDR, e.g. 192.168.1.25/24")
    ap.add_argument("--gateway", default="192.168.1.1")
    ap.add_argument("--dns", default="8.8.8.8,8.8.4.4")
    ap.add_argument("--ssid", default=local.get("ssid"),
                    help="2.4G AP SSID (or wifi.json ssid)")
    ap.add_argument("--ssid5g", default=local.get("ssid5g"),
                    help="5G AP SSID (default <ssid>_5G)")
    ap.add_argument("--key", default=local.get("key"),
                    help="Wi-Fi WPA2 PSK (or wifi.json key)")
    ap.add_argument("--mesh-id", default=local.get("mesh_id") or "mesh-backhaul")
    ap.add_argument("--mesh-key", default=local.get("mesh_key"),
                    help="SAE mesh key, same on all devices (64 hex recommended)")
    ap.add_argument("--channel-24", default="1")
    ap.add_argument("--channel-5g", default="36")
    ap.add_argument("--htmode-24", default="HT20")
    ap.add_argument("--htmode-5g", default="VHT80")
    ap.add_argument("--country", default=local.get("country") or "SG")
    ap.add_argument("--txpower", default="23")
    ap.add_argument("--ap24-mac", default=None,
                    help="optional 2.4G AP BSSID override")
    ap.add_argument("--ap5g-mac", default=None,
                    help="optional 5G AP BSSID override")
    ap.add_argument("--root-password", default=None,
                    help="root password to set (default: --key)")
    ap.add_argument("--no-root-password", action="store_true")
    ap.add_argument("--no-reboot", action="store_true")
    a = ap.parse_args(argv)

    if not a.ssid or not a.key:
        ap.error("--ssid and --key are required (or provide wifi.json)")
    if not a.ssid5g:
        a.ssid5g = a.ssid + "_5G"
    if not a.mesh_key:
        ap.error("--mesh-key is required (use the same value on all mesh devices; "
                 "e.g. openssl rand -hex 32)")
    if "/" not in a.lan_ip:
        a.lan_ip += "/24"

    wireless = render_wireless(a, a.role)
    network = render_network(a, a.role)
    q = shlex.quote

    ssh = DeviceSSH(a.host, a.ssh_user, a.ssh_password,
                    log=lambda *x: print(*x))
    print(f"connecting to {a.ssh_user}@{a.host} ...")
    ssh.connect()
    try:
        run(ssh, "mkdir -p /tmp/mesh-80211s-backup && "
                 "cp -a /etc/config/wireless /etc/config/network /etc/rc.local "
                 "/tmp/mesh-80211s-backup/ 2>/dev/null || true")
        run(ssh, "cat > /etc/config/wireless <<'WIFIEOF'\n" + wireless + "\nWIFIEOF\n"
                 "cat > /etc/config/network <<'NETEOF'\n" + network + "\nNETEOF\n")
        run(ssh, "printf '#!/bin/sh\\n\\n# 802.11s mesh; relayd removed\\nexit 0\\n' "
                 "> /etc/rc.local && chmod +x /etc/rc.local")
        # OpenWrt: main router stays the only DHCP server.
        for cmd in [
            "uci set dhcp.lan.ignore='1'",
            "uci set dhcp.lan.dhcpv4='disabled'",
            "uci set dhcp.lan.dhcpv6='disabled'",
            "uci set dhcp.lan.ra='disabled'",
            "uci set dhcp.lan.ndp='disabled'",
            "uci commit dhcp",
            "uci -q delete network.relay || true",
            "uci -q delete network.wwan || true",
            "uci commit network || true",
            "uci commit wireless || true",
            "/etc/init.d/relayd disable 2>/dev/null || true",
            "/etc/init.d/relayd stop 2>/dev/null || true",
        ]:
            rc, _, _ = ssh.exec_text(cmd, timeout=15)
        if a.role == "root":
            for cmd in [
                "/etc/init.d/firewall disable 2>/dev/null || true",
                "/etc/init.d/firewall stop 2>/dev/null || true",
                "/etc/init.d/odhcpd disable 2>/dev/null || true",
                "/etc/init.d/odhcpd stop 2>/dev/null || true",
            ]:
                ssh.exec_text(cmd, timeout=15)
        # Local ARP replies from br-lan static IP must work for AP clients.
        run(ssh,
            "sysctl -w net.ipv4.conf.all.arp_ignore=0 "
            "net.ipv4.conf.default.arp_ignore=0 "
            "net.ipv4.conf.br-lan.arp_ignore=0 >/dev/null 2>&1 || true; "
            "for l in net.ipv4.conf.all.arp_ignore=0 "
            "net.ipv4.conf.default.arp_ignore=0 "
            "net.ipv4.conf.br-lan.arp_ignore=0; do "
            "grep -qxF \"$l\" /etc/sysctl.conf 2>/dev/null || "
            "echo \"$l\" >> /etc/sysctl.conf; done")
        if not a.no_root_password:
            pw = a.root_password or a.key
            run(ssh, f"printf '%s\\n%s\\n' {q(pw)} {q(pw)} | passwd root")
            print("root password set")
        run(ssh, "cp /etc/config/wireless /etc/wireless.factory && "
                 "chmod 600 /etc/wireless.factory")
        print("config written; management IP after reboot:", a.lan_ip)
        if a.no_reboot:
            print("not rebooting (run 'reboot' manually; boot is needed so "
                  "AP+mesh on the same radio start cleanly)")
        else:
            try:
                ssh.exec_text("sync; (sleep 1; reboot) >/dev/null 2>&1 & echo ok", 10)
            except SSHError:
                pass
            print("rebooting; wait ~45-60 s, then verify mesh with:")
            print("  iw dev; iw dev phy1-mesh0 station dump   # or phy0-mesh0 on R7800")
    finally:
        ssh.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
