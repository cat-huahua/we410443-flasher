"""Minimal UDP DNS responder: answers every A query with the fake gateway IP."""

from __future__ import annotations

import socket
import struct
import threading

from . import constants as C


def build_dns_response(query: bytes, answer_ip: str = C.FAKE_GW) -> bytes | None:
    if len(query) < 12:
        return None
    qdcount, = struct.unpack(">H", query[4:6])
    if qdcount < 1:
        return None
    i = 12
    labels: list[bytes] = []
    while i < len(query):
        ln = query[i]
        if ln == 0:
            i += 1
            break
        if ln & 0xC0:
            return None
        labels.append(query[i + 1:i + 1 + ln])
        i += 1 + ln
        if i > len(query):
            return None
    if i + 4 > len(query):
        return None
    qtype, qclass = struct.unpack(">HH", query[i:i + 4])
    qend = i + 4
    question = query[12:qend]
    flags_in, = struct.unpack(">H", query[2:4])
    rd = flags_in & 0x0100
    rflags = 0x8000 | 0x0400 | rd | 0x0080  # QR, AA, RD copy, RA
    if qtype == 1:  # A
        header = query[:2] + struct.pack(">HHHHH", rflags, 1, 1, 0, 0)
        answer = (
            b"\xc0\x0c"
            + struct.pack(">HHIH", 1, 1, 30, 4)
            + socket.inet_aton(answer_ip)
        )
        return header + question + answer
    # AAAA / other: NOERROR, no answer
    header = query[:2] + struct.pack(">HHHHH", rflags, 1, 0, 0, 0)
    return header + question


class DnsServer(threading.Thread):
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
            s.bind((self.bind_ip, C.DNS_PORT))
            s.settimeout(0.5)
            self._sock = s
        except OSError as e:
            self.log(f"DNS 启动失败 ({self.bind_ip}:{C.DNS_PORT}): {e}")
            return
        self.log(f"DNS 服务已启动: {self.bind_ip}:{C.DNS_PORT} (所有 A -> {self.bind_ip})")
        while not self.stop_event.is_set():
            try:
                data, addr = s.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                break
            resp = build_dns_response(data, self.bind_ip)
            if resp:
                try:
                    s.sendto(resp, addr)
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
