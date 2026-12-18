import http.client
import socket
import struct
import time
import unittest
import zlib

from flasher import constants as C
from flasher.acs import AcsServer
from flasher.dhcp import (
    MAGIC, build_dhcp_reply, parse_dhcp,
)
from flasher.dns import build_dns_response
from flasher.image import (
    ImageError, parse_env_block, patch_uboot_env, verify_sysupgrade_bytes,
)
from flasher.ntp import build_ntp_reply


def make_dhcp(msg_type, mac, vendor=b"Whole Home 02e (01/v6.02.00)",
              xid=0x12345678):
    pkt = bytearray(240)
    pkt[0] = 1
    pkt[1] = 1
    pkt[2] = 6
    pkt[4:8] = struct.pack(">I", xid)
    pkt[28:34] = mac
    pkt[236:240] = MAGIC
    opts = bytes([53, 1, msg_type, 60, len(vendor)]) + vendor
    opts += bytes([55, 3, 1, 3, 6, 255])
    pkt.extend(opts)
    pkt.extend(b"\x00" * max(0, 300 - len(pkt)))
    return bytes(pkt)


def parse_options(pkt):
    i = 240
    out = {}
    while i < len(pkt):
        code = pkt[i]
        i += 1
        if code == 0:
            continue
        if code == 255:
            break
        ln = pkt[i]
        i += 1
        out[code] = pkt[i:i + ln]
        i += ln
    return out


class DhcpTests(unittest.TestCase):
    def test_parse_and_offer_probe(self):
        mac = C.PROBE_MAC
        req = parse_dhcp(make_dhcp(1, mac))
        self.assertIsNotNone(req)
        self.assertEqual(req["chaddr"], mac)
        self.assertEqual(req["msg_type"], 1)
        self.assertEqual(req["xid"], 0x12345678)
        self.assertIn(b"Whole Home", req["vendor"])
        reply = build_dhcp_reply(req, 2, C.PROBE_IP)
        self.assertEqual(reply[0], 2)
        self.assertEqual(reply[28:34], mac)
        self.assertEqual(socket.inet_ntoa(reply[16:20]), C.PROBE_IP)
        self.assertEqual(struct.unpack(">I", reply[4:8])[0], 0x12345678)
        self.assertEqual(reply[236:240], MAGIC)
        opts = parse_options(reply)
        self.assertEqual(opts[53], b"\x02")
        self.assertEqual(socket.inet_ntoa(opts[54]), C.FAKE_GW)
        self.assertEqual(socket.inet_ntoa(opts[3]), C.FAKE_GW)
        self.assertEqual(socket.inet_ntoa(opts[6]), C.FAKE_GW)
        self.assertIn(42, opts)

    def test_request_ack(self):
        mac = bytes.fromhex("001122334455")
        req = parse_dhcp(make_dhcp(3, mac))
        self.assertEqual(req["msg_type"], 3)
        reply = build_dhcp_reply(req, 5, C.DEVICE_IP)
        self.assertEqual(socket.inet_ntoa(reply[16:20]), C.DEVICE_IP)
        self.assertEqual(parse_options(reply)[53], b"\x05")

    def test_bad_packet(self):
        self.assertIsNone(parse_dhcp(b"\x00" * 100))
        self.assertIsNone(parse_dhcp(b"\x01" * 300))


class DnsTests(unittest.TestCase):
    @staticmethod
    def _query(name, qtype):
        q = bytearray(struct.pack(">HHHHHH", 0x1234, 0x0100, 1, 0, 0, 0))
        for lab in name.split("."):
            q.append(len(lab))
            q.extend(lab.encode())
        q.append(0)
        q.extend(struct.pack(">HH", qtype, 1))
        return bytes(q)

    def test_a_answer(self):
        resp = build_dns_response(self._query("ntp5.singnet.com.sg", 1))
        self.assertIsNotNone(resp)
        ancount = struct.unpack(">H", resp[6:8])[0]
        self.assertEqual(ancount, 1)
        self.assertEqual(resp[-4:], socket.inet_aton(C.FAKE_GW))

    def test_aaaa_empty(self):
        resp = build_dns_response(self._query("example.com", 28))
        self.assertIsNotNone(resp)
        self.assertEqual(struct.unpack(">H", resp[6:8])[0], 0)


