# 附录：Python 刷机包（flashing pack）说明

本附录说明本仓库 Python 实现的结构与流程：GUI 刷写器、假网络服务、镜像校验、
mesh 配网脚本之间如何配合，以及已经踩过并修掉的设备/系统坑。

## 1. 总览

三个入口：

| 入口 | 用途 |
| --- | --- |
| `app.py` | Tkinter GUI：选有线网卡，点“写入 OpenWrt”，看日志/进度 |
| `scripts/flash_and_provision.py` | 一键命令行刷机包：刷 OpenWrt **并**配置为同网段 relayd mesh 节点 |
| `scripts/provision_mesh_node.py` | 单独的 mesh 配网脚本（设备已刷好 OpenWrt，LAN 为 `192.168.1.1`） |

核心逻辑集中在 `flasher/` 包，GUI 与 CLI 共用同一套已验证流程。

## 2. 文件/模块说明

| 文件 | 作用 |
| --- | --- |
| `flasher/constants.py` | 假网络地址（`192.168.77.0/24`，设备 `192.168.77.200`）、端口（DHCP 67 / DNS 53 / NTP 123 / ACS 18080 / HTTP 18081）、OpenWrt 版本/URL/sha256、flash 布局、默认 Wi-Fi 值 |
| `flasher/platform_net.py` | 跨平台网卡列表、临时 IP 增删、`AddedIPs` 清理、权限检查；Linux 下临时让 NetworkManager 释放网卡/恢复管理 |
| `flasher/dhcp.py` | 绑定在刷机网卡上的极简 DHCP 服务。对原厂合成探测（`chaddr d0:05:2a:22:22:22`，vendor class `KPN Mesh DHCP Detect`）回 `192.168.77.3`；对原厂真实 DHCP 请求（vendor 含 `Whole Home` / `KPN`）回 `192.168.77.200`，网关/DNS/NTP 均 `192.168.77.1` |
| `flasher/dns.py` | `192.168.77.1:53` 假 DNS，A 记录一律回 `192.168.77.1` |
| `flasher/ntp.py` | `192.168.77.1:123` 假 NTP，过原厂时钟检查 |
| `flasher/acs.py` | 假 TR-069 ACS（`/acs`）：收到 `Inform` 后发 `GetParameterValues` 查询 `Device.X_SINGTEL_COM_SSH.*`，再 `SetParameterValues` 设置 `Enable=1`、`Port=22`、`Interface=WAN`、随机 16 位密码，等待 `SetParameterValuesResponse Status=0` |
| `flasher/httpfiles.py` | `192.168.77.1:18081` 小 HTTP 文件服务，供设备 `wget` 下载 env/镜像 |
| `flasher/image.py` | 查 `downloads.openwrt.org/.versions.json` + `sha256sums`、下载/缓存/本地镜像选择、SHA-256/大小校验、Arcadyan `]Cot` TRX 与 uImage CRC 校验、squashfs magic 检查、U-Boot env CRC 解析/修补（`BootType`/`bootpartition`）、整片备份结构验证 |
| `flasher/sshdev.py` | Paramiko SSH 封装，兼容原厂旧 dropbear 算法，带超时/重试/端口探测 |
| `flasher/workflow.py` | `FlasherWorkflow` 全部流程：配 IP、起服务、等设备、POST `set_tr69.cgi`、SSH 登录、设备检查、切 bank B、备份 32 MiB flash、`flashcp` 写 mtd4 并回读、修补/写入/回读 U-Boot env、重启、等 OpenWrt、可选 Wi-Fi 配置 + `/etc/wireless.factory` + reset 脚本、清理 |
| `scripts/provision_mesh_node.py` | 通过 SSH 配 relayd mesh（2.4G STA 上行 + 2.4G/5G AP、relayd、br-lan IP 规则、`arp_ignore`、返回 `ip rule`、root 密码、wireless factory/reset 脚本） |
| `scripts/flash_and_provision.py` | 以 `provision_wifi=False`、`restore_interface=False` 跑 `FlasherWorkflow`，成功后调用 `provision_mesh_node.main()`，`finally` 里恢复 NetworkManager |
| `tests/test_core.py` | 单元测试：DHCP 编解码、DNS/NTP、ACS XML、TRX/uImage/env 校验、版本比较与发布检查 |

## 3. 刷写流程（线协议）

1. 电脑给刷机网卡加 `192.168.77.1/24`、`8.8.8.8/32`、`1.1.1.1/32`、`192.168.1.100/24`（Linux 下先让 NetworkManager 暂时不管理该网卡）。
2. 原厂设备以太网 link-up 后发送：
   - 合成 KPN 探测（`KPN Mesh DHCP Detect`，固定探测 MAC）→ 回 `192.168.77.3`，满足原厂上游检测；
   - 原厂 DHCP `DISCOVER`（vendor class `Whole Home ...` 或 `KPN ...`）→ 回 `192.168.77.200`，网关/DNS/NTP `192.168.77.1`，租期 120 秒。
