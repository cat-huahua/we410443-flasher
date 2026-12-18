"""SSH wrapper around paramiko that also supports old dropbear algorithms."""

from __future__ import annotations

import socket
import time

import paramiko

KEX = [
    "curve25519-sha256@libssh.org",
    "ecdh-sha2-nistp256",
    "ecdh-sha2-nistp384",
    "ecdh-sha2-nistp521",
    "diffie-hellman-group16-sha512",
    "diffie-hellman-group-exchange-sha256",
    "diffie-hellman-group14-sha256",
    "diffie-hellman-group-exchange-sha1",
    "diffie-hellman-group14-sha1",
    "diffie-hellman-group1-sha1",
]
KEY_TYPES = [
    "ssh-ed25519",
    "ecdsa-sha2-nistp256",
    "ecdsa-sha2-nistp384",
    "ecdsa-sha2-nistp521",
    "rsa-sha2-512",
    "rsa-sha2-256",
    "ssh-rsa",
]
CIPHERS = [
    "aes128-ctr", "aes192-ctr", "aes256-ctr",
    "aes128-cbc", "aes192-cbc", "aes256-cbc", "3des-cbc",
    "aes128-gcm@openssh.com", "aes256-gcm@openssh.com",
]
DIGESTS = [
    "hmac-sha2-256", "hmac-sha2-512",
    "hmac-sha2-256-etm@openssh.com", "hmac-sha2-512-etm@openssh.com",
    "hmac-sha1", "hmac-md5", "hmac-sha1-96", "hmac-md5-96",
]


class SSHError(Exception):
    pass


class DeviceSSH:
    def __init__(self, host: str, user: str, password: str, port: int = 22,
                 log=None):
        self.host = host
        self.user = user
        self.password = password
        self.port = port
        self.log = log or (lambda *_: None)
        self.transport: paramiko.Transport | None = None

    def close(self) -> None:
        if self.transport is not None:
            try:
                self.transport.close()
            except Exception:
                pass
            self.transport = None

    def connect(self, timeout: float = 20.0) -> None:
        self.close()
        try:
            t = paramiko.Transport((self.host, self.port))
            t.set_keepalive(5)
            o = t.get_security_options()
            o.kex = KEX
            o.key_types = KEY_TYPES
            o.ciphers = CIPHERS
            o.digests = DIGESTS
            t.start_client(timeout=timeout)
            if self.password == "":
                # OpenWrt's dropbear accepts "none" auth when root has no password.
                try:
                    t.auth_none(self.user)
                except Exception:
                    t.auth_password(self.user, self.password)
            else:
                t.auth_password(self.user, self.password)
        except Exception as e:
            try:
                t.close()  # type: ignore[possibly-undefined]
            except Exception:
                pass
            raise SSHError(f"SSH 连接 {self.user}@{self.host}:{self.port} 失败: {e}") from e
        self.transport = t

    def _ensure(self) -> paramiko.Transport:
        if self.transport is None or not self.transport.is_active():
            self.connect()
        assert self.transport is not None
        return self.transport

    def exec(self, cmd: str, timeout: float = 30.0) -> tuple[int, bytes, bytes]:
        t = self._ensure()
        try:
            chan = t.open_session(timeout=10)
            chan.settimeout(0.05)
            chan.exec_command(cmd)
            out = bytearray()
            err = bytearray()
            deadline = time.time() + timeout
            while True:
                while chan.recv_ready():
                    out += chan.recv(65536)
                while chan.recv_stderr_ready():
                    err += chan.recv_stderr(65536)
                if chan.exit_status_ready() and not chan.recv_ready() \
                        and not chan.recv_stderr_ready():
                    break
                if time.time() > deadline:
                    chan.close()
                    raise SSHError(f"SSH 命令超时: {cmd[:60]}")
                time.sleep(0.01)
            rc = chan.recv_exit_status()
            chan.close()
            return rc, bytes(out), bytes(err)
        except SSHError:
            raise
        except Exception as e:
            self.transport = None
            raise SSHError(f"SSH 命令执行失败 ({cmd[:40]}): {e}") from e

    def exec_text(self, cmd: str, timeout: float = 30.0) -> tuple[int, str, str]:
        rc, out, err = self.exec(cmd, timeout=timeout)
        return (rc, out.decode("utf-8", "replace"),
                err.decode("utf-8", "replace"))

    def exec_retry(self, cmd: str, timeout: float = 30.0,
                   retries: int = 3) -> tuple[int, bytes, bytes]:
        last: Exception | None = None
        for n in range(retries):
            try:
                return self.exec(cmd, timeout=timeout)
            except SSHError as e:
                last = e
                self.close()
                time.sleep(1)
        raise SSHError(str(last))


def tcp_port_open(host: str, port: int, timeout: float = 1.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False
