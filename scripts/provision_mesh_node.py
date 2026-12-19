#!/usr/bin/env python3
"""Provision a freshly flashed WE410443 (OpenWrt, default 192.168.1.1)
as a same-subnet relayd mesh node that connects to the home Wi-Fi/router.

Example:
    python3 scripts/provision_mesh_node.py --ip 192.168.1.20

Reads SSID/PSK by default from ~/.config/we410443-flasher/wifi.json
({"ssid": "...", "key": "..."}); the 5G uplink SSID defaults to
"<ssid>_5G" (override with --ssid5g).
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

RESET_BUTTON_SCRIPT = """#!/bin/sh

. /lib/functions.sh

OVERLAY="$( grep ' /overlay ' /proc/mounts )"

case "$ACTION" in
pressed)
\t[ -z "$OVERLAY" ] && return 0
\t[ -f /etc/wireless.factory ] || return 0
\treturn 5
;;
released)
\tif [ "$SEEN" -lt 1 ]
\tthen
\t\techo "REBOOT" > /dev/console
\t\tsync
\t\treboot
\telif [ "$SEEN" -ge 5 -a -f /etc/wireless.factory ]
\tthen
\t\techo "RESTORE WIFI DEFAULTS" > /dev/console
\t\tcp /etc/wireless.factory /etc/config/wireless
\t\tsync
\t\tsleep 1
\t\t( wifi reload; sleep 2; reboot ) >/dev/console 2>&1 &
\tfi
;;
esac

return 0
"""


LED_STATUS_SCRIPT = """#!/bin/sh
LEDDIR=/sys/class/leds

set_led() {
\tfor spec in "red:$1" "green:$2" "blue:$3"; do
\t\tc=${spec%%:*}; v=${spec#*:}
\t\tp="$LEDDIR/$c:status"
\t\t[ -d "$p" ] || continue
\t\techo none > "$p/trigger" 2>/dev/null
\t\techo "$v" > "$p/brightness" 2>/dev/null
\tdone
}

while true; do
\tif [ -f /tmp/led-force ]; then
\t\tstate=$(cat /tmp/led-force 2>/dev/null)
\t\tcase "$state" in
\t\t\tblue|good) set_led 0 0 1 ;;
\t\t\tamber|yellow|poor) set_led 1 1 0 ;;
\t\t\tpurple|upgrade) set_led 1 0 1 ;;
\t\t\tred|error) set_led 1 0 0 ;;
\t\t\toff) set_led 0 0 0 ;;
\t\tesac
\t\tsleep 2
\t\tcontinue
\tfi
\tinet_ok=0
\tgw_ok=0
\tping -c 1 -W 1 8.8.8.8 >/dev/null 2>&1 && inet_ok=1
\tping -c 1 -W 1 @GW@ >/dev/null 2>&1 && gw_ok=1
\tif [ "$inet_ok" = 1 ]; then
\t\tset_led 0 0 1
\telif [ "$gw_ok" = 1 ]; then
\t\tset_led 1 1 0
\telse
\t\tset_led 1 0 0
\tfi
\tsleep 8
done
"""

LED_INIT_SCRIPT = """#!/bin/sh /etc/rc.common

START=95
STOP=10
USE_PROCD=1

