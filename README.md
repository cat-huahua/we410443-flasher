# WE410443 OpenWrt Flasher

一个跨平台（Windows / Linux / macOS）的图形化工具：**把 Singtel / Arcadyan
WE410443-ST 灭霸（mesh extender）从原厂固件自动刷成 OpenWrt**。

**只用于你自己的设备。** 这个工具会在本地模拟 DHCP/DNS/NTP/TR-069 环境，
利用原厂固件的未认证配置接口开启 SSH，然后写入 OpenWrt。请勿用于他人的设备
或网络。

> English: [README.en.md](README.en.md)  
> 附录：Python 刷机包详细说明见 [docs/PY-PACK-ANNEX.md](docs/PY-PACK-ANNEX.md)
> ([English](docs/PY-PACK-ANNEX.en.md))；命令行脚本见
> [scripts/README.md](scripts/README.md)。

## 它能做什么（一键流程）

打开程序 → 用网线连接电脑以太网口和设备 LAN 口 → 设备用**原厂固件**开机 →
点 **“写入 OpenWrt”**。工具会自动：

1. 给所选网卡临时添加 `192.168.77.1/24`、`8.8.8.8/32`、`1.1.1.1/32`、
   `192.168.1.100/24`；
2. 启动本地假 DHCP / DNS / NTP / TR-069 ACS / HTTP 文件服务；
3. 等设备拿到 `192.168.77.200`，POST 设备的 `set_tr69.cgi` 把 ACS 指向本机；
4. 通过假 ACS 下发 `X_SINGTEL_COM_SSH`（Enable=1, Port=22, Interface=WAN,
   随机密码）开启 SSH；
5. SSH 登录为 root，校验设备型号、分区、原厂固件和工具；
6. 如果设备正在 bank A 运行（`bootpartition=0`），先安全切到 bank B 再继续；
7. 通过 SSH 分块备份整片 32 MiB flash 到
   `~/we410443-backups/we410443_backup_YYYYmmdd-HHMMSS.bin`；
8. 先检查 `downloads.openwrt.org` 最新稳定版（程序启动时也会自动检查并
   显示“已是最新”/“发现新固件”；离线/检查失败时回退到内置 25.12.6），
   下载对应官方 sysupgrade 镜像并做 SHA-256 与大小校验（也可把镜像放到
   程序目录的 `images/` 下离线使用），校验 TRX/uImage CRC；
9. 用 `flashcp` 写 `/dev/mtd4`（bank A），回读 md5 校验；
10. 生成并写入 `bootpartition=0`、`BootType=3` 的 U-Boot env（CRC 重算），
    回读校验；
11. `sync` + `reboot`，等待 OpenWrt 在 `http://192.168.1.1/` 上线；
12. 可选：用 OpenWrt 默认空密码 SSH 进去，自动开启 2.4G + 5G Wi-Fi AP
    （WPA2-PSK，SSID/密码在界面里填，默认 `OpenWrt` / `openwrt1234`），并把
    这份 Wi-Fi 配置保存为“刷机默认值”。之后**长按 reset 键约 5 秒**会恢复
    这次设置的 Wi-Fi（像原厂恢复默认 Wi-Fi），短按 reset 仍是重启；要彻底
    清空 OpenWrt 全部配置需在 LuCI/SSH 里执行 `firstboot`。

成功后保留 `192.168.1.100/24`，浏览器打开 **http://192.168.1.1/** 即可进
LuCI（root 初始空密码，请尽快在 System → Administration → Router Password
或 SSH `passwd` 设置密码）。

## 使用提示

- **设备必须是原厂固件且能正常启动**（红灯/黄灯/紫灯都可以）。如果 30 秒没
  反应：**拔插网线 / 按一下 WPS / 重启设备**（原厂在以太网 link-up 时才发
  KPN 探测）。
- **Windows**：直接运行 exe，会弹出 UAC 请求管理员权限。
- **Linux**：需要 root（绑定 67/53/123 和改 IP）。终端运行
  `sudo ./WE410443-Flasher`，或从脚本运行 `sudo python3 app.py`；部分桌面
  环境会自动用 `pkexec` 提权。
- **macOS**：需从终端运行：
  `sudo /Applications/WE410443-Flasher.app/Contents/MacOS/WE410443-Flasher`
  （或 `sudo python3 app.py`）。
- 程序退出/取消时会移除自己添加的 `192.168.77.1`、`8.8.8.8`、`1.1.1.1`；
  刷写成功会保留 `192.168.1.100` 方便访问 LuCI（“清理本机临时 IP”按钮可删掉）。
