"""Fake TR-069 ACS server that enables the vendor SSH server."""

from __future__ import annotations

import re
import socketserver
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from xml.sax.saxutils import escape

from . import constants as C

SOAP_NS = "urn:dslforum-org:cwmp-1-2"


def _envelope(body: str, cid: str) -> bytes:
    return (
        '<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/" '
        f'xmlns:cwmp="{SOAP_NS}">'
        f"<soap:Header><cwmp:ID>{escape(cid)}</cwmp:ID></soap:Header>"
        f"<soap:Body>{body}</soap:Body></soap:Envelope>"
    ).encode()


def get_values_xml(names: list[str] | None = None) -> str:
    names = names or C.ACS_SSH_PARAMS
    s = "".join(f"<Name>{escape(n)}</Name>" for n in names)
    return (
        '<cwmp:GetParameterValues><ParameterNames '
        f'SOAP-ENC:arrayType="xsd:string[{len(names)}]" '
        'xmlns:SOAP-ENC="http://schemas.xmlsoap.org/soap/encoding/" '
        'xmlns:xsd="http://www.w3.org/2001/XMLSchema">'
        f"{s}</ParameterNames></cwmp:GetParameterValues>"
    )


def set_values_xml(pairs: list[tuple[str, str, str]]) -> str:
    s = ""
    for n, _t, v in pairs:
        s += (
            "<ParameterValueStruct><Name>"
            + escape(n)
            + '</Name><Value xsi:type="xsd:string">'
            + escape(v)
            + "</Value></ParameterValueStruct>"
        )
    return (
        '<cwmp:SetParameterValues><ParameterList '
        f'SOAP-ENC:arrayType="cwmp:ParameterValueStruct[{len(pairs)}]" '
        'xmlns:SOAP-ENC="http://schemas.xmlsoap.org/soap/encoding/" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
        'xmlns:xsd="http://www.w3.org/2001/XMLSchema">'
        f"{s}</ParameterList><ParameterKey></ParameterKey></cwmp:SetParameterValues>"
    )


class _FastHTTPServer(HTTPServer):
    """Skip HTTPServer.server_bind()'s socket.getfqdn() call (slow on macOS)."""

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = host
        self.server_port = port


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ACS/1.0"

    def log_message(self, *args):  # silence default stderr logging
        pass

    def _send(self, body: bytes = b"") -> None:
        self.send_response(200)
        if body:
            self.send_header("Content-Type", "text/xml; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_POST(self):
        srv: AcsServer = self.server.acs  # type: ignore[attr-defined]
        try:
            n = int(self.headers.get("Content-Length", "0") or 0)
        except ValueError:
            n = 0
        body = self.rfile.read(n) if n > 0 else b""
        srv.log(f"ACS: POST len={len(body)}")
        m = re.search(rb"<cwmp:ID[^>]*>([^<]*)</cwmp:ID>", body)
        cid = m.group(1).decode("utf-8", "replace") if m else "1"

        with srv.lock:
            if b"<cwmp:Inform" in body:
                srv.inform = True
                srv.sent_get = False
                srv.sent_set = False
                srv.log("ACS: 收到 Inform -> 回复 InformResponse")
                self._send(_envelope(
                    "<cwmp:InformResponse><MaxEnvelopes>1</MaxEnvelopes>"
                    "</cwmp:InformResponse>", cid))
                return
            if not body:
                if srv.inform and not srv.sent_get:
                    srv.sent_get = True
                    srv.log("ACS: 发送 GetParameterValues")
                    self._send(_envelope(get_values_xml(), "acs-gv"))
                else:
                    self._send()
                return
            if b"GetParameterValuesResponse" in body:
                for mm in re.finditer(
                    rb"<ParameterValueStruct>\s*<Name>([^<]+)</Name>\s*"
                    rb"<Value[^>]*xsi:type=\"xsd:([^\"]+)\">([^<]*)</Value>",
                    body, re.S,
                ):
                    nm = mm.group(1).decode("utf-8", "replace")
                    ty = mm.group(2).decode("utf-8", "replace")
                    val = mm.group(3).decode("utf-8", "replace")
                    srv.types[nm] = ty
                    srv.log(f"ACS: 当前 {nm} = {val!r}")
                pairs: list[tuple[str, str, str]] = []
                for nm in C.ACS_SSH_PARAMS:
                    ty = srv.types.get(nm, "string")
                    if nm.endswith(".Enable"):
                        pairs.append((nm, ty, "1"))
                    elif nm.endswith(".Port"):
                        pairs.append((nm, ty, "22"))
                    elif nm.endswith(".Interface"):
                        pairs.append((nm, ty, "WAN"))
                    elif nm.endswith(".Password"):
                        pairs.append((nm, ty, srv.ssh_password))
                srv.sent_set = True
                srv.log("ACS: 发送 SetParameterValues (SSH enable/port/interface/password)")
                self._send(_envelope(set_values_xml(pairs), "acs-sv"))
                return
            if b"SetParameterValuesResponse" in body:
                sm = re.search(rb"<Status>(\d+)</Status>", body)
                status = int(sm.group(1)) if sm else -1
                srv.log(f"ACS: 收到 SetParameterValuesResponse Status={status}")
                if status == 0:
                    srv.session_ok = True
                    srv.done_event.set()
                self._send()
                return
            srv.log("ACS: 未识别的请求，回复空 200")
            self._send()

    def do_GET(self):
        self._send(b"ok")


class AcsServer(threading.Thread):
    def __init__(self, bind_ip: str = C.FAKE_GW, port: int = C.ACS_PORT,
                 ssh_password: str = "", log=None):
        super().__init__(daemon=True)
        self.bind_ip = bind_ip
        self.port = port
        self.ssh_password = ssh_password
        self.log = log or (lambda *_: None)
        self.stop_event = threading.Event()
        self.lock = threading.RLock()
        self.done_event = threading.Event()
        self.inform = False
        self.sent_get = False
        self.sent_set = False
        self.session_ok = False
        self.types: dict[str, str] = {}
        self.httpd: HTTPServer | None = None
        self.actual_port: int | None = None

    def reset(self) -> None:
        with self.lock:
            self.inform = False
            self.sent_get = False
            self.sent_set = False
            self.session_ok = False
            self.types = {}
            self.done_event.clear()

    def run(self) -> None:
        try:
            httpd = _FastHTTPServer((self.bind_ip, self.port), _Handler)
        except OSError as e:
            self.log(f"ACS 启动失败 ({self.bind_ip}:{self.port}): {e}")
            return
        httpd.acs = self  # type: ignore[attr-defined]
        httpd.timeout = 0.5
        self.httpd = httpd
        self.actual_port = httpd.server_address[1]
        self.log(f"ACS 服务已启动: http://{self.bind_ip}:{self.actual_port}/acs")
        while not self.stop_event.is_set():
            try:
                httpd.handle_request()
            except OSError:
                break
        self.close()

    def close(self) -> None:
        self.stop_event.set()
        if self.httpd is not None:
            try:
                self.httpd.server_close()
            except OSError:
                pass
            self.httpd = None
