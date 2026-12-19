#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unisoc UIS8310/UMS9117 SPRD DIAG (0x7E / 0x68) AT bridge, RF controls, sensors, and lpac runner."""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import glob
import http.client
import ipaddress
import json
import os
import pty
import re
import select
import shutil
import socket
import ssl
import struct
import subprocess
import termios
import threading
import time
from pathlib import Path
from typing import Any, Iterator, Optional

USB_VENDOR = "1782"
USB_PRODUCT = "4d27"
DIAG_CANDIDATES = [
    "/dev/lenovo-mifi-diag",
    "/dev/serial/by-id/usb-Unisoc_Unisoc_Phone_Unisoc_Phone-if03-port0",
]
LOCK_FILE = "/tmp/lenovo-mifi-diag.lock"
def _resolve_lpac_bin() -> str:
    env_bin = os.environ.get("LPAC_BIN", "").strip()
    if env_bin:
        return env_bin
    which_bin = shutil.which("lpac")
    if which_bin:
        return which_bin
    user_local = Path.home() / ".local" / "bin" / "lpac"
    if user_local.is_file():
        return str(user_local)
    return "lpac"

_DIAG_LOCK = threading.RLock()
_STATION_TRAFFIC_ENABLED = False
_BENCH_LOCK = threading.Lock()
_BENCH_ABORT = threading.Event()
_BENCH_STATE: dict[str, Any] = {
    "running": False,
    "current_band": None,
    "phase": "idle",
    "completed": 0,
    "total": 0,
    "results": [],
    "applied_band": None,
    "summary": "",
    "error": None,
    "started_at": None,
    "finished_at": None,
}

# Safe AT allow/deny rules to prevent Hayes ATD dial asserts or destructive NV/FS commands.
_SAFE_EXACT_AT = frozenset({"AT", "ATE0", "ATE1", "ATI", "ATQ0", "ATV1"})
_BLOCKED_AT_PREFIXES = (
    "ATD",
    "AT+EUICC=",
    "AT+SIMCROSS=",
    "AT+FORMAT",
    "AT+RMFILE",
    "AT+RMTREE",
    "AT+WRFILE",
    "AT+NVOPERATE",
    "AT+AUTODLOADER",
    "AT+WRITEEFUSE",
    "AT+ETSRESET",
)
ALLOWED_COUNTRY_CODES = frozenset({"CN", "HK", "JP", "US", "CA", "DE"})
BW_MAP = {
    "0": "1.4 MHz",
    "1": "3 MHz",
    "2": "5 MHz",
    "3": "10 MHz",
    "4": "15 MHz",
    "5": "20 MHz",
}
MENSURA_HOST = "mensura.cdn-apple.com"
_SSL_CTX = ssl.create_default_context()

# Factory band bitmasks verified from AT+SPLBAND=0 -> +SPLBAND: 0,416,2056,213,0
BAND_GROUPS = {
    "fdd_lo": {1: 1, 3: 4, 5: 16, 7: 64, 8: 128},      # factory sum = 213
    "fdd_hi": {20: 8, 28: 2048},                        # factory sum = 2056
    "tdd": {38: 32, 40: 128, 41: 256},                  # factory sum = 416
}
FACTORY_FDD_LO = 213
FACTORY_FDD_HI = 2056
FACTORY_TDD = 416
SUPPORTED_BANDS = sorted(
    b for grp in BAND_GROUPS.values() for b in grp.keys()
)

RE_CESQ = re.compile(r"\+CESQ:\s*(\d+),(\d+),(\d+),(\d+),(\d+),(\d+)")
RE_CCED = re.compile(
    r"\+CCED:\s*(\d+),(\d+),([0-9A-Fa-f]+),([0-9A-Fa-f]+),(\d+),(\d+),(\d+),(\d+)"
)
RE_NEIGHBOR_TUPLE = re.compile(
    r"(\d+),(\d+),(-?\d+),(-?\d+),(-?\d+),(-?\d+),(-?\d+),(-?\d+),(-?\d+),(-?\d+),(-?\d+),(-?\d+),(-?\d+)"
)
RE_SPLBAND = re.compile(r"\+SPLBAND:\s*(\d+),(\d+),(\d+),(\d+),(\d+)")
RE_SPFRQ = re.compile(r"\+SPFRQ:\s*(\d+),(\d+),(\d+),(\d+)")
RE_INT = re.compile(r"-?\d+")
RE_IPV4_SIMPLE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")
RE_USSD_CODE = re.compile(r"^[0-9*#+]{1,40}$")
RE_CUSD = re.compile(r'\+CUSD:\s*(\d+)(?:,"([^"]*)"(?:,(\d+))?)?')
RE_CSIM = re.compile(r'\+CSIM:\s*(\d+),"?([0-9A-Fa-f]+)"?')
RE_CCHO_RESP = re.compile(r"\+CCHO:\s*(\d+)")
RE_CCHO_CMD = re.compile(r'^AT\+CCHO="([0-9A-Fa-f]+)"$', re.I)
RE_CGLA_CMD = re.compile(r'^AT\+CGLA=(\d+),(\d+),"([0-9A-Fa-f]+)"$', re.I)
RE_CCHC_CMD = re.compile(r'^AT\+CCHC=(\d+)$', re.I)
RE_STATION_TRAFFIC = re.compile(
    r"Station\d+\s+mac\s+\[([0-9A-Fa-f:]{17})\]:\s*downlink:(\d+),\s*uplink:(\d+)",
    re.I,
)
RE_IPFILTER_CHAIN = re.compile(r"\+IPFILTER:(\d+)\s+for\s+chain\s+(\w+)", re.I)
RE_HSSCCODE = re.compile(r"\+HSSCCODE:\s*([A-Z]{2})", re.I)
RE_NETINFO_IFACE = re.compile(r"iface\((\d+)\).*?desc\(([^)]+)\)", re.I)
RE_NETINFO_MTU = re.compile(r"^\s*mtu\s*-\s*(\d+)", re.I)
RE_NETINFO_MTU6 = re.compile(r"^\s*ip6_mtu\s*-\s*(\d+)", re.I)
RE_CEREG_OK = re.compile(r"\+CEREG:\s*\d+,([15])\b")
RE_PING_LOSS = re.compile(r"(\d+(?:\.\d+)?)%\s*packet loss")
RE_PING_RTT = re.compile(r"rtt\s+\S+\s*=\s*[\d.]+/([\d.]+)/[\d.]+/[\d.]+\s*ms")


def validate_safe_at(cmd: str) -> str:
    clean = cmd.strip()
    upper = clean.upper()
    if upper in _SAFE_EXACT_AT:
        return clean
    if upper in ("AT+SSYS=2", "AT+SSYS=3"):
        raise ValueError(f"已拦截危险卡槽指令: {clean}")
    if any(upper.startswith(p) for p in _BLOCKED_AT_PREFIXES):
        raise ValueError(f"已拦截危险/易假死 AT 指令: {clean}")
    if not upper.startswith(("AT+", "AT^", "AT*")):
        raise ValueError(f"仅允许标准 AT+/AT^/AT* 前缀指令: {clean}")
    return clean


def earfcn_to_band(earfcn: int) -> str:
    if 0 <= earfcn <= 599:
        return "B1"
    if 1200 <= earfcn <= 1949:
        return "B3"
    if 2400 <= earfcn <= 2649:
        return "B5"
    if 2750 <= earfcn <= 3449:
        return "B7"
    if 3450 <= earfcn <= 3799:
        return "B8"
    if 6150 <= earfcn <= 6449:
        return "B20"
    if 9210 <= earfcn <= 9659:
        return "B28"
    if 37750 <= earfcn <= 38249:
        return "B38"
    if 38650 <= earfcn <= 39649:
        return "B40"
    if 39650 <= earfcn <= 41589:
        return "B41"
    return "--"


def hdlc_wrap(raw: bytes) -> bytes:
    out = bytearray([0x7E])
    for b in raw:
        if b == 0x7E:
            out.extend([0x7D, 0x5E])
        elif b == 0x7D:
            out.extend([0x7D, 0x5D])
        else:
            out.append(b)
    out.append(0x7E)
    return bytes(out)


def hdlc_extract_at_text(buf: bytes) -> str:
    texts: list[str] = []
    for part in buf.split(b"\x7e"):
        if not part:
            continue
        raw = bytearray()
        i = 0
        while i < len(part):
            if part[i] == 0x7D and i + 1 < len(part):
                raw.append(part[i + 1] ^ 0x20)
                i += 2
            else:
                raw.append(part[i])
                i += 1
        if len(raw) >= 8:
            _, _, mtype, _ = struct.unpack("<IHBB", raw[:8])
            if mtype == 0x9C:
                texts.append(bytes(raw[8:]).decode("utf-8", errors="ignore"))
    return "".join(texts)


def find_diag_port() -> Optional[str]:
    for cand in DIAG_CANDIDATES:
        if os.path.exists(cand) and os.access(cand, os.R_OK | os.W_OK):
            return cand
    for dev_path in glob.glob("/sys/bus/usb/devices/*"):
        vid_p = os.path.join(dev_path, "idVendor")
        pid_p = os.path.join(dev_path, "idProduct")
        if not (os.path.isfile(vid_p) and os.path.isfile(pid_p)):
            continue
        try:
            vid = Path(vid_p).read_text().strip().lower()
            pid = Path(pid_p).read_text().strip().lower()
        except OSError:
            continue
        if vid == USB_VENDOR and pid == USB_PRODUCT:
            for if_dir in sorted(glob.glob(f"{dev_path}:*")):
                if_num_p = os.path.join(if_dir, "bInterfaceNumber")
                if not os.path.isfile(if_num_p):
                    continue
                try:
                    if Path(if_num_p).read_text().strip() != "03":
                        continue
                except OSError:
                    continue
                for tty in sorted(glob.glob(os.path.join(if_dir, "ttyUSB*"))):
                    port = os.path.join("/dev", os.path.basename(tty))
                    if os.path.exists(port) and os.access(port, os.R_OK | os.W_OK):
                        return port
    return None