3. 对 `https://192.168.77.200/cgi-bin/set_tr69.cgi` POST（原厂未认证 CGI），`url_value=http://192.168.77.1:18080/acs`。
4. 原厂 TR-069 客户端连假 ACS；ACS 读 `Device.X_SINGTEL_COM_SSH.Enable/Port/Interface/Password` 并改为 `1 / 22 / WAN / <随机密码>`，返回 Status=0 结束会话。
5. SSH 在 `192.168.77.200:22` 开放；以 `admin` 登录（原厂 root shell），检查 `/proc/mtd` 分区名/大小、原厂固件标志（无 `/etc/openwrt_release`，有 `/usr/sbin/flashcp`）和工具（`flashcp wget uboot_env dd md5sum` 逐个检查，因为 BusyBox `command -v` 只认第一个参数）。
6. 若 `bootpartition != 1`，先读 `/dev/mtd2`，改 `BootType=3`、`bootpartition=1` 写回并重启到 bank B 再重连。
7. 整片备份：通过 SSH 分 32×1 MiB 读 `/dev/mtd0`，存到 `~/we410443-backups/we410443_backup_YYYYmmdd-HHMMSS.bin`，并做 env CRC / bank A/B TRX 结构校验。
8. 镜像检查：`.versions.json` → stable 版本 → `sha256sums` → HEAD 大小；本地 `WE410443_IMAGE` / `images/` / 缓存必须 SHA-256 匹配；TRX/uImage CRC 和 `0x440000` 的 `hsqs` 必须有效。
9. 设备 `wget` 下载到 `/tmp/ow.bin`（经假 HTTP 服务，md5 + 大小校验）；`flashcp /tmp/ow.bin /dev/mtd4`；回读 md5。
10. 修补 U-Boot env 为 `bootpartition=0`、`BootType=3`；`flashcp` 写 `/dev/mtd2`；回读（`uboot_env --get`）并校验 md5。
11. `sync; reboot`；轮询 `http://192.168.1.1/` 直到 OpenWrt 上线。
12. 可选 Wi-Fi 配置（GUI/默认）：SSH `root@192.168.1.1`（初始空密码），设置双频 SSID/PSK，保存 `/etc/wireless.factory`（0600），用 heredoc 写 `/etc/rc.button/reset`（OpenWrt BusyBox 没有 `base64`）。

### reset 键语义

- 短按：重启。
- 长按（≥ 5 秒，且 `/overlay` 已挂载、`/etc/wireless.factory` 存在）：拷回 `/etc/wireless.factory` 到 `/etc/config/wireless`，`wifi reload` 并重启。
- 这恢复的是**刷机时设置的 Wi-Fi**（类似原厂恢复默认 Wi-Fi），**不会**清 OpenWrt overlay；要彻底重置需在 LuCI/SSH 执行 `firstboot`。

## 4. Mesh 配网（`provision_mesh_node.py`）

Phase 1（仍处于 `192.168.1.1`）：
- `radio0` ch1 HT20 country SG：2.4G AP（同 SSID/PSK）+ 2.4G STA（`sta_radio0`，`wwan`），可选固定连主路由 2.4G BSSID（`--uplink-bssid`，不指定则不固定）；STA MAC 由 LAN MAC 确定性派生（本地管理位 + 末字节 +2），便于提前在主路由做静态绑定；
- `radio1` ch36 VHT80：5G AP（默认 `<ssid>_5G`）；5G STA 禁用；
- `wwan` DHCP，DNS `8.8.8.8`/`8.8.4.4`（Google DNS）；LAN DHCP 关闭（`ignore=1`，dhcpv4/dhcpv6/ra/ndp disabled）；`wwan` 放入 lan firewall zone（无 NAT）；时区 `SGT-8`，NTP 走 `wwan`；
- 等设备能经 2.4G 上行 ping 通 `8.8.8.8`；
- 安装 `relayd`、`luci-proto-relay`、`ip-full`。

