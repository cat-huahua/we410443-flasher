"""Tiny cross-platform DHCP server + parser/builder for the flasher."""

from __future__ import annotations

import select
import socket
import struct
import sys
import threading
import time

from . import constants as C

MAGIC = b"\x63\x82\x53\x63"
DHCP_DISCOVER = 1
DHCP_OFFER = 2
DHCP_REQUEST = 3
DHCP_ACK = 5
IP_BOUND_IF = 25  # macOS setsockopt(IPPROTO_IP, IP_BOUND_IF, ifindex)
SO_BINDTODEVICE = 25  # Linux SOL_SOCKET


def parse_dhcp(data: bytes) -> dict | None:
    if len(data) < 240 or data[0] != 1 or data[236:240] != MAGIC:
        return None
    xid, = struct.unpack(">I", data[4:8])
    flags, = struct.unpack(">H", data[10:12])
    ciaddr = socket.inet_ntoa(data[12:16])
    giaddr = socket.inet_ntoa(data[24:28])
    chaddr = data[28:34]
    opts: dict[int, bytes] = {}
    i = 240
    while i < len(data):
        code = data[i]
        i += 1
        if code == 0:
            continue
        if code == 255:
            break
        if i >= len(data):
            break
        ln = data[i]
        i += 1
        if i + ln > len(data):
            break
        opts[code] = data[i:i + ln]
        i += ln
    msg_type = opts[53][0] if 53 in opts and opts[53] else None
    return {
        "xid": xid,
        "flags": flags,
        "ciaddr": ciaddr,
        "giaddr": giaddr,
        "chaddr": chaddr,
        "opts": opts,
        "msg_type": msg_type,
        "vendor": opts.get(60, b""),
    }


