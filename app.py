#!/usr/bin/env python3
"""WE410443 OpenWrt Flasher - cross-platform GUI."""

from __future__ import annotations

import json
import os
import queue
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

import flasher.platform_net as pn
from flasher import constants as C
from flasher.image import latest_release_info, version_key
from flasher.workflow import FlasherWorkflow


def _load_wifi_defaults() -> tuple[str, str]:
    """Load optional local SSID/key defaults (never stored in the repo)."""
    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).resolve().parent / "local_wifi.json")
    candidates.append(Path(__file__).resolve().parent / "local_wifi.json")
    candidates.append(Path.home() / ".config" / "we410443-flasher" / "wifi.json")
    env_ssid = os.environ.get("WE410443_WIFI_SSID")
    env_key = os.environ.get("WE410443_WIFI_KEY")
    if env_ssid and env_key:
        return env_ssid, env_key
    for p in candidates:
        try:
            if not p.is_file():
                continue
            d = json.loads(p.read_text(encoding="utf-8"))
            ssid = d.get("ssid")
            key = d.get("key")
            if isinstance(ssid, str) and isinstance(key, str) \
                    and 1 <= len(ssid) <= 32 and 8 <= len(key) <= 63 \
                    and not any(ord(c) < 32 or ord(c) > 126 or c in "'\"\\"
                                for c in ssid + key):
                return ssid, key
        except Exception:
            continue
    return C.DEFAULT_SSID, C.DEFAULT_WIFI_KEY


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.ifaces: list[dict] = []
        self.workflow: FlasherWorkflow | None = None
        self.worker: threading.Thread | None = None
        self.q: queue.Queue = queue.Queue()
        self.admin = pn.is_admin()

        root.title(C.APP_NAME)
        root.geometry("860x640")
        root.minsize(760, 560)
        self._checking_updates = False
        self._build_ui()
        self.refresh_ifaces()
        self.root.after(100, self._poll)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._check_updates_async()

    # ------------------------------------------------------------------- UI
    def _build_ui(self) -> None:
        top = ttk.Frame(self.root, padding=12)
        top.pack(fill="both", expand=True)

        ttk.Label(
            top,
            text="WE410443 (Singtel Mesh) → OpenWrt 一键刷写",
            font=("TkDefaultFont", 13, "bold"),
        ).pack(anchor="w")
        ttk.Label(
            top,
            text=(
                "步骤：1) 用网线把电脑以太网口接到设备 LAN 口  "
                "2) 设备用原厂固件开机  3) 选好网卡后点【写入 OpenWrt】。\n"
                "若 30 秒内无反应：拔插网线 / 按 WPS / 重启设备。只对你自己"
                "的设备使用！"
            ),
            foreground="#555",
        ).pack(anchor="w", pady=(4, 8))

        if not self.admin:
            self.admin_lbl = tk.Label(
                top, text="未以管理员/root 运行：" + pn.elevation_hint(),
                fg="white", bg="#b00020", anchor="w", padx=6, pady=4,
            )
            self.admin_lbl.pack(fill="x", pady=(0, 8))
        else:
            ttk.Label(top, text="权限：管理员/root OK", foreground="#1a7f37"
                      ).pack(anchor="w", pady=(0, 6))

        row = ttk.Frame(top)
        row.pack(fill="x", pady=(2, 4))
        ttk.Label(row, text="以太网卡:").pack(side="left")
        self.iface_var = tk.StringVar()
        self.iface_cb = ttk.Combobox(
            row, textvariable=self.iface_var, state="readonly", width=60)
        self.iface_cb.pack(side="left", padx=6, fill="x", expand=True)
        self.iface_cb.bind("<<ComboboxSelected>>", lambda *_: self._update_iface_info())
        ttk.Button(row, text="刷新", command=self.refresh_ifaces).pack(side="left")
        self.iface_info = ttk.Label(top, text="", foreground="#555")
        self.iface_info.pack(anchor="w", pady=(0, 8))

        opts = ttk.LabelFrame(top, text="刷写完成后自动配置 Wi-Fi AP（可选）",
                              padding=8)
        opts.pack(fill="x", pady=(0, 8))
        self.prov_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(opts, text="启用自动配置（WPA2-PSK，2.4G+5G 同名）",
                        variable=self.prov_var, command=self._toggle_prov
                        ).grid(row=0, column=0, columnspan=2, sticky="w")
        def_ssid, def_key = _load_wifi_defaults()
        ttk.Label(opts, text="SSID:").grid(row=1, column=0, sticky="e", pady=(6, 0))
        self.ssid_var = tk.StringVar(value=def_ssid)
        self.ssid_entry = ttk.Entry(opts, textvariable=self.ssid_var, width=32)
        self.ssid_entry.grid(row=1, column=1, sticky="w", pady=(6, 0), padx=6)
        ttk.Label(opts, text="密码 (8-63):").grid(row=2, column=0, sticky="e", pady=(4, 0))
        self.key_var = tk.StringVar(value=def_key)
        self.key_entry = ttk.Entry(opts, textvariable=self.key_var, width=32)
        self.key_entry.grid(row=2, column=1, sticky="w", pady=(4, 0), padx=6)

        upd = ttk.Frame(top)
        upd.pack(fill="x", pady=(0, 8))
        self.check_updates_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(upd, text="写入前自动检查 OpenWrt 最新固件",
                        variable=self.check_updates_var).pack(side="left")
        ttk.Button(upd, text="立即检查", command=self._check_updates_async
                   ).pack(side="left", padx=8)
        self.update_lbl = ttk.Label(upd, text="", foreground="#555")
        self.update_lbl.pack(side="left")

        btns = ttk.Frame(top)
        btns.pack(fill="x", pady=(2, 8))
        self.write_btn = ttk.Button(btns, text="写入 OpenWrt", command=self.start,
                                    style="Write.TButton")
        self.write_btn.pack(side="left", padx=(0, 8))
        self.stop_btn = ttk.Button(btns, text="停止", command=self.stop,
                                   state="disabled")
        self.stop_btn.pack(side="left", padx=(0, 8))
        ttk.Button(btns, text="清理本机临时 IP", command=self.cleanup_ips
                   ).pack(side="left")

        self.progress = ttk.Progressbar(top, maximum=100, mode="determinate")
        self.progress.pack(fill="x", pady=(0, 2))
        self.status_var = tk.StringVar(value="就绪")
        ttk.Label(top, textvariable=self.status_var, foreground="#333"
                  ).pack(anchor="w", pady=(0, 6))

        logf = ttk.Frame(top)
        logf.pack(fill="both", expand=True)
        self.log = tk.Text(logf, height=14, wrap="word", state="disabled",
                           background="#111", foreground="#ddd",
                           insertbackground="#ddd", font=("TkFixedFont", 9))
        sb = ttk.Scrollbar(logf, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=sb.set)
        self.log.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.log.tag_configure("error", foreground="#ff6b6b")
        self.log.tag_configure("warn", foreground="#ffd166")
        self.log.tag_configure("success", foreground="#7bd88f")

        if not self.admin:
            self.write_btn.configure(state="disabled")
        self._toggle_prov()

    def _toggle_prov(self) -> None:
        st = "normal" if self.prov_var.get() else "disabled"
        self.ssid_entry.configure(state=st)
        self.key_entry.configure(state=st)

    def _append_log(self, msg: str, level: str = "info") -> None:
        ts = time.strftime("%H:%M:%S")
        self.log.configure(state="normal")
        self.log.insert("end", f"[{ts}] {msg}\n",
                        (level,) if level in ("error", "warn", "success") else ())
        self.log.see("end")
        self.log.configure(state="disabled")

    # ------------------------------------------------------------- interfaces
    def refresh_ifaces(self) -> None:
        self.ifaces = pn.list_interfaces()
        vals = []
        for d in self.ifaces:
            ips = ",".join(d["ips"]) or "无IP"
            tag = "Wi-Fi" if d["wireless"] else "有线"
            vals.append(f'{d["name"]}  [{tag}]  {d["mac"]}  {ips}'
                        + ("" if d["up"] else "  (DOWN)"))
        self.iface_cb["values"] = vals
        if not vals:
            self.iface_var.set("")
            self.iface_info.configure(text="未找到可用网络接口")
            return
        # prefer first wired & up, else first
        idx = 0
        for i, d in enumerate(self.ifaces):
            if not d["wireless"] and d["up"]:
                idx = i
                break
        self.iface_cb.current(idx)
        self._update_iface_info()

    def _selected_iface(self) -> dict | None:
        i = self.iface_cb.current()
        if 0 <= i < len(self.ifaces):
            return self.ifaces[i]
        return None

    def _update_iface_info(self) -> None:
        d = self._selected_iface()
        if not d:
            self.iface_info.configure(text="")
            return
        self.iface_info.configure(
            text=f'已选: {d["name"]}  MAC={d["mac"]}  IP={", ".join(d["ips"]) or "无"}'
                 f'  状态={"UP" if d["up"] else "DOWN"}')

    # ---------------------------------------------------------------- actions
    def start(self) -> None:
        if not self.admin:
            messagebox.showerror(C.APP_NAME, "需要管理员/root 权限。\n" + pn.elevation_hint())
            return
        d = self._selected_iface()
        if not d:
            messagebox.showerror(C.APP_NAME, "请选择连接设备的以太网卡")
            return
        if d["wireless"]:
            if not messagebox.askyesno(
                    C.APP_NAME, "你选择的是无线网卡，确认要继续吗？\n" + d["name"]):
                return
        prov = bool(self.prov_var.get())
        ssid = self.ssid_var.get()
        key = self.key_var.get()
        if prov:
            if not (1 <= len(ssid) <= 32) or any(
                    ord(c) < 32 or ord(c) > 126 or c in "'\"\\" for c in ssid):
                messagebox.showerror(C.APP_NAME, "SSID 不合法（1-32 个可见字符，"
                                     "不能含引号/反斜杠）")
                return
            if not (8 <= len(key) <= 63) or any(
                    ord(c) < 32 or ord(c) > 126 or c in "'\"\\" for c in key):
                messagebox.showerror(C.APP_NAME, "Wi-Fi 密码需 8-63 个可见字符，"
                                     "不能含引号/反斜杠")
                return
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")
        self.progress["value"] = 0
        self.status_var.set("准备中…")
        self.write_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.iface_cb.configure(state="disabled")

        def log_cb(msg, level="info"):
            self.q.put(("log", msg, level))

        def prog_cb(pct, label):
            self.q.put(("progress", pct, label))

        try:
            self.workflow = FlasherWorkflow(
                d["name"], log=log_cb, progress=prog_cb,
                provision_wifi=prov, ssid=ssid, wifi_key=key,
                check_updates=bool(self.check_updates_var.get()))
        except Exception as e:
            messagebox.showerror(C.APP_NAME, str(e))
            self.write_btn.configure(state="normal")
            self.stop_btn.configure(state="disabled")
            self.iface_cb.configure(state="readonly")
            return

        def work():
            assert self.workflow is not None
            try:
                self.workflow.run()
            finally:
                self.q.put(("done", self.workflow.success, self.workflow.error))

        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    def stop(self) -> None:
        if self.workflow:
            self.workflow.stop()
            self.status_var.set("正在停止…")
            self.stop_btn.configure(state="disabled")

    def _check_updates_async(self) -> None:
        if self._checking_updates:
            return
        self._checking_updates = True
        self.update_lbl.configure(text="正在检查 OpenWrt 最新固件…",
                                  foreground="#555")

        def work():
            try:
                info = latest_release_info()
                self.q.put(("update_check", info, None))
            except Exception as e:
                self.q.put(("update_check", None, str(e)))

        threading.Thread(target=work, daemon=True).start()

    def cleanup_ips(self) -> None:
        d = self._selected_iface()
        if not d:
            return
        if not self.admin:
            messagebox.showerror(C.APP_NAME, pn.elevation_hint())
            return
        t = threading.Thread(
            target=lambda: pn.AddedIPs(d["name"], lambda m, *_:
                                       self.q.put(("log", m, "info"))
                                       ).remove_all_known(),
            daemon=True)
        t.start()

    def _poll(self) -> None:
        try:
            while True:
                item = self.q.get_nowait()
                kind = item[0]
                if kind == "log":
                    self._append_log(item[1], item[2])
                elif kind == "progress":
                    pct, label = item[1], item[2]
                    self.progress["value"] = max(0, min(100, pct))
                    self.status_var.set(label)
                elif kind == "update_check":
                    self._checking_updates = False
                    info, err = item[1], item[2]
                    if info is None:
                        self.update_lbl.configure(
                            text=f"检查更新失败（将使用内置 {C.OPENWRT_VERSION}）",
                            foreground="#b00020")
                        self._append_log(f"检查 OpenWrt 新固件失败: {err}", "warn")
                    else:
                        ver = info["version"]
                        try:
                            newer = version_key(ver) > version_key(C.OPENWRT_VERSION)
                        except ValueError:
                            newer = False
                        if newer:
                            self.update_lbl.configure(
                                text=f"发现新固件 OpenWrt {ver}（写入时自动下载）",
                                foreground="#1a7f37")
                            self._append_log(
                                f"发现新 OpenWrt 固件: {C.OPENWRT_VERSION} → {ver}",
                                "success")
                        else:
                            self.update_lbl.configure(
                                text=f"OpenWrt 固件已是最新：{ver}",
                                foreground="#1a7f37")
                            self._append_log(f"OpenWrt 固件已是最新: {ver}")
                elif kind == "done":
                    success, error = item[1], item[2]
                    self.write_btn.configure(state="normal")
                    self.stop_btn.configure(state="disabled")
                    self.iface_cb.configure(state="readonly")
                    if success:
                        self.status_var.set("完成：OpenWrt 已安装，打开 http://192.168.1.1/")
                        self.progress["value"] = 100
                    else:
                        self.status_var.set("失败：" + (error or "已取消"))
                    self.workflow = None
        except queue.Empty:
            pass
        self.root.after(100, self._poll)

    def _on_close(self) -> None:
        if self.workflow:
            self.workflow.stop()
        self.root.destroy()


def main() -> None:
    if "--elevated" in sys.argv:
        sys.argv = [a for a in sys.argv if a != "--elevated"]
    if not pn.is_admin():
        if pn.try_elevate():
            return
    root = tk.Tk()
    try:
        style = ttk.Style(root)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        style.configure("Write.TButton", font=("TkDefaultFont", 11, "bold"),
                        padding=(14, 8))
    except Exception:
        pass
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
