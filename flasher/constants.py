"""Shared constants for the WE410443 OpenWrt flasher."""

APP_NAME = "WE410443 OpenWrt Flasher"
APP_VERSION = "0.1.0"

# Fake WAN side of the exploit chain (PC side)
FAKE_GW = "192.168.77.1"
DEVICE_IP = "192.168.77.200"
PROBE_IP = "192.168.77.3"

# Fixed chaddr used by the vendor's KPN Mesh DHCP Detect probe (protocol constant)
PROBE_MAC = bytes.fromhex("d0052a222222")

# Post-flash OpenWrt LAN side
OPENWRT_IP = "192.168.1.1"
OPENWRT_HOST_ALIAS = "192.168.1.100"

DHCP_PORT = 67
DNS_PORT = 53
NTP_PORT = 123
ACS_PORT = 18080
FILE_PORT = 18081

# Public IPs aliased on the PC Ethernet interface so the device's WAN checks
# (ICMP echo) are answered locally without enabling NAT/forwarding.
PING_ALIASES = ("8.8.8.8", "1.1.1.1")

# TR-069 / ACS parameters that enable the vendor SSH server.
SSH_USER = "admin"
SSH_PORT = 22
ACS_SSH_PARAMS = [
    "Device.X_SINGTEL_COM_SSH.Enable",
    "Device.X_SINGTEL_COM_SSH.Port",
    "Device.X_SINGTEL_COM_SSH.Interface",
    "Device.X_SINGTEL_COM_SSH.Password",
]

# Official OpenWrt image for Arcadyan WE410443.
# These pinned values are the built-in/offline fallback; the app can check
# https://downloads.openwrt.org/.versions.json for a newer stable release.
OPENWRT_VERSION = "25.12.6"
OPENWRT_FILENAME_TEMPLATE = (
    "openwrt-{version}-ramips-mt7621-arcadyan_we410443-squashfs-sysupgrade.bin"
)
OPENWRT_FILENAME = OPENWRT_FILENAME_TEMPLATE.format(version=OPENWRT_VERSION)
OPENWRT_URL = (
    f"https://downloads.openwrt.org/releases/{OPENWRT_VERSION}/"
    f"targets/ramips/mt7621/{OPENWRT_FILENAME}"
)
OPENWRT_SHA256 = "7efd576e3bb792b849077e29454bd8455f90e8313d656853dc68e8f81917cddb"
OPENWRT_SIZE = 9241136
OPENWRT_VERSIONS_URL = "https://downloads.openwrt.org/.versions.json"
OPENWRT_RELEASES_BASE = "https://downloads.openwrt.org/releases/"

# Flash layout (vendor MTD names / offsets)
FLASH_SIZE = 32 * 1024 * 1024
MTD_ENV_OFFSET = 0x30000
MTD_ENV_SIZE = 0x10000
MTD_KERNEL_OFFSET = 0x50000
MTD_KERNEL2_OFFSET = 0x1000000

# Defaults for optional post-flash Wi-Fi AP provisioning
DEFAULT_SSID = "OpenWrt"
DEFAULT_WIFI_KEY = "openwrt1234"
