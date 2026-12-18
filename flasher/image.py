"""OpenWrt sysupgrade download / validation and U-Boot env patching."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import struct
import sys
import tempfile
import urllib.request
import zlib
from pathlib import Path

from . import constants as C

UIMAGE_MAGIC = 0x27051956
TRX_MAGIC = b"]Cot"


class ImageError(Exception):
    pass


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def md5_bytes(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


def _raw_crc32(data: bytes) -> int:
    """U-Boot Arcadyan TRX CRC: standard CRC-32 without final inversion."""
    return (zlib.crc32(data) ^ 0xFFFFFFFF) & 0xFFFFFFFF


def _check_uimage(buf: bytes, off: int, label: str) -> dict:
    if off + 64 > len(buf):
        raise ImageError(f"{label}: uImage header out of range")
    (magic, hcrc, _ts, size, load, ep, dcrc,
     os_, arch, typ, comp) = struct.unpack(">IIIIIIIBBBB", buf[off:off + 32])
    if magic != UIMAGE_MAGIC:
        raise ImageError(f"{label}: bad uImage magic 0x{magic:08x}")
    hdr = bytearray(buf[off:off + 64])
    hdr[4:8] = b"\x00\x00\x00\x00"
    if (zlib.crc32(hdr) & 0xFFFFFFFF) != hcrc:
        raise ImageError(f"{label}: uImage header CRC mismatch")
    if off + 64 + size > len(buf):
        raise ImageError(f"{label}: uImage payload out of range")
    if (zlib.crc32(buf[off + 64:off + 64 + size]) & 0xFFFFFFFF) != dcrc:
        raise ImageError(f"{label}: uImage data CRC mismatch")
    return {
        "size": size, "load": load, "ep": ep,
        "os": os_, "arch": arch, "type": typ, "comp": comp,
    }


def verify_trx(data: bytes, base: int, label: str) -> dict:
    """Validate an Arcadyan ]Cot TRX container and its embedded uImage."""
    if len(data) < base + 0x1C + 64:
        raise ImageError(f"{label}: too small")
    if data[base:base + 4] != TRX_MAGIC:
        raise ImageError(f"{label}: not a ]Cot TRX (magic={data[base:base + 4]!r})")
    decl, crc, _unk, imgoff, rootoff, flags = struct.unpack(
        "<IIIIII", data[base + 4:base + 28]
    )
    if decl < 0x1C or base + decl > len(data):
        raise ImageError(f"{label}: bad TRX declared length 0x{decl:x}")
    calc = _raw_crc32(data[base + 12:base + decl])
    if calc != crc:
        raise ImageError(
            f"{label}: TRX CRC mismatch (stored 0x{crc:08x}, calc 0x{calc:08x})"
        )
    if imgoff != 0x1C:
        raise ImageError(f"{label}: unexpected image offset 0x{imgoff:x}")
    ui = _check_uimage(data, base + imgoff, label)
    return {"decl": decl, "rootoff": rootoff, "flags": flags, "uimage": ui}


def verify_sysupgrade_bytes(data: bytes) -> dict:
    """Validate the OpenWrt WE410443 sysupgrade image layout."""
    if len(data) < 0x440000 + 4:
        raise ImageError("image too small")
    info = verify_trx(data, 0, "sysupgrade")
    if data[0x440000:0x440004] != b"hsqs":
        raise ImageError("squashfs magic not found at 0x440000")
    info["sha256"] = hashlib.sha256(data).hexdigest()
    info["md5"] = hashlib.md5(data).hexdigest()
    return info


def verify_backup_bytes(data: bytes) -> dict:
    """Best-effort validation of a 32 MiB flash backup."""
    result: dict = {"size": len(data), "ok": True, "notes": []}
    if len(data) != C.FLASH_SIZE:
        raise ImageError(f"backup size is {len(data)}, expected {C.FLASH_SIZE}")
    # U-Boot env
    env = data[C.MTD_ENV_OFFSET:C.MTD_ENV_OFFSET + 0x1000]
    ok, env_vars = parse_env_block(env)
    result["env_crc_ok"] = ok
    result["env_boot"] = env_vars.get("BootType")
    result["env_bootpartition"] = env_vars.get("bootpartition")
    if not ok:
        result["ok"] = False
        result["notes"].append("env CRC invalid")
    for base, name in (
        (C.MTD_KERNEL_OFFSET, "bankA"),
        (C.MTD_KERNEL2_OFFSET, "bankB"),
    ):
        try:
            verify_trx(data, base, name)
            result[name] = "valid TRX/uImage"
        except ImageError as e:
            result[name] = str(e)
            result["ok"] = False
            result["notes"].append(str(e))
    return result


def _http_read(url: str, timeout: float = 15.0, method: str = "GET") -> tuple[bytes, dict]:
    req = urllib.request.Request(
        url, method=method,
        headers={"User-Agent": f"we410443-flasher/{C.APP_VERSION}"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(), dict(resp.headers)


def version_key(version: str) -> tuple[int, ...]:
    if not re.fullmatch(r"\d+(?:\.\d+)*", version or ""):
        raise ValueError(f"bad version: {version!r}")
    return tuple(int(x) for x in version.split("."))


def _pinned_release() -> dict:
    return {
        "version": C.OPENWRT_VERSION,
        "filename": C.OPENWRT_FILENAME,
        "url": C.OPENWRT_URL,
        "sha256": C.OPENWRT_SHA256,
        "size": C.OPENWRT_SIZE,
    }


def latest_release_info(timeout: float = 15.0) -> dict:
    """Query downloads.openwrt.org for the newest stable WE410443 sysupgrade image.

    Returns {"version", "filename", "url", "sha256", "size"}. Raises ImageError
    when the version list or the target's sha256sums cannot be read/parsed.
    """
    raw, _ = _http_read(C.OPENWRT_VERSIONS_URL, timeout)
    try:
        meta = json.loads(raw.decode("utf-8"))
    except Exception as e:
        raise ImageError(f"OpenWrt 版本清单解析失败: {e}") from e
    version = str(meta.get("stable_version") or "").strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ImageError(f"OpenWrt stable_version 异常: {version!r}")
    if version == C.OPENWRT_VERSION:
        return _pinned_release()
    filename = C.OPENWRT_FILENAME_TEMPLATE.format(version=version)
    base = (f"{C.OPENWRT_RELEASES_BASE}{version}/"
            "targets/ramips/mt7621/")
    url = base + filename
    sums_raw, _ = _http_read(base + "sha256sums", timeout)
    sha = None
    for line in sums_raw.decode("utf-8", "replace").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[-1].lstrip("*") == filename \
                and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            sha = parts[0].lower()
            break
    if not sha:
        raise ImageError(f"sha256sums 中找不到 {filename}")
    size = None
    try:
        _, headers = _http_read(url, timeout, method="HEAD")
        cl = headers.get("Content-Length") or headers.get("content-length")
        if cl and int(cl) > 0:
            size = int(cl)
    except Exception:
        size = None
    return {
        "version": version, "filename": filename, "url": url,
        "sha256": sha, "size": size,
    }


def _candidate_image_paths(filename: str) -> list[Path]:
    paths: list[Path] = []
    env = os.environ.get("WE410443_IMAGE")
    if env:
        paths.append(Path(env))
    if getattr(sys, "frozen", False):
        base = Path(sys.executable).resolve().parent
        paths.append(base / "images" / filename)
        paths.append(base / filename)
    here = Path(__file__).resolve().parent.parent
    paths.append(here / "images" / filename)
    paths.append(Path.cwd() / "images" / filename)
    paths.append(Path.home() / ".cache" / "we410443-flasher" / filename)
    return paths


def ensure_openwrt_image(log, check_updates: bool = True) -> tuple[Path, dict]:
    """Return (path, release_info) for a verified official sysupgrade image.

    When check_updates is True, asks downloads.openwrt.org for the latest
    stable release; falls back to the built-in pinned version on failure.
    """
    release = _pinned_release()
    if check_updates:
        try:
            latest = latest_release_info()
            if version_key(latest["version"]) >= version_key(C.OPENWRT_VERSION):
                release = latest
                if latest["version"] == C.OPENWRT_VERSION:
                    log(f"OpenWrt 固件已是最新稳定版: {latest['version']}")
                else:
                    log(f"发现新的 OpenWrt 稳定版: {C.OPENWRT_VERSION} → "
                        f"{latest['version']}")
            else:
                log(f"服务器稳定版 {latest['version']} 低于内置 "
                    f"{C.OPENWRT_VERSION}，继续使用内置版本", "warn")
        except Exception as e:
            log(f"检查新固件失败，使用内置 OpenWrt {C.OPENWRT_VERSION}: {e}",
                "warn")

    for p in _candidate_image_paths(release["filename"]):
        if p.is_file():
            digest = sha256_file(p)
            if digest == release["sha256"]:
                log(f"使用本地 OpenWrt {release['version']} 镜像: {p}")
                return p, release
            log(f"忽略 sha256 不匹配的本地文件: {p}", "warn")
    cache_dir = Path.home() / ".cache" / "we410443-flasher"
    cache_dir.mkdir(parents=True, exist_ok=True)
    target = cache_dir / release["filename"]
    part = target.with_suffix(target.suffix + ".part")
    log(f"下载 OpenWrt {release['version']} 镜像: {release['url']}")
    req = urllib.request.Request(
        release["url"],
        headers={"User-Agent": f"we410443-flasher/{C.APP_VERSION}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp, open(part, "wb") as f:
            total = int(resp.headers.get("Content-Length") or 0)
            seen = 0
            last_mb = -1
            while True:
                chunk = resp.read(64 * 1024)
                if not chunk:
                    break
                f.write(chunk)
                seen += len(chunk)
                mb = seen // (1024 * 1024)
                if mb != last_mb:
                    last_mb = mb
                    if total:
                        log(f"  已下载 {seen // 1024} KiB / {total // 1024} KiB")
            f.flush()
            os.fsync(f.fileno())
    except Exception as e:
        part.unlink(missing_ok=True)
        raise ImageError(f"镜像下载失败: {e}") from e
    digest = sha256_file(part)
    expected_size = release.get("size")
    size_bad = bool(expected_size) and part.stat().st_size != expected_size
    if digest != release["sha256"] or size_bad:
        size = part.stat().st_size
        part.unlink(missing_ok=True)
        raise ImageError(
            f"下载镜像校验失败: sha256={digest}, size={size}"
        )
    try:
        verify_sysupgrade_bytes(part.read_bytes())
    except ImageError:
        part.unlink(missing_ok=True)
        raise
    os.replace(part, target)
    log(f"镜像 sha256 校验通过 ({release['sha256'][:16]}...)")
    return target, release


# --------------------------------------------------------------------------
# U-Boot environment helpers
# --------------------------------------------------------------------------

def parse_env_block(block: bytes) -> tuple[bool, dict[str, str]]:
    """Parse a 4 KiB U-Boot env block (CRC32 LE over bytes 4..4096)."""
    if len(block) < 0x1000:
        return False, {}
    stored, = struct.unpack("<I", block[:4])
    ok = stored == (zlib.crc32(block[4:0x1000]) & 0xFFFFFFFF)
    env: dict[str, str] = {}
    for raw in block[4:0x1000].split(b"\x00"):
        if not raw:
            break
        if b"=" in raw:
            k, v = raw.split(b"=", 1)
            env[k.decode("latin1")] = v.decode("latin1")
    return ok, env


def patch_uboot_env(mtd2: bytes, updates: dict[str, str]) -> bytes:
    """Return a patched 64 KiB mtd2 image with updated env variables and CRC."""
    if len(mtd2) < C.MTD_ENV_SIZE:
        raise ImageError("mtd2 image must be 64 KiB")
    block = bytearray(mtd2[:0x1000])
    ok, _ = parse_env_block(bytes(block))
    if not ok:
        raise ImageError("existing U-Boot env CRC is invalid; refusing to patch")
    entries: list[bytes] = []
    for raw in bytes(block[4:0x1000]).split(b"\x00"):
        if not raw:
            break
        entries.append(raw)
    changed = dict(updates)
    out: list[bytes] = []
    for raw in entries:
        if b"=" in raw:
            k = raw.split(b"=", 1)[0].decode("latin1")
            if k in changed:
                raw = k.encode("latin1") + b"=" + changed.pop(k).encode("latin1")
        out.append(raw)
    for k, v in changed.items():
        out.append(k.encode("latin1") + b"=" + v.encode("latin1"))
    payload = b"\x00".join(out) + b"\x00\x00"
    if len(payload) > 0x1000 - 4:
        raise ImageError("environment too large")
    new_block = bytearray(0x1000)
    new_block[4:4 + len(payload)] = payload
    crc = zlib.crc32(new_block[4:0x1000]) & 0xFFFFFFFF
    new_block[:4] = struct.pack("<I", crc)
    new_mtd2 = bytearray(mtd2)
    new_mtd2[:0x1000] = new_block
    ok2, env2 = parse_env_block(bytes(new_block))
    if not ok2:
        raise ImageError("internal error: patched env CRC invalid")
    for k, v in updates.items():
        if env2.get(k) != v:
            raise ImageError(f"internal error: env var {k} not set")
    return bytes(new_mtd2)


def verify_local_backup(path: Path) -> dict:
    return verify_backup_bytes(path.read_bytes())
