"""Minimal UDP NTP server (mode 4 reply) for the fake WAN."""

from __future__ import annotations

import socket
import struct
import threading
import time

from . import constants as C

EPOCH = 2208988800


def build_ntp_reply(request: bytes, now: float | None = None) -> bytes | None:
    if len(request) < 48:
        return None
    mode = request[0] & 7
    if mode != 3:
        return None
    now = time.time() if now is None else now
    sec = int(now) + EPOCH
    frac = int((now - int(now)) * (1 << 32))
    ref_sec = sec - 1
    pkt = bytearray(48)
    pkt[0] = (0 << 6) | (4 << 3) | 4  # LI=0 VN=4 Mode=4
    pkt[1] = 2  # stratum
    pkt[2] = 4  # poll
    pkt[3] = 0xEC
    struct.pack_into("!I", pkt, 4, 0)
    struct.pack_into("!I", pkt, 8, 0)
    struct.pack_into("!I", pkt, 12, 0x4C4F434C)  # 'LOCL'
    struct.pack_into("!II", pkt, 16, ref_sec, 0)
    pkt[24:32] = request[40:48]  # origin = client transmit timestamp
    struct.pack_into("!II", pkt, 32, sec, frac)
    struct.pack_into("!II", pkt, 40, sec, frac)
    return bytes(pkt)


class NtpServer(threading.Thread):
    def __init__(self, bind_ip: str = C.FAKE_GW, log=None):
        super().__init__(daemon=True)
        self.bind_ip = bind_ip
        self.log = log or (lambda *_: None)
        self.stop_event = threading.Event()
        self._sock: socket.socket | None = None

    def run(self) -> None:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind((self.bind_ip, C.NTP_PORT))
            s.settimeout(0.5)
            self._sock = s
        except OSError as e:
            self.log(f"NTP 启动失败 ({self.bind_ip}:{C.NTP_PORT}): {e}")
            return
        self.log(f"NTP 服务已启动: {self.bind_ip}:{C.NTP_PORT}")
        while not self.stop_event.is_set():
            try:
                data, addr = s.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                break
            reply = build_ntp_reply(data)
            if reply:
                try:
                    s.sendto(reply, addr)
                except OSError:
                    pass
        self.close()

    def close(self) -> None:
        self.stop_event.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
