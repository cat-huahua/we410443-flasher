# 802.11s Mesh 最终配置示例（已脱敏）

这里是从实际稳定运行的 **R7800 根节点 + WE410443 节点** 配置脱敏得到的示例，
对应 `docs/MESH-80211S.md` / `docs/MESH-80211S.en.md` 的 802.11s 方案。
真实 SSID、密码、Mesh key、MAC、DUID、ULAN 前缀和内网网段都已替换。

## 需要替换的占位符

| 占位符 | 说明 |
| --- | --- |
| `Home24` / `Home24_5G` | 你的 2.4G / 5G AP SSID（可改成原来的家庭 SSID） |
| `CHANGE_ME_WIFI_PSK` | Wi-Fi WPA2 密码（所有 AP 一致） |
| `mesh-backhaul` | Mesh `mesh_id`（所有设备一致） |
| `CHANGE_ME_64_HEX_SAE_MESH_KEY` | SAE Mesh key，64 位 hex（`openssl rand -hex 32`，所有设备一致） |
| `02:00:00:00:00:01` | MAC 占位符；可改成设备自己的 MAC，或删除对应 `macaddr` 行 |
| `192.168.1.x` | 你的主路由网段（示例用 `192.168.1.0/24`） |

## 文件

- `r7800-wireless.conf`：R7800 根节点 `/etc/config/wireless`
  - radio0（5G ch36 VHT80）：5G AP + `mesh_backhaul` 802.11s mesh
  - radio1（2.4G ch6 HT20）：2.4G AP
- `r7800-network.conf`：R7800 `/etc/config/network`
  - `br-lan` 桥接 `lan1 lan2 lan3 lan4 wan`
  - `wan_conduit`（`option conduit 'eth1'`）——R7800 qca8k 多 CPU 桥接必需
- `r7800-firewall.conf` / `r7800-rc.local`：R7800 防火墙/启动脚本
- `node-wireless.conf`：WE410443 节点 `/etc/config/wireless`
  - radio0（2.4G ch1 HT20）：2.4G AP
  - radio1（5G ch36 VHT80）：5G AP + `mesh_backhaul` 802.11s mesh
- `node-network.conf`：WE410443 节点 `/etc/config/network`（br-lan 静态 IP）
- `node-firewall.conf` / `node-rc.local`：节点防火墙/启动脚本

不要把写有真实密码/Mesh key 的配置提交到 git；推荐使用
`python3 scripts/provision_mesh_80211s.py` 从本机文件
`~/.config/we410443-flasher/wifi.json` 生成。