- 备份文件默认保存在用户主目录的 `we410443-backups/`。

## ⚠️ 关于原厂 fallback

官方 OpenWrt 镜像的 `rootfs` 分区（`0x490000..0x1fb0000`）覆盖了原厂 bank B
（`0x1000000..0x1fa0000`）。**OpenWrt 首次启动格式化 overlay 时会擦掉原厂
bank B**，所以刷完后 flash 上没有原厂双系统 fallback，恢复只能靠本工具事先
保存的 32 MiB 整片备份（或 SPI/UART 重刷）。工具会在刷写前强制备份。

## ✅ 状态：全部完成并固化（2026-12-21）

802.11s Mesh 方案已在 **R7800 + 3× WE410443** 上完成部署、测试并固化：

- **全部硬件射频同时工作**：每台设备 5G radio = `5G AP + 802.11s SAE mesh`，
  2.4G radio = `2.4G AP`；所有接口桥接进 `br-lan`，无 relayd / 无 STA 上行
- **Mesh 拓扑验证通过**：4 台设备两两 `mesh plink: ESTAB`，5G 链路
  585–1560 Mbps
- **全部 8 个 AP 验证通过**（4 台设备 × 5G/2.4G）：逐一二层客户端测试
  DHCP、DNS、HTTP、局域网访问全部正常
- **ESP32 / 2.4G-only 设备可用**：所有 2.4G AP 为 `802.11b/g/n HT20`、
  WPA2-PSK / CCMP、PMF 关闭、SSID 正常广播，信道 1/6，已有 2.4G 客户端
  在线
- **配置已固化**：标准配置以 `scripts/provision_mesh_80211s.py` 和
  `docs/MESH-80211S.md` / `.en.md` 为准；真实 SSID/密码/Mesh key 只在本地
  配置文件，不进入 git
- 注意：AP 和 mesh 共用同一 5G radio，改配置后建议完整重启（或 R7800 单独
  重启 radio0），不要只做 `wifi reload`

## 推荐方案：802.11s 无线 Mesh（所有射频同时 AP + Mesh）

比 relayd 更简单干净的纯二层 Mesh：R7800（OpenWrt 根节点）和所有 WE410443
节点的 5G 射频**同时**跑 `5G AP + 802.11s mesh`，2.4G 射频跑 `2.4G AP`；全部
接口桥接进同一个 `br-lan`，不用 relayd / STA 上行。所有节点都广播 2.4G 和
5G 两个 SSID，客户端连任意节点都能通过主路由拿 DHCP/DNS/NAT。

详细拓扑、根节点和节点配置命令见：
[docs/MESH-80211S.md](docs/MESH-80211S.md) (English:
[docs/MESH-80211S.en.md](docs/MESH-80211S.en.md))。

```sh
# WE410443 节点（R7800 根节点用 --role root，见文档）
python3 scripts/provision_mesh_80211s.py --role node \
  --host 192.168.1.1 --lan-ip 192.168.1.25/24 --gateway 192.168.1.1 \
  --ssid MyHome --ssid5g MyHome_5G --key 'wifi-password' \
  --mesh-id mesh-backhaul --mesh-key '<same-mesh-key>'
```

## 备选方案：把新设备接入家里的 Wi-Fi/路由器（relayd 同网段中继）

### 一键刷机 + mesh（flashing pack）

原厂固件设备用网线接电脑 LAN 口，然后一条命令完成“刷 OpenWrt + 配置 mesh”：

```sh
sudo python3 scripts/flash_and_provision.py --ip 192.168.1.20
# 可选：--iface enx... --ssid ... --ssid5g ... --key ... --hostname ... --image ...
```

脚本会先跑完整刷写流程（备份整片 flash、校验并写入 OpenWrt），成功后自动调用
下面的 `provision_mesh_node.py` 配好 2.4G STA 上行 + 双频 AP + relayd 同网段
中继；跑完按提示把打印出的 STA MAC 绑定到主路由的 `--ip`（如 `192.168.1.20`），
重启后即作为 mesh 节点工作。SSID/密码默认同样读取
`~/.config/we410443-flasher/wifi.json`。

### 已刷 OpenWrt 后再配置（单独运行）

刷好 OpenWrt 的下一台 WE410443 用网线接到电脑 LAN 口（默认 `192.168.1.1`），
然后运行：