def build_dhcp_reply(
    req: dict,
    msg_type: int,
    yiaddr: str,
    server_ip: str = C.FAKE_GW,
    lease: int = 120,
    ntp_ip: str = C.FAKE_GW,
    broadcast: str = "192.168.77.255",
) -> bytes:
    pkt = bytearray(240)
    pkt[0] = 2  # BOOTREPLY
    pkt[1] = 1  # Ethernet
    pkt[2] = 6  # hlen
    pkt[3] = 0
    pkt[4:8] = struct.pack(">I", req["xid"])
    pkt[8:10] = b"\x00\x00"
    # Reply broadcast: safest before the client has configured its address.
    pkt[10:12] = struct.pack(">H", req["flags"] | 0x8000)
    pkt[12:16] = b"\x00\x00\x00\x00"
    pkt[16:20] = socket.inet_aton(yiaddr)
    pkt[24:28] = (
        socket.inet_aton(req["giaddr"])
        if req["giaddr"] != "0.0.0.0"
        else b"\x00\x00\x00\x00"
    )
    pkt[28:34] = req["chaddr"]
    pkt[236:240] = MAGIC

    opts = bytearray()

    def add(code: int, val: bytes) -> None:
        opts.extend(bytes([code, len(val)]) + val)

    add(53, bytes([msg_type]))
    add(54, socket.inet_aton(server_ip))
    add(51, struct.pack(">I", lease))
    add(1, socket.inet_aton("255.255.255.0"))
    add(3, socket.inet_aton(server_ip))
    add(6, socket.inet_aton(server_ip))
    add(15, b"lan")
    add(28, socket.inet_aton(broadcast))
    add(42, socket.inet_aton(ntp_ip))
    add(58, struct.pack(">I", lease // 2))
    add(59, struct.pack(">I", lease * 3 // 4))
    opts.append(255)
    pkt.extend(opts)
    if len(pkt) < 300:
        pkt.extend(b"\x00" * (300 - len(pkt)))
    return bytes(pkt)


class DhcpServer(threading.Thread):
    """Minimal DHCP server bound to one interface.

    Answers the vendor's synthetic KPN probe with 192.168.77.3 and normal
    requests from the target device with 192.168.77.200.
    """

    def __init__(self, iface: str, bind_ip: str = C.FAKE_GW, log=None):
        super().__init__(daemon=True)
        self.iface = iface
        self.bind_ip = bind_ip
        self.log = log or (lambda *_: None)
        self.stop_event = threading.Event()
        self.device_event = threading.Event()  # set once the real device got ACK
        self._sock: socket.socket | None = None       # 0.0.0.0:67 (broadcast rx)
        self._local_sock: socket.socket | None = None  # bind_ip:67 (source/tx)
        self._seen: set[tuple[bytes, int]] = set()
        self._recent: dict[tuple, float] = {}

    def _log_once(self, key: tuple[bytes, int], msg: str) -> None:
        if key not in self._seen:
            self._seen.add(key)
            self.log(msg)

    def _bind_iface(self, s: socket.socket) -> None:
        if sys.platform.startswith("linux"):
            try:
                s.setsockopt(socket.SOL_SOCKET, SO_BINDTODEVICE,
                             self.iface.encode() + b"\x00")
            except OSError as e:
                self.log(f"DHCP: SO_BINDTODEVICE 失败: {e} (忽略)")
        elif sys.platform == "darwin":
            try:
                idx = socket.if_nametoindex(self.iface)
                s.setsockopt(socket.IPPROTO_IP, IP_BOUND_IF,
                             struct.pack("I", idx))
            except OSError as e:
                self.log(f"DHCP: IP_BOUND_IF 失败: {e} (忽略)")

    def _new_sock(self) -> socket.socket:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        return s

    def _make_sockets(self) -> None:
        # NOTE: SO_BINDTODEVICE/IP_BOUND_IF must NOT be set on the wildcard
        # receive socket: at least on Linux that makes the kernel drop DHCP
        # broadcasts. The wildcard socket receives on all interfaces; we
        # filter by the vendor's DHCP vendor-class / probe MAC instead.
        wildcard = self._new_sock()
        wildcard.bind(("0.0.0.0", C.DHCP_PORT))
        self._sock = wildcard
        # A second socket bound to the fake WAN IP + device binding forces
        # replies to have source IP 192.168.77.1 / port 67 and to leave via
        # the selected Ethernet interface.
        try:
            local = self._new_sock()
            self._bind_iface(local)
            local.bind((self.bind_ip, C.DHCP_PORT))
            self._local_sock = local
        except OSError as e:
            self.log(f"DHCP: 绑定 {self.bind_ip}:{C.DHCP_PORT} 失败: {e} "
                     "(使用通配 socket 源地址)")
            self._local_sock = None

    def _send_reply(self, pkt: bytes, req: dict) -> None:
        targets = [("255.255.255.255", 68), ("192.168.77.255", 68)]
        giaddr = req.get("giaddr", "0.0.0.0")
        if giaddr != "0.0.0.0":
            targets = [(giaddr, C.DHCP_PORT)]
        sock = self._local_sock or self._sock
        assert sock is not None
        for addr in targets:
            try:
                sock.sendto(pkt, addr)
            except OSError as e:
                self.log(f"DHCP: 发送到 {addr[0]}:68 失败: {e}")

    def run(self) -> None:
        try:
            self._make_sockets()
        except OSError as e:
            self.log(f"DHCP 启动失败 (端口 {C.DHCP_PORT}, 需要管理员/root): {e}")
            self.stop_event.set()
            return
        self.log(f"DHCP 服务已启动: {self.iface} -> {self.bind_ip}:{C.DHCP_PORT}")
        socks = [s for s in (self._sock, self._local_sock) if s is not None]
        while not self.stop_event.is_set():
            try:
                ready, _, _ = select.select(socks, [], [], 0.5)
            except (OSError, ValueError):
                break
            for s in ready:
                try:
                    data, addr = s.recvfrom(2048)
                except OSError:
                    continue
                req = parse_dhcp(data)
                if not req:
                    continue
                mt = req["msg_type"]
                chaddr = req["chaddr"]
                synth = chaddr == C.PROBE_MAC
                if not synth and b"Whole Home" not in req["vendor"] \
                        and b"KPN" not in req["vendor"]:
                    continue
                now = time.time()
                key = (req["xid"], chaddr, mt)
                if now - self._recent.get(key, 0.0) < 1.0:
                    continue
                self._recent[key] = now
                if len(self._recent) > 64:
                    self._recent = {k: v for k, v in self._recent.items()
                                    if now - v < 5.0}
                lease_ip = C.PROBE_IP if synth else C.DEVICE_IP
                if mt == DHCP_DISCOVER:
                    self._log_once(
                        (chaddr, mt),
                        f"DHCP DISCOVER 来自 {chaddr.hex(':')} "
                        f"(vendor={req['vendor'][:32]!r}) -> OFFER {lease_ip}",
                    )
                    self._send_reply(
                        build_dhcp_reply(req, DHCP_OFFER, lease_ip), req
                    )
                elif mt == DHCP_REQUEST:
                    self._log_once(
                        (chaddr, mt),
                        f"DHCP REQUEST 来自 {chaddr.hex(':')} -> ACK {lease_ip}",
                    )
                    self._send_reply(
                        build_dhcp_reply(req, DHCP_ACK, lease_ip), req
                    )
                    if not synth:
                        self.device_event.set()
                elif mt == 8:  # INFORM
                    self._send_reply(
                        build_dhcp_reply(req, DHCP_ACK, "0.0.0.0"), req
                    )
        self.close()

    def close(self) -> None:
        self.stop_event.set()
        for s in (self._sock, self._local_sock):
            if s is not None:
                try:
                    s.close()
                except OSError:
                    pass
        self._sock = None
        self._local_sock = None