class NtpTests(unittest.TestCase):
    def test_mode4_reply(self):
        req = bytearray(48)
        req[0] = 0x23  # VN=4, mode=3
        req[40:48] = b"ABCDEFGH"
        reply = build_ntp_reply(bytes(req), now=1000.0)
        self.assertIsNotNone(reply)
        self.assertEqual(len(reply), 48)
        self.assertEqual(reply[0] & 7, 4)
        self.assertEqual(reply[24:32], b"ABCDEFGH")


class EnvTests(unittest.TestCase):
    def test_parse_patch_roundtrip(self):
        block = bytearray(0x1000)
        payload = (b"bootcmd=tftp\x00bootdelay=5\x00BootType=3\x00"
                   b"bootpartition=1\x00ethaddr=x\x00\x00")
        block[4:4 + len(payload)] = payload
        crc = zlib.crc32(block[4:]) & 0xFFFFFFFF
        block[:4] = struct.pack("<I", crc)
        mtd2 = bytes(block) + b"\xff" * 0xF000
        ok, env = parse_env_block(mtd2[:0x1000])
        self.assertTrue(ok)
        self.assertEqual(env["bootpartition"], "1")
        patched = patch_uboot_env(mtd2, {"bootpartition": "0", "BootType": "3"})
        ok2, env2 = parse_env_block(patched[:0x1000])
        self.assertTrue(ok2)
        self.assertEqual(env2["bootpartition"], "0")
        self.assertEqual(env2["BootType"], "3")
        self.assertEqual(env2["ethaddr"], "x")
        self.assertEqual(patched[0x1000:], mtd2[0x1000:])

    def test_bad_crc_refused(self):
        block = bytearray(0x1000)
        block[4:12] = b"BootType"
        with self.assertRaises(ImageError):
            patch_uboot_env(bytes(block) + b"\xff" * 0xF000,
                            {"bootpartition": "0"})


class ImageTests(unittest.TestCase):
    def test_synthetic_sysupgrade(self):
        buf = bytearray(0x440004)
        payload = b"kerneldata" * 10
        hdr = bytearray(64)
        struct.pack_into(">IIIIIIIBBBB", hdr, 0,
                         0x27051956, 0, 0, len(payload), 0x80001000,
                         0x80001000, zlib.crc32(payload) & 0xFFFFFFFF,
                         5, 5, 2, 0)
        hcrc = zlib.crc32(hdr) & 0xFFFFFFFF
        struct.pack_into(">I", hdr, 4, hcrc)
        trx_start = 0x1C
        buf[trx_start:trx_start + 64] = hdr
        buf[trx_start + 64:trx_start + 64 + len(payload)] = payload
        decl = trx_start + 64 + len(payload)
        buf[0:4] = b"]Cot"
        struct.pack_into("<I", buf, 4, decl)
        struct.pack_into("<I", buf, 8, 0)
        struct.pack_into("<I", buf, 16, 0x1C)
        raw_crc = (zlib.crc32(bytes(buf[12:decl])) ^ 0xFFFFFFFF) & 0xFFFFFFFF
        struct.pack_into("<I", buf, 8, raw_crc)
        buf[0x440000:0x440004] = b"hsqs"
        info = verify_sysupgrade_bytes(bytes(buf))
        self.assertEqual(info["uimage"]["size"], len(payload))

    def test_bad_trx_crc(self):
        buf = bytearray(0x440004)
        buf[0:4] = b"]Cot"
        struct.pack_into("<I", buf, 4, 0xC0)
        struct.pack_into("<I", buf, 16, 0x1C)
        buf[0x440000:0x440004] = b"hsqs"
        with self.assertRaises(ImageError):
            verify_sysupgrade_bytes(bytes(buf))