Phase 2：
- `lan` 设为静态 `--brlan-ip`（默认由 `--ip` 推：`.20 → 192.168.1.201`，`.21 → 192.168.1.211`），无 gateway/DNS；
- `network.relay` proto `relay`，network `lan` + `wwan`，`forward_dhcp=1`、`forward_bcast=1`；启用 relayd；
- **AP 客户端可达修复**：OpenWrt 每接口默认 `arp_ignore=1`，Linux 取 `max(all, iface)`，只设 `all=0` 仍会导致 AP 客户端 ARP 不到 `wwan` 管理 IP。脚本把 `net.ipv4.conf.{all,default,br-lan,phy0-sta0}.arp_ignore=0` 写入 `/etc/sysctl.conf`（net hotplug `00-sysctl` 会在接口出现时按接口名重放）。BusyBox `ip` 不认表 16800（报 invalid argument '16800' to 'table'），所以装 `ip-full`，并在 `/etc/rc.local` 加：
  ```sh
  ip rule add from <管理IP> lookup 16800 pref 3 2>/dev/null
  ip rule add from <brlan-ip> lookup 16800 pref 3 2>/dev/null
  ```
  relayd 把 AP 后面客户端的主机路由放在表 16800；这些规则让管理 IP 发出的本地回复（DNS/SSH）从 `br-lan` 回去。规则在 relayd 重启和重启系统后都保留（`/etc/rc.local`）。
- root 密码 = Wi-Fi 密码；保存 `/etc/wireless.factory`；写入 reset 键脚本；安装 LED 状态脚本（`/usr/sbin/led-status.sh` + `/etc/init.d/led-status`：外网通=蓝、仅网关通=黄、都不通=红，`/tmp/led-force` 可强制）；重启；打印 LAN MAC 和派生 STA MAC 供主路由静态绑定。

### 为什么 relayd 用表 16800 / 16801

OpenWrt `relayd` 使用两张策略路由表：表 16800 放 AP 后面下游客户端的主机路由（`dev br-lan`），表 16801 放经 STA 接口的上游路由/default。pref 2 的规则按入接口（`br-lan` / STA）选表。本机自身发出的流量（源为管理 IP）走 `main` 表，而在 main 表里 `192.168.1.0/24 dev phy0-sta0` 可能挡住 `dev br-lan`，所以需要本包加 pref 3 的规则。

## 5. 已处理的系统/设备坑

- **Linux NetworkManager 抢网卡**：原厂设备拿到 `192.168.77.200` 租约后可能关掉自己的 LAN DHCP；NetworkManager 掉租约后重连会清掉刷写器加的静态 IP（`192.168.77.1` 等），出现 “Network is unreachable”。`platform_net.nm_unmanage_iface()` 会先执行 `nmcli device set <iface> managed no`，清理时恢复（CLI 刷机包在 mesh 配网结束后恢复）。不要用 `ip link set down/up` 折腾 USB 网卡（可能卡死）。
- **BusyBox `ip` 表号限制**：BusyBox `ip` 不认 16800，要先装 `ip-full` 才能操作 relayd 规则。
- **BusyBox `command -v`**：多参数只检查第一个，要用 shell 循环逐个检查。
- **BusyBox `base64`**：OpenWrt 没有，写 `/etc/rc.button/reset` 必须用 heredoc。
- **原厂 A/B bank**：OpenWrt 写入 bank A（`/dev/mtd4`），设 `bootpartition=0` 启动；首次启动格式化 overlay 会覆盖原厂 bank B，所以必须保留 32 MiB 整片备份。
- **不要整板 CH341A 供电**：会过热损坏；除非有 SPI/UART 条件，优先走本网络刷写路径。

## 6. 本地文件与密钥

- `~/.config/we410443-flasher/wifi.json`（`{"ssid": "...", "key": "..."}`）或程序目录 `local_wifi.json` 提供默认 SSID/密码；均不入 git、不随仓库分发。
- CLI 可用 `--ssid`、`--key`、`--ssid5g` 覆盖。
- 运行备份在 `~/we410443-backups/`；刷机日志含 MAC/IP，请自行保管。

## 7. 排错

| 现象 | 原因 / 处理 |
| --- | --- |
| 一直等 DHCP 探测 | 拔插网线 / 按 WPS / 重启设备；确认网线接在设备 LAN 口；确认 NetworkManager 没在清 IP |
| `set_tr69.cgi` 超时 | 确认网卡上有 `192.168.77.1`；重试；设备拿到 DHCP 后 HTTPS 可能需几秒才起 |
| `env 回读不符` | 旧版 `_get_env` 返回 bytes；已修为 UTF-8 解码 |
| `设备缺少必要工具` | 原厂 BusyBox `command -v` 多参数问题；已修 |
| 等 OpenWrt 超时 | 首次启动格式化 overlay 可等 5 分钟；检查 `192.168.1.1`、回读 md5 |
| AP 客户端访问不了管理 DNS/IP | 设每接口 `arp_ignore=0`、装 `ip-full` 并加 `ip rule ... lookup 16800 pref 3` |

## 8. 安全提醒

仅用于自己的设备。刷机后原厂固件被改动（开 SSH、改 U-Boot env、写 bank A），且 OpenWrt overlay 会覆盖 bank B，flash 内不再有原厂 fallback；请务必保留刷机前的 32 MiB 整片备份。
