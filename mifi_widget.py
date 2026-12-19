#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Minimalist dark desktop widget for Lenovo Unisoc 4G Pocket Wi-Fi (1782:4d27)."""

from __future__ import annotations

import argparse
import collections
import fcntl
import glob
import ipaddress
import json
import os
import re
import select
import signal
import subprocess
import sys
import tempfile
import termios
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

APP_ID = "lenovo-mifi-widget"
APP_TITLE = "随身网络"
USB_VENDOR = "1782"
USB_PRODUCT = "4d27"
DEFAULT_SSID = ""
PANEL_URL = "http://127.0.0.1:8765/"
ADMIN_URL = "http://192.168.0.1/"
PUBLIC_PING_HOST = "223.5.5.5"
DEFAULT_GW = "192.168.0.1"
HISTORY_LEN = 60
PING_WINDOW = 20

SIM_SLOT_LABELS = {
    0: "内置移动 (eSIM1)",
    1: "内置 CMHK (eSIM2)",
    2: "外置插拔卡",
}

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
ICON_PATH = SCRIPT_DIR / "icon.svg"


def ensure_panel_running() -> bool:
    try:
        from mifi_panel import start_panel_background_server

        return bool(start_panel_background_server())
    except Exception:
        panel_script = SCRIPT_DIR / "mifi_panel.py"
        if panel_script.is_file():
            subprocess.Popen(
                [sys.executable, str(panel_script)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return True
        return False
STATE_DIR = Path.home() / ".config" / APP_ID
STATE_FILE = STATE_DIR / "state.json"
STATE_LOCK_FILE = "/tmp/lenovo-mifi-state.lock"

TELEMETRY_CANDIDATES = [
    "/dev/lenovo-mifi-telemetry",
    "/dev/serial/by-id/usb-Unisoc_Unisoc_Phone_Unisoc_Phone-if02-port0",
]

RE_CESQ = re.compile(
    r"\+CESQ:\s*(\d+),(\d+),(\d+),(\d+),(\d+),(\d+)(?:,(\d+))?(?:,(\d+))?"
)
RE_CSQ = re.compile(r"\+CSQ:\s*(\d+),(\d+)")
RE_SPPCI = re.compile(r"\+SPPCI:\s*([0-9A-Fa-f]+)")
RE_PING_TIME = re.compile(r"time[=<]([\d.]+)\s*ms")
RE_IW_SSID = re.compile(r"SSID:\s*(.+)")
RE_IW_SIGNAL = re.compile(r"signal:\s*(-?\d+(?:\.\d+)?)\s*dBm")
RE_IW_RX = re.compile(r"rx bitrate:\s*([\d.]+\s*\S+)")
RE_IW_TX = re.compile(r"tx bitrate:\s*([\d.]+\s*\S+)")
RE_IW_FREQ = re.compile(r"freq:\s*([\d.]+)")
RE_JSONP_WRAP = re.compile(r"^\s*[A-Za-z0-9_$.]+\s*\((.*)\)\s*;?\s*$", re.DOTALL)
RE_TRAFFIC_STR = re.compile(r"^\s*([\d.]+)\s*([KMGT]?B?)\s*$", re.IGNORECASE)
RE_INT_TOKEN = re.compile(r"-?\d+")

CARRIER_MAP = {
    "CMCC": "移动",
    "CUCC": "联通",
    "UNICOM": "联通",
    "CTCC": "电信",
    "TELECOM": "电信",
    "CBN": "广电",
}


def extract_jsonp_payload(text: str) -> str:
    m = RE_JSONP_WRAP.match(text)
    if not m:
        return text.strip()
    inner = m.group(1).strip()
    if inner.startswith('"'):
        try:
            decoded = json.loads(inner)
            if isinstance(decoded, str):
                return decoded
        except Exception:
            return inner.strip('"')
    return inner


def extract_xml_tag(xml_text: str, tag: str) -> Optional[str]:
    m = re.search(rf"<{re.escape(tag)}>\s*(.*?)\s*</{re.escape(tag)}>", xml_text, re.DOTALL)
    if not m:
        return None
    val = m.group(1).strip()
    return val if val else None


def parse_int_token(raw: Optional[str]) -> Optional[int]:
    if not raw:
        return None
    m = RE_INT_TOKEN.search(raw)
    if not m:
        return None
    try:
        return int(m.group(0))
    except ValueError:
        return None


def normalize_network_type(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    collapsed = re.sub(r"\s+", " ", raw).strip()
    if not collapsed:
        return None
    parts = collapsed.split(" ")
    first = parts[0].upper()
    if first in CARRIER_MAP:
        parts[0] = CARRIER_MAP[first]
    return " ".join(parts)


def format_band(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    s = raw.strip()
    if not s or s in ("--", "0"):
        return None
    if s.isdigit():
        return f"B{s}"
    return s.upper()


def format_traffic_str(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    m = RE_TRAFFIC_STR.match(raw)
    if not m:
        return raw.strip() or None
    try:
        val = float(m.group(1))
    except ValueError:
        return raw.strip() or None
    unit = m.group(2).upper()
    if unit in ("K", "M", "G", "T"):
        unit += "B"
    elif not unit:
        unit = "B"
    if unit in ("GB", "TB"):
        return f"{val:.2f} {unit}"
    if unit in ("MB", "KB"):
        return f"{val:.1f} {unit}" if val < 100 else f"{val:.0f} {unit}"
    return f"{val:.0f} {unit}"


def format_rate(bps: float) -> str:
    if bps < 0:
        bps = 0.0
    if bps < 1024:
        return f"{bps:.0f} B/s"
    if bps < 1024 * 1024:
        return f"{bps / 1024:.0f} KB/s"
    return f"{bps / (1024 * 1024):.1f} MB/s"


def format_bytes(num: int) -> str:
    if num < 1024:
        return f"{num} B"
    if num < 1024 * 1024:
        return f"{num / 1024:.1f} KB"
    if num < 1024 * 1024 * 1024:
        return f"{num / (1024 * 1024):.1f} MB"
    return f"{num / (1024 * 1024 * 1024):.2f} GB"


def signal_rating(rsrp_dbm: Optional[int]) -> tuple[str, str, int]:
    """Return (label, hex_accent_color, bars_0_to_4)."""
    if rsrp_dbm is None:
        return ("未就绪", "#636366", 0)
    if rsrp_dbm >= -80:
        return ("极佳", "#30D158", 4)
    if rsrp_dbm >= -88:
        return ("良好", "#30D158", 3)
    if rsrp_dbm >= -98:
        return ("一般", "#FFD60A", 2)
    return ("较弱", "#FF453A", 1)


def find_telemetry_port() -> Optional[str]:
    for cand in TELEMETRY_CANDIDATES:
        if os.path.exists(cand) and os.access(cand, os.R_OK):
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
                    if Path(if_num_p).read_text().strip() != "02":
                        continue
                except OSError:
                    continue
                for tty in sorted(glob.glob(os.path.join(if_dir, "ttyUSB*"))):
                    port = os.path.join("/dev", os.path.basename(tty))
                    if os.path.exists(port) and os.access(port, os.R_OK):
                        return port
    return None


def find_usb_rndis_iface() -> Optional[str]:
    for net_path in sorted(glob.glob("/sys/class/net/*")):
        iface = os.path.basename(net_path)
        dev_link = os.path.join(net_path, "device")
        if not os.path.exists(dev_link):
            continue
        real = os.path.realpath(dev_link)
        cur = real
        for _ in range(4):
            vid_p = os.path.join(cur, "idVendor")
            pid_p = os.path.join(cur, "idProduct")
            if os.path.isfile(vid_p) and os.path.isfile(pid_p):
                try:
                    vid = Path(vid_p).read_text().strip().lower()
                    pid = Path(pid_p).read_text().strip().lower()
                    if vid == USB_VENDOR and pid == USB_PRODUCT:
                        return iface
                except OSError:
                    pass
                break
            parent = os.path.dirname(cur)
            if parent == cur:
                break
            cur = parent
    return None


def read_iface_bytes(iface: str) -> tuple[int, int]:
    try:
        rx = int(Path(f"/sys/class/net/{iface}/statistics/rx_bytes").read_text().strip())
        tx = int(Path(f"/sys/class/net/{iface}/statistics/tx_bytes").read_text().strip())
        return rx, tx
    except (OSError, ValueError):
        return 0, 0


def iface_is_up(iface: str) -> bool:
    try:
        flags = int(Path(f"/sys/class/net/{iface}/flags").read_text().strip(), 16)
        return bool(flags & 0x1)
    except (OSError, ValueError):
        return False


def get_iface_addrs(iface: str) -> tuple[Optional[str], Optional[str]]:
    try:
        out = subprocess.check_output(
            ["ip", "-j", "addr", "show", "dev", iface],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
        data = json.loads(out)
    except Exception:
        return None, None
    ipv4 = None
    ipv6 = None
    if data:
        for info in data[0].get("addr_info", []):
            fam = info.get("family")
            local = info.get("local")
            scope = info.get("scope")
            if fam == "inet" and scope == "global" and not ipv4:
                ipv4 = local
            elif fam == "inet6" and scope == "global" and not ipv6:
                ipv6 = local
    return ipv4, ipv6


def get_iface_gateway(iface: str) -> Optional[str]:
    try:
        out = subprocess.check_output(
            ["ip", "-4", "route", "show", "default", "dev", iface],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
        m = re.search(r"\bvia\s+(\d+\.\d+\.\d+\.\d+)", out)
        if m:
            return m.group(1)
    except Exception:
        pass
    return None


def find_wifi_ifaces() -> list[str]:
    ifaces: list[str] = []
    for net_path in sorted(glob.glob("/sys/class/net/*")):
        if os.path.isdir(os.path.join(net_path, "wireless")) or os.path.isdir(
            os.path.join(net_path, "phy80211")
        ):
            ifaces.append(os.path.basename(net_path))
    return ifaces


def same_ipv4_subnet24(ip_a: Optional[str], ip_b: Optional[str]) -> bool:
    if not ip_a or not ip_b:
        return False
    try:
        return ipaddress.IPv4Address(ip_a).packed[:3] == ipaddress.IPv4Address(ip_b).packed[:3]
    except ValueError:
        return False


def get_custom_gateway() -> str:
    raw = str(load_ui_state().get("custom_gateway") or "").strip()
    if not raw:
        return ""
    try:
        ipaddress.IPv4Address(raw)
        return raw
    except ValueError:
        return ""


def get_saved_target_ssid() -> str:
    return (
        os.environ.get("LENOVO_MIFI_SSID", "").strip()
        or str(load_ui_state().get("target_ssid") or "").strip()
    )


def get_wifi_info(
    target_ssid: str = "",
    expected_gw: str = DEFAULT_GW,
    probe_cache: Optional[dict[tuple[str, str], tuple[bool, float]]] = None,
    usb_connected: bool = False,
) -> dict:
    info: dict = {
        "connected": False,
        "iface": None,
        "ssid": None,
        "signal_dbm": None,
        "rx_rate": None,
        "tx_rate": None,
        "freq": None,
    }
    want_ssid = target_ssid.strip() or get_saved_target_ssid()
    for iface in find_wifi_ifaces():
        try:
            out = subprocess.check_output(
                ["iw", "dev", iface, "link"],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=2,
            )
        except Exception:
            continue
        if "Not connected" in out:
            continue
        m_ssid = RE_IW_SSID.search(out)
        if not m_ssid:
            continue
        ssid = m_ssid.group(1).strip()
        sig_dbm = None
        m_sig = RE_IW_SIGNAL.search(out)
        if m_sig:
            sig_dbm = int(round(float(m_sig.group(1))))
        m_rx = RE_IW_RX.search(out)
        m_tx = RE_IW_TX.search(out)
        m_freq = RE_IW_FREQ.search(out)

        if want_ssid:
            matched = ssid == want_ssid
        else:
            iface_gw = get_iface_gateway(iface)
            ip4, _ = get_iface_addrs(iface)
            on_subnet = (iface_gw == expected_gw) or same_ipv4_subnet24(ip4, expected_gw)
            if not on_subnet:
                matched = False
            elif usb_connected:
                matched = True
            else:
                probe_gw = iface_gw or expected_gw
                cache_key = (ssid, probe_gw)
                now = time.time()
                cached = probe_cache.get(cache_key) if probe_cache is not None else None
                if cached is not None and (cached[0] or (now - cached[1] < 60.0)):
                    matched = cached[0]
                else:
                    is_mifi = False
                    try:
                        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                        req = urllib.request.Request(
                            f"http://{probe_gw}/jsonp_dashboard?callback=cb",
                            headers={"User-Agent": APP_ID, "Connection": "close"},
                        )
                        with opener.open(req, timeout=1.5) as resp:
                            body = resp.read(16384).decode("utf-8", errors="ignore")
                        is_mifi = "<deviceinfo>" in body
                    except Exception:
                        is_mifi = False
                    if probe_cache is not None:
                        probe_cache[cache_key] = (is_mifi, now)
                    matched = is_mifi

        info["iface"] = iface
        info["ssid"] = ssid
        info["signal_dbm"] = sig_dbm
        info["rx_rate"] = m_rx.group(1) if m_rx else None
        info["tx_rate"] = m_tx.group(1) if m_tx else None
        info["freq"] = m_freq.group(1) if m_freq else None
        if matched:
            info["connected"] = True
            return info
    return info


@dataclass
class MiFiState:
    telemetry_port: Optional[str] = None
    telemetry_ok: bool = False
    telemetry_error: str = ""
    rsrp_dbm: Optional[int] = None
    rsrq_db: Optional[float] = None
    csq_a: Optional[int] = None
    csq_b: Optional[int] = None
    ext1: Optional[int] = None
    ext2: Optional[int] = None
    pci: Optional[int] = None
    last_telemetry_ts: float = 0.0

    api_ok: bool = False
    api_rsrp_dbm: Optional[int] = None
    band: Optional[str] = None
    sinr_db: Optional[int] = None
    battery_pct: Optional[int] = None
    is_charging: bool = False
    network_label: Optional[str] = None
    client_count: Optional[int] = None
    uptime_str: Optional[str] = None
    wan_ip: Optional[str] = None
    fw_version: Optional[str] = None
    mifi_total_traffic: Optional[str] = None
    sim_slot: Optional[int] = None
    switching_sim: bool = False
    last_api_ts: float = 0.0

    diag_ok: bool = False
    earfcn: Optional[int] = None
    cpu_temp_c: Optional[int] = None
    board_temp_c: Optional[int] = None
    battery_mv: Optional[int] = None

    peak_rsrp_dbm: Optional[int] = None
    min_rsrp_dbm: Optional[int] = None
    is_new_peak: bool = False
    peak_flash_until: float = 0.0

    mode: str = "disconnected"
    usb_iface: Optional[str] = None
    active_iface: Optional[str] = None
    conflict: bool = False
    wifi_iface: Optional[str] = None
    wifi_ssid: Optional[str] = None
    wifi_rssi_dbm: Optional[int] = None
    wifi_rx_rate: Optional[str] = None
    wifi_tx_rate: Optional[str] = None
    ipv4: Optional[str] = None
    ipv6: Optional[str] = None
    gateway: str = DEFAULT_GW

    rx_rate: float = 0.0
    tx_rate: float = 0.0
    session_rx: int = 0
    session_tx: int = 0
    total_rx: int = 0
    total_tx: int = 0

    gw_ping_ms: Optional[float] = None
    pub_ping_ms: Optional[float] = None
    loss_pct: float = 0.0

    rsrp_history: collections.deque = field(
        default_factory=lambda: collections.deque(maxlen=HISTORY_LEN)
    )
    rx_history: collections.deque = field(
        default_factory=lambda: collections.deque(maxlen=HISTORY_LEN)
    )


class MiFiMonitor:
    """Thread-safe collector for 4G serial telemetry, traffic, IP, and ping."""

    def __init__(self, target_ssid: str = DEFAULT_SSID) -> None:
        self.target_ssid = target_ssid
        self.lock = threading.Lock()
        self.state = MiFiState()
        self._stop = threading.Event()
        self._net_ready = threading.Event()
        self._api_first_done = threading.Event()
        self._threads: list[threading.Thread] = []
        self._ping_outcomes: collections.deque = collections.deque(maxlen=PING_WINDOW)
        self._prev_iface: Optional[str] = None
        self._prev_bytes: Optional[tuple[int, int]] = None
        self._prev_ts: float = 0.0
        self._base_bytes: Optional[tuple[int, int]] = None
        self._last_addr_poll: float = 0.0
        self._wifi_probe_cache: dict[tuple[str, str], tuple[bool, float]] = {}

    def start(self) -> None:
        self._stop.clear()
        self._net_ready.clear()
        self._api_first_done.clear()
        for target, name in [
            (self._telemetry_loop, "mifi-telemetry"),
            (self._net_loop, "mifi-net"),
            (self._http_api_loop, "mifi-http-api"),
            (self._ping_loop, "mifi-ping"),
        ]:
            t = threading.Thread(target=target, name=name, daemon=True)
            t.start()
            self._threads.append(t)

    def stop(self) -> None:
        self._stop.set()
        self._net_ready.set()
        self._api_first_done.set()
        for t in self._threads:
            t.join(timeout=1.5)
        self._threads.clear()

    def _update_peak_locked(self, s: MiFiState, dbm: int, now: float) -> None:
        if s.peak_rsrp_dbm is None or dbm > s.peak_rsrp_dbm:
            if s.peak_rsrp_dbm is not None:
                s.peak_flash_until = now + 2.5
            s.peak_rsrp_dbm = dbm
        if s.min_rsrp_dbm is None or dbm < s.min_rsrp_dbm:
            s.min_rsrp_dbm = dbm

    def _clear_api_locked(self, s: MiFiState) -> None:
        s.api_ok = False
        s.api_rsrp_dbm = None
        s.band = None
        s.sinr_db = None
        s.battery_pct = None
        s.is_charging = False
        s.network_label = None
        s.client_count = None
        s.uptime_str = None
        s.wan_ip = None
        s.fw_version = None
        s.mifi_total_traffic = None
        s.sim_slot = None
        s.last_api_ts = 0.0
        s.diag_ok = False
        s.earfcn = None
        s.cpu_temp_c = None
        s.board_temp_c = None
        s.battery_mv = None

    def reset_peak(self) -> None:
        with self.lock:
            s = self.state
            if s.telemetry_ok and s.rsrp_dbm is not None:
                cur = s.rsrp_dbm
            elif s.diag_ok and s.rsrp_dbm is not None:
                cur = s.rsrp_dbm
            elif s.api_ok and s.api_rsrp_dbm is not None:
                cur = s.api_rsrp_dbm
            else:
                cur = None
            s.peak_rsrp_dbm = cur
            s.min_rsrp_dbm = cur
            s.peak_flash_until = 0.0
            s.is_new_peak = False

    def snapshot(self) -> dict:
        with self.lock:
            s = self.state
            return {
                "telemetry_port": s.telemetry_port,
                "telemetry_ok": s.telemetry_ok,
                "telemetry_error": s.telemetry_error,
                "rsrp_dbm": s.rsrp_dbm,
                "rsrq_db": s.rsrq_db,
                "csq_a": s.csq_a,
                "csq_b": s.csq_b,
                "ext1": s.ext1,
                "ext2": s.ext2,
                "pci": s.pci,
                "last_telemetry_ts": s.last_telemetry_ts,
                "api_ok": s.api_ok,
                "api_rsrp_dbm": s.api_rsrp_dbm,
                "band": s.band,
                "sinr_db": s.sinr_db,
                "battery_pct": s.battery_pct,
                "is_charging": s.is_charging,
                "network_label": s.network_label,
                "client_count": s.client_count,
                "uptime_str": s.uptime_str,
                "wan_ip": s.wan_ip,
                "fw_version": s.fw_version,
                "mifi_total_traffic": s.mifi_total_traffic,
                "sim_slot": s.sim_slot,
                "switching_sim": s.switching_sim,
                "diag_ok": s.diag_ok,
                "earfcn": s.earfcn,
                "cpu_temp_c": s.cpu_temp_c,
                "board_temp_c": s.board_temp_c,
                "battery_mv": s.battery_mv,
                "peak_rsrp_dbm": s.peak_rsrp_dbm,
                "min_rsrp_dbm": s.min_rsrp_dbm,
                "is_new_peak": time.time() < s.peak_flash_until,
                "mode": s.mode,
                "usb_iface": s.usb_iface,
                "active_iface": s.active_iface,
                "conflict": s.conflict,
                "wifi_iface": s.wifi_iface,
                "wifi_ssid": s.wifi_ssid,
                "wifi_rssi_dbm": s.wifi_rssi_dbm,
                "wifi_rx_rate": s.wifi_rx_rate,
                "wifi_tx_rate": s.wifi_tx_rate,
                "ipv4": s.ipv4,
                "ipv6": s.ipv6,
                "gateway": s.gateway,
                "rx_rate": s.rx_rate,
                "tx_rate": s.tx_rate,
                "session_rx": s.session_rx,
                "session_tx": s.session_tx,
                "total_rx": s.total_rx,
                "total_tx": s.total_tx,
                "gw_ping_ms": s.gw_ping_ms,
                "pub_ping_ms": s.pub_ping_ms,
                "loss_pct": s.loss_pct,
                "rsrp_history": list(s.rsrp_history),
                "rx_history": list(s.rx_history),
            }

    def _parse_telemetry_line(self, line: str) -> None:
        now = time.time()
        m = RE_CESQ.search(line)
        if m:
            rsrq_idx = int(m.group(5))
            rsrp_idx = int(m.group(6))
            ext1 = int(m.group(7)) if m.group(7) is not None else None
            ext2 = int(m.group(8)) if m.group(8) is not None else None
            rsrp_dbm = (-140 + rsrp_idx) if 0 <= rsrp_idx <= 97 else None
            rsrq_db = (-19.5 + rsrq_idx * 0.5) if 0 <= rsrq_idx <= 34 else None
            with self.lock:
                s = self.state
                s.telemetry_ok = True
                s.telemetry_error = ""
                s.last_telemetry_ts = now
                if rsrp_dbm is not None:
                    s.rsrp_dbm = rsrp_dbm
                    self._update_peak_locked(s, rsrp_dbm, now)
                if rsrq_db is not None:
                    s.rsrq_db = rsrq_db
                s.ext1 = ext1
                s.ext2 = ext2
            return

        m = RE_CSQ.search(line)
        if m:
            with self.lock:
                self.state.csq_a = int(m.group(1))
                self.state.csq_b = int(m.group(2))
                self.state.last_telemetry_ts = now
            return

        m = RE_SPPCI.search(line)
        if m:
            try:
                pci = int(m.group(1), 16)
            except ValueError:
                return
            with self.lock:
                self.state.pci = pci
                self.state.last_telemetry_ts = now

    def _telemetry_loop(self) -> None:
        while not self._stop.is_set():
            port = find_telemetry_port()
            if not port:
                with self.lock:
                    self.state.telemetry_port = None
                    self.state.telemetry_ok = False
                    self.state.telemetry_error = "未连接遥测口"
                self._stop.wait(1.5)
                continue

            fd = None
            try:
                fd = os.open(port, os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK)
                attrs = termios.tcgetattr(fd)
                attrs[0] = 0
                attrs[1] = 0
                attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
                attrs[3] = 0
                attrs[4] = attrs[5] = termios.B115200
                termios.tcsetattr(fd, termios.TCSANOW, attrs)
                with self.lock:
                    self.state.telemetry_port = port
                    self.state.telemetry_error = ""
                buf = ""
                while not self._stop.is_set():
                    r, _, _ = select.select([fd], [], [], 0.35)
                    if not r:
                        with self.lock:
                            if (
                                self.state.last_telemetry_ts > 0
                                and time.time() - self.state.last_telemetry_ts > 4.0
                            ):
                                self.state.telemetry_ok = False
                        continue
                    chunk = os.read(fd, 4096)
                    if not chunk:
                        break
                    buf += chunk.decode("ascii", errors="ignore")
                    while "\n" in buf or "\r" in buf:
                        sep_pos = min(
                            [p for p in (buf.find("\n"), buf.find("\r")) if p != -1]
                        )
                        line = buf[:sep_pos].strip()
                        buf = buf[sep_pos + 1 :]
                        if line:
                            self._parse_telemetry_line(line)
                    if len(buf) > 4096:
                        buf = buf[-1024:]
            except PermissionError:
                with self.lock:
                    self.state.telemetry_port = port
                    self.state.telemetry_ok = False
                    self.state.telemetry_error = "无串口读取权限"
                self._stop.wait(2.0)
            except OSError:
                with self.lock:
                    self.state.telemetry_ok = False
                self._stop.wait(1.0)
            finally:
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass

    def _net_loop(self) -> None:
        while not self._stop.is_set():
            now = time.time()
            custom_gw = get_custom_gateway()
            expected_gw = custom_gw or DEFAULT_GW
            usb_iface = find_usb_rndis_iface()
            usb_up = bool(usb_iface and iface_is_up(usb_iface))

            usb_ip4, usb_ip6 = (None, None)
            if usb_up and usb_iface:
                usb_ip4, usb_ip6 = get_iface_addrs(usb_iface)
            usb_has_addr = bool(usb_ip4 or usb_ip6)
            usb_active = bool(usb_up and usb_has_addr)

            wifi = get_wifi_info(
                self.target_ssid,
                expected_gw=expected_gw,
                probe_cache=self._wifi_probe_cache,
                usb_connected=usb_active,
            )
            wifi_connected = wifi["connected"]
            conflict = bool(usb_active and wifi_connected)

            if usb_active:
                mode = "usb"
                active = usb_iface
            elif wifi_connected and wifi["iface"]:
                mode = "wifi"
                active = wifi["iface"]
            else:
                mode = "disconnected"
                active = None

            ipv4, ipv6, gw = None, None, expected_gw
            if active:
                if active == usb_iface:
                    ipv4, ipv6 = usb_ip4, usb_ip6
                elif now - self._last_addr_poll >= 4.0 or self._prev_iface != active:
                    ipv4, ipv6 = get_iface_addrs(active)
                else:
                    with self.lock:
                        ipv4, ipv6 = self.state.ipv4, self.state.ipv6
                if now - self._last_addr_poll >= 4.0 or self._prev_iface != active:
                    gw = custom_gw or get_iface_gateway(active) or DEFAULT_GW
                    self._last_addr_poll = now
                else:
                    with self.lock:
                        gw = self.state.gateway

            rx_rate = 0.0
            tx_rate = 0.0
            total_rx, total_tx = 0, 0
            session_rx, session_tx = 0, 0
            if active:
                total_rx, total_tx = read_iface_bytes(active)
                if active != self._prev_iface or self._prev_bytes is None:
                    self._prev_iface = active
                    self._prev_bytes = (total_rx, total_tx)
                    self._base_bytes = (total_rx, total_tx)
                    self._prev_ts = now
                else:
                    dt = max(now - self._prev_ts, 0.1)
                    rx_rate = max(0.0, (total_rx - self._prev_bytes[0]) / dt)
                    tx_rate = max(0.0, (total_tx - self._prev_bytes[1]) / dt)
                    self._prev_bytes = (total_rx, total_tx)
                    self._prev_ts = now
                    if self._base_bytes is not None:
                        session_rx = max(0, total_rx - self._base_bytes[0])
                        session_tx = max(0, total_tx - self._base_bytes[1])
            else:
                self._prev_iface = None
                self._prev_bytes = None
                self._base_bytes = None

            with self.lock:
                s = self.state
                s.mode = mode
                s.usb_iface = usb_iface
                s.active_iface = active
                s.conflict = conflict
                s.wifi_iface = wifi["iface"]
                s.wifi_ssid = wifi["ssid"]
                s.wifi_rssi_dbm = wifi["signal_dbm"]
                s.wifi_rx_rate = wifi["rx_rate"]
                s.wifi_tx_rate = wifi["tx_rate"]
                s.ipv4 = ipv4
                s.ipv6 = ipv6
                s.gateway = gw
                s.rx_rate = rx_rate
                s.tx_rate = tx_rate
                s.total_rx = total_rx
                s.total_tx = total_tx
                s.session_rx = session_rx
                s.session_tx = session_tx

                if mode == "disconnected":
                    self._clear_api_locked(s)

                if (s.telemetry_ok or s.diag_ok) and s.rsrp_dbm is not None:
                    sig_val = s.rsrp_dbm
                elif s.api_ok and s.api_rsrp_dbm is not None:
                    sig_val = s.api_rsrp_dbm
                elif mode == "wifi" and self._api_first_done.is_set():
                    sig_val = wifi["signal_dbm"]
                else:
                    sig_val = None
                s.rsrp_history.append(sig_val)
                s.rx_history.append(rx_rate)

            self._net_ready.set()
            self._stop.wait(1.0)

    def _http_get_text(self, opener: urllib.request.OpenerDirector, url: str, timeout: float = 1.8) -> str:
        req = urllib.request.Request(
            url, headers={"User-Agent": APP_ID, "Connection": "close"}
        )
        with opener.open(req, timeout=timeout) as resp:
            return resp.read(32768).decode("utf-8", errors="ignore")

    def _http_get_xml(self, opener: urllib.request.OpenerDirector, url: str) -> str:
        return extract_jsonp_payload(self._http_get_text(opener, url, timeout=1.8))

    def switch_sim_slot(
        self, target_slot: int, username: str, password: str
    ) -> tuple[bool, str]:
        if target_slot not in SIM_SLOT_LABELS:
            return (False, "无效的卡槽编号")
        st = load_ui_state()
        if (target_slot == 1 and st.get("disable_cmhk")) or (
            target_slot == 2 and st.get("disable_external")
        ):
            return (False, f"{SIM_SLOT_LABELS[target_slot]} 已在管理面板中禁用")
        with self.lock:
            gw = self.state.gateway
            mode = self.state.mode
            if mode not in ("usb", "wifi") or not gw:
                return (False, "未连接随身网络")
            self.state.switching_sim = True

        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            login_json = json.dumps(
                {"username": username, "password": password},
                separators=(",", ":"),
            )
            login_url = (
                f"http://{gw}/adminLogin?callback=cb&loginparam="
                f"{urllib.parse.quote(login_json)}"
            )
            login_payload = extract_jsonp_payload(
                self._http_get_text(opener, login_url, timeout=3.0)
            )
            login_obj = json.loads(login_payload)
            if int(login_obj.get("state", 0)) != 1:
                return (False, "后台登录密码错误")

            sw_json = json.dumps(
                {"index": str(target_slot), "autoswitch": 0},
                separators=(",", ":"),
            )
            sw_url = (
                f"http://{gw}/post3sim?callback=cb&post3sim="
                f"{urllib.parse.quote(sw_json)}"
            )
            sw_payload = extract_jsonp_payload(
                self._http_get_text(opener, sw_url, timeout=4.0)
            )
            sw_obj = json.loads(sw_payload)
            if int(sw_obj.get("state", 0)) != 1:
                return (False, "切卡指令未生效")

            with self.lock:
                self.state.sim_slot = target_slot

            time.sleep(1.5)
            try:
                xml_3sim = self._http_get_xml(
                    opener, f"http://{gw}/jsonp_three_sim?callback=cb"
                )
                slot_val = parse_int_token(extract_xml_tag(xml_3sim, "simIndex"))
                if slot_val in SIM_SLOT_LABELS:
                    with self.lock:
                        self.state.sim_slot = slot_val
            except Exception:
                pass
            try:
                xml_dash = self._http_get_xml(
                    opener, f"http://{gw}/jsonp_dashboard?callback=cb"
                )
                if "<deviceinfo>" in xml_dash:
                    api_rsrp = parse_int_token(extract_xml_tag(xml_dash, "strengthDbm"))
                    if api_rsrp is not None and not (-140 <= api_rsrp <= -30):
                        api_rsrp = None
                    net_label = normalize_network_type(
                        extract_xml_tag(xml_dash, "networkType")
                    )
                    with self.lock:
                        self.state.api_rsrp_dbm = api_rsrp
                        self.state.network_label = net_label
            except Exception:
                pass

            return (True, f"已切换至 {SIM_SLOT_LABELS[target_slot]}")
        except Exception as exc:
            return (False, f"切卡请求失败: {exc}")
        finally:
            with self.lock:
                self.state.switching_sim = False

    def _http_api_loop(self) -> None:
        # Read-only polling of jsonp_dashboard, jsonp_statistics, and jsonp_three_sim.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self._net_ready.wait(timeout=1.5)
        last_stats_ts = 0.0
        last_stats_attempt = 0.0
        last_3sim_ts = 0.0
        last_3sim_attempt = 0.0
        last_diag_ts = 0.0

        while not self._stop.is_set():
            with self.lock:
                mode = self.state.mode
                gw = self.state.gateway

            if mode not in ("usb", "wifi") or not gw:
                with self.lock:
                    self._clear_api_locked(self.state)
                last_stats_ts = 0.0
                last_stats_attempt = 0.0
                last_3sim_ts = 0.0
                last_3sim_attempt = 0.0
                last_diag_ts = 0.0
                self._stop.wait(1.5)
                continue

            now = time.time()
            dash_ok = False
            try:
                xml_dash = self._http_get_xml(
                    opener, f"http://{gw}/jsonp_dashboard?callback=cb"
                )
                if "<deviceinfo>" in xml_dash:
                    api_rsrp = parse_int_token(extract_xml_tag(xml_dash, "strengthDbm"))
                    if api_rsrp is not None and not (-140 <= api_rsrp <= -30):
                        api_rsrp = None
                    band = format_band(extract_xml_tag(xml_dash, "dashBand"))
                    sinr_db = parse_int_token(extract_xml_tag(xml_dash, "dashSinr"))
                    bat_pct = parse_int_token(extract_xml_tag(xml_dash, "batteryPercent"))
                    if bat_pct is not None and not (0 <= bat_pct <= 100):
                        bat_pct = None
                    charge_raw = extract_xml_tag(xml_dash, "isCharge")
                    is_charging = bool(charge_raw and charge_raw.lower() == "true")
                    net_label = normalize_network_type(
                        extract_xml_tag(xml_dash, "networkType")
                    )
                    clients = parse_int_token(extract_xml_tag(xml_dash, "hotcount"))
                    uptime = extract_xml_tag(xml_dash, "functionTimes")
                    wan_ip = extract_xml_tag(xml_dash, "ipAddress")
                    sw_ver = extract_xml_tag(xml_dash, "swVersion")
                    hw_ver = extract_xml_tag(xml_dash, "hwVersion")
                    if sw_ver and hw_ver:
                        fw_ver = f"{sw_ver} ({hw_ver})"
                    else:
                        fw_ver = sw_ver or hw_ver

                    with self.lock:
                        s = self.state
                        if s.mode in ("usb", "wifi"):
                            s.api_ok = True
                            s.last_api_ts = now
                            s.api_rsrp_dbm = api_rsrp
                            s.band = band
                            s.sinr_db = sinr_db
                            s.battery_pct = bat_pct
                            s.is_charging = is_charging
                            s.network_label = net_label
                            s.client_count = clients
                            s.uptime_str = uptime
                            s.wan_ip = wan_ip
                            s.fw_version = fw_ver
                            if (
                                api_rsrp is not None
                                and not (s.telemetry_ok and s.rsrp_dbm is not None)
                            ):
                                self._update_peak_locked(s, api_rsrp, now)
                    dash_ok = True
            except Exception:
                pass

            if not dash_ok:
                with self.lock:
                    if (
                        self.state.last_api_ts > 0
                        and now - self.state.last_api_ts > 6.0
                    ):
                        self.state.api_ok = False
                        self.state.api_rsrp_dbm = None

            need_stats = (
                (last_stats_ts == 0.0 and now - last_stats_attempt >= 5.0)
                or (now - last_stats_ts >= 10.0 and now - last_stats_attempt >= 5.0)
            )
            if dash_ok and need_stats:
                last_stats_attempt = now
                try:
                    xml_stats = self._http_get_xml(
                        opener, f"http://{gw}/jsonp_statistics?callback=cb"
                    )
                    total_raw = extract_xml_tag(xml_stats, "sumstatis")
                    total_fmt = format_traffic_str(total_raw)
                    if total_fmt:
                        with self.lock:
                            if self.state.mode in ("usb", "wifi"):
                                self.state.mifi_total_traffic = total_fmt
                        last_stats_ts = now
                except Exception:
                    pass

            need_3sim = (
                (last_3sim_ts == 0.0 and now - last_3sim_attempt >= 5.0)
                or (now - last_3sim_ts >= 10.0 and now - last_3sim_attempt >= 5.0)
            )
            if dash_ok and need_3sim:
                last_3sim_attempt = now
                try:
                    xml_3sim = self._http_get_xml(
                        opener, f"http://{gw}/jsonp_three_sim?callback=cb"
                    )
                    slot_val = parse_int_token(extract_xml_tag(xml_3sim, "simIndex"))
                    if slot_val in SIM_SLOT_LABELS:
                        with self.lock:
                            if self.state.mode in ("usb", "wifi"):
                                self.state.sim_slot = slot_val
                        last_3sim_ts = now
                except Exception:
                    pass

            if mode == "usb" and (now - last_diag_ts >= 4.0):
                last_diag_ts = now
                try:
                    from diag_at import get_quick_telemetry

                    qt = get_quick_telemetry(blocking=False)
                    if qt.get("ok"):
                        with self.lock:
                            s = self.state
                            if s.mode == "usb":
                                s.diag_ok = True
                                if "earfcn" in qt:
                                    s.earfcn = qt["earfcn"]
                                if "cpu_temp_c" in qt:
                                    s.cpu_temp_c = qt["cpu_temp_c"]
                                if "board_temp_c" in qt:
                                    s.board_temp_c = qt["board_temp_c"]
                                if "battery_mv" in qt:
                                    s.battery_mv = qt["battery_mv"]
                                if not s.telemetry_ok:
                                    if "rsrp_dbm" in qt:
                                        s.rsrp_dbm = qt["rsrp_dbm"]
                                        self._update_peak_locked(s, qt["rsrp_dbm"], now)
                                    if "rsrq_db" in qt:
                                        s.rsrq_db = qt["rsrq_db"]
                                    if "pci" in qt:
                                        s.pci = qt["pci"]
                    elif not qt.get("busy"):
                        with self.lock:
                            self.state.diag_ok = False
                except Exception:
                    pass
            elif mode != "usb":
                with self.lock:
                    self.state.diag_ok = False
                    self.state.earfcn = None
                    self.state.cpu_temp_c = None
                    self.state.board_temp_c = None
                    self.state.battery_mv = None

            self._api_first_done.set()
            self._stop.wait(2.0)

    def _run_ping(self, iface: str, host: str) -> Optional[float]:
        try:
            out = subprocess.check_output(
                ["ping", "-I", iface, "-c", "1", "-W", "1", host],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=2.2,
            )
            m = RE_PING_TIME.search(out)
            if m:
                return float(m.group(1))
        except Exception:
            pass
        return None

    def _ping_loop(self) -> None:
        while not self._stop.is_set():
            with self.lock:
                iface = self.state.active_iface
                gw = self.state.gateway
                has_v4 = bool(self.state.ipv4)
            if not iface or not has_v4:
                with self.lock:
                    self.state.gw_ping_ms = None
                    self.state.pub_ping_ms = None
                    self.state.loss_pct = 0.0
                self._stop.wait(2.0)
                continue

            gw_ms = self._run_ping(iface, gw)
            pub_ms = self._run_ping(iface, PUBLIC_PING_HOST)
            self._ping_outcomes.append(pub_ms is not None)
            loss = (
                100.0
                * (1.0 - sum(1 for x in self._ping_outcomes if x) / len(self._ping_outcomes))
                if self._ping_outcomes
                else 0.0
            )
            with self.lock:
                self.state.gw_ping_ms = gw_ms
                self.state.pub_ping_ms = pub_ms
                self.state.loss_pct = loss

            self._stop.wait(3.0)


def run_cli(monitor: MiFiMonitor) -> int:
    monitor.start()
    try:
        while True:
            snap = monitor.snapshot()
            is_usb_4g = (snap["telemetry_ok"] or snap["diag_ok"]) and snap["rsrp_dbm"] is not None
            is_api_4g = snap["api_ok"] and snap["api_rsrp_dbm"] is not None
            if is_usb_4g:
                sig = snap["rsrp_dbm"]
            elif is_api_4g:
                sig = snap["api_rsrp_dbm"]
            else:
                sig = snap["wifi_rssi_dbm"]
            label, _, bars = signal_rating(sig)
            conn_str = {
                "usb": "USB",
                "wifi": f"Wi-Fi ({snap['wifi_ssid']})",
                "disconnected": "未连接",
            }.get(snap["mode"], snap["mode"])
            net_parts = [p for p in (snap["network_label"], snap["band"], conn_str) if p]
            mode_str = " · ".join(net_parts)
            sig_txt = f"{sig} dBm" if sig is not None else "--"
            peak_txt = f"{snap['peak_rsrp_dbm']} dBm" if snap["peak_rsrp_dbm"] is not None else "--"
            sinr_txt = f"{snap['sinr_db']} dB" if snap["sinr_db"] is not None else "--"
            rsrq_txt = f"{snap['rsrq_db']:.1f} dB" if snap["rsrq_db"] is not None else "--"
            pci_txt = str(snap["pci"]) if snap["pci"] is not None else "--"
            bat_txt = (
                f"{snap['battery_pct']}%" + (" (充电中)" if snap["is_charging"] else "")
                if snap["battery_pct"] is not None
                else "--"
            )
            clients_txt = str(snap["client_count"]) if snap["client_count"] is not None else "--"
            total_txt = snap["mifi_total_traffic"] or "--"
            slot_txt = SIM_SLOT_LABELS.get(snap["sim_slot"], "--")
            gw_txt = f"{snap['gw_ping_ms']:.2f} ms" if snap["gw_ping_ms"] is not None else "--"
            pub_txt = f"{snap['pub_ping_ms']:.0f} ms" if snap["pub_ping_ms"] is not None else "--"
            bar_str = "▮" * bars + "▯" * (4 - bars)

            sys.stdout.write("\033[2J\033[H")
            print(f"{APP_TITLE}  {mode_str}  {bar_str}  {label}")
            if snap["conflict"]:
                print("提示  USB 与 Wi-Fi 同时连接，存在同网段冲突")
            print(f"信号  {sig_txt:<10} 峰值  {peak_txt:<10} SINR  {sinr_txt:<8} RSRQ  {rsrq_txt:<8} PCI  {pci_txt}")
            temp_txt = f"  温度 {snap['cpu_temp_c']}°C" if snap["cpu_temp_c"] is not None else ""
            print(f"设备  电量 {bat_txt:<10} 在线  {clients_txt:<3} 已用  {total_txt:<9} 卡槽  {slot_txt}{temp_txt}")
            print(f"速率  ↓ {format_rate(snap['rx_rate']):<10} ↑ {format_rate(snap['tx_rate']):<10} 会话  ↓ {format_bytes(snap['session_rx'])} ↑ {format_bytes(snap['session_tx'])}")
            print(f"延迟  网关 {gw_txt:<9} 公网 {pub_txt:<8} 丢包  {snap['loss_pct']:.0f}%")
            print(f"地址  IPv4 {snap['ipv4'] or '--':<15} IPv6  {snap['ipv6'] or '--'}")
            sys.stdout.flush()
            time.sleep(1.0)
    except KeyboardInterrupt:
        print()
    finally:
        monitor.stop()
    return 0


def load_ui_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_ui_state(data: dict) -> None:
    lock_fd = None
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        lock_fd = os.open(STATE_LOCK_FILE, os.O_CREAT | os.O_RDWR, 0o666)
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        merged = load_ui_state()
        if not isinstance(merged, dict):
            merged = {}
        merged.update(data)
        tmp_path = STATE_FILE.with_suffix(".json.tmp")
        tmp_path.write_text(
            json.dumps(merged, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, STATE_FILE)
    except Exception:
        pass
    finally:
        if lock_fd is not None:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                os.close(lock_fd)
            except OSError:
                pass


def run_gui(monitor: MiFiMonitor, start_mini: bool = False, self_test: bool = False) -> int:
    from PySide6 import QtCore, QtGui, QtWidgets

    class AppleCellularBars(QtWidgets.QWidget):
        def __init__(self, parent=None, bar_w: float = 3.2, gap: float = 2.4, max_h: float = 14.0):
            super().__init__(parent)
            self._bars = 0
            self._bar_w = bar_w
            self._gap = gap
            self._max_h = max_h
            self._heights = [4.5, 7.5, 10.8, 14.0]
            total_w = int(round(bar_w * 4 + gap * 3 + 2))
            self.setFixedSize(total_w, int(round(max_h + 2)))

        def set_bars(self, bars: int) -> None:
            bars = max(0, min(4, bars))
            if bars != self._bars:
                self._bars = bars
                self.update()

        def paintEvent(self, event) -> None:
            p = QtGui.QPainter(self)
            p.setRenderHint(QtGui.QPainter.Antialiasing)
            p.setPen(QtCore.Qt.NoPen)
            for i in range(4):
                h = self._heights[i] * (self._max_h / 14.0)
                x = 1.0 + i * (self._bar_w + self._gap)
                y = self._max_h + 1.0 - h
                rect = QtCore.QRectF(x, y, self._bar_w, h)
                if i < self._bars:
                    p.setBrush(QtGui.QColor("#F5F5F7"))
                else:
                    p.setBrush(QtGui.QColor(255, 255, 255, 45))
                p.drawRoundedRect(rect, self._bar_w / 2.0, self._bar_w / 2.0)

    class WindowGlyphButton(QtWidgets.QPushButton):
        def __init__(self, kind: str, parent=None):
            super().__init__(parent)
            self._kind = kind
            self._active = False
            self._hovered = False
            self.setFixedSize(20, 20)
            self.setCursor(QtCore.Qt.PointingHandCursor)
            self.setFlat(True)
            self.setStyleSheet("background: transparent; border: none;")

        def set_active(self, active: bool) -> None:
            if active != self._active:
                self._active = active
                self.update()

        def enterEvent(self, event) -> None:
            self._hovered = True
            self.update()
            super().enterEvent(event)

        def leaveEvent(self, event) -> None:
            self._hovered = False
            self.update()
            super().leaveEvent(event)

        def paintEvent(self, event) -> None:
            p = QtGui.QPainter(self)
            p.setRenderHint(QtGui.QPainter.Antialiasing)
            cx = self.width() / 2.0
            cy = self.height() / 2.0
            col = QtGui.QColor("#F5F5F7") if (self._hovered or self._active) else QtGui.QColor("#636366")
            if self._kind == "mini":
                pen = QtGui.QPen(col, 1.35, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap)
                p.setPen(pen)
                p.drawLine(QtCore.QPointF(cx - 4.0, cy), QtCore.QPointF(cx + 4.0, cy))
            elif self._kind == "pin":
                r = 2.75
                if self._active:
                    p.setPen(QtCore.Qt.NoPen)
                    p.setBrush(col)
                else:
                    p.setPen(QtGui.QPen(col, 1.3))
                    p.setBrush(QtCore.Qt.NoBrush)
                p.drawEllipse(QtCore.QPointF(cx, cy), r, r)
            elif self._kind == "close":
                pen = QtGui.QPen(col, 1.35, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap)
                p.setPen(pen)
                d = 3.25
                p.drawLine(QtCore.QPointF(cx - d, cy - d), QtCore.QPointF(cx + d, cy + d))
                p.drawLine(QtCore.QPointF(cx + d, cy - d), QtCore.QPointF(cx - d, cy + d))

    class SmoothSparkline(QtWidgets.QWidget):
        def __init__(self, parent=None):
            super().__init__(parent)
            self._data: list[Optional[int]] = []
            self._accent = "#30D158"
            self.setFixedHeight(44)

        def set_data(self, data: list[Optional[int]], accent_hex: str) -> None:
            self._data = data
            self._accent = accent_hex
            self.update()

        def paintEvent(self, event) -> None:
            p = QtGui.QPainter(self)
            p.setRenderHint(QtGui.QPainter.Antialiasing)
            w = float(self.width())
            h = float(self.height())
            pad_y = 6.0
            pad_x = 2.0

            valid = [float(v) for v in self._data if v is not None]
            if len(valid) < 2:
                p.setPen(QtGui.QPen(QtGui.QColor(255, 255, 255, 16), 1.0))
                p.drawLine(QtCore.QPointF(pad_x, h / 2.0), QtCore.QPointF(w - pad_x, h / 2.0))
                return

            vmin = min(-102.0, min(valid) - 3.0)
            vmax = max(-70.0, max(valid) + 3.0)
            span = max(vmax - vmin, 1.0)
            n = max(HISTORY_LEN - 1, len(self._data) - 1, 1)
            start_idx = max(0, HISTORY_LEN - len(self._data))
            plot_w = max(w - pad_x * 2, 1.0)
            plot_h = max(h - pad_y * 2, 1.0)

            pts: list[QtCore.QPointF] = []
            for idx, v in enumerate(self._data):
                if v is None:
                    continue
                x = pad_x + (start_idx + idx) / n * plot_w
                clamped = max(vmin, min(vmax, float(v)))
                y = pad_y + (1.0 - (clamped - vmin) / span) * plot_h
                pts.append(QtCore.QPointF(x, y))

            if len(pts) < 2:
                p.setPen(QtGui.QPen(QtGui.QColor(255, 255, 255, 16), 1.0))
                p.drawLine(QtCore.QPointF(pad_x, h / 2.0), QtCore.QPointF(w - pad_x, h / 2.0))
                return

            line_path = QtGui.QPainterPath(pts[0])
            for i in range(1, len(pts)):
                prev = pts[i - 1]
                cur = pts[i]
                mid_x = (prev.x() + cur.x()) / 2.0
                line_path.cubicTo(
                    QtCore.QPointF(mid_x, prev.y()),
                    QtCore.QPointF(mid_x, cur.y()),
                    cur,
                )

            col = QtGui.QColor(self._accent)
            fill_path = QtGui.QPainterPath(line_path)
            fill_path.lineTo(pts[-1].x(), h)
            fill_path.lineTo(pts[0].x(), h)
            fill_path.closeSubpath()

            grad = QtGui.QLinearGradient(0, pad_y, 0, h)
            c_top = QtGui.QColor(col)
            c_top.setAlpha(34)
            c_bot = QtGui.QColor(col)
            c_bot.setAlpha(0)
            grad.setColorAt(0.0, c_top)
            grad.setColorAt(1.0, c_bot)
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(grad)
            p.drawPath(fill_path)

            p.setPen(
                QtGui.QPen(
                    col, 1.6, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap, QtCore.Qt.RoundJoin
                )
            )
            p.setBrush(QtCore.Qt.NoBrush)
            p.drawPath(line_path)

            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(col)
            p.drawEllipse(pts[-1], 2.4, 2.4)

    class MiFiWidget(QtWidgets.QWidget):
        simSwitchFinished = QtCore.Signal(bool, str)

        def __init__(self, mon: MiFiMonitor, ui_state: dict, force_mini: bool = False):
            super().__init__()
            self.monitor = mon
            self._pinned = bool(ui_state.get("pinned", True))
            self._mini = force_mini or bool(ui_state.get("mini", False))
            self._drag_pos: Optional[QtCore.QPoint] = None
            self._allow_quit = False
            self._last_menu_sig: Optional[tuple] = None
            self.simSwitchFinished.connect(self._on_sim_switch_finished)

            self.setWindowTitle(APP_TITLE)
            if ICON_PATH.exists():
                self.setWindowIcon(QtGui.QIcon(str(ICON_PATH)))
            self.setAttribute(QtCore.Qt.WA_TranslucentBackground, True)
            self._apply_window_flags(initial=True)

            self.setStyleSheet(
                """
                QWidget {
                    color: #F5F5F7;
                    font-family: "Inter", "Noto Sans CJK SC", sans-serif;
                }
                QPushButton#inlineLink {
                    background: transparent;
                    border: none;
                    color: #8E8E93;
                    font-size: 11px;
                    padding: 0;
                }
                QPushButton#inlineLink:hover {
                    color: #F5F5F7;
                }
                QPushButton#conflictAction {
                    background: transparent;
                    border: none;
                    color: #F5F5F7;
                    font-size: 11px;
                    font-weight: 500;
                    padding: 0;
                }
                QPushButton#conflictAction:hover {
                    color: #FFD60A;
                }
                QMenu {
                    background: #1C1C1E;
                    color: #F5F5F7;
                    border: 1px solid rgba(255, 255, 255, 0.12);
                    border-radius: 10px;
                    padding: 5px;
                    font-family: "Inter", "Noto Sans CJK SC", sans-serif;
                    font-size: 12px;
                }
                QMenu::item {
                    padding: 6px 14px;
                    border-radius: 6px;
                }
                QMenu::item:selected {
                    background: rgba(255, 255, 255, 0.12);
                }
                QMenu::separator {
                    height: 1px;
                    background: rgba(255, 255, 255, 0.08);
                    margin: 4px 8px;
                }
                """
            )

            outer = QtWidgets.QVBoxLayout(self)
            outer.setContentsMargins(0, 0, 0, 0)
            self.stack = QtWidgets.QStackedWidget()
            outer.addWidget(self.stack)

            self._build_full_page()
            self._build_mini_page()
            self._build_tray()
            self._set_mini_mode(self._mini, save=False)

            x = ui_state.get("x")
            y = ui_state.get("y")
            if isinstance(x, int) and isinstance(y, int):
                self.move(x, y)
            else:
                scr = QtGui.QGuiApplication.primaryScreen()
                if scr:
                    geo = scr.availableGeometry()
                    self.move(geo.right() - self.width() - 28, geo.top() + 56)

            self._timer = QtCore.QTimer(self)
            self._timer.timeout.connect(self._refresh)
            self._timer.start(500)
            self._refresh()

        def _apply_window_flags(self, initial: bool = False) -> None:
            flags = QtCore.Qt.FramelessWindowHint | QtCore.Qt.Window
            if self._pinned:
                flags |= QtCore.Qt.WindowStaysOnTopHint
            was_visible = self.isVisible()
            self.setWindowFlags(flags)
            if not initial and was_visible:
                self.show()

        def _make_font(self, family: str, pixel_size: int, weight: QtGui.QFont.Weight) -> QtGui.QFont:
            f = QtGui.QFont(family)
            f.setPixelSize(pixel_size)
            f.setWeight(weight)
            return f

        def _build_full_page(self) -> None:
            page = QtWidgets.QWidget()
            lay = QtWidgets.QVBoxLayout(page)
            lay.setContentsMargins(20, 16, 20, 16)
            lay.setSpacing(0)

            # 1. Header row
            hdr = QtWidgets.QHBoxLayout()
            hdr.setContentsMargins(0, 0, 0, 0)
            hdr.setSpacing(5)
            self.bars_full = AppleCellularBars(bar_w=3.2, gap=2.4, max_h=14.0)
            hdr.addWidget(self.bars_full, 0, QtCore.Qt.AlignVCenter)

            self.header_lbl = QtWidgets.QLabel("随身网络 · 未连接")
            self.header_lbl.setFont(self._make_font("Inter", 12, QtGui.QFont.Weight.Medium))
            self.header_lbl.setStyleSheet("color: #8E8E93; background: transparent;")
            hdr.addWidget(self.header_lbl, 0, QtCore.Qt.AlignVCenter)
            hdr.addStretch(1)

            self.bat_lbl = QtWidgets.QLabel("")
            self.bat_lbl.setFont(self._make_font("Inter", 11, QtGui.QFont.Weight.Medium))
            self.bat_lbl.setStyleSheet("color: #8E8E93; background: transparent;")
            self.bat_lbl.setVisible(False)
            hdr.addWidget(self.bat_lbl, 0, QtCore.Qt.AlignVCenter)

            btn_mini = WindowGlyphButton("mini")
            btn_mini.setToolTip("迷你视图")
            btn_mini.clicked.connect(lambda: self._set_mini_mode(True))
            hdr.addWidget(btn_mini, 0, QtCore.Qt.AlignVCenter)

            self.btn_pin = WindowGlyphButton("pin")
            self.btn_pin.set_active(self._pinned)
            self.btn_pin.setToolTip("置顶显示")
            self.btn_pin.clicked.connect(self._toggle_pin)
            hdr.addWidget(self.btn_pin, 0, QtCore.Qt.AlignVCenter)

            btn_close = WindowGlyphButton("close")
            btn_close.setToolTip("收起到托盘")
            btn_close.clicked.connect(self._hide_or_quit)
            hdr.addWidget(btn_close, 0, QtCore.Qt.AlignVCenter)
            lay.addLayout(hdr)

            # 2. Optional conflict row
            self.conflict_widget = QtWidgets.QWidget()
            self.conflict_widget.setFixedHeight(22)
            c_lay = QtWidgets.QHBoxLayout(self.conflict_widget)
            c_lay.setContentsMargins(0, 4, 0, 0)
            c_lay.setSpacing(6)
            c_lbl = QtWidgets.QLabel("同网段冲突")
            c_lbl.setFont(self._make_font("Inter", 11, QtGui.QFont.Weight.Normal))
            c_lbl.setStyleSheet("color: #FFD60A; background: transparent;")
            c_lay.addWidget(c_lbl)
            c_lay.addStretch(1)
            c_btn = QtWidgets.QPushButton("断开 Wi-Fi")
            c_btn.setObjectName("conflictAction")
            c_btn.setCursor(QtCore.Qt.PointingHandCursor)
            c_btn.clicked.connect(self._disconnect_wifi)
            c_lay.addWidget(c_btn)
            self.conflict_widget.setVisible(False)
            lay.addWidget(self.conflict_widget)

            # 3. Hero signal section
            lay.addSpacing(8)
            hero_row = QtWidgets.QHBoxLayout()
            hero_row.setContentsMargins(0, 0, 0, 0)
            hero_row.setSpacing(0)

            self.hero_num = QtWidgets.QLabel("--")
            self.hero_num.setFont(self._make_font("Inter Display", 44, QtGui.QFont.Weight.Medium))
            self.hero_num.setFixedHeight(48)
            self.hero_num.setAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)
            self.hero_num.setStyleSheet("color: #F5F5F7; background: transparent;")
            hero_row.addWidget(self.hero_num, 0, QtCore.Qt.AlignBottom)

            self.hero_unit = QtWidgets.QLabel("dBm")
            self.hero_unit.setFont(self._make_font("Inter", 13, QtGui.QFont.Weight.Normal))
            self.hero_unit.setContentsMargins(5, 0, 0, 10)
            self.hero_unit.setStyleSheet("color: #8E8E93; background: transparent;")
            hero_row.addWidget(self.hero_unit, 0, QtCore.Qt.AlignBottom)

            hero_row.addStretch(1)

            self.quality_lbl = QtWidgets.QLabel("未就绪")
            self.quality_lbl.setFont(self._make_font("Inter", 12, QtGui.QFont.Weight.Medium))
            self.quality_lbl.setContentsMargins(0, 0, 0, 8)
            self.quality_lbl.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignBottom)
            self.quality_lbl.setStyleSheet("color: #636366; background: transparent;")
            hero_row.addWidget(self.quality_lbl, 0, QtCore.Qt.AlignBottom)
            lay.addLayout(hero_row)

            lay.addSpacing(2)
            sub_row = QtWidgets.QHBoxLayout()
            sub_row.setContentsMargins(0, 0, 0, 0)
            sub_row.setSpacing(0)

            self.peak_btn = QtWidgets.QPushButton("峰值 --")
            self.peak_btn.setObjectName("inlineLink")
            self.peak_btn.setCursor(QtCore.Qt.PointingHandCursor)
            self.peak_btn.setToolTip("点击重置峰值")
            self.peak_btn.clicked.connect(self.monitor.reset_peak)
            sub_row.addWidget(self.peak_btn)

            self.meta_lbl = QtWidgets.QLabel("")
            self.meta_lbl.setFont(self._make_font("Inter", 11, QtGui.QFont.Weight.Normal))
            self.meta_lbl.setStyleSheet("color: #636366; background: transparent;")
            sub_row.addWidget(self.meta_lbl)
            sub_row.addStretch(1)
            lay.addLayout(sub_row)

            # 4. Ambient sparkline
            lay.addSpacing(8)
            self.spark = SmoothSparkline()
            lay.addWidget(self.spark)

            # 5. Hairline divider
            lay.addSpacing(8)
            divider = QtWidgets.QFrame()
            divider.setFixedHeight(1)
            divider.setStyleSheet("background: rgba(255, 255, 255, 18); border: none;")
            lay.addWidget(divider)

            # 6. Bottom two-column metrics
            lay.addSpacing(10)
            foot = QtWidgets.QHBoxLayout()
            foot.setContentsMargins(0, 0, 0, 0)
            foot.setSpacing(0)

            left_col = QtWidgets.QVBoxLayout()
            left_col.setSpacing(2)
            self.rate_cap = QtWidgets.QLabel("速率")
            self.rate_cap.setFont(self._make_font("Inter", 10, QtGui.QFont.Weight.Normal))
            self.rate_cap.setStyleSheet("color: #636366; background: transparent;")
            left_col.addWidget(self.rate_cap)

            rate_vals = QtWidgets.QHBoxLayout()
            rate_vals.setSpacing(8)
            self.rx_lbl = QtWidgets.QLabel("↓ 0 B/s")
            self.rx_lbl.setFont(self._make_font("Inter", 13, QtGui.QFont.Weight.DemiBold))
            self.rx_lbl.setStyleSheet("color: #F5F5F7; background: transparent;")
            self.tx_lbl = QtWidgets.QLabel("↑ 0 B/s")
            self.tx_lbl.setFont(self._make_font("Inter", 12, QtGui.QFont.Weight.Normal))
            self.tx_lbl.setStyleSheet("color: #8E8E93; background: transparent;")
            rate_vals.addWidget(self.rx_lbl)
            rate_vals.addWidget(self.tx_lbl)
            left_col.addLayout(rate_vals)
            foot.addLayout(left_col)

            foot.addStretch(1)

            right_col = QtWidgets.QVBoxLayout()
            right_col.setSpacing(2)
            self.lat_cap = QtWidgets.QLabel("延迟")
            self.lat_cap.setFont(self._make_font("Inter", 10, QtGui.QFont.Weight.Normal))
            self.lat_cap.setAlignment(QtCore.Qt.AlignRight)
            self.lat_cap.setStyleSheet("color: #636366; background: transparent;")
            right_col.addWidget(self.lat_cap)

            self.lat_val = QtWidgets.QLabel("-- ms")
            self.lat_val.setFont(self._make_font("Inter", 13, QtGui.QFont.Weight.DemiBold))
            self.lat_val.setAlignment(QtCore.Qt.AlignRight)
            self.lat_val.setStyleSheet("color: #F5F5F7; background: transparent;")
            right_col.addWidget(self.lat_val)
            foot.addLayout(right_col)

            lay.addLayout(foot)
            self.stack.addWidget(page)

        def _build_mini_page(self) -> None:
            page = QtWidgets.QWidget()
            lay = QtWidgets.QHBoxLayout(page)
            lay.setContentsMargins(14, 0, 14, 0)
            lay.setSpacing(0)

            self.bars_mini = AppleCellularBars(bar_w=2.8, gap=2.0, max_h=12.0)
            lay.addWidget(self.bars_mini, 0, QtCore.Qt.AlignVCenter)
            lay.addSpacing(8)

            self.mini_sig = QtWidgets.QLabel("-- dBm")
            self.mini_sig.setFont(self._make_font("Inter", 12, QtGui.QFont.Weight.DemiBold))
            self.mini_sig.setStyleSheet("color: #F5F5F7; background: transparent;")
            lay.addWidget(self.mini_sig, 0, QtCore.Qt.AlignVCenter)

            lay.addStretch(1)

            self.mini_rx = QtWidgets.QLabel("↓ 0 B/s")
            self.mini_rx.setFont(self._make_font("Inter", 12, QtGui.QFont.Weight.Normal))
            self.mini_rx.setStyleSheet("color: #8E8E93; background: transparent;")
            lay.addWidget(self.mini_rx, 0, QtCore.Qt.AlignVCenter)
            lay.addSpacing(10)

            self.mini_lat = QtWidgets.QLabel("-- ms")
            self.mini_lat.setFont(self._make_font("Inter", 12, QtGui.QFont.Weight.Normal))
            self.mini_lat.setStyleSheet("color: #8E8E93; background: transparent;")
            lay.addWidget(self.mini_lat, 0, QtCore.Qt.AlignVCenter)

            self.stack.addWidget(page)

        def _build_menu(self, include_toggle_visible: bool = False) -> QtWidgets.QMenu:
            menu = QtWidgets.QMenu(self)
            if include_toggle_visible:
                act_toggle = menu.addAction("显示 / 隐藏")
                act_toggle.triggered.connect(self._toggle_visible)

            act_mini = menu.addAction("迷你视图")
            act_mini.setCheckable(True)
            act_mini.setChecked(self._mini)
            act_mini.triggered.connect(lambda checked: self._set_mini_mode(checked))

            act_pin = menu.addAction("置顶显示")
            act_pin.setCheckable(True)
            act_pin.setChecked(self._pinned)
            act_pin.triggered.connect(lambda _: self._toggle_pin())

            act_reset = menu.addAction("重置信号峰值")
            act_reset.triggered.connect(self.monitor.reset_peak)

            snap = self.monitor.snapshot()
            st = load_ui_state()
            disabled_slots = (
                ({1} if st.get("disable_cmhk") else set())
                | ({2} if st.get("disable_external") else set())
            )
            sim_menu = menu.addMenu("SIM 卡切换")
            sim_group = QtGui.QActionGroup(sim_menu)
            sim_group.setExclusive(True)
            can_switch = snap["mode"] in ("usb", "wifi") and not snap["switching_sim"]
            for slot_idx, slot_label in SIM_SLOT_LABELS.items():
                is_dis = slot_idx in disabled_slots
                act_slot = sim_menu.addAction(
                    f"{slot_label} (已禁用)" if is_dis else slot_label
                )
                act_slot.setCheckable(True)
                act_slot.setChecked(snap["sim_slot"] == slot_idx)
                act_slot.setEnabled(can_switch and not is_dis)
                act_slot.triggered.connect(
                    lambda checked, idx=slot_idx: self._trigger_sim_switch(idx)
                )
                sim_group.addAction(act_slot)

            act_panel = menu.addAction("管理面板 (127.0.0.1:8765)")
            act_panel.triggered.connect(self._open_panel)

            act_admin = menu.addAction("原厂后台 (192.168.0.1)")
            act_admin.triggered.connect(self._open_admin)

            menu.addSeparator()
            act_quit = menu.addAction("退出")
            act_quit.triggered.connect(self._quit_app)
            return menu

        def _build_tray(self) -> None:
            self.tray: Optional[QtWidgets.QSystemTrayIcon] = None
            if not QtWidgets.QSystemTrayIcon.isSystemTrayAvailable():
                return
            tray = QtWidgets.QSystemTrayIcon(self)
            if ICON_PATH.exists():
                tray.setIcon(QtGui.QIcon(str(ICON_PATH)))
            tray.setToolTip(APP_TITLE)
            tray.activated.connect(self._on_tray_activated)
            self._sync_tray_menu(tray)
            tray.show()
            self.tray = tray

        def _sync_tray_menu(self, tray: Optional[QtWidgets.QSystemTrayIcon] = None) -> None:
            t = tray or self.tray
            if t is None:
                return
            t.setContextMenu(self._build_menu(include_toggle_visible=True))

        def _on_tray_activated(self, reason) -> None:
            if reason == QtWidgets.QSystemTrayIcon.Trigger:
                self._toggle_visible()

        def _toggle_visible(self) -> None:
            if self.isVisible():
                self.hide()
            else:
                self.show()
                self.raise_()
                self.activateWindow()

        def _set_mini_mode(self, mini: bool, save: bool = True) -> None:
            self._mini = mini
            if mini:
                self.stack.setCurrentIndex(1)
                self.setFixedSize(228, 38)
            else:
                self.stack.setCurrentIndex(0)
                self.setFixedSize(296, 258 if self.conflict_widget.isVisible() else 232)
            self._sync_tray_menu()
            if save:
                self._save_state()

        def _toggle_pin(self) -> None:
            self._pinned = not self._pinned
            self.btn_pin.set_active(self._pinned)
            self._apply_window_flags()
            self._sync_tray_menu()
            self._save_state()

        def _open_panel(self) -> None:
            ensure_panel_running()
            subprocess.Popen(
                ["xdg-open", PANEL_URL],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

        def _open_admin(self) -> None:
            subprocess.Popen(
                ["xdg-open", ADMIN_URL],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

        def _trigger_sim_switch(self, slot_idx: int) -> None:
            st = load_ui_state()
            user = str(st.get("admin_user") or "admin")
            pw = str(st.get("admin_password") or "")
            if not pw:
                entered, ok = QtWidgets.QInputDialog.getText(
                    self,
                    "SIM 卡切换",
                    "请输入随身 WiFi 管理后台密码：",
                    QtWidgets.QLineEdit.Password,
                )
                if not ok or not entered:
                    self._sync_tray_menu()
                    return
                pw = entered
                save_ui_state({"admin_user": user, "admin_password": pw})

            def worker() -> None:
                res_ok, res_msg = self.monitor.switch_sim_slot(slot_idx, user, pw)
                self.simSwitchFinished.emit(res_ok, res_msg)

            threading.Thread(target=worker, name="mifi-sim-switch", daemon=True).start()
            self._refresh()
            self._sync_tray_menu()

        def _on_sim_switch_finished(self, ok: bool, msg: str) -> None:
            if not ok and "密码错误" in msg:
                save_ui_state({"admin_password": ""})
            self._refresh()
            self._sync_tray_menu()
            if ok:
                if self.tray and self.tray.isVisible():
                    self.tray.showMessage(
                        APP_TITLE,
                        msg,
                        QtWidgets.QSystemTrayIcon.Information,
                        2000,
                    )
            else:
                QtWidgets.QMessageBox.warning(self, APP_TITLE, msg)

        def _disconnect_wifi(self) -> None:
            iface = self.monitor.snapshot().get("wifi_iface") or (find_wifi_ifaces() or [None])[0]
            if not iface:
                return
            subprocess.Popen(
                ["nmcli", "device", "disconnect", iface],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

        def _hide_or_quit(self) -> None:
            if self.tray and self.tray.isVisible():
                self.hide()
            else:
                self._quit_app()

        def _quit_app(self) -> None:
            self._allow_quit = True
            self._save_state()
            self._timer.stop()
            if self.tray:
                self.tray.hide()
            QtWidgets.QApplication.quit()

        def _save_state(self) -> None:
            if self_test:
                return
            save_ui_state(
                {
                    "x": self.x(),
                    "y": self.y(),
                    "pinned": self._pinned,
                    "mini": self._mini,
                }
            )

        def contextMenuEvent(self, event) -> None:
            menu = self._build_menu(include_toggle_visible=False)
            menu.exec(event.globalPos())

        def closeEvent(self, event) -> None:
            if not self._allow_quit and self.tray and self.tray.isVisible():
                event.ignore()
                self.hide()
                return
            self._save_state()
            event.accept()

        def mousePressEvent(self, event) -> None:
            if event.button() == QtCore.Qt.LeftButton:
                self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                event.accept()

        def mouseMoveEvent(self, event) -> None:
            if self._drag_pos is not None and (event.buttons() & QtCore.Qt.LeftButton):
                self.move(event.globalPosition().toPoint() - self._drag_pos)
                event.accept()

        def mouseReleaseEvent(self, event) -> None:
            if self._drag_pos is not None:
                self._drag_pos = None
                self._save_state()
                event.accept()

        def mouseDoubleClickEvent(self, event) -> None:
            if event.button() == QtCore.Qt.LeftButton and self._mini:
                self._set_mini_mode(False)
                event.accept()

        def paintEvent(self, event) -> None:
            p = QtGui.QPainter(self)
            p.setRenderHint(QtGui.QPainter.Antialiasing)
            radius = 19.0 if self._mini else 22.0
            rect = QtCore.QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            p.setBrush(QtGui.QColor(22, 22, 24, 242))
            p.setPen(QtGui.QPen(QtGui.QColor(255, 255, 255, 24), 1.0))
            p.drawRoundedRect(rect, radius, radius)

        def _refresh(self) -> None:
            snap = self.monitor.snapshot()

            # Header text, battery, & details tooltip
            if snap["switching_sim"]:
                self.header_lbl.setText("随身网络 · 正在切卡…")
            elif snap["mode"] in ("usb", "wifi"):
                conn = "USB" if snap["mode"] == "usb" else "Wi-Fi"
                if snap["network_label"] or snap["band"]:
                    hdr_parts = [p for p in (snap["network_label"], snap["band"], conn) if p]
                    self.header_lbl.setText(" · ".join(hdr_parts))
                else:
                    self.header_lbl.setText(f"随身网络 · {conn}")
            else:
                self.header_lbl.setText("随身网络 · 未连接")

            now_t = time.monotonic()
            if now_t - getattr(self, "_last_dis_poll", 0.0) >= 2.0:
                self._last_dis_poll = now_t
                st_cur = load_ui_state()
                self._cached_dis = (
                    bool(st_cur.get("disable_cmhk")),
                    bool(st_cur.get("disable_external")),
                )
            menu_sig = (
                snap["mode"],
                snap["sim_slot"],
                snap["switching_sim"],
                getattr(self, "_cached_dis", (False, False)),
            )
            if menu_sig != self._last_menu_sig:
                self._last_menu_sig = menu_sig
                self._sync_tray_menu()

            bat_pct = snap["battery_pct"]
            if bat_pct is not None:
                self.bat_lbl.setText(f"{bat_pct}%")
                if snap["is_charging"]:
                    bat_col = "#30D158"
                    self.bat_lbl.setToolTip("充电中")
                elif bat_pct <= 20:
                    bat_col = "#FF453A"
                    self.bat_lbl.setToolTip("电量较低")
                else:
                    bat_col = "#8E8E93"
                    self.bat_lbl.setToolTip("设备电量")
                self.bat_lbl.setStyleSheet(f"color: {bat_col}; background: transparent;")
                self.bat_lbl.setVisible(True)
            else:
                self.bat_lbl.setVisible(False)

            v4 = snap["ipv4"] or "--"
            v6 = snap["ipv6"] or "无"
            iface_tip = snap["active_iface"] or "--"
            tip_lines = []
            if snap["mode"] == "usb":
                tip_lines.append("连接: USB")
            elif snap["mode"] == "wifi":
                tip_lines.append(f"连接: Wi-Fi ({snap['wifi_ssid'] or '--'})")
            else:
                tip_lines.append("连接: 未连接")
            if snap["network_label"] or snap["band"]:
                net_line = " · ".join(p for p in (snap["network_label"], snap["band"]) if p)
                tip_lines.append(f"网络: {net_line}")
            if snap["sim_slot"] in SIM_SLOT_LABELS:
                slot_line = SIM_SLOT_LABELS[snap["sim_slot"]]
                if snap["switching_sim"]:
                    slot_line += " (切换中...)"
                tip_lines.append(f"卡槽: {slot_line}")
            if snap["sinr_db"] is not None:
                tip_lines.append(f"SINR: {snap['sinr_db']} dB")
            if snap["earfcn"] is not None:
                tip_lines.append(f"频点: EARFCN {snap['earfcn']}")
            if snap["cpu_temp_c"] is not None or snap["board_temp_c"] is not None:
                ct = f"{snap['cpu_temp_c']}°C" if snap["cpu_temp_c"] is not None else "--"
                bt = f"{snap['board_temp_c']}°C" if snap["board_temp_c"] is not None else "--"
                tip_lines.append(f"温度: CPU {ct} · 主板 {bt}")
            if bat_pct is not None:
                mv_str = f" · {snap['battery_mv']} mV" if snap["battery_mv"] is not None else ""
                tip_lines.append(
                    f"电量: {bat_pct}%{' (充电中)' if snap['is_charging'] else ''}{mv_str}"
                )
            if snap["client_count"] is not None:
                tip_lines.append(f"连接设备: {snap['client_count']} 台")
            if snap["uptime_str"]:
                tip_lines.append(f"运行时间: {snap['uptime_str']}")
            if snap["wan_ip"]:
                tip_lines.append(f"基站 IP: {snap['wan_ip']}")
            tip_lines.extend([f"IPv4: {v4}", f"IPv6: {v6}", f"接口: {iface_tip}"])
            if snap["fw_version"]:
                tip_lines.append(f"固件: {snap['fw_version']}")
            if snap["diag_ok"]:
                tip_lines.append("主控: UIS8310 (Mocor RTOS)")
            self.header_lbl.setToolTip("\n".join(tip_lines))

            # Conflict inline strip
            show_conflict = bool(snap["conflict"])
            if show_conflict != self.conflict_widget.isVisible():
                self.conflict_widget.setVisible(show_conflict)
                if not self._mini:
                    self.setFixedSize(296, 258 if show_conflict else 232)

            # Signal reading (prefer USB serial / DIAG-AT RSRP, then HTTP API RSRP, then Wi-Fi RSSI)
            is_usb_4g = (snap["telemetry_ok"] or snap["diag_ok"]) and snap["rsrp_dbm"] is not None
            is_api_4g = snap["api_ok"] and snap["api_rsrp_dbm"] is not None
            if is_usb_4g:
                sig_val = snap["rsrp_dbm"]
            elif is_api_4g:
                sig_val = snap["api_rsrp_dbm"]
            elif snap["mode"] == "wifi":
                sig_val = snap["wifi_rssi_dbm"]
            else:
                sig_val = None

            label, accent, bars = signal_rating(sig_val)
            self.bars_full.set_bars(bars)
            self.bars_mini.set_bars(bars)

            self.hero_num.setText(str(sig_val) if sig_val is not None else "--")
            self.hero_num.setStyleSheet(
                f"color: {'#F5F5F7' if sig_val is not None else '#636366'}; background: transparent;"
            )
            self.quality_lbl.setText(label)
            self.quality_lbl.setStyleSheet(f"color: {accent}; background: transparent;")

            if snap["peak_rsrp_dbm"] is not None:
                self.peak_btn.setText(f"峰值 {snap['peak_rsrp_dbm']} dBm")
                pk_col = "#30D158" if snap["is_new_peak"] else "#8E8E93"
            else:
                self.peak_btn.setText("峰值 --")
                pk_col = "#8E8E93"
            self.peak_btn.setStyleSheet(
                f"QPushButton {{ background: transparent; border: none; color: {pk_col}; "
                "font-size: 11px; padding: 0; } "
                "QPushButton:hover { color: #F5F5F7; }"
            )

            parts = []
            has_usb_meta = snap["rsrq_db"] is not None and snap["pci"] is not None
            if snap["sinr_db"] is not None:
                parts.append(f"SINR {snap['sinr_db']}" if has_usb_meta else f"SINR {snap['sinr_db']} dB")
            if snap["rsrq_db"] is not None:
                parts.append(f"RSRQ {snap['rsrq_db']:.1f}")
            if snap["pci"] is not None:
                parts.append(f"PCI {snap['pci']}")
            if not has_usb_meta and snap["mode"] == "wifi" and snap["wifi_rssi_dbm"] is not None:
                parts.append(f"Wi-Fi {snap['wifi_rssi_dbm']} dBm")
            self.meta_lbl.setText((" · " + " · ".join(parts)) if parts else "")

            # Ambient sparkline
            self.spark.set_data(snap["rsrp_history"], accent)

            # Bottom metrics
            total_traffic = snap["mifi_total_traffic"]
            self.rate_cap.setText(f"速率 · 已用 {total_traffic}" if total_traffic else "速率")
            self.rx_lbl.setText(f"↓ {format_rate(snap['rx_rate'])}")
            self.tx_lbl.setText(f"↑ {format_rate(snap['tx_rate'])}")
            self.lat_cap.setText("延迟 · IPv6" if snap["ipv6"] else "延迟")
            pub_short = f"{snap['pub_ping_ms']:.0f} ms" if snap["pub_ping_ms"] is not None else "-- ms"
            self.lat_val.setText(pub_short)

            gw_str = f"{snap['gw_ping_ms']:.2f} ms" if snap["gw_ping_ms"] is not None else "--"
            detail_lines = [
                f"网关 {gw_str}  ·  公网 {pub_short}  ·  丢包 {snap['loss_pct']:.0f}%",
                f"会话累计 ↓ {format_bytes(snap['session_rx'])}  ↑ {format_bytes(snap['session_tx'])}",
            ]
            if total_traffic:
                detail_lines.append(f"设备累计 {total_traffic}")
            detail_tip = "\n".join(detail_lines)
            self.lat_val.setToolTip(detail_tip)
            self.rx_lbl.setToolTip(detail_tip)
            self.rate_cap.setToolTip(detail_tip)

            # Mini pill & tray tooltip
            sig_short = f"{sig_val} dBm" if sig_val is not None else "-- dBm"
            self.mini_sig.setText(sig_short)
            self.mini_rx.setText(f"↓ {format_rate(snap['rx_rate'])}")
            self.mini_lat.setText(pub_short)
            if self.tray:
                tray_tip = f"随身网络 · {sig_short} · ↓ {format_rate(snap['rx_rate'])} · {pub_short}"
                if bat_pct is not None:
                    tray_tip += f" · {bat_pct}%"
                self.tray.setToolTip(tray_tip)

    app = QtWidgets.QApplication(sys.argv)
    app.setApplicationName(APP_ID)
    app.setApplicationDisplayName(APP_TITLE)
    app.setDesktopFileName(APP_ID)
    app.setQuitOnLastWindowClosed(False)
    if ICON_PATH.exists():
        app.setWindowIcon(QtGui.QIcon(str(ICON_PATH)))

    signal.signal(signal.SIGINT, lambda *_: app.quit())
    if not self_test:
        ensure_panel_running()
    monitor.start()
    ui_state = load_ui_state()
    widget = MiFiWidget(monitor, ui_state, force_mini=start_mini)
    widget.show()

    if self_test:
        scratch_dir = Path(tempfile.gettempdir()) / "lenovo-mifi-selftest"
        scratch_dir.mkdir(parents=True, exist_ok=True)
        full_preview = scratch_dir / "widget_preview.png"
        mini_preview = scratch_dir / "widget_mini_preview.png"
        exit_box = {"code": 0}

        def finish_self_test() -> None:
            orig_mini = widget._mini
            widget._set_mini_mode(False, save=False)
            widget._refresh()
            QtWidgets.QApplication.processEvents()
            pix_full = widget.grab()
            pix_full.save(str(full_preview))

            widget._set_mini_mode(True, save=False)
            widget._refresh()
            QtWidgets.QApplication.processEvents()
            pix_mini = widget.grab()
            pix_mini.save(str(mini_preview))

            widget._set_mini_mode(orig_mini, save=False)

            snap = monitor.snapshot()
            summary = {
                "preview_full": str(full_preview),
                "preview_full_size": [pix_full.width(), pix_full.height()],
                "preview_mini": str(mini_preview),
                "preview_mini_size": [pix_mini.width(), pix_mini.height()],
                "mode": snap["mode"],
                "active_iface": snap["active_iface"],
                "telemetry_port": snap["telemetry_port"],
                "telemetry_ok": snap["telemetry_ok"],
                "rsrp_dbm": snap["rsrp_dbm"],
                "rsrq_db": snap["rsrq_db"],
                "pci": snap["pci"],
                "api_ok": snap["api_ok"],
                "api_rsrp_dbm": snap["api_rsrp_dbm"],
                "band": snap["band"],
                "sinr_db": snap["sinr_db"],
                "battery_pct": snap["battery_pct"],
                "is_charging": snap["is_charging"],
                "network_label": snap["network_label"],
                "mifi_total_traffic": snap["mifi_total_traffic"],
                "client_count": snap["client_count"],
                "sim_slot": snap["sim_slot"],
                "sim_slot_label": SIM_SLOT_LABELS.get(snap["sim_slot"]),
                "diag_ok": snap["diag_ok"],
                "earfcn": snap["earfcn"],
                "cpu_temp_c": snap["cpu_temp_c"],
                "board_temp_c": snap["board_temp_c"],
                "battery_mv": snap["battery_mv"],
                "peak_rsrp_dbm": snap["peak_rsrp_dbm"],
                "gw_ping_ms": snap["gw_ping_ms"],
                "pub_ping_ms": snap["pub_ping_ms"],
                "ipv4": snap["ipv4"],
                "ipv6": snap["ipv6"],
                "conflict": snap["conflict"],
            }
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            has_usb_4g = (snap["telemetry_ok"] or snap["diag_ok"]) and snap["rsrp_dbm"] is not None
            has_api_4g = snap["api_ok"] and snap["api_rsrp_dbm"] is not None
            if not (has_usb_4g or has_api_4g):
                exit_box["code"] = 1
            widget._allow_quit = True
            if widget.tray:
                widget.tray.hide()
            app.quit()

        QtCore.QTimer.singleShot(3800, finish_self_test)
        app.exec()
        monitor.stop()
        return exit_box["code"]

    rc = app.exec()
    monitor.stop()
    return rc


def main() -> int:
    parser = argparse.ArgumentParser(description="联想随身 WiFi 极简监控小组件")
    parser.add_argument("--cli", action="store_true", help="终端实时监控模式")
    parser.add_argument("--mini", action="store_true", help="以迷你胶囊视图启动")
    parser.add_argument("--self-test", action="store_true", help="运行自检并导出预览图")
    parser.add_argument("--panel", action="store_true", help="启动并在浏览器打开重构版极简管理面板")
    parser.add_argument("--ssid", default=DEFAULT_SSID, help="指定随身 WiFi 热点名称（留空则自动探测随身网络网关）")
    parser.add_argument(
        "--switch-sim",
        type=int,
        choices=[0, 1, 2],
        default=None,
        help="切换随身 WiFi 卡槽（0=内置移动 eSIM1, 1=内置漫游 eSIM2, 2=外置插拔卡）",
    )
    parser.add_argument("--admin-password", default="", help="管理后台密码（未指定时读取本地配置）")
    args = parser.parse_args()

    monitor = MiFiMonitor(target_ssid=args.ssid)
    if args.switch_sim is not None:
        st = load_ui_state()
        user = str(st.get("admin_user") or "admin")
        pw = args.admin_password or str(st.get("admin_password") or "")
        if not pw:
            print("错误：未找到后台登录密码，请使用 --admin-password 或在桌面小组件中输入保存", file=sys.stderr)
            return 1
        usb_iface = find_usb_rndis_iface()
        usb_up = bool(usb_iface and iface_is_up(usb_iface))
        usb_ip4, usb_ip6 = get_iface_addrs(usb_iface) if (usb_up and usb_iface) else (None, None)
        custom_gw = get_custom_gateway()
        expected_gw = custom_gw or DEFAULT_GW
        usb_active = bool(usb_up and (usb_ip4 or usb_ip6))
        wifi = get_wifi_info(
            args.ssid,
            expected_gw=expected_gw,
            usb_connected=usb_active,
        )
        if usb_active:
            monitor.state.mode = "usb"
            monitor.state.gateway = custom_gw or get_iface_gateway(usb_iface) or DEFAULT_GW
        elif wifi["connected"]:
            monitor.state.mode = "wifi"
            wifi_iface = wifi.get("iface")
            monitor.state.gateway = (
                expected_gw
                if custom_gw
                else ((get_iface_gateway(wifi_iface) if wifi_iface else None) or DEFAULT_GW)
            )
        else:
            print("错误：未检测到 USB 或随身 WiFi 连接", file=sys.stderr)
            return 1
        ok, msg = monitor.switch_sim_slot(args.switch_sim, user, pw)
        print(msg)
        return 0 if ok else 1

    if args.panel:
        panel_script = SCRIPT_DIR / "mifi_panel.py"
        return subprocess.call([sys.executable, str(panel_script), "--open"])

    if args.cli:
        return run_cli(monitor)
    return run_gui(monitor, start_mini=args.mini, self_test=args.self_test)


if __name__ == "__main__":
    raise SystemExit(main())