start_service() {
\tprocd_open_instance
\tprocd_set_param command /usr/sbin/led-status.sh
\tprocd_set_param respawn
\tprocd_close_instance
}
"""


def load_local_wifi() -> tuple[str, str]:
    p = Path.home() / ".config" / "we410443-flasher" / "wifi.json"
    d = json.loads(p.read_text(encoding="utf-8"))
    return str(d["ssid"]), str(d["key"])


def run(ssh: DeviceSSH, cmd: str, timeout: float = 30.0) -> str:
    rc, out, err = ssh.exec_text(cmd, timeout=timeout)
    if rc != 0:
        raise RuntimeError(f"command failed ({rc}): {cmd[:80]}\n{out}\n{err}")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="192.168.1.1",
                    help="current OpenWrt IP (default 192.168.1.1)")
    ap.add_argument("--ip", required=True,
                    help="new management IP in home subnet, e.g. 192.168.1.20")
    ap.add_argument("--gateway", default=None)
    ap.add_argument("--brlan-ip", default=None,
                    help="local br-lan IP (default: last octet *10+1, "
                         "e.g. .20 -> 192.168.1.201, .21 -> 192.168.1.211)")
    ap.add_argument("--uplink-bssid", default=None,
                    help="optional 2.4G upstream AP BSSID to pin the STA to")
    ap.add_argument("--ssid", default=None)
    ap.add_argument("--ssid5g", default=None)
    ap.add_argument("--key", default=None)
    ap.add_argument("--hostname", default=None)
    ap.add_argument("--no-reboot", action="store_true")
    ap.add_argument("--no-root-password", action="store_true",
                    help="do not set root password to the Wi-Fi password")
    args = ap.parse_args(argv)

    if args.ssid is None or args.key is None:
        d_ssid, d_key = load_local_wifi()
        ssid = args.ssid or d_ssid
        key = args.key or d_key
    else:
        ssid = args.ssid
        key = args.key
    ssid5g = args.ssid5g or (ssid + "_5G")
    hostname = args.hostname or ("OpenWrt-Mesh-" + args.ip.split(".")[-1])
    q = shlex.quote
    octets = args.ip.split(".")
    if args.brlan_ip:
        brlan_ip = args.brlan_ip
    else:
        last = int(octets[-1])
        br_last = last * 10 + 1 if 20 <= last <= 25 else last + 1
        if br_last > 254:
            raise SystemExit("cannot derive br-lan IP; pass --brlan-ip")
        brlan_ip = ".".join(octets[:3] + [str(br_last)])
    print(f"management IP: {args.ip}   br-lan IP: {brlan_ip}")

    ssh = DeviceSSH(args.host, "root", "", 22)
    ssh.connect()
    print(f"connected to {args.host}")

    # Derive a predictable STA MAC from the device LAN MAC (ours: local bit
    # set, last octet +2) so the Huawei static binding can be created ahead.
    rc, out, _ = ssh.exec_text("cat /sys/class/net/br-lan/address", 10)
    try:
        lan_mac = out.strip().lower()
        parts = [int(x, 16) for x in lan_mac.split(":")]
        sta_parts = [parts[0] | 0x02] + parts[1:5] + [(parts[5] + 2) & 0xff]
        sta_mac = ":".join(f"{x:02x}" for x in sta_parts)
    except Exception:
        lan_mac = "(unknown)"
        sta_mac = ""
    print(f"LAN MAC: {lan_mac}   STA MAC (for Huawei binding): {sta_mac}")

    # Backups
    run(ssh, "mkdir -p /root/pre-mesh && cp /etc/config/network "
             "/etc/config/wireless /etc/config/dhcp /etc/config/firewall "
             "/etc/config/system /root/pre-mesh/")

    # Phase 1: Wi-Fi + 2.4G uplink while keeping default LAN 192.168.1.1.
    cmds = [
        # 2.4G AP (ch1, co-channel with Huawei because 2.4G also does STA)
        "uci set wireless.radio0.channel='1'",
        "uci set wireless.radio0.htmode='HT20'",
        "uci set wireless.radio0.country='SG'",
        "uci set wireless.radio0.txpower='23'",
        "uci set wireless.default_radio0.disabled='0'",
        f"uci set wireless.default_radio0.ssid={q(ssid)}",
        "uci set wireless.default_radio0.encryption='psk2'",
        f"uci set wireless.default_radio0.key={q(key)}",
        "uci set wireless.default_radio0.network='lan'",
        # 2.4G STA uplink (better through walls), pinned to upstream BSSID
        "uci -q delete wireless.sta_radio0 || true",
        "uci set wireless.sta_radio0=wifi-iface",
        "uci set wireless.sta_radio0.device='radio0'",
        "uci set wireless.sta_radio0.network='wwan'",
        "uci set wireless.sta_radio0.mode='sta'",
        f"uci set wireless.sta_radio0.ssid={q(ssid)}",
        "uci set wireless.sta_radio0.encryption='psk2'",
        f"uci set wireless.sta_radio0.key={q(key)}",
        *([f"uci set wireless.sta_radio0.bssid={q(args.uplink_bssid)}"]
          if args.uplink_bssid else []),
        *([f"uci set wireless.sta_radio0.macaddr={q(sta_mac)}"] if sta_mac else []),
        "uci set wireless.sta_radio0.disabled='0'",
        # 5G: pure AP ch36 (VHT80), same SSID/key; no 5G STA
        "uci set wireless.radio1.channel='36'",
        "uci set wireless.radio1.htmode='VHT80'",
        "uci set wireless.radio1.country='SG'",
        "uci set wireless.radio1.txpower='23'",
        "uci set wireless.default_radio1.disabled='0'",
        f"uci set wireless.default_radio1.ssid={q(ssid5g)}",
        "uci set wireless.default_radio1.encryption='psk2'",
        f"uci set wireless.default_radio1.key={q(key)}",
        "uci set wireless.default_radio1.network='lan'",
        "uci -q delete wireless.sta_radio1 || true",
        # wwan DHCP + public DNS fallback
        "uci set network.wwan=interface",
        "uci set network.wwan.proto='dhcp'",
        "uci set network.wwan.peerdns='0'",
        "uci -q delete network.wwan.dns || true",
        "uci add_list network.wwan.dns='8.8.8.8'",
        "uci add_list network.wwan.dns='8.8.4.4'",
        # disable local DHCP server on lan
        "uci set dhcp.lan.ignore='1'",
        "uci set dhcp.lan.dhcpv4='disabled'",
        "uci set dhcp.lan.dhcpv6='disabled'",
        "uci set dhcp.lan.ra='disabled'",
        "uci set dhcp.lan.ndp='disabled'",
        # move wwan into lan firewall zone (no NAT)
        "uci -q del_list firewall.@zone[1].network='wwan' || true",
        "uci -q del_list firewall.@zone[0].network='wwan' || true",
        "uci add_list firewall.@zone[0].network='wwan'",
        # system / NTP
        f"uci set system.@system[0].hostname={q(hostname)}",
        "uci set system.@system[0].timezone='SGT-8'",
        "uci set system.@system[0].zonename='Asia/Singapore'",
        "uci set system.ntp.enabled='1'",
        "uci set system.ntp.enable_server='0'",
        "uci -q delete system.ntp.server || true",
        "uci add_list system.ntp.server='162.159.200.1'",
        "uci add_list system.ntp.server='216.239.35.0'",
        "uci -q delete system.ntp.interface || true",
        "uci add_list system.ntp.interface='wwan'",
        "uci commit",
        "/etc/init.d/network reload",
        "wifi reload",
        "/etc/init.d/dnsmasq restart",
        "/etc/init.d/firewall restart",
    ]
    for c in cmds:
        ssh.exec_text(c, timeout=15)
    print("Wi-Fi/uplink configured, waiting for upstream internet…")

    deadline = time.time() + 90
    ok = False
    while time.time() < deadline:
        rc, out, _ = ssh.exec_text("ping -c 1 -W 2 8.8.8.8 >/dev/null 2>&1 && echo INET", 10)
        if "INET" in out:
            ok = True
            break
        time.sleep(3)
    if not ok:
        raise RuntimeError(
            "router cannot reach the internet over 2.4G STA; check SSID/PSK/signal "
            "and retry (LAN still 192.168.1.1)")

    # Install relayd while LAN is still reachable. A freshly booted OpenWrt
    # may not have NTP-synced yet (clock at image build date), which makes
    # wget's TLS verification fail; retry while forcing/awaiting a clock sync.
    last = ""
    for attempt in range(1, 13):
        try:
            rc, out, err = ssh.exec_text(
                "apk update >/dev/null 2>&1; "
                "apk add relayd luci-proto-relay ip-full 2>&1",
                timeout=180)
        except SSHError as e:
            rc, out, err = 1, "", str(e)
        if rc == 0:
            _, chk, _ = ssh.exec_text(
                "test -x /usr/sbin/relayd && "
                "test -x /usr/libexec/ip-full && echo PKG_OK", timeout=15)
            if "PKG_OK" in chk:
                break
            last = f"apk 返回 0 但软件未安装: {(out + ' ' + err).strip()[-200:]}"
        else:
            last = (out + " " + err).strip()[-300:]
        print(f"apk 安装失败（可能时钟未同步），重试 {attempt}/12…")
        try:
            ssh.exec_text(
                "ntpd -n -q -p 162.159.200.1 -p 216.239.35.0 "
                ">/dev/null 2>&1 || true", timeout=30)
        except SSHError:
            pass
        time.sleep(5)
    else:
        raise RuntimeError(f"apk add relayd failed: {last}")
    print("relayd + ip-full installed")

    # Phase 2: br-lan in 3.x (distinct from wwan .ip), no DHCP, relayd bridge.
    cmds = [
        "uci set network.lan.proto='static'",
        "uci -q delete network.lan.ipaddr || true",
        f"uci add_list network.lan.ipaddr={q(brlan_ip + '/24')}",
        "uci -q delete network.lan.gateway || true",
        "uci -q delete network.lan.dns || true",
        "uci -q delete network.lan.ip6assign || true",
        "uci set network.relay=interface",
        "uci set network.relay.proto='relay'",
        "uci -q delete network.relay.network || true",
        "uci add_list network.relay.network='lan'",
        "uci add_list network.relay.network='wwan'",
        "uci -q delete network.relay.ipaddr || true",
        "uci set network.relay.forward_dhcp='1'",
        "uci set network.relay.forward_bcast='1'",
        "uci commit network",
        # allow clients on br-lan to ARP the wwan management IP.
        # Linux uses max(all, <iface>), so OpenWrt's per-interface
        # arp_ignore=1 must be overridden too (hotplug 00-sysctl reapplies
        # the per-interface lines when br-lan / phy0-sta0 appear).
        "sysctl -w net.ipv4.conf.all.arp_ignore=0 "
        "net.ipv4.conf.default.arp_ignore=0 "
        "net.ipv4.conf.br-lan.arp_ignore=0 "
        "net.ipv4.conf.phy0-sta0.arp_ignore=0",
    ]
    for c in cmds:
        run(ssh, c)
    run(ssh,
        "for l in net.ipv4.conf.all.arp_ignore=0 "
        "net.ipv4.conf.default.arp_ignore=0 "
        "net.ipv4.conf.br-lan.arp_ignore=0 "
        "net.ipv4.conf.phy0-sta0.arp_ignore=0; do "
        "grep -qxF \"$l\" /etc/sysctl.conf 2>/dev/null || "
        "echo \"$l\" >> /etc/sysctl.conf; done")

    # Local replies from the wwan management IP / br-lan IP to AP clients
    # must leave via br-lan. relayd keeps downstream client host routes in
    # table 16800; add policy rules (after relayd's iif rules, before main).
    rc_local = (
        "if ! grep -q mesh-return-rule /etc/rc.local; then\n"
        "  sed -i '/^exit 0/d' /etc/rc.local\n"
        "  cat >> /etc/rc.local <<'EOF'\n"
        "# mesh-return-rule (AP clients via 16800, upstream hosts via 16801)\n"
        f"ip rule add from {args.ip} lookup 16800 pref 3 2>/dev/null\n"
        f"ip rule add from {args.ip} lookup 16801 pref 4 2>/dev/null\n"
        f"ip rule add from {brlan_ip} lookup 16800 pref 5 2>/dev/null\n"
        f"ip rule add from {brlan_ip} lookup 16801 pref 6 2>/dev/null\n"
        "exit 0\n"
        "EOF\n"
        "fi\n"
        f"ip rule add from {args.ip} lookup 16800 pref 3 2>/dev/null || true\n"
        f"ip rule add from {args.ip} lookup 16801 pref 4 2>/dev/null || true\n"
        f"ip rule add from {brlan_ip} lookup 16800 pref 5 2>/dev/null || true\n"
        f"ip rule add from {brlan_ip} lookup 16801 pref 6 2>/dev/null || true\n"
    )
    run(ssh, rc_local)
    run(ssh, "/etc/init.d/relayd enable")

    # LED status: blue=internet OK, amber=gateway only, red=no connection.
    gw = args.gateway or ".".join(octets[:3] + ["1"])
    led_sh = LED_STATUS_SCRIPT.replace("@GW@", gw)
    run(ssh, "cat > /usr/sbin/led-status.sh <<'LEDSH'\n" + led_sh
             + "LEDSH\nchmod 755 /usr/sbin/led-status.sh")
    run(ssh, "cat > /etc/init.d/led-status <<'LEDINIT'\n" + LED_INIT_SCRIPT
             + "LEDINIT\nchmod 755 /etc/init.d/led-status && "
             "/etc/init.d/led-status enable && /etc/init.d/led-status restart")

    # Root password = Wi-Fi password (like the #2 setup)
    if not args.no_root_password:
        run(ssh, f"printf '%s\\n%s\\n' {q(key)} {q(key)} | passwd root")
        print("root password set to the Wi-Fi password")

    # Save Wi-Fi defaults + custom reset button (restore Wi-Fi on long-press)
    run(ssh, "cp /etc/config/wireless /etc/wireless.factory && "
             "chmod 600 /etc/wireless.factory && mkdir -p /etc/rc.button")
    reset_cmd = (
        "cat > /etc/rc.button/reset <<'WIFIRESET'\n"
        + RESET_BUTTON_SCRIPT
        + "WIFIRESET\nchmod +x /etc/rc.button/reset && sync"
    )
    run(ssh, reset_cmd)

    print(f"all done; new management IP: {args.ip}")
    if args.no_reboot:
        print("not rebooting (config committed; run reboot / reload network manually)")
    else:
        try:
            ssh.exec_text("sync; (sleep 1; reboot) >/dev/null 2>&1 & echo ok", 10)
        except SSHError:
            pass
        print("rebooting; after ~40s SSH to root@" + args.ip + " (empty password)")
    ssh.close()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as e:
        print("ERROR:", e, file=sys.stderr)
        raise SystemExit(1)
