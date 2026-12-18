"""Cross-platform interface listing/IP alias helpers and elevation."""

from __future__ import annotations

import ctypes
import os
import platform
import shutil
import socket
import subprocess
import sys

from . import constants as C

try:
    import psutil
except Exception:  # pragma: no cover
    psutil = None

IS_WIN = sys.platform.startswith("win")
IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")


def run_cmd(args: list[str], timeout: int = 20) -> tuple[int, str, str]:
    kwargs = {}
    if IS_WIN:
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        p = subprocess.run(
            args, capture_output=True, text=True, timeout=timeout, **kwargs
        )
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except FileNotFoundError as e:
        return 127, "", str(e)
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"


def is_admin() -> bool:
    if IS_WIN:
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False
    try:
        return os.geteuid() == 0
    except Exception:
        return False


def elevation_hint() -> str:
    if IS_WIN:
        return "请右键以管理员身份运行本程序（或允许 UAC 提权）。"
    if IS_MAC:
        return ("请从 Terminal 用 sudo 运行，例如: "
                "sudo /Applications/WE410443-Flasher.app/Contents/MacOS/WE410443-Flasher")
    return "请用 root 运行（例如: sudo python3 app.py 或 sudo ./WE410443-Flasher）。"


def try_elevate() -> bool:
    """Best-effort self-elevation. Returns True if a relaunch was started."""
    if os.environ.get("WE410443_ELEVATED") == "1":
        return False
    env = dict(os.environ, WE410443_ELEVATED="1")
    if IS_WIN:
        try:
            if getattr(sys, "frozen", False):
                exe = sys.executable
                args = subprocess.list2cmdline(sys.argv[1:] + ["--elevated"])
            else:
                exe = sys.executable
                args = subprocess.list2cmdline(sys.argv + ["--elevated"])
            rc = ctypes.windll.shell32.ShellExecuteW(
                None, "runas", exe, args, None, 1
            )
            return rc > 32
        except Exception:
            return False
    if IS_LINUX:
        pkexec = shutil.which("pkexec")
        if not pkexec:
            return False
        if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            return False
        env_args = [pkexec, "env"]
        for k in ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY",
                  "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS"):
            if os.environ.get(k):
                env_args.append(f"{k}={os.environ[k]}")
        os.execvpe(pkexec, env_args + [sys.executable] + sys.argv, env)
        return True  # pragma: no cover
    return False


def _mac_wifi_devices() -> set[str]:
    names: set[str] = set()
    try:
        rc, out, _ = run_cmd(["networksetup", "-listallhardwareports"])
        if rc != 0:
            return names
        port = ""
        for line in out.splitlines():
            if line.startswith("Hardware Port:"):
                port = line.split(":", 1)[1].strip()
            elif line.startswith("Device:"):
                dev = line.split(":", 1)[1].strip()
                if "wi-fi" in port.lower() or "airport" in port.lower():
                    names.add(dev)
    except Exception:
        pass
    return names


def _is_wireless(name: str, mac_wifi: set[str]) -> bool:
    low = name.lower()
    if any(x in low for x in ("wi-fi", "wifi", "wlan", "wireless", "无线",
                              "airport", "awdl", "llw")):
        return True
    if IS_LINUX:
        try:
            return os.path.exists(f"/sys/class/net/{name}/wireless")
        except OSError:
            return False
    if IS_MAC:
        return name in mac_wifi
    return False


def list_interfaces() -> list[dict]:
    """Return [{name, mac, ips, up, wireless}] sorted with wired first."""
    if psutil is None:
        return []
    mac_wifi = _mac_wifi_devices() if IS_MAC else set()
    addrs = psutil.net_if_addrs()
    stats = psutil.net_if_stats()
    out: list[dict] = []
    for name in addrs:
        low = name.lower()
        if low in ("lo", "loopback") or low.startswith(("lo", "docker", "virbr",
                                                         "veth", "vmnet", "br-")):
            continue
        mac = ""
        ips: list[str] = []
        for a in addrs[name]:
            if a.family == socket.AF_INET:
                ips.append(a.address)
            elif getattr(a, "family", None) == getattr(psutil, "AF_LINK", -1):
                mac = a.address
        st = stats.get(name)
        out.append({
            "name": name,
            "mac": mac,
            "ips": ips,
            "up": bool(st.isup) if st else False,
            "wireless": _is_wireless(name, mac_wifi),
        })
    out.sort(key=lambda d: (d["wireless"], not d["up"], d["name"]))
    return out


def mask_from_prefix(prefix: int) -> str:
    bits = (0xFFFFFFFF << (32 - prefix)) & 0xFFFFFFFF
    return socket.inet_ntoa(bits.to_bytes(4, "big"))


def ensure_interface_up(iface: str) -> None:
    if IS_LINUX:
        run_cmd(["ip", "link", "set", "dev", iface, "up"])
    elif IS_MAC:
        run_cmd(["ifconfig", iface, "up"])
    elif IS_WIN:
        run_cmd(["netsh", "interface", "set", "interface", iface, "admin=enable"])


def _nm_device_state(iface: str) -> str | None:
    if not IS_LINUX or not shutil.which("nmcli"):
        return None
    rc, out, _ = run_cmd(["nmcli", "-t", "-f", "DEVICE,STATE", "device"])
    if rc != 0:
        return None
    for line in out.splitlines():
        parts = line.split(":", 1)
        if len(parts) == 2 and parts[0] == iface:
            return parts[1]
    return None