@contextlib.contextmanager
def _diag_file_lock(blocking: bool = True) -> Iterator[bool]:
    acquired_thread = _DIAG_LOCK.acquire(blocking=blocking)
    if not acquired_thread:
        yield False
        return
    lock_fd = None
    acquired_file = False
    try:
        lock_fd = os.open(LOCK_FILE, os.O_CREAT | os.O_RDWR, 0o666)
        flags = fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB)
        try:
            fcntl.flock(lock_fd, flags)
            acquired_file = True
        except BlockingIOError:
            acquired_file = False
        yield acquired_file
    finally:
        if lock_fd is not None:
            if acquired_file:
                try:
                    fcntl.flock(lock_fd, fcntl.LOCK_UN)
                except OSError:
                    pass
            try:
                os.close(lock_fd)
            except OSError:
                pass
        _DIAG_LOCK.release()


def _open_diag_fd(port: str) -> int:
    fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    attrs = termios.tcgetattr(fd)
    attrs[0] = 0
    attrs[1] = 0
    attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
    attrs[3] = 0
    attrs[4] = attrs[5] = termios.B115200
    termios.tcsetattr(fd, termios.TCSANOW, attrs)
    fcntl.ioctl(fd, termios.TIOCMBIS, struct.pack("I", termios.TIOCM_DTR | termios.TIOCM_RTS))
    # Drain stale buffered frames
    end = time.time() + 0.04
    while time.time() < end:
        r, _, _ = select.select([fd], [], [], 0.01)
        if not r:
            break
        try:
            os.read(fd, 16384)
        except BlockingIOError:
            break
    return fd


def _has_terminal_at(text: str) -> bool:
    for line in text.splitlines():
        s = line.strip()
        if s == "OK" or s == "ERROR" or s.startswith("+CME ERROR:") or s.startswith("+CMS ERROR:"):
            return True
    return False


_SEQ_COUNTER = 1000
_SEQ_LOCK = threading.Lock()


def _next_seq() -> int:
    global _SEQ_COUNTER
    with _SEQ_LOCK:
        _SEQ_COUNTER = (_SEQ_COUNTER + 1) & 0x7FFFFFFF
        return _SEQ_COUNTER


def _write_all_nonblock(fd: int, data: bytes, timeout: float = 2.0) -> None:
    view = memoryview(data)
    written = 0
    end = time.time() + timeout
    while written < len(view):
        try:
            n = os.write(fd, view[written:])
            if n > 0:
                written += n
                continue
        except BlockingIOError:
            pass
        rem = end - time.time()
        if rem <= 0:
            raise TimeoutError("写入串口超时")
        _, w, _ = select.select([], [fd], [], min(0.05, rem))
        if not w and time.time() >= end:
            raise TimeoutError("写入串口超时")


def _send_at_on_fd(fd: int, cmd: str, timeout: float = 1.5, wait_cusd: bool = False) -> str:
    safe_cmd = validate_safe_at(cmd)
    body = (safe_cmd + "\r\n").encode("ascii", errors="ignore")
    pkt = hdlc_wrap(struct.pack("<IHBB", _next_seq(), 8 + len(body), 0x68, 0x00) + body)
    _write_all_nonblock(fd, pkt, timeout=max(2.0, timeout))
    end = time.time() + timeout
    buf = b""
    last_text = ""
    while time.time() < end:
        r, _, _ = select.select([fd], [], [], 0.06)
        if not r:
            continue
        try:
            c = os.read(fd, 32768)
        except BlockingIOError:
            continue
        if not c:
            break
        buf += c
        last_text = hdlc_extract_at_text(buf)
        if wait_cusd:
            if "+CUSD:" in last_text or "ERROR" in last_text:
                # Allow short trailing tail
                time.sleep(0.05)
                try:
                    c2 = os.read(fd, 8192)
                    if c2:
                        buf += c2
                        last_text = hdlc_extract_at_text(buf)
                except BlockingIOError:
                    pass
                break
        elif _has_terminal_at(last_text):
            break
    return last_text.strip()


def send_diag_at(
    cmd: str,
    timeout: float = 1.5,
    blocking: bool = True,
    wait_cusd: bool = False,
) -> Optional[str]:
    port = find_diag_port()
    if not port:
        return None
    with _diag_file_lock(blocking=blocking) as locked:
        if not locked:
            return None
        fd = None
        try:
            fd = _open_diag_fd(port)
            return _send_at_on_fd(fd, cmd, timeout=timeout, wait_cusd=wait_cusd)
        except Exception:
            return None
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass


def _split_signed_hyphen(s: str) -> list[str]:
    """Split Unisoc '-' delimited fields while preserving negative signs like '--8150'."""
    tokens: list[str] = []
    cur: list[str] = []
    for ch in s.strip():
        if ch == "-" and cur:
            tokens.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    if cur:
        tokens.append("".join(cur))
    return tokens


