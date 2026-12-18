#!/usr/bin/env python3
"""One-shot "flashing pack": flash a factory WE410443 to OpenWrt and configure
it as a same-subnet relayd mesh node.

Example (as root / sudo):
    sudo python3 scripts/flash_and_provision.py --ip 192.168.1.20
    # optional: --iface enx... --ssid ... --ssid5g ... --key ... --hostname ...

Steps:
  1. Exploit vendor TR-069 -> SSH, back up full 32 MiB flash, write OpenWrt to
     bank A, set U-Boot env to boot it (same as the GUI flasher).
  2. Wait for OpenWrt at 192.168.1.1 (root empty password) and run
     provision_mesh_node.py: 2.4G AP + 2.4G STA uplink to the home router,
     5G AP ch36, relayd same-subnet bridge, br-lan IP derived from --ip,
     root password = Wi-Fi password, /etc/wireless.factory + reset button.
  3. Reboot into the mesh node. The script prints the STA MAC that must be
     bound to --ip on the main router (or already has a DHCP lease until then).

SSID/PSK default to ~/.config/we410443-flasher/wifi.json (never committed).
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from flasher import constants as C  # noqa: E402
from flasher.platform_net import (  # noqa: E402
    is_admin,
    list_interfaces,
    nm_restore_iface,
)
from flasher.workflow import FlasherWorkflow  # noqa: E402
import provision_mesh_node as pm  # noqa: E402


def pick_iface() -> str:
    cands = [i["name"] for i in list_interfaces()
             if not i["wireless"] and i["up"]]
    if len(cands) == 1:
        return cands[0]
    raise SystemExit(
        "请用 --iface 指定连接设备的以太网卡；当前有线且 up 的网卡: "
        + (", ".join(cands) if cands else "(无)"))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="一键刷 OpenWrt 并配置为同网段 relayd mesh 节点")
    ap.add_argument("--iface", default=None,
                    help="连接设备的电脑有线网卡（默认自动选择唯一有线 up 网卡）")
    ap.add_argument("--ip", required=True,
                    help="该节点在家庭网段的管理 IP，如 192.168.1.20")
    ap.add_argument("--brlan-ip", default=None)
    ap.add_argument("--hostname", default=None)
    ap.add_argument("--uplink-bssid", default=None,
                    help="可选：固定 2.4G STA 上行连接的 BSSID")
    ap.add_argument("--ssid", default=None)
    ap.add_argument("--ssid5g", default=None)
    ap.add_argument("--key", default=None)
    ap.add_argument("--image", default=None,
                    help="本地 OpenWrt sysupgrade 镜像路径")
    ap.add_argument("--no-check-updates", action="store_true")
    ap.add_argument("--no-root-password", action="store_true")
    ap.add_argument("--no-reboot", action="store_true")
    args = ap.parse_args(argv)

    if not is_admin():
        print("请用 root/sudo 运行（需要改网卡 IP、绑定 67/53/123 端口）。",
              file=sys.stderr)
        return 1
    if args.image:
        os.environ["WE410443_IMAGE"] = str(Path(args.image).resolve())
    iface = args.iface or pick_iface()

    def log(msg: str, level: str = "info") -> None:
        print(f"[{level}] {msg}", flush=True)

    wf = FlasherWorkflow(
        iface, log=log, progress=lambda p, l: None,
        provision_wifi=False, check_updates=not args.no_check_updates,
        restore_interface=False)
    log(f"刷写 OpenWrt：网卡 {iface}（设备需为原厂固件并接在该口）")
    try:
        wf.run()
        if not wf.success:
            log(f"刷写失败: {wf.error}", "error")
            return 1
        log("OpenWrt 已刷入；开始配置 mesh 节点…")
        # The workflow left the interface unmanaged so the static 192.168.1.100
        # alias survives until provision_mesh_node connects to 192.168.1.1.
        return _provision(args, log)
    finally:
        if wf._nm_unmanaged:
            nm_restore_iface(iface, log)
            wf._nm_unmanaged = False


def _provision(args, log) -> int:
    pargv = ["--host", C.OPENWRT_IP, "--ip", args.ip]
    if args.brlan_ip:
        pargv += ["--brlan-ip", args.brlan_ip]
    if args.hostname:
        pargv += ["--hostname", args.hostname]
    if args.uplink_bssid:
        pargv += ["--uplink-bssid", args.uplink_bssid]
    if args.ssid:
        pargv += ["--ssid", args.ssid]
    if args.ssid5g:
        pargv += ["--ssid5g", args.ssid5g]
    if args.key:
        pargv += ["--key", args.key]
    if args.no_root_password:
        pargv.append("--no-root-password")
    if args.no_reboot:
        pargv.append("--no-reboot")
    rc = pm.main(pargv)
    if rc != 0:
        log("mesh 配置失败；设备仍是 OpenWrt 默认 LAN 192.168.1.1，可手动重试 "
            "scripts/provision_mesh_node.py", "error")
        return rc
    log("完成：已刷 OpenWrt 并配置为 mesh 节点。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