```sh
python3 scripts/provision_mesh_node.py --ip 192.168.1.20
# 可选：--host 192.168.1.1 --ssid ... --ssid5g ... --key ... --hostname ...
```

脚本会：配置 2.4G AP（ch1，同 SSID/密码）+ 2.4G STA 上行（固定连华为 2.4G
BSSID（可选 `--uplink-bssid aa:bb:cc:dd:ee:ff`；不指定则不固定，穿墙好）+ 5G AP（ch36，同 SSID）+ 禁用 5G STA → 等设备
联网 → 安装并启用 `relayd`、`ip-full`（`lan`+`wwan`，无 NAT 同网段中继）→ 设
`arp_ignore=0`（all/default/br-lan/phy0-sta0）和 `ip rule ... lookup 16800 pref 3`，
让连在该节点 AP 后面的客户端也能访问管理 IP（例如 DNS 3.20）与 br-lan → 把
**br-lan** 设为 `--brlan-ip`（默认由 `--ip` 推出来：`.20` → `192.168.1.201`，
`.21` → `192.168.1.211`；br-lan 上 DHCP 关闭，所有接口都在 `192.168.1.0/24`）→
保存 Wi-Fi 默认值和 reset 键恢复脚本 → 设 root 密码 = Wi-Fi 密码 → 重启。管理 IP
`--ip` 由华为静态绑定给 STA MAC（脚本会打印 LAN MAC 和推导出的 STA MAC，需在
华为 3.1 上把 `.20/.21` 绑到这个 STA MAC）。默认 SSID/密码从
`~/.config/we410443-flasher/wifi.json` 读取（`--no-root-password` 可跳过改密码）。
之后它在华为/主路由 Wi-Fi 覆盖
范围内即可作为同网段 mesh 节点工作（客户端拿主路由 DHCP 的 192.168.1.x）。

## 从源码运行 / 构建

需要 Python 3.10+（装了 Tk）。

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
python3 app.py                     # 运行 GUI（Linux/macOS 加 sudo）
python3 -m unittest discover -s tests -v   # 跑单元测试

# 打包单文件可执行程序
pyinstaller --noconfirm --clean --onefile --windowed --name WE410443-Flasher app.py
# Windows 额外加 --uac-admin
```

仓库自带 GitHub Actions（`.github/workflows/build.yml`）：push/手动触发后，
在 Actions 页面下载三个平台的 artifact（Windows x64 / Linux x86_64 /
macOS）。

## 文件结构

- `app.py` — Tkinter GUI 入口（可在本机 `~/.config/we410443-flasher/wifi.json`
  或程序目录 `local_wifi.json` 放 `{"ssid": "...", "key": "..."}` 作为默认
  SSID/密码；该文件不进 git）
- `flasher/dhcp.py`, `dns.py`, `ntp.py`, `acs.py`, `httpfiles.py` — 本地假服务
- `flasher/platform_net.py` — 跨平台网卡/IP 辅助与提权
- `flasher/sshdev.py` — Paramiko SSH（兼容原厂旧 dropbear 算法）
- `flasher/image.py` — OpenWrt 镜像下载/校验、U-Boot env 修补
- `flasher/workflow.py` — 完整刷写流程
- `scripts/flash_and_provision.py` — 一键刷机 + mesh 配网 CLI（flashing pack）
- `scripts/provision_mesh_node.py` — relayd mesh 节点配网（备选）
- `scripts/provision_mesh_80211s.py` — 802.11s Mesh（5G AP+Mesh、2.4G AP）配网
- `examples/mesh-80211s/` — 脱敏后的 R7800 + 节点最终配置示例
- `scripts/README.md` — 脚本中英文使用说明
- `tests/` — 单元测试（DHCP/DNS/NTP/ACS/env/镜像校验）
- `docs/PY-PACK-ANNEX.md` / `docs/PY-PACK-ANNEX.en.md` — Python 刷机包附录（中/英）

## 文档

- [English README](README.en.md)
- [802.11s Mesh 方案（中文）](docs/MESH-80211S.md)
- [802.11s Mesh plan (English)](docs/MESH-80211S.en.md)
- [Python 刷机包附录（中文）](docs/PY-PACK-ANNEX.md)
- [Python pack appendix (English)](docs/PY-PACK-ANNEX.en.md)
- [scripts 使用说明](scripts/README.md)

## 许可

MIT（见 `LICENSE`）。使用的依赖：Paramiko（LGPL）、psutil（BSD）、Tk。