class AcsTests(unittest.TestCase):
    def test_session(self):
        srv = AcsServer("127.0.0.1", 0, "Secr3tPassw0rd")
        srv.start()
        for _ in range(50):
            if srv.actual_port:
                break
            time.sleep(0.05)
        self.assertTrue(srv.actual_port)
        port = srv.actual_port

        def post(body: bytes) -> bytes:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("POST", "/acs", body=body,
                         headers={"Content-Type": "text/xml",
                                  "Content-Length": str(len(body))})
            r = conn.getresponse()
            data = r.read()
            conn.close()
            return data

        try:
            r = post(b"<soap:Envelope><cwmp:Inform><cwmp:ID>1</cwmp:ID>"
                     b"</cwmp:Inform></soap:Envelope>")
            self.assertIn(b"InformResponse", r)
            r = post(b"")
            self.assertIn(b"GetParameterValues", r)
            pv = b"".join(
                b"<ParameterValueStruct><Name>" + n.encode() +
                b"</Name><Value xsi:type=\"xsd:string\">x</Value>"
                b"</ParameterValueStruct>"
                for n in C.ACS_SSH_PARAMS
            )
            r = post(b"<cwmp:GetParameterValuesResponse>" + pv +
                     b"</cwmp:GetParameterValuesResponse>")
            self.assertIn(b"SetParameterValues", r)
            self.assertIn(b"Secr3tPassw0rd", r)
            r = post(b"<cwmp:SetParameterValuesResponse><Status>0</Status>"
                     b"</cwmp:SetParameterValuesResponse>")
            self.assertTrue(srv.done_event.wait(1))
        finally:
            srv.close()
            srv.join(timeout=2)


class ReleaseCheckTests(unittest.TestCase):
    def test_version_key(self):
        from flasher.image import version_key
        self.assertEqual(version_key("25.12.6"), (25, 12, 6))
        self.assertGreater(version_key("25.12.10"), version_key("25.12.6"))
        with self.assertRaises(ValueError):
            version_key("25.12.6-rc1")

    def test_latest_release_info_pinned(self):
        from unittest import mock
        import flasher.image as I
        with mock.patch.object(
            I, "_http_read",
            lambda url, timeout=15.0, method="GET":
                (b'{"stable_version":"25.12.6"}', {}),
        ):
            info = I.latest_release_info()
        self.assertEqual(info["version"], C.OPENWRT_VERSION)
        self.assertEqual(info["sha256"], C.OPENWRT_SHA256)
        self.assertEqual(info["size"], C.OPENWRT_SIZE)

    def test_latest_release_info_newer(self):
        from unittest import mock
        import flasher.image as I
        name = (
            "openwrt-25.12.7-ramips-mt7621-arcadyan_we410443-"
            "squashfs-sysupgrade.bin"
        )
        sha = "ab" * 32

        def fake(url, timeout=15.0, method="GET"):
            if url.endswith(".versions.json"):
                return b'{"stable_version":"25.12.7"}', {}
            if url.endswith("sha256sums"):
                return (f"{sha} *{name}\n").encode(), {}
            if method == "HEAD":
                return b"", {"Content-Length": "9300000"}
            raise AssertionError(url)

        with mock.patch.object(I, "_http_read", fake):
            info = I.latest_release_info()
        self.assertEqual(info["version"], "25.12.7")
        self.assertEqual(info["filename"], name)
        self.assertEqual(info["sha256"], sha)
        self.assertEqual(info["size"], 9300000)
        self.assertIn("/releases/25.12.7/targets/ramips/mt7621/", info["url"])

    def test_latest_release_info_missing_hash_fails(self):
        from unittest import mock
        import flasher.image as I

        def fake(url, timeout=15.0, method="GET"):
            if url.endswith(".versions.json"):
                return b'{"stable_version":"25.12.7"}', {}
            return b"0000 *other.bin\n", {}

        with mock.patch.object(I, "_http_read", fake):
            with self.assertRaises(ImageError):
                I.latest_release_info()


if __name__ == "__main__":
    unittest.main()