def nm_unmanage_iface(iface: str, log=None) -> bool:
    """Temporarily let NetworkManager stop managing the flashing interface.

    Without this, NM's DHCP client can lose its lease when the vendor device
    switches to DHCP-client mode; NM then tears the interface down and flushes
    the static IPs (192.168.77.1, ...) the flasher added. Returns True only if
    this call actually changed the device to unmanaged.
    """
    log = log or (lambda *_: None)
    st = _nm_device_state(iface)
    if st is None or st == "unmanaged":
        return False
    rc, out, err = run_cmd(["nmcli", "device", "set", iface, "managed", "no"])
    if rc == 0:
        log(f"已让 NetworkManager 暂时不管理 {iface}（避免 DHCP 掉租约清掉静态 IP）")
        return True
    log(f"警告: 无法让 NetworkManager 释放 {iface}: {out} {err}".strip(), "warn")
    return False


def nm_restore_iface(iface: str, log=None) -> None:
    log = log or (lambda *_: None)
    if not IS_LINUX or not shutil.which("nmcli"):
        return
    rc, out, err = run_cmd(["nmcli", "device", "set", iface, "managed", "yes"])
    if rc == 0:
        log(f"已恢复 NetworkManager 管理 {iface}")
    else:
        log(f"警告: 恢复 NetworkManager 管理 {iface} 失败: {out} {err}".strip(),
            "warn")


def _current_ips(iface: str) -> set[str]:
    if psutil is None:
        return set()
    try:
        return {
            a.address
            for a in psutil.net_if_addrs().get(iface, [])
            if a.family == socket.AF_INET
        }
    except Exception:
        return set()


def _win_ps(cmd: str) -> tuple[int, str, str]:
    return run_cmd(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd])


def add_ip(iface: str, ip: str, prefix: int, log=None) -> bool:
    log = log or (lambda *_: None)
    if ip in _current_ips(iface):
        log(f"IP {ip}/{prefix} 已在 {iface} 上，跳过添加")
        return True
    rc, out, err = 1, "", ""
    if IS_LINUX:
        rc, out, err = run_cmd(["ip", "addr", "add", f"{ip}/{prefix}", "dev", iface])
        if rc != 0 and "File exists" in (out + err):
            rc = 0
    elif IS_MAC:
        rc, out, err = run_cmd(
            ["ifconfig", iface, "alias", ip, mask_from_prefix(prefix)])
        if rc != 0 and "File exists" in (out + err):
            rc = 0
    elif IS_WIN:
        rc, out, err = run_cmd(
            ["netsh", "interface", "ipv4", "add", "address", iface, ip,
             mask_from_prefix(prefix)])
        if rc != 0:
            ps = (f"New-NetIPAddress -InterfaceAlias '{iface}' -IPAddress '{ip}' "
                  f"-PrefixLength {prefix} -SkipAsSource:$true -ErrorAction Stop")
            rc2, out2, err2 = _win_ps(ps)
            if rc2 == 0:
                rc, out, err = 0, out2, err2
    if rc != 0:
        log(f"添加 IP {ip}/{prefix} 到 {iface} 失败: {out} {err}".strip())
        return False
    log(f"已给 {iface} 添加 IP {ip}/{prefix}")
    return True


def remove_ip(iface: str, ip: str, prefix: int, log=None) -> None:
    log = log or (lambda *_: None)
    if ip not in _current_ips(iface):
        return
    rc, out, err = 1, "", ""
    if IS_LINUX:
        rc, out, err = run_cmd(["ip", "addr", "del", f"{ip}/{prefix}", "dev", iface])
    elif IS_MAC:
        rc, out, err = run_cmd(["ifconfig", iface, "-alias", ip])
    elif IS_WIN:
        rc, out, err = run_cmd(
            ["netsh", "interface", "ipv4", "delete", "address", iface, ip])
        if rc != 0:
            rc, out, err = _win_ps(
                f"Remove-NetIPAddress -InterfaceAlias '{iface}' -IPAddress '{ip}' "
                "-Confirm:$false -ErrorAction SilentlyContinue")
    if rc == 0:
        log(f"已移除 {iface} 上的 IP {ip}/{prefix}")
    else:
        log(f"移除 IP {ip}/{prefix} 失败(忽略): {out} {err}".strip())


class AddedIPs:
    """Track IPs added by the app so cleanup only removes what we added."""

    def __init__(self, iface: str, log=None):
        self.iface = iface
        self.log = log or (lambda *_: None)
        self.items: list[tuple[str, int, bool]] = []

    def add(self, ip: str, prefix: int) -> bool:
        existed = ip in _current_ips(self.iface)
        ok = add_ip(self.iface, ip, prefix, self.log)
        if ok:
            self.items.append((ip, prefix, not existed))
        return ok

    def cleanup(self, keep: set[str] | None = None) -> None:
        keep = keep or set()
        for ip, prefix, owned in reversed(self.items):
            if owned and ip not in keep:
                remove_ip(self.iface, ip, prefix, self.log)
        self.items = [(ip, p, o) for ip, p, o in self.items
                      if not o or ip in keep]

    def remove_all_known(self) -> None:
        """Remove any leftover flasher addresses regardless of tracking."""
        for ip, prefix in ((C.FAKE_GW, 24), *[(x, 32) for x in C.PING_ALIASES],
                           (C.OPENWRT_HOST_ALIAS, 24)):
            remove_ip(self.iface, ip, prefix, self.log)
