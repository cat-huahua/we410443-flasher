"""Tiny HTTP file server for transferring images to the device via wget."""

from __future__ import annotations

import socketserver
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import constants as C


class _FastThreadingHTTPServer(ThreadingHTTPServer):
    """Skip HTTPServer.server_bind()'s socket.getfqdn() call (slow on macOS)."""

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = host
        self.server_port = port


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "FlasherFiles/1.0"

    def log_message(self, *args):
        pass

    def _serve(self, head_only: bool) -> None:
        srv: FileServer = self.server.files_server  # type: ignore[attr-defined]
        path = self.path.split("?", 1)[0]
        data = srv.files.get(path)
        if data is None:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        srv.log(f"HTTP: {self.command} {path} -> {len(data)} bytes")
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if not head_only:
            try:
                self.wfile.write(data)
            except OSError:
                pass

    def do_GET(self):
        self._serve(False)

    def do_HEAD(self):
        self._serve(True)


class FileServer(threading.Thread):
    def __init__(self, bind_ip: str = C.FAKE_GW, port: int = C.FILE_PORT,
                 files: dict[str, bytes] | None = None, log=None):
        super().__init__(daemon=True)
        self.bind_ip = bind_ip
        self.port = port
        self.files: dict[str, bytes] = dict(files or {})
        self.log = log or (lambda *_: None)
        self.stop_event = threading.Event()
        self.httpd: ThreadingHTTPServer | None = None

    def run(self) -> None:
        try:
            httpd = _FastThreadingHTTPServer((self.bind_ip, self.port), _Handler)
        except OSError as e:
            self.log(f"HTTP 文件服务启动失败 ({self.bind_ip}:{self.port}): {e}")
            return
        httpd.files_server = self  # type: ignore[attr-defined]
        httpd.timeout = 0.5
        self.httpd = httpd
        self.log(f"HTTP 文件服务已启动: http://{self.bind_ip}:{self.port}/")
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