def parse_spengmd_serving(raw: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    first_line = ""
    for line in raw.splitlines():
        s = line.strip()
        if s and s != "OK" and "ERROR" not in s:
            first_line = s
            break
    if not first_line:
        return out
    toks = _split_signed_hyphen(first_line)
    try:
        if len(toks) >= 5:
            band_num = int(toks[0])
            out["band"] = f"B{band_num}" if band_num > 0 else "--"
            out["band_num"] = band_num
            out["earfcn"] = int(toks[1])
            out["pci"] = int(toks[2])
            out["rsrp_dbm"] = round(int(toks[3]) / 100.0, 1)
            out["rsrq_db"] = round(int(toks[4]) / 100.0, 1)
        if len(toks) > 7 and toks[7] in BW_MAP:
            out["dl_bw_mhz"] = BW_MAP[toks[7]]
    except ValueError:
        pass
    return out


def parse_spengmd_neighbors(raw: str) -> list[dict[str, Any]]:
    neighbors: list[dict[str, Any]] = []
    for m in RE_NEIGHBOR_TUPLE.finditer(raw):
        earfcn = int(m.group(1))
        if earfcn <= 0:
            continue
        neighbors.append(
            {
                "earfcn": earfcn,
                "pci": int(m.group(2)),
                "rsrp_dbm": round(int(m.group(3)) / 100.0, 1),
                "rsrq_db": round(int(m.group(8)) / 100.0, 1),
            }
        )
    return neighbors


def parse_splband(raw: str) -> dict[str, Any]:
    m = RE_SPLBAND.search(raw)
    if not m:
        return {"raw": raw, "enabled_bands": [], "is_default": True}
    tdd_hi, tdd, fdd_hi, fdd_lo, fdd_ext = [int(x) for x in m.groups()]
    enabled: list[int] = []
    for band, bit in sorted(BAND_GROUPS["fdd_lo"].items()):
        if fdd_lo & bit:
            enabled.append(band)
    for band, bit in sorted(BAND_GROUPS["fdd_hi"].items()):
        if fdd_hi & bit:
            enabled.append(band)
    for band, bit in sorted(BAND_GROUPS["tdd"].items()):
        if tdd & bit:
            enabled.append(band)
    is_default = (tdd == FACTORY_TDD and fdd_hi == FACTORY_FDD_HI and fdd_lo == FACTORY_FDD_LO)
    return {
        "raw": f"{tdd_hi},{tdd},{fdd_hi},{fdd_lo},{fdd_ext}",
        "enabled_bands": sorted(enabled),
        "supported_bands": SUPPORTED_BANDS,
        "is_default": is_default,
    }


def parse_spfrq(raw: str) -> dict[str, Any]:
    matches = RE_SPFRQ.findall(raw)
    if not matches:
        return {"locked": False, "earfcn": None, "raw": raw}
    vals = [int(x[0]) for x in matches]
    locked_val = next((v for v in vals if v != 4294967295 and v > 0), None)
    return {
        "locked": locked_val is not None,
        "earfcn": locked_val,
        "slots": vals,
    }


def _extract_first_int(raw: str) -> Optional[int]:
    for line in raw.splitlines():
        s = line.strip()
        if s and s != "OK" and "ERROR" not in s:
            m = RE_INT.search(s)
            if m:
                return int(m.group(0))
    return None


def _select_ssys_on_fd(fd: int, target_ssys: Optional[int] = None) -> int:
    if target_ssys in (0, 1):
        _send_at_on_fd(fd, f"AT+SSYS={target_ssys}", timeout=1.0)
        return target_ssys
    # Passive telemetry / engineering polling must NEVER mutate AT+SSYS.
    cur = _send_at_on_fd(fd, "AT+SSYS?", timeout=0.8)
    return 1 if "+SSYS: 1" in cur else 0


def ensure_data_service_enabled() -> tuple[bool, str]:
    port = find_diag_port()
    if not port:
        return False, "未检测到 USB DIAG 端口"
    with _diag_file_lock(blocking=True) as locked:
        if not locked:
            return False, "DIAG 通道正忙"
        fd = None
        try:
            fd = _open_diag_fd(port)
            ds = _send_at_on_fd(fd, "AT+DATASRV?", timeout=1.0)
            changed = False
            if ":0" in ds or "DISABLE" in ds.upper():
                r_ds = _send_at_on_fd(fd, "AT+DATASRV=1", timeout=1.5)
                if "ERROR" in r_ds.upper():
                    return False, f"AT+DATASRV=1 失败: {r_ds}"
                changed = True
            cpin = _send_at_on_fd(fd, "AT+CPIN?", timeout=1.0)
            if "+CPIN: READY" in cpin:
                cgatt = _send_at_on_fd(fd, "AT+CGATT?", timeout=1.0)
                if "+CGATT: 0" in cgatt:
                    _send_at_on_fd(fd, "AT+CGATT=1", timeout=2.5)
                    changed = True
            return True, "已恢复基带数据服务" if changed else "基带数据服务已就绪"
        except Exception as exc:
            return False, f"恢复数据服务异常: {exc}"
        finally:
            if fd is not None:
                os.close(fd)


def get_quick_telemetry(blocking: bool = False) -> dict[str, Any]:
    """Fast poll for desktop widget; skips cleanly if DIAG lock is held by lpac."""
    port = find_diag_port()
    if not port:
        return {"ok": False, "available": False}
    with _diag_file_lock(blocking=blocking) as locked:
        if not locked:
            return {"ok": False, "busy": True, "available": True}
        fd = None
        try:
            fd = _open_diag_fd(port)
            active_ssys = _select_ssys_on_fd(fd, None)
            res: dict[str, Any] = {"ok": True, "available": True, "ssys": active_ssys}

            cesq = _send_at_on_fd(fd, "AT+CESQ", timeout=0.7)
            m = RE_CESQ.search(cesq)
            if m:
                rsrq_idx = int(m.group(5))
                rsrp_idx = int(m.group(6))
                if 0 <= rsrp_idx <= 97:
                    res["rsrp_dbm"] = -140 + rsrp_idx
                if 0 <= rsrq_idx <= 34:
                    res["rsrq_db"] = round(-19.5 + rsrq_idx * 0.5, 1)

            raw_srv = _send_at_on_fd(fd, f"AT+SPENGMD={active_ssys},6,0", timeout=0.8)
            srv = parse_spengmd_serving(raw_srv)
            if not srv and active_ssys != 0:
                srv = parse_spengmd_serving(_send_at_on_fd(fd, "AT+SPENGMD=0,6,0", timeout=0.8))
            if srv:
                if "pci" in srv:
                    res["pci"] = srv["pci"]
                if "earfcn" in srv:
                    res["earfcn"] = srv["earfcn"]
                if "band" in srv:
                    res["band"] = srv["band"]

            cced = _send_at_on_fd(fd, "AT+CCED=0,1", timeout=0.7)
            mc = RE_CCED.search(cced)
            if mc:
                res["tac"] = mc.group(3)
                res["cell_id"] = mc.group(4)
                res.setdefault("earfcn", int(mc.group(6)))

            cpu_t = _extract_first_int(_send_at_on_fd(fd, "AT+CPUTEMP?", timeout=0.6))
            brd_t = _extract_first_int(_send_at_on_fd(fd, "AT+BOARDTEMP?", timeout=0.6))
            bat_mv = _extract_first_int(_send_at_on_fd(fd, "AT+BATVOL?", timeout=0.6))
            if cpu_t is not None:
                res["cpu_temp_c"] = cpu_t
            if brd_t is not None:
                res["board_temp_c"] = brd_t
            if bat_mv is not None:
                res["battery_mv"] = bat_mv
            return res
        except Exception as exc:
            return {"ok": False, "available": True, "error": str(exc)}
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass


def _parse_kv_after_colon(raw: str) -> str:
    for line in raw.splitlines():
        s = line.strip()
        if ":" in s and "ERROR" not in s:
            return s.split(":", 1)[1].strip()
    return ""


def parse_staratelimit(raw: str) -> list[dict[str, Any]]:
    stations: list[dict[str, Any]] = []
    cur: Optional[dict[str, Any]] = None
    for line in raw.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.lower().startswith("mac:"):
            if cur:
                stations.append(cur)
            mac = s.split(":", 1)[1].strip().lower()
            cur = {"mac": mac, "ip": "--", "up_limit": None, "down_limit": None}
        elif cur is not None and s.lower().startswith("sta_ip:"):
            cur["ip"] = s.split(":", 1)[1].strip() or "--"
        elif cur is not None and "is_limit:" in s.lower():
            sl = s.lower()
            val_raw = s.split("is_limit:", 1)[1].strip()
            limit_val: Optional[int] = None
            if "no set" not in val_raw.lower():
                m = RE_INT.search(val_raw)
                if m:
                    n = int(m.group(0))
                    if n > 0:
                        limit_val = n
            if "upload" in sl:
                cur["up_limit"] = limit_val
            elif "download" in sl:
                cur["down_limit"] = limit_val
    if cur:
        stations.append(cur)
    return stations


def parse_netinfo_mtus(raw: str) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    cur_name: Optional[str] = None
    for line in raw.splitlines():
        s = line.strip()
        mi = RE_NETINFO_IFACE.search(s)
        if mi:
            cur_name = mi.group(2).strip().upper()
            out.setdefault(cur_name, {})
            continue
        if not cur_name:
            continue
        mv4 = RE_NETINFO_MTU.match(s)
        if mv4:
            out[cur_name]["mtu_v4"] = int(mv4.group(1))
            continue
        mv6 = RE_NETINFO_MTU6.match(s)
        if mv6:
            out[cur_name]["mtu_v6"] = int(mv6.group(1))
    return out


def parse_ipfilter_summary(raw: str) -> tuple[dict[str, int], int]:
    chains = {"RX": 0, "INPUT": 0, "OUTPUT": 0, "FORWARD": 0, "TX": 0}
    for m in RE_IPFILTER_CHAIN.finditer(raw):
        chains[m.group(2).upper()] = int(m.group(1))
    return chains, sum(chains.values())


def align_ssys_for_slot(sim_slot: Optional[int]) -> None:
    if sim_slot not in (0, 1, 2):
        return
    port = find_diag_port()
    if not port:
        return
    expected = 1 if sim_slot == 2 else 0
    with _diag_file_lock(blocking=True) as locked:
        if not locked:
            return
        fd = None
        try:
            fd = _open_diag_fd(port)
            cur = _send_at_on_fd(fd, "AT+SSYS?", timeout=0.8)
            cur_idx = 1 if "+SSYS: 1" in cur else 0
            if cur_idx != expected:
                _send_at_on_fd(fd, f"AT+SSYS={expected}", timeout=1.0)
        except Exception:
            pass
        finally:
            if fd is not None:
                os.close(fd)


def get_full_engineering(blocking: bool = False, sim_slot: Optional[int] = None) -> dict[str, Any]:
    global _STATION_TRAFFIC_ENABLED
    port = find_diag_port()
    if not port:
        return {"available": False, "reason": "未检测到 USB DIAG 端口（需插上 USB 数据线）"}
    with _diag_file_lock(blocking=blocking) as locked:
        if not locked:
            return {"available": True, "busy": True, "reason": "DIAG 通道正忙（正在执行 eSIM / 测速操作）"}
        fd = None
        try:
            fd = _open_diag_fd(port)
            cur = _send_at_on_fd(fd, "AT+SSYS?", timeout=0.8)
            cur_idx = 1 if "+SSYS: 1" in cur else 0
            if sim_slot in (0, 1, 2):
                expected = 1 if sim_slot == 2 else 0
                if cur_idx != expected:
                    _send_at_on_fd(fd, f"AT+SSYS={expected}", timeout=1.0)
                active_ssys = expected
            else:
                active_ssys = cur_idx
            cgmr = _send_at_on_fd(fd, "AT+CGMR", timeout=1.0)
            plat_info: dict[str, str] = {}
            for line in cgmr.splitlines():
                s = line.strip()
                if ":" in s and s != "OK":
                    k, v = s.split(":", 1)
                    k_clean = re.sub(r"\s+", " ", k.strip()).lower()
                    if k_clean in ("platform version", "software version", "hw version", "base version", "buildtime"):
                        plat_info[k_clean] = v.strip()

            cpu_t = _extract_first_int(_send_at_on_fd(fd, "AT+CPUTEMP?", timeout=0.7))
            brd_t = _extract_first_int(_send_at_on_fd(fd, "AT+BOARDTEMP?", timeout=0.7))
            rf_t_raw = _extract_first_int(_send_at_on_fd(fd, "AT+RFTEMP?", timeout=0.6))
            rf_t = rf_t_raw if (rf_t_raw is not None and 5 <= rf_t_raw <= 90) else None
            bat_mv = _extract_first_int(_send_at_on_fd(fd, "AT+BATVOL?", timeout=0.7))

            raw_srv = _send_at_on_fd(fd, f"AT+SPENGMD={active_ssys},6,0", timeout=0.9)
            serving = parse_spengmd_serving(raw_srv)
            if not serving and active_ssys != 0:
                serving = parse_spengmd_serving(_send_at_on_fd(fd, "AT+SPENGMD=0,6,0", timeout=0.9))
            cced_raw = _send_at_on_fd(fd, "AT+CCED=0,1", timeout=0.8)
            mc = RE_CCED.search(cced_raw)
            if mc:
                serving["plmn"] = f"{mc.group(1)}-{mc.group(2)}"
                serving["tac"] = mc.group(3)
                serving["cell_id"] = mc.group(4)
                serving.setdefault("earfcn", int(mc.group(6)))
            raw_nb = _send_at_on_fd(fd, f"AT+SPENGMD={active_ssys},6,6", timeout=0.9)
            neighbors = parse_spengmd_neighbors(raw_nb)
            if not neighbors and active_ssys != 0:
                neighbors = parse_spengmd_neighbors(_send_at_on_fd(fd, "AT+SPENGMD=0,6,6", timeout=0.9))

            band_lock = parse_splband(_send_at_on_fd(fd, "AT+SPLBAND=0", timeout=0.8))
            cell_lock = parse_spfrq(_send_at_on_fd(fd, "AT+SPFRQ?", timeout=0.8))

            chnl = _extract_first_int(_send_at_on_fd(fd, "AT+HSSCHNL?", timeout=0.7)) or 0
            iso_raw = _send_at_on_fd(fd, "AT+HSISO?", timeout=0.7)
            ap_iso = "sta_iso=1" in iso_raw
            auto_off = _extract_first_int(_send_at_on_fd(fd, "AT+HSAUTOOFF?", timeout=0.7)) or 0
            dns1 = _parse_kv_after_colon(_send_at_on_fd(fd, "AT+HSSDNS1?", timeout=0.7))
            dns2 = _parse_kv_after_colon(_send_at_on_fd(fd, "AT+HSSDNS2?", timeout=0.7))
            cc_raw = _send_at_on_fd(fd, "AT+HSSCCODE?", timeout=0.7)
            mc_cc = RE_HSSCCODE.search(cc_raw)
            country_code = mc_cc.group(1).upper() if mc_cc else "CN"

            # Feature 2: Power policy
            ap_raw = _send_at_on_fd(fd, "AT+AUTOPOWERON?", timeout=0.7).upper()
            auto_power_on = (":ON" in ap_raw) or ("AUTOPOWERON:1" in ap_raw) or ("AUTOPOWERON: 1" in ap_raw)
            slp_raw = _send_at_on_fd(fd, "AT+SLEEP?", timeout=0.7).upper()
            sleep_enabled = ("[1]" in slp_raw) or ("ENABLE" in slp_raw and "[0]" not in slp_raw)

            # Feature 3: Per-station traffic & rate limits
            if not _STATION_TRAFFIC_ENABLED:
                st_en = _send_at_on_fd(fd, "AT+STATIONTRAFFIC=enable", timeout=0.8)
                if "ok" in st_en.lower():
                    _STATION_TRAFFIC_ENABLED = True
            tr_raw = _send_at_on_fd(fd, "AT+STATIONTRAFFIC=traffic", timeout=0.9)
            traffic_map: dict[str, dict[str, int]] = {}
            for mt in RE_STATION_TRAFFIC.finditer(tr_raw):
                traffic_map[mt.group(1).lower()] = {
                    "down_bytes": int(mt.group(2)),
                    "up_bytes": int(mt.group(3)),
                }
            rl_raw = _send_at_on_fd(fd, "AT+STARATELIMIT?", timeout=1.0)
            stations = parse_staratelimit(rl_raw)
            seen_macs = set()
            for st in stations:
                t = traffic_map.get(st["mac"]) or {"down_bytes": 0, "up_bytes": 0}
                st["down_bytes"] = t["down_bytes"]
                st["up_bytes"] = t["up_bytes"]
                seen_macs.add(st["mac"])
            for mac_k, t in traffic_map.items():
                if mac_k not in seen_macs:
                    stations.append(
                        {
                            "mac": mac_k,
                            "ip": "--",
                            "down_bytes": t["down_bytes"],
                            "up_bytes": t["up_bytes"],
                            "up_limit": None,
                            "down_limit": None,
                        }
                    )

            # Feature 5: IP filter counts & live netif MTU
            ipf_raw = _send_at_on_fd(fd, "AT+IPFILTER?", timeout=0.9)
            ipfilter_chains, ipfilter_total = parse_ipfilter_summary(ipf_raw)
            netinfo_raw = _send_at_on_fd(fd, "AT+NETINFO=net info", timeout=1.0)
            netinfo_mtus = parse_netinfo_mtus(netinfo_raw)

            return {
                "available": True,
                "port": port,
                "platform": {
                    "soc": plat_info.get("hw version", "UIS8310 / UMS9117"),
                    "os": "Mocor RTOS (Thin Modem)",
                    "sw": plat_info.get("software version", "--"),
                    "base": plat_info.get("base version", "--"),
                    "buildtime": plat_info.get("buildtime", "--"),
                    "raw_platform": plat_info.get("platform version", "--"),
                },
                "cpu_temp_c": cpu_t,
                "board_temp_c": brd_t,
                "rf_temp_c": rf_t,
                "battery_mv": bat_mv,
                "serving_cell": serving,
                "neighbors": neighbors,
                "band_lock": band_lock,
                "cell_lock": cell_lock,
                "power_policy": {
                    "auto_power_on": auto_power_on,
                    "sleep_enabled": sleep_enabled,
                },
                "stations": stations,
                "ipfilter_chains": ipfilter_chains,
                "ipfilter_total": ipfilter_total,
                "netinfo_mtus": netinfo_mtus,
                "wifi_adv": {
                    "channel": chnl,
                    "ap_isolation": ap_iso,
                    "auto_off_sec": auto_off,
                    "dns1": dns1 or "192.168.0.1",
                    "dns2": dns2 or "192.168.0.1",
                    "country_code": country_code,
                },
            }
        except Exception as exc:
            return {"available": False, "reason": f"DIAG 通信异常: {exc}"}
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass


def _bounce_radio_on_fd(fd: int) -> None:
    _send_at_on_fd(fd, "AT+CFUN=0", timeout=3.0)
    time.sleep(0.8)
    _send_at_on_fd(fd, "AT+CFUN=1", timeout=4.0)


def set_band_lock(bands: Optional[list[int]]) -> tuple[bool, str]:
    port = find_diag_port()
    if not port:
        return False, "未检测到 USB DIAG 端口"
    if bands is None or len(bands) == 0:
        tdd, fdd_hi, fdd_lo = FACTORY_TDD, FACTORY_FDD_HI, FACTORY_FDD_LO
        desc = "全频段默认"
    else:
        clean = sorted({int(b) for b in bands})
        invalid = [b for b in clean if b not in SUPPORTED_BANDS]
        if invalid:
            return False, f"不支持的频段: {invalid}"
        fdd_lo = sum(BAND_GROUPS["fdd_lo"][b] for b in clean if b in BAND_GROUPS["fdd_lo"])
        fdd_hi = sum(BAND_GROUPS["fdd_hi"][b] for b in clean if b in BAND_GROUPS["fdd_hi"])
        tdd = sum(BAND_GROUPS["tdd"][b] for b in clean if b in BAND_GROUPS["tdd"])
        if tdd == 0 and fdd_hi == 0 and fdd_lo == 0:
            return False, "至少选择一个频段"
        desc = ", ".join(f"B{b}" for b in clean)

    with _diag_file_lock(blocking=True) as locked:
        if not locked:
            return False, "DIAG 通道正忙"
        fd = None
        try:
            fd = _open_diag_fd(port)
            resp = _send_at_on_fd(fd, f"AT+SPLBAND=1,0,{tdd},{fdd_hi},{fdd_lo},0", timeout=2.5)
            if "ERROR" in resp:
                return False, f"锁频指令失败: {resp}"
            _bounce_radio_on_fd(fd)
            return True, f"已应用频段设置：{desc}（基带已重连）"
        except Exception as exc:
            return False, f"锁频异常: {exc}"
        finally:
            if fd is not None:
                os.close(fd)


def set_cell_lock(earfcn: Optional[int], pci: Optional[int] = None) -> tuple[bool, str]:
    port = find_diag_port()
    if not port:
        return False, "未检测到 USB DIAG 端口"
    with _diag_file_lock(blocking=True) as locked:
        if not locked:
            return False, "DIAG 通道正忙"
        fd = None
        try:
            fd = _open_diag_fd(port)
            if earfcn is None:
                resp = _send_at_on_fd(fd, "AT+SPFRQ=1,4,0,0", timeout=2.0)
                if "ERROR" in resp:
                    return False, f"解除锁小区失败: {resp}"
                _bounce_radio_on_fd(fd)
                return True, "已解除频点/小区锁定，基带已重新搜索"
            earfcn_i = int(earfcn)
            if not (0 < earfcn_i <= 16777215):
                return False, "EARFCN 数值无效"
            if pci is not None:
                pci_i = int(pci)
                if not (0 <= pci_i <= 503):
                    return False, "PCI 需在 0–503 之间"
                cmd = f"AT+SPFRQ=0,4,{earfcn_i},{pci_i}"
                desc = f"EARFCN {earfcn_i} / PCI {pci_i}"
            else:
                cmd = f"AT+SPFRQ=0,4,{earfcn_i}"
                desc = f"EARFCN {earfcn_i}"
            resp = _send_at_on_fd(fd, cmd, timeout=2.0)
            if "ERROR" in resp:
                return False, f"锁小区失败: {resp}"
            _bounce_radio_on_fd(fd)
            return True, f"已锁定 {desc}（基带已重连）"
        except Exception as exc:
            return False, f"锁小区异常: {exc}"
        finally:
            if fd is not None:
                os.close(fd)


def _valid_ipv4(addr: str) -> bool:
    if not RE_IPV4_SIMPLE.match(addr):
        return False
    try:
        ipaddress.IPv4Address(addr)
        return True
    except ValueError:
        return False


def set_wifi_advanced(
    channel: int,
    ap_isolation: bool,
    auto_off_sec: int,
    dns1: str,
    dns2: str,
    country_code: str = "CN",
) -> tuple[bool, str]:
    if not (0 <= channel <= 14):
        return False, "信道范围需在 0（自动）–14 之间"
    if not (0 <= auto_off_sec <= 86400):
        return False, "自动关热点时间需在 0–86400 秒之间"
    dns1 = dns1.strip()
    dns2 = dns2.strip()
    if not (_valid_ipv4(dns1) and _valid_ipv4(dns2)):
        return False, "DNS 地址格式无效"
    cc = (country_code or "CN").strip().upper()
    if cc not in ALLOWED_COUNTRY_CODES:
        return False, f"不支持的国家码: {cc}"

    port = find_diag_port()
    if not port:
        return False, "未检测到 USB DIAG 端口"
    with _diag_file_lock(blocking=True) as locked:
        if not locked:
            return False, "DIAG 通道正忙"
        fd = None
        try:
            fd = _open_diag_fd(port)
            cmds = [
                f"AT+HSSCHNL={channel}",
                f"AT+HSISO={1 if ap_isolation else 0}",
                f"AT+HSAUTOOFF={auto_off_sec}",
                f'AT+HSSDNS1="{dns1}"',
                f'AT+HSSDNS2="{dns2}"',
                f"AT+HSSCCODE={cc}",
            ]
            for c in cmds:
                r = _send_at_on_fd(fd, c, timeout=1.5)
                if "ERROR" in r:
                    return False, f"指令 {c} 返回错误: {r}"
            return True, f"Wi-Fi 硬件调优参数已下发（国家码 {cc}）"
        except Exception as exc:
            return False, f"设置失败: {exc}"
        finally:
            if fd is not None:
                os.close(fd)


def set_power_policy(auto_power_on: bool, sleep_enabled: bool) -> tuple[bool, str]:
    port = find_diag_port()
    if not port:
        return False, "未检测到 USB DIAG 端口"
    with _diag_file_lock(blocking=True) as locked:
        if not locked:
            return False, "DIAG 通道正忙"
        fd = None
        try:
            fd = _open_diag_fd(port)
            r1 = _send_at_on_fd(fd, f"AT+AUTOPOWERON={1 if auto_power_on else 0}", timeout=1.5)
            r2 = _send_at_on_fd(fd, f"AT+SLEEP={1 if sleep_enabled else 0}", timeout=1.5)
            if "ERROR" in r1.upper() or "ERROR" in r2.upper():
                return False, f"策略下发返回异常: {r1} / {r2}"
            return True, "电源与休眠策略已保存"
        except Exception as exc:
            return False, f"设置失败: {exc}"
        finally:
            if fd is not None:
                os.close(fd)


def set_station_ratelimit(
    mac: str,
    up_limit: Optional[int],
    down_limit: Optional[int],
) -> tuple[bool, str]:
    mac_l = (mac or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{2}(?::[0-9a-f]{2}){5}", mac_l):
        return False, "MAC 地址格式无效"
    up_tok = "ff" if (up_limit is None or up_limit <= 0) else str(int(up_limit))
    dn_tok = "ff" if (down_limit is None or down_limit <= 0) else str(int(down_limit))
    port = find_diag_port()
    if not port:
        return False, "未检测到 USB DIAG 端口"
    with _diag_file_lock(blocking=True) as locked:
        if not locked:
            return False, "DIAG 通道正忙"
        fd = None
        try:
            fd = _open_diag_fd(port)
            r_up = _send_at_on_fd(fd, f"AT+STARATELIMIT={mac_l},up,{up_tok}", timeout=1.8)
            r_dn = _send_at_on_fd(fd, f"AT+STARATELIMIT={mac_l},down,{dn_tok}", timeout=1.8)
            if "ERROR" in r_up.upper() or "FAIL" in r_up.upper():
                return False, f"上行限速设置失败: {r_up}"
            if "ERROR" in r_dn.upper() or "FAIL" in r_dn.upper():
                return False, f"下行限速设置失败: {r_dn}"
            return True, f"已更新 {mac_l} 限速策略"
        except Exception as exc:
            return False, f"限速设置异常: {exc}"
        finally:
            if fd is not None:
                os.close(fd)


def set_mtu(mtu_v4: Optional[int], mtu_v6: Optional[int]) -> tuple[bool, str]:
    cmds: list[str] = []
    if mtu_v4 is not None:
        v4 = int(mtu_v4)
        if not (1280 <= v4 <= 1500):
            return False, "IPv4 MTU 范围需在 1280–1500 之间"
        cmds.append(f"AT+MTU=V4,1,{v4}")
    if mtu_v6 is not None:
        v6 = int(mtu_v6)
        if not (1280 <= v6 <= 1500):
            return False, "IPv6 MTU 范围需在 1280–1500 之间"
        cmds.append(f"AT+MTU=V6,1,{v6}")
    if not cmds:
        return False, "未指定 MTU 参数"

    port = find_diag_port()
    if not port:
        return False, "未检测到 USB DIAG 端口"
    with _diag_file_lock(blocking=True) as locked:
        if not locked:
            return False, "DIAG 通道正忙"
        fd = None
        try:
            fd = _open_diag_fd(port)
            for c in cmds:
                r = _send_at_on_fd(fd, c, timeout=1.8)
                if "FAIL" in r.upper() or "ERROR" in r.upper():
                    return False, f"{c} 执行失败: {r}"
            return True, "MTU 调优参数已应用到 USB/WAN 通道"
        except Exception as exc:
            return False, f"MTU 设置异常: {exc}"
        finally:
            if fd is not None:
                os.close(fd)


def _format_ipfilter_cmd(op: str, rule: dict[str, Any]) -> str:
    family = str(rule.get("family") or "ipv6").lower()
    if family not in ("ipv4", "ipv6"):
        raise ValueError("协议族仅支持 ipv4 或 ipv6")
    proto = int(rule.get("proto", 6))
    if proto not in (1, 6, 17):
        raise ValueError("协议仅支持 1(ICMP)/6(TCP)/17(UDP)")
    p_start = int(rule.get("port_start", 1))
    p_end = int(rule.get("port_end", p_start))
    if not (0 <= p_start <= 65535 and 0 <= p_end <= 65535 and p_start <= p_end):
        raise ValueError("端口范围无效（0–65535）")
    action = str(rule.get("action") or "deny").lower()
    if action not in ("deny", "permit"):
        raise ValueError("动作仅支持 deny 或 permit")
    chain = str(rule.get("chain") or "RX").upper()
    if chain not in ("RX", "INPUT", "OUTPUT", "FORWARD", "FORWORD", "TX"):
        raise ValueError("链名无效")
    # Verified syntax from firmware:
    # IPv6: add,ipv6,::,::,0,65535,<p_start>,<p_end>,<proto>,<action>,<chain>,REMOTE,,,
    # IPv4: add,ipv4,0.0.0.0,0.0.0.0,0,65535,<p_start>,<p_end>,<proto>,<action>,<chain>,REMOTE
    if family == "ipv6":
        return f"AT+IPFILTER={op},ipv6,::,::,0,65535,{p_start},{p_end},{proto},{action},{chain},REMOTE,,,"
    return f"AT+IPFILTER={op},ipv4,0.0.0.0,0.0.0.0,0,65535,{p_start},{p_end},{proto},{action},{chain},REMOTE"


def apply_ipfilter_rule(op: str, rule: dict[str, Any]) -> tuple[bool, str]:
    if op not in ("add", "del"):
        return False, "无效的防火墙操作"
    try:
        cmd = _format_ipfilter_cmd(op, rule)
    except ValueError as exc:
        return False, str(exc)

    port = find_diag_port()
    if not port:
        return False, "未检测到 USB DIAG 端口"
    with _diag_file_lock(blocking=True) as locked:
        if not locked:
            return False, "DIAG 通道正忙"
        fd = None
        try:
            fd = _open_diag_fd(port)
            r = _send_at_on_fd(fd, cmd, timeout=2.0)
            if "+IPFILTER:0" in r:
                return True, "防火墙规则已生效"
            if "abort" in r.lower() or "error" in r.lower() or "return (" in r.lower():
                # Allow idempotent delete if rule was already absent
                if op == "del" and "return (4)" in r.lower():
                    return True, "规则已不存在"
                return False, f"硬件防火墙返回错误: {r}"
            return True, "防火墙规则已提交"
        except Exception as exc:
            return False, f"防火墙操作异常: {exc}"
        finally:
            if fd is not None:
                os.close(fd)


def run_netscan(max_cells: int = 12, min_rssi: int = -120) -> dict[str, Any]:
    max_cells = max(1, min(20, int(max_cells)))
    min_rssi = max(-125, min(-47, int(min_rssi)))
    port = find_diag_port()
    if not port:
        return {"ok": False, "error": "未检测到 USB DIAG 端口"}
    with _diag_file_lock(blocking=True) as locked:
        if not locked:
            return {"ok": False, "error": "DIAG 通道正忙"}
        fd = None
        try:
            fd = _open_diag_fd(port)
            active_ssys = _select_ssys_on_fd(fd, None)
            cells: list[dict[str, Any]] = []
            source = "spengmd"
            raw_scan = _send_at_on_fd(fd, f"AT^NETSCAN={max_cells},{min_rssi},2", timeout=14.0)
            if "+NETSCAN:" in raw_scan.upper() or "^NETSCAN:" in raw_scan.upper():
                source = "netscan"
                for line in raw_scan.splitlines():
                    s = line.strip()
                    if "NETSCAN:" not in s.upper():
                        continue
                    payload = s.split(":", 1)[1].strip()
                    parts = [p.strip().strip('"') for p in payload.split(",")]
                    nums = [int(p) for p in parts if re.fullmatch(r"-?\d+", p)]
                    if len(nums) >= 3:
                        earfcn = next((n for n in nums if 100 <= n <= 50000), 0)
                        rsrp = next((n for n in nums if -145 <= n <= -30), None)
                        pci = next((n for n in nums if 0 <= n <= 503 and n != earfcn), None)
                        cells.append(
                            {
                                "role": "扫频",
                                "band": earfcn_to_band(earfcn),
                                "earfcn": earfcn,
                                "pci": pci,
                                "rsrp_dbm": rsrp,
                                "rsrq_db": None,
                                "extra": payload[:48],
                            }
                        )

            # Always enrich with current serving cell + AT+SPENGMD neighbor snapshot.
            srv_raw = _send_at_on_fd(fd, f"AT+SPENGMD={active_ssys},6,0", timeout=1.0)
            srv = parse_spengmd_serving(srv_raw)
            if not srv and active_ssys != 0:
                srv = parse_spengmd_serving(_send_at_on_fd(fd, "AT+SPENGMD=0,6,0", timeout=1.0))
            if srv.get("earfcn"):
                cells.insert(
                    0,
                    {
                        "role": "主小区",
                        "band": srv.get("band") or earfcn_to_band(int(srv["earfcn"])),
                        "earfcn": srv.get("earfcn"),
                        "pci": srv.get("pci"),
                        "rsrp_dbm": srv.get("rsrp_dbm"),
                        "rsrq_db": srv.get("rsrq_db"),
                        "extra": srv.get("dl_bw_mhz") or "--",
                    },
                )
            nb_raw = _send_at_on_fd(fd, f"AT+SPENGMD={active_ssys},6,6", timeout=1.0)
            for nb in parse_spengmd_neighbors(nb_raw):
                cells.append(
                    {
                        "role": "邻区",
                        "band": earfcn_to_band(int(nb["earfcn"])),
                        "earfcn": nb["earfcn"],
                        "pci": nb["pci"],
                        "rsrp_dbm": nb["rsrp_dbm"],
                        "rsrq_db": nb["rsrq_db"],
                        "extra": "--",
                    }
                )
            return {
                "ok": True,
                "source": source,
                "cells": cells,
                "note": (
                    "已完成底层 NETSCAN 扫频"
                    if source == "netscan"
                    else "当前固件禁用了主动 NETSCAN 扫频（+CME ERROR 50 / 无响应），已返回主服务小区与基带邻区实时扫描结果"
                ),
            }
        except Exception as exc:
            return {"ok": False, "error": f"扫频异常: {exc}"}
        finally:
            if fd is not None:
                os.close(fd)


def get_band_benchmark_status() -> dict[str, Any]:
    with _BENCH_LOCK:
        return {"ok": True, **_BENCH_STATE, "results": list(_BENCH_STATE["results"])}


def stop_band_benchmark() -> dict[str, Any]:
    _BENCH_ABORT.set()
    return {"ok": True, "message": "已发送停止信号，测速将在当前频段结束后安全恢复原频段"}


def _bench_ping(bind_iface: Optional[str]) -> tuple[Optional[float], Optional[float]]:
    cmd = ["ping", "-n", "-c", "4", "-i", "0.2", "-W", "1"]
    if bind_iface:
        cmd.extend(["-I", bind_iface])
    cmd.append("223.5.5.5")
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=6)
        out = proc.stdout + "\n" + proc.stderr
        ml = RE_PING_LOSS.search(out)
        mr = RE_PING_RTT.search(out)
        loss = float(ml.group(1)) if ml else None
        rtt = round(float(mr.group(1)), 1) if mr else None
        return rtt, loss
    except Exception:
        return None, None


def _bench_download(
    bind_ipv4: Optional[str],
    threads: int = 3,
    warmup: float = 0.4,
    window: float = 2.6,
) -> float:
    t_start = time.monotonic() + warmup
    t_end = t_start + window
    lock = threading.Lock()
    total_bytes = 0
    src_addr = (bind_ipv4, 0) if bind_ipv4 else None

    def worker() -> None:
        nonlocal total_bytes
        while time.monotonic() < t_end and not _BENCH_ABORT.is_set():
            conn = None
            try:
                conn = http.client.HTTPSConnection(
                    MENSURA_HOST, timeout=3.5, context=_SSL_CTX, source_address=src_addr
                )
                conn.request("GET", "/api/v1/gm/large", headers={"User-Agent": "Mozilla/5.0", "Connection": "close"})
                resp = conn.getresponse()
                if resp.status != 200:
                    resp.read()
                    continue
                while time.monotonic() < t_end and not _BENCH_ABORT.is_set():
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    if time.monotonic() >= t_start:
                        with lock:
                            total_bytes += len(chunk)
            except Exception:
                time.sleep(0.05)
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass

    ws = [threading.Thread(target=worker, daemon=True) for _ in range(threads)]
    for w in ws:
        w.start()
    for w in ws:
        w.join(timeout=max(0.2, (t_end + 1.2) - time.monotonic()))
    return round(total_bytes * 8.0 / window / 1e6, 2)


def _bench_wait_wan(bind_ipv4: Optional[str], timeout_sec: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout_sec
    src_addr = (bind_ipv4, 0) if bind_ipv4 else None
    while time.monotonic() < deadline and not _BENCH_ABORT.is_set():
        conn = None
        try:
            conn = http.client.HTTPSConnection(
                MENSURA_HOST, timeout=1.8, context=_SSL_CTX, source_address=src_addr
            )
            conn.request("GET", "/api/v1/gm/small", headers={"User-Agent": "Mozilla/5.0", "Connection": "close"})
            resp = conn.getresponse()
            resp.read()
            if resp.status == 200:
                return True
        except Exception:
            pass
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
        time.sleep(0.4)
    return False


def _bench_wait_reg(timeout_sec: float = 9.0, ssys: int = 0) -> tuple[bool, dict[str, Any]]:
    deadline = time.monotonic() + timeout_sec
    last_srv: dict[str, Any] = {}
    while time.monotonic() < deadline and not _BENCH_ABORT.is_set():
        cereg = send_diag_at("AT+CEREG?", timeout=0.9, blocking=True) or ""
        raw_srv = send_diag_at(f"AT+SPENGMD={ssys},6,0", timeout=0.9, blocking=True) or ""
        srv = parse_spengmd_serving(raw_srv)
        if not srv and ssys != 0:
            srv = parse_spengmd_serving(send_diag_at("AT+SPENGMD=0,6,0", timeout=0.9, blocking=True) or "")
        if srv:
            last_srv = srv
        if RE_CEREG_OK.search(cereg) and srv.get("band_num", 0) > 0 and srv.get("earfcn", 0) > 0:
            return True, srv
        time.sleep(0.8)
    return False, last_srv


def _bench_worker(
    bands: list[int],
    auto_lock_best: bool,
    bind_ipv4: Optional[str],
    bind_iface: Optional[str],
    ssys: int = 0,
) -> None:
    orig_bands: Optional[list[int]] = None
    best_band: Optional[int] = None
    best_dl = -1.0
    no_svc_streak = 0
    results: list[dict[str, Any]] = []

    try:
        eng0 = get_full_engineering(blocking=True)
        bl0 = eng0.get("band_lock") or {}
        if not bl0.get("is_default") and bl0.get("enabled_bands"):
            orig_bands = list(bl0["enabled_bands"])

        for idx, b in enumerate(bands):
            if _BENCH_ABORT.is_set():
                break
            with _BENCH_LOCK:
                _BENCH_STATE["current_band"] = b
                _BENCH_STATE["phase"] = f"正在测试 B{b}（{idx + 1}/{len(bands)}）"

            # Guard against firmware ~35s no-service SIM failover watchdog.
            if no_svc_streak >= 2:
                with _BENCH_LOCK:
                    _BENCH_STATE["phase"] = "短暂恢复默认频段以重置无服务看门狗…"
                set_band_lock(orig_bands)
                _bench_wait_reg(timeout_sec=8.0, ssys=ssys)
                no_svc_streak = 0

            ok, _ = set_band_lock([b])
            reg_ok, srv = _bench_wait_reg(timeout_sec=9.0, ssys=ssys) if ok else (False, {})
            if not reg_ok:
                no_svc_streak += 1
                row = {
                    "band": b,
                    "band_label": f"B{b}",
                    "status": "无服务",
                    "dl_bw_mhz": "--",
                    "earfcn": None,
                    "pci": None,
                    "rsrp_dbm": None,
                    "rsrq_db": None,
                    "ping_ms": None,
                    "loss_pct": None,
                    "dl_mbps": 0.0,
                }
            else:
                no_svc_streak = 0
                _bench_wait_wan(bind_ipv4, timeout_sec=5.0)
                ping_ms, loss_pct = _bench_ping(bind_iface)
                dl_mbps = _bench_download(bind_ipv4) if not _BENCH_ABORT.is_set() else 0.0
                row = {
                    "band": b,
                    "band_label": f"B{b}",
                    "status": "正常",
                    "dl_bw_mhz": srv.get("dl_bw_mhz") or "--",
                    "earfcn": srv.get("earfcn"),
                    "pci": srv.get("pci"),
                    "rsrp_dbm": srv.get("rsrp_dbm"),
                    "rsrq_db": srv.get("rsrq_db"),
                    "ping_ms": ping_ms,
                    "loss_pct": loss_pct,
                    "dl_mbps": dl_mbps,
                }
                if dl_mbps > best_dl:
                    best_dl = dl_mbps
                    best_band = b

            results.append(row)
            with _BENCH_LOCK:
                _BENCH_STATE["completed"] = idx + 1
                _BENCH_STATE["results"] = list(results)
    except Exception as exc:
        with _BENCH_LOCK:
            _BENCH_STATE["error"] = str(exc)
    finally:
        aborted = _BENCH_ABORT.is_set()
        if auto_lock_best and best_band is not None and not aborted:
            target = [best_band]
            applied_desc = f"已自动锁定最快频段 B{best_band}（{best_dl:.2f} Mbps）"
        else:
            target = orig_bands
            applied_desc = (
                "已恢复原频段设置"
                if not aborted
                else "已取消测速并恢复原频段设置"
            )
        with _BENCH_LOCK:
            _BENCH_STATE["phase"] = "正在恢复频段并确认驻网…"
        set_band_lock(target)
        _bench_wait_reg(timeout_sec=10.0, ssys=ssys)
        with _BENCH_LOCK:
            _BENCH_STATE["running"] = False
            _BENCH_STATE["current_band"] = None
            _BENCH_STATE["phase"] = "done"
            _BENCH_STATE["applied_band"] = best_band if (auto_lock_best and best_band and not aborted) else None
            _BENCH_STATE["summary"] = applied_desc
            _BENCH_STATE["finished_at"] = time.strftime("%H:%M:%S")


def start_band_benchmark(
    bands: list[int],
    auto_lock_best: bool = True,
    bind_ipv4: Optional[str] = None,
    bind_iface: Optional[str] = None,
    ssys: int = 0,
) -> tuple[bool, str]:
    clean = sorted({int(b) for b in bands if int(b) in SUPPORTED_BANDS})
    if not clean:
        return False, "请至少勾选一个支持的 LTE 频段"
    if not find_diag_port():
        return False, "未检测到 USB DIAG 端口"
    with _BENCH_LOCK:
        if _BENCH_STATE["running"]:
            return False, "频段测速任务正在运行中"
        _BENCH_ABORT.clear()
        _BENCH_STATE.update(
            {
                "running": True,
                "current_band": clean[0],
                "phase": f"准备测速 {len(clean)} 个频段…",
                "completed": 0,
                "total": len(clean),
                "results": [],
                "applied_band": None,
                "summary": "",
                "error": None,
                "started_at": time.strftime("%H:%M:%S"),
                "finished_at": None,
            }
        )
    t = threading.Thread(
        target=_bench_worker,
        args=(clean, auto_lock_best, bind_ipv4, bind_iface, 1 if ssys == 1 else 0),
        name="mifi-band-bench",
        daemon=True,
    )
    t.start()
    return True, f"已开始测速 {len(clean)} 个频段（约需 {len(clean) * 12} 秒）"


def _decode_ussd_text(text: str, dcs_str: Optional[str]) -> str:
    if not text:
        return ""
    if dcs_str == "72" and re.fullmatch(r"[0-9A-Fa-f]+", text) and len(text) % 4 == 0:
        try:
            return bytes.fromhex(text).decode("utf-16-be")
        except Exception:
            pass
    return text


def send_ussd(code: str) -> dict[str, Any]:
    code = code.strip()
    if not RE_USSD_CODE.match(code):
        return {"ok": False, "error": "USSD 代码仅支持数字、*、# 和 +"}
    port = find_diag_port()
    if not port:
        return {"ok": False, "error": "未检测到 USB DIAG 端口"}
    with _diag_file_lock(blocking=True) as locked:
        if not locked:
            return {"ok": False, "error": "DIAG 通道正忙"}
        fd = None
        try:
            fd = _open_diag_fd(port)
            _select_ssys_on_fd(fd, None)
            raw = _send_at_on_fd(fd, f'AT+CUSD=1,"{code}",15', timeout=6.5, wait_cusd=True)
            m = RE_CUSD.search(raw)
            if m:
                decoded = _decode_ussd_text(m.group(2) or "", m.group(3))
                return {"ok": True, "response": decoded or raw, "status": int(m.group(1))}
            if "ERROR" in raw:
                return {"ok": False, "error": f"运营商或当前卡不支持 USSD：{raw}"}
            return {"ok": True, "response": raw or "已发送，暂未收到网络返回"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        finally:
            if fd is not None:
                os.close(fd)


class _DiagATPtyBridge:
    """Bridges standard raw serial AT (used by lpac) onto Unisoc 0x7E/0x68 DIAG frames."""

    def __init__(self, diag_fd: int) -> None:
        self.diag_fd = diag_fd
        self.master_fd, self.slave_fd = pty.openpty()
        attrs = termios.tcgetattr(self.slave_fd)
        attrs[0] = 0
        attrs[1] = 0
        attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
        attrs[3] = 0
        attrs[4] = attrs[5] = termios.B115200
        termios.tcsetattr(self.slave_fd, termios.TCSANOW, attrs)
        self.slave_path = os.ttyname(self.slave_fd)
        self.last_cme_error: Optional[str] = None
        self.last_ccho_error: Optional[str] = None
        self._csim_sessions: dict[int, int] = {}
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, name="diag-at-pty", daemon=True)

    def _csim_tx(self, apdu_hex: str, timeout: float = 15.0) -> Optional[tuple[str, str]]:
        apdu_u = apdu_hex.upper()
        raw = _send_at_on_fd(self.diag_fd, f'AT+CSIM={len(apdu_u)},"{apdu_u}"', timeout=timeout)
        m = RE_CSIM.search(raw)
        if not m:
            return None
        hx = m.group(2).upper()
        if len(hx) < 4:
            return ("", hx)
        return (hx[:-4], hx[-4:])

    def _handle_ccho_with_fallback(self, line: str, upper: str) -> str:
        raw = _send_at_on_fd(self.diag_fd, line, timeout=5.0)
        mc = RE_CCHO_RESP.search(raw)
        if mc and "ERROR" not in raw.upper():
            sid = int(mc.group(1))
            self._csim_sessions.pop(sid, None)
            return self._format_at_for_lpac(upper, raw)

        formatted_err = self._format_at_for_lpac(upper, raw)
        ma = RE_CCHO_CMD.match(line)
        if not ma:
            return formatted_err
        aid = ma.group(1).upper()
        if len(aid) % 2 != 0 or len(aid) > 32:
            return formatted_err

        mc_open = self._csim_tx("0070000001", timeout=3.0)
        if not mc_open or mc_open[1] != "9000" or len(mc_open[0]) != 2:
            return formatted_err
        ch = int(mc_open[0], 16)
        if not (1 <= ch <= 3):
            return formatted_err

        aid_len = len(aid) // 2
        selected = False
        for p2 in ("00", "04"):
            sel = self._csim_tx(f"{ch:02X}A404{p2}{aid_len:02X}{aid}", timeout=5.0)
            if not sel:
                break
            _, sw = sel
            for _ in range(16):
                if not sw.startswith("61"):
                    break
                gr = self._csim_tx(f"{ch:02X}C00000{sw[2:4]}", timeout=5.0)
                if not gr:
                    sw = ""
                    break
                _, sw = gr
            if sw == "9000":
                selected = True
                break
            if sw != "6A86":
                break

        if selected:
            self._csim_sessions[1] = ch
            self.last_ccho_error = None
            return "\r\n+CCHO: 1\r\nOK\r\n"

        self._csim_tx(f"007080{ch:02X}00", timeout=3.0)
        return formatted_err

    def _handle_cgla_with_fallback(self, line: str, upper: str) -> str:
        mg = RE_CGLA_CMD.match(line)
        if mg:
            sid = int(mg.group(1))
            if sid in self._csim_sessions:
                ch = self._csim_sessions[sid]
                apdu_hex = mg.group(3).upper()
                if len(apdu_hex) < 8 or len(apdu_hex) % 2 != 0:
                    return "\r\nERROR\r\n"
                cla = (int(apdu_hex[:2], 16) & 0xFC) | (ch & 0x03)
                apdu_rw = f"{cla:02X}{apdu_hex[2:]}"
                tx = self._csim_tx(apdu_rw, timeout=18.0)
                if not tx:
                    return "\r\nERROR\r\n"
                data_hex, sw = tx
                if sw.startswith("6C") and len(apdu_rw) == 10:
                    tx2 = self._csim_tx(apdu_rw[:8] + sw[2:4], timeout=18.0)
                    if not tx2:
                        return "\r\nERROR\r\n"
                    data_hex, sw = tx2
                acc = data_hex
                for _ in range(32):
                    if not sw.startswith("61"):
                        break
                    gr = self._csim_tx(f"{cla:02X}C00000{sw[2:4]}", timeout=10.0)
                    if not gr:
                        return "\r\nERROR\r\n"
                    acc += gr[0]
                    sw = gr[1]
                full = acc + sw
                return f"\r\n+CGLA: {len(full)},{full}\r\nOK\r\n"
        raw = _send_at_on_fd(self.diag_fd, line, timeout=18.0)
        return self._format_at_for_lpac(upper, raw)

    def _handle_cchc_with_fallback(self, line: str, upper: str) -> str:
        mh = RE_CCHC_CMD.match(line)
        if mh:
            sid = int(mh.group(1))
            if sid in self._csim_sessions:
                ch = self._csim_sessions.pop(sid)
                if ch > 0:
                    self._csim_tx(f"007080{ch:02X}00", timeout=3.0)
                return "\r\nOK\r\n"
        raw = _send_at_on_fd(self.diag_fd, line, timeout=3.0)
        return self._format_at_for_lpac(upper, raw)

    def _format_at_for_lpac(self, cmd_upper: str, raw: str) -> str:
        out_lines: list[str] = []
        for line in raw.splitlines():
            s = line.strip()
            if not s:
                continue
            su = s.upper()
            if su.startswith("+CME ERROR") or su.startswith("+CMS ERROR"):
                self.last_cme_error = s
                if cmd_upper.startswith("AT+CCHO=") and not cmd_upper.startswith("AT+CCHO=?"):
                    self.last_ccho_error = s
                out_lines.append("ERROR")
            else:
                out_lines.append(s)
        if not out_lines:
            return "\r\nERROR\r\n"
        if out_lines[-1] not in ("OK", "ERROR"):
            out_lines.append("ERROR")
        return "\r\n" + "\r\n".join(out_lines) + "\r\n"

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=1.5)
        for fd in (self.master_fd, self.slave_fd):
            try:
                os.close(fd)
            except OSError:
                pass

    def _serve(self) -> None:
        buf = b""
        while not self._stop.is_set():
            r, _, _ = select.select([self.master_fd], [], [], 0.05)
            if not r:
                continue
            try:
                chunk = os.read(self.master_fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            buf += chunk
            while b"\r" in buf or b"\n" in buf:
                pos_r = buf.find(b"\r")
                pos_n = buf.find(b"\n")
                cuts = [p for p in (pos_r, pos_n) if p != -1]
                cut = min(cuts)
                line = buf[:cut].decode("ascii", errors="ignore").strip()
                buf = buf[cut + 1 :].lstrip(b"\r\n")
                if not line:
                    continue
                upper = line.upper()
                if upper in ("AT", "ATE0", "ATE1") or upper.startswith(("AT+CMEE=", "ATQ0", "ATV1")):
                    resp = "\r\nOK\r\n"
                elif upper.startswith("AT+CCHO=") and not upper.startswith("AT+CCHO=?"):
                    resp = self._handle_ccho_with_fallback(line, upper)
                elif upper.startswith("AT+CGLA=") and not upper.startswith("AT+CGLA=?"):
                    resp = self._handle_cgla_with_fallback(line, upper)
                elif upper.startswith("AT+CCHC=") and not upper.startswith("AT+CCHC=?"):
                    resp = self._handle_cchc_with_fallback(line, upper)
                else:
                    raw = _send_at_on_fd(self.diag_fd, line, timeout=3.0)
                    resp = self._format_at_for_lpac(upper, raw)
                try:
                    data = resp.encode("ascii", errors="ignore")
                    view = memoryview(data)
                    sent = 0
                    while sent < len(view):
                        n = os.write(self.master_fd, view[sent:])
                        if n <= 0:
                            break
                        sent += n
                except OSError:
                    return


def _parse_lpac_output(stdout_text: str) -> tuple[bool, Any, Optional[str]]:
    last_payload = None
    for line in stdout_text.splitlines():
        s = line.strip()
        if not s.startswith("{"):
            continue
        try:
            obj = json.loads(s)
        except Exception:
            continue
        if obj.get("type") == "lpa":
            payload = obj.get("payload") or {}
            last_payload = payload
    if last_payload is None:
        return False, None, stdout_text.strip() or "lpac 未返回 JSON 数据"
    code = last_payload.get("code")
    if code == 0:
        return True, last_payload.get("data"), None
    return False, last_payload.get("data"), str(last_payload.get("message") or last_payload.get("data") or f"lpac 错误码 {code}")


def _is_local_proxy_listening(host: str = "127.0.0.1", port: int = 7890, timeout: float = 0.2) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _run_lpac_with_bridge(
    diag_fd: int,
    bridge: _DiagATPtyBridge,
    args: list[str],
    timeout: float = 45.0,
    use_proxy: bool = False,
    ssys: Optional[int] = 1,
) -> dict[str, Any]:
    env = os.environ.copy()
    env["LPAC_APDU"] = "at"
    env["LPAC_APDU_AT_DEVICE"] = bridge.slave_path
    env["AT_DEVICE"] = bridge.slave_path
    if use_proxy and _is_local_proxy_listening("127.0.0.1", 7890, timeout=0.2):
        env["HTTP_PROXY"] = "http://127.0.0.1:7890"
        env["HTTPS_PROXY"] = "http://127.0.0.1:7890"
        env["ALL_PROXY"] = "http://127.0.0.1:7890"
        env["NO_PROXY"] = "localhost,127.0.0.1,192.168.0.1"

    is_version = args[:1] == ["version"]
    if not is_version:
        if ssys in (0, 1):
            _select_ssys_on_fd(diag_fd, ssys)
        # Wait briefly while SIM reports busy (14) or settling right after slot switch (10).
        busy_deadline = time.monotonic() + 4.5
        while time.monotonic() < busy_deadline:
            cpin = _send_at_on_fd(diag_fd, "AT+CPIN?", timeout=1.0)
            if "+CME ERROR: 14" in cpin or (
                "+CME ERROR: 10" in cpin and (busy_deadline - time.monotonic()) > 2.5
            ):
                time.sleep(0.5)
                continue
            break

    max_attempts = 1 if is_version else 3
    last_res: dict[str, Any] = {"ok": False, "driver": "at", "data": None, "error": "unknown"}
    for attempt in range(max_attempts):
        if not is_version and ssys in (0, 1):
            _select_ssys_on_fd(diag_fd, ssys)
        bridge.last_cme_error = None
        bridge.last_ccho_error = None
        proc = subprocess.run(
            [_resolve_lpac_bin(), *args],
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        ok, data, err = _parse_lpac_output(proc.stdout)
        last_res = {"ok": ok, "driver": "at", "data": data, "error": err}
        if ok:
            return last_res
        if (err or "").strip() == "euicc_init" and attempt + 1 < max_attempts:
            time.sleep(1.3)
            continue
        break

    if not last_res["ok"] and (last_res.get("error") or "").strip() == "euicc_init":
        cpin = _send_at_on_fd(diag_fd, "AT+CPIN?", timeout=1.0)
        if "+CPIN: READY" in cpin:
            last_res["error"] = (
                "已识别到外置 SIM 卡，但无法打开 eUICC 管理通道 (ISD-R)，该卡可能为普通 SIM 卡或未开放 AT 管理权限"
            )
        else:
            last_res["error"] = (
                "外置卡槽暂未检测到就绪的实体 eSIM（请确认卡片已插紧；若刚切卡可隔 2 秒再点刷新）"
            )
        if bridge.last_ccho_error:
            last_res["ccho_error"] = bridge.last_ccho_error
    return last_res


def run_lpac(
    args: list[str],
    timeout: float = 45.0,
    use_proxy: bool = False,
    ssys: Optional[int] = 1,
) -> dict[str, Any]:
    lpac_bin = _resolve_lpac_bin()
    if not ((os.path.isfile(lpac_bin) and os.access(lpac_bin, os.X_OK)) or shutil.which(lpac_bin)):
        return {"ok": False, "error": "未找到可执行 lpac（请安装 lpac 至 PATH 或 ~/.local/bin/lpac，或设置 LPAC_BIN 环境变量）"}
    port = find_diag_port()
    if not port:
        return {"ok": False, "error": "未检测到 USB DIAG 端口（需插上 USB 数据线）"}

    with _diag_file_lock(blocking=True) as locked:
        if not locked:
            return {"ok": False, "error": "DIAG 通道正忙，请稍后重试"}
        diag_fd = None
        bridge = None
        try:
            diag_fd = _open_diag_fd(port)
            bridge = _DiagATPtyBridge(diag_fd)
            bridge.start()
            return _run_lpac_with_bridge(
                diag_fd, bridge, args, timeout=timeout, use_proxy=use_proxy, ssys=ssys
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "lpac 操作超时"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        finally:
            if bridge is not None:
                bridge.close()
            if diag_fd is not None:
                try:
                    os.close(diag_fd)
                except OSError:
                    pass


def main() -> int:
    parser = argparse.ArgumentParser(description="联想随身 WiFi SPRD DIAG/AT 工程工具")
    parser.add_argument("--self-test", action="store_true", help="运行只读传感器、基站与 lpac 桥接自检")
    parser.add_argument("--at", default="", help="通过 0x7E/0x68 隧道发送单条 AT 指令")
    parser.add_argument("--probe-esim", action="store_true", help="通过 lpac 读取当前卡槽 eUICC 信息")
    args = parser.parse_args()

    if args.at:
        out = send_diag_at(args.at, timeout=3.0)
        print(out if out is not None else "ERROR: no diag port or busy")
        return 0 if out is not None else 1

    if args.probe_esim:
        print(json.dumps(run_lpac(["chip", "info"]), ensure_ascii=False, indent=2))
        return 0

    if args.self_test:
        quick = get_quick_telemetry(blocking=True)
        eng = get_full_engineering(blocking=True)
        lpac_ver = run_lpac(["version"], timeout=10.0)
        summary = {
            "diag_port": find_diag_port(),
            "quick_ok": quick.get("ok"),
            "cpu_temp_c": eng.get("cpu_temp_c"),
            "board_temp_c": eng.get("board_temp_c"),
            "battery_mv": eng.get("battery_mv"),
            "serving_cell": eng.get("serving_cell"),
            "neighbors_count": len(eng.get("neighbors") or []),
            "band_lock": eng.get("band_lock"),
            "cell_lock": eng.get("cell_lock"),
            "power_policy": eng.get("power_policy"),
            "stations_count": len(eng.get("stations") or []),
            "ipfilter_chains": eng.get("ipfilter_chains"),
            "netinfo_mtus": eng.get("netinfo_mtus"),
            "wifi_adv": eng.get("wifi_adv"),
            "lpac_bridge_version": lpac_ver,
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        ok = bool(eng.get("available") and eng.get("cpu_temp_c") is not None and lpac_ver.get("ok"))
        return 0 if ok else 1

    print(json.dumps(get_full_engineering(blocking=True), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
