#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Local backup engine and Apple-minimalist management console server for Lenovo Unisoc 4G MiFi."""

from __future__ import annotations

import argparse
import fcntl
import glob
import hashlib
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional

APP_ID = "lenovo-mifi-widget"
PANEL_APP_NAME = "lenovo-mifi-panel"
PANEL_HOST = "127.0.0.1"
PANEL_PORT = 8765
PANEL_URL = f"http://{PANEL_HOST}:{PANEL_PORT}/"
DEFAULT_GW = "192.168.0.1"
DEFAULT_SSID = ""
USB_VENDOR = "1782"
USB_PRODUCT = "4d27"

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
PANEL_UI_DIR = SCRIPT_DIR / "panel_ui"
ICON_PATH = SCRIPT_DIR / "icon.svg"
BACKUPS_DIR = SCRIPT_DIR / "backups"
STATE_DIR = Path.home() / ".config" / APP_ID
STATE_FILE = STATE_DIR / "state.json"
STATE_LOCK_FILE = "/tmp/lenovo-mifi-state.lock"

SIM_SLOT_LABELS = {
    0: "内置移动 (eSIM1)",
    1: "内置 CMHK (eSIM2)",
    2: "外置插拔卡",
}

CARRIER_MAP = {
    "CMCC": "移动",
    "CUCC": "联通",
    "UNICOM": "联通",
    "CTCC": "电信",
    "TELECOM": "电信",
    "CBN": "广电",
}

RE_JSONP_WRAP = re.compile(r"^\s*[A-Za-z0-9_$.]+\s*\((.*)\)\s*;?\s*$", re.DOTALL)
RE_TRAFFIC_STR = re.compile(r"^\s*([\d.]+)\s*([KMGT]?B?)\s*$", re.IGNORECASE)
RE_INT_TOKEN = re.compile(r"-?\d+")
RE_MAC = re.compile(r"^[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}$")
RE_ALNUM = re.compile(r"^[A-Za-z0-9]+$")
RE_BAD_WIFI_CHARS = re.compile(r"[`~!@#$^&*()=|{}':;,\[\].<>/?~！@#￥\\…&*（）——|{}【】‘；：”’。，、？\"\']")
RE_IMAGE_REF = re.compile(r"""(?:images|image)/[A-Za-z0-9_./-]+\.(?:png|jpg|jpeg|gif|svg|ico|bmp|webp)""", re.IGNORECASE)

WEBUI_SEED_PATHS = [
    "",
    "ap-x.rss",
    "xml/ui_mifi.xml",
    "properties/Messages.properties",
    "properties/Messages_cn.properties",
    "properties/Messages_en.properties",
    "js/rel/jquery.min.js?webroot=true",
    "js/jquery/jquery.i18n.properties-1.0.4.js?webroot=true",
    "js/rel/all-library.js",
    "js/rel/knockout-2.1.0.js",
    "js/rel/all-controls_mini.js",
    "js/rel/ajax_calls_mini.js",
    "js/rel/db_net_pb_ussd_wire_mini.js",
    "js/rel/internet_router_sms_mini.js",
    "js/rel/WebDavObj_mini.js",
    "css/styles_mini.css?webroot=true",
    "css/default.css?webroot=true",
    "css/common.css?webroot=true",
    "css/css.css?webroot=true",
    "css/chosen.css?webroot=true",
    "html/adminApp.html?webroot=true",
    "html/dashboard.html?webroot=true",
    "html/quick_setup.html?webroot=true",
    "html/home_network/connected_device.html?webroot=true",
    "html/home_network/mydhcp_settings.html?webroot=true",
    "html/phoneBook/MyphoneBook.html?webroot=true",
    "html/ussd/ussd.html?webroot=true",
    "html/wireless/wireless_mac_filters.html?webroot=true",
    "html/wireless/mywireless_network.html?webroot=true",
    "html/wireless/quickwireless.html?webroot=true",
    "html/internet/myinternet_connection.html?webroot=true",
    "html/internet/mytraffic_statistics.html?webroot=true",
    "html/internet/myobjApnSetting.html?webroot=true",
    "html/internet/data_usage_setting.html?webroot=true",
    "html/internet/myoperator_switch.html?webroot=true",
    "html/internet/esim_switch.html?webroot=true",
    "html/internet/esim_select.html?webroot=true",
    "html/router/user_management.html?webroot=true",
    "html/router/myuser_manage.html?webroot=true",
    "html/router/mysoftware_upgrade.html?webroot=true",
    "html/router/soft_tool.html?webroot=true",
    "html/router/reboot_router.html?webroot=true",
    "html/router/PowerOff_router.html?webroot=true",
    "html/SMS/MYSMS.html?webroot=true",
]

READONLY_SNAPSHOT_ENDPOINTS = [
    ("dashboard", "jsonp_dashboard?callback=cb"),
    ("statistics", "jsonp_statistics?callback=cb"),
    ("three_sim", "jsonp_three_sim?callback=cb"),
    ("internetconn", "jsonp_internetconn?callback=cb"),
    ("apn", "jsonp_pin_apn_setting?callback=cb"),
    ("datausage", "jsonp_datausagestatus?callback=cb"),
    ("lan", "jsonp_lan?callback=cb"),
    ("devices", "jsonp_device_management_all?callback=cb"),
    ("wifi", "jsonp_uapxb_wlan_security_settings?callback=cb"),
    ("macfilter", "jsonp_macfilterslist?callback=cb"),
    ("usbstatus1", "jsonp_usbstatus1?callback=cb"),
    ("sms_page1", "PageList?callback=cb&pageIndex=1"),
]

_ROUTER_LOCK = threading.Lock()
_SERVER_LOCK = threading.Lock()
_SERVER_INSTANCE: Optional[ThreadingHTTPServer] = None
_ENG_CACHE: dict[str, Any] = {"ts": 0.0, "data": {"available": False}}
_AUTH_CONFIG_CACHE: dict[str, Any] = {"ts": 0.0, "gw": "", "data": None}
_LAST_SIM_SLOT: Optional[int] = None


def invalidate_router_cache() -> None:
    _AUTH_CONFIG_CACHE["ts"] = 0.0
    _AUTH_CONFIG_CACHE["data"] = None


def get_cached_engineering(force: bool = False, sim_slot: Optional[int] = None) -> dict[str, Any]:
    now = time.time()
    prev = _ENG_CACHE["data"]
    if not force and (now - _ENG_CACHE["ts"] < 2.0) and prev and not prev.get("busy"):
        return prev
    try:
        from diag_at import get_full_engineering

        data = get_full_engineering(blocking=False, sim_slot=sim_slot)
    except Exception as exc:
        data = {"available": False, "reason": str(exc)}
    if data.get("busy") and prev and prev.get("available") and not prev.get("busy"):
        return prev
    _ENG_CACHE["ts"] = now
    _ENG_CACHE["data"] = data
    return data


def invalidate_eng_cache() -> None:
    _ENG_CACHE["ts"] = 0.0


def compact_json(obj: Any) -> str:
    """Java com.linsx.webserver rejects spaces after ':' or ',' in JSON query params."""
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def load_state() -> dict[str, Any]:
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def get_disabled_sim_slots(st: Optional[dict[str, Any]] = None) -> set[int]:
    data = st if st is not None else load_state()
    disabled: set[int] = set()
    if data.get("disable_cmhk"):
        disabled.add(1)
    if data.get("disable_external"):
        disabled.add(2)
    return disabled


def save_state(updates: dict[str, Any]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    lock_fd = os.open(STATE_LOCK_FILE, os.O_CREAT | os.O_RDWR, 0o666)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        merged = load_state()
        merged.update(updates)
        tmp_path = STATE_FILE.with_suffix(".json.tmp")
        tmp_path.write_text(
            json.dumps(merged, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, STATE_FILE)
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(lock_fd)


def get_credentials() -> tuple[str, str]:
    st = load_state()
    return str(st.get("admin_user") or "admin"), str(st.get("admin_password") or "")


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


def extract_xml_tag_raw(xml_text: str, tag: str) -> str:
    m = re.search(rf"<{re.escape(tag)}>(.*?)</{re.escape(tag)}>", xml_text, re.DOTALL)
    return m.group(1) if m else ""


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


def unescape_wifi_field(val: str) -> str:
    return val.replace("0x92", "<").replace("0x93", ">")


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


def parse_traffic_bytes(raw: Optional[str]) -> int:
    if not raw:
        return 0
    m = RE_TRAFFIC_STR.match(str(raw).strip())
    if not m:
        return 0
    try:
        val = float(m.group(1))
    except ValueError:
        return 0
    unit = m.group(2).upper()
    mult_map = {
        "": 1,
        "B": 1,
        "K": 1024,
        "KB": 1024,
        "M": 1024**2,
        "MB": 1024**2,
        "G": 1024**3,
        "GB": 1024**3,
        "T": 1024**4,
        "TB": 1024**4,
    }
    return int(round(val * mult_map.get(unit, 1)))


def format_bytes_human(num: int) -> str:
    if num < 1024:
        return f"{num} B"
    if num < 1024**2:
        return f"{num / 1024:.1f} KB"
    if num < 1024**3:
        return f"{num / (1024**2):.1f} MB"
    return f"{num / (1024**3):.2f} GB"


IPV6_SHIELD_RULES = [
    {"id": "shield-tcp-1-1024", "family": "ipv6", "proto": 6, "port_start": 1, "port_end": 1024, "action": "deny", "chain": "RX", "preset": True, "label": "TCP 1–1024"},
    {"id": "shield-udp-1-1024", "family": "ipv6", "proto": 17, "port_start": 1, "port_end": 1024, "action": "deny", "chain": "RX", "preset": True, "label": "UDP 1–1024"},
    {"id": "shield-tcp-3389", "family": "ipv6", "proto": 6, "port_start": 3389, "port_end": 3389, "action": "deny", "chain": "RX", "preset": True, "label": "RDP 3389"},
    {"id": "shield-tcp-5900", "family": "ipv6", "proto": 6, "port_start": 5900, "port_end": 5900, "action": "deny", "chain": "RX", "preset": True, "label": "VNC 5900"},
]


def signal_rating(rsrp_dbm: Optional[int]) -> tuple[str, int]:
    if rsrp_dbm is None:
        return ("未就绪", 0)
    if rsrp_dbm >= -80:
        return ("极佳", 4)
    if rsrp_dbm >= -88:
        return ("良好", 3)
    if rsrp_dbm >= -98:
        return ("一般", 2)
    return ("较弱", 1)


def _find_usb_rndis_iface() -> Optional[str]:
    for net_path in sorted(glob.glob("/sys/class/net/*")):
        iface = os.path.basename(net_path)
        dev_link = os.path.join(net_path, "device")
        if not os.path.exists(dev_link):
            continue
        cur = os.path.realpath(dev_link)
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


def _iface_is_up(iface: str) -> bool:
    try:
        flags = int(Path(f"/sys/class/net/{iface}/flags").read_text().strip(), 16)
        return bool(flags & 0x1)
    except (OSError, ValueError):
        return False


def _get_iface_addrs(iface: str) -> tuple[Optional[str], Optional[str]]:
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
    ipv4 = ipv6 = None
    if data:
        for info in data[0].get("addr_info", []):
            if info.get("scope") != "global":
                continue
            if info.get("family") == "inet" and not ipv4:
                ipv4 = info.get("local")
            elif info.get("family") == "inet6" and not ipv6:
                ipv6 = info.get("local")
    return ipv4, ipv6


def _get_iface_gateway(iface: str) -> Optional[str]:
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


def _find_wifi_ifaces() -> list[str]:
    ifaces: list[str] = []
    for net_path in sorted(glob.glob("/sys/class/net/*")):
        if os.path.isdir(os.path.join(net_path, "wireless")) or os.path.isdir(
            os.path.join(net_path, "phy80211")
        ):
            ifaces.append(os.path.basename(net_path))
    return ifaces


def _same_ipv4_subnet24(ip_a: Optional[str], ip_b: Optional[str]) -> bool:
    if not ip_a or not ip_b:
        return False
    try:
        return ipaddress.IPv4Address(ip_a).packed[:3] == ipaddress.IPv4Address(ip_b).packed[:3]
    except ValueError:
        return False


def _get_target_ssid() -> str:
    return (
        os.environ.get("LENOVO_MIFI_SSID", "").strip()
        or str(load_state().get("target_ssid") or "").strip()
        or DEFAULT_SSID
    )


def _detect_mifi_wifi(expected_gw: str) -> Optional[dict[str, Optional[str]]]:
    want_ssid = _get_target_ssid()
    for iface in _find_wifi_ifaces():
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
        m = re.search(r"SSID:\s*(.+)", out)
        if not m:
            continue
        ssid = m.group(1).strip()
        ip4, ip6 = _get_iface_addrs(iface)
        iface_gw = _get_iface_gateway(iface)
        if want_ssid:
            matched = ssid == want_ssid
        else:
            matched = (iface_gw == expected_gw) or _same_ipv4_subnet24(ip4, expected_gw)
        if matched:
            return {
                "iface": iface,
                "ssid": ssid,
                "ipv4": ip4,
                "ipv6": ip6,
                "gateway": iface_gw,
            }
    return None


def _get_custom_gateway() -> str:
    raw = str(load_state().get("custom_gateway") or "").strip()
    if not raw:
        return ""
    try:
        ipaddress.IPv4Address(raw)
        return raw
    except ValueError:
        return ""


def detect_connection() -> dict[str, Any]:
    custom_gw = _get_custom_gateway()
    usb_iface = _find_usb_rndis_iface()
    if usb_iface and _iface_is_up(usb_iface):
        ip4, ip6 = _get_iface_addrs(usb_iface)
        if ip4 or ip6:
            return {
                "mode": "usb",
                "active_iface": usb_iface,
                "ipv4": ip4,
                "ipv6": ip6,
                "gateway": custom_gw or _get_iface_gateway(usb_iface) or DEFAULT_GW,
            }
    wifi_hit = _detect_mifi_wifi(custom_gw or DEFAULT_GW)
    if wifi_hit is not None:
        return {
            "mode": "wifi",
            "active_iface": wifi_hit["iface"],
            "ipv4": wifi_hit["ipv4"],
            "ipv6": wifi_hit["ipv6"],
            "gateway": custom_gw or wifi_hit["gateway"] or DEFAULT_GW,
        }
    return {
        "mode": "disconnected",
        "active_iface": None,
        "ipv4": None,
        "ipv6": None,
        "gateway": custom_gw or DEFAULT_GW,
    }


def _make_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def router_get_bytes(
    gateway: str,
    path: str,
    timeout: float = 3.5,
    retries: int = 1,
) -> bytes:
    url = f"http://{gateway}/{path.lstrip('/')}"
    opener = _make_opener()
    last_err: Optional[Exception] = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": PANEL_APP_NAME, "Connection": "close"},
            )
            with opener.open(req, timeout=timeout) as resp:
                return resp.read()
        except Exception as exc:
            last_err = exc
            if attempt < retries:
                time.sleep(0.18)
    raise last_err if last_err else RuntimeError(f"GET failed: {url}")


def router_get_text(
    gateway: str,
    path: str,
    timeout: float = 3.5,
    retries: int = 1,
) -> str:
    return router_get_bytes(gateway, path, timeout=timeout, retries=retries).decode(
        "utf-8", errors="ignore"
    )


def router_login_locked(gateway: str, user: str = "", password: str = "") -> tuple[bool, str]:
    if not user or not password:
        u, p = get_credentials()
        user = user or u
        password = password or p
    if not password:
        return False, "未配置后台密码（请在桌面小组件或 ~/.config/lenovo-mifi-widget/state.json 中保存）"
    login_json = compact_json({"username": user, "password": password})
    raw = router_get_text(
        gateway,
        f"adminLogin?callback=cb&loginparam={urllib.parse.quote(login_json)}",
        timeout=3.5,
        retries=1,
    )
    payload = extract_jsonp_payload(raw)
    obj = json.loads(payload)
    if int(obj.get("state", 0)) == 1:
        return True, "ok"
    return False, "后台登录密码错误"


def router_call_json_locked(gateway: str, path: str, timeout: float = 4.0) -> dict[str, Any]:
    raw = router_get_text(gateway, path, timeout=timeout, retries=0)
    payload = extract_jsonp_payload(raw)
    return json.loads(payload)


def router_get_xml_locked(gateway: str, path: str, timeout: float = 3.0) -> str:
    raw = router_get_text(gateway, path, timeout=timeout, retries=1)
    return extract_jsonp_payload(raw)


def _normalize_backup_relpath(raw_path: str) -> str:
    clean = raw_path.split("?", 1)[0].lstrip("/")
    if not clean:
        return "index.html"
    return clean


def list_backups() -> list[dict[str, Any]]:
    if not BACKUPS_DIR.exists():
        return []
    items: list[dict[str, Any]] = []
    for p in sorted(BACKUPS_DIR.glob("*.tar.gz"), key=lambda x: x.stat().st_mtime, reverse=True):
        if p.is_symlink():
            continue
        st = p.stat()
        items.append(
            {
                "name": p.name,
                "path": str(p),
                "size_bytes": st.st_size,
                "created_at": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
            }
        )
    return items


def run_firmware_backup(gateway: Optional[str] = None) -> dict[str, Any]:
    if not gateway:
        gateway = detect_connection()["gateway"]

    BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(BACKUPS_DIR, 0o700)

    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    fw_tag = "Stoneoim-V1.6"

    with _ROUTER_LOCK:
        # Attempt login so authenticated read-only XML endpoints succeed.
        login_ok, login_msg = router_login_locked(gateway)
        if not login_ok:
            raise RuntimeError(f"无法登录随身 WiFi 后台：{login_msg}")

        # Discover firmware tag from dashboard.
        dash_xml = ""
        try:
            dash_xml = router_get_xml_locked(gateway, "jsonp_dashboard?callback=cb")
            sw = extract_xml_tag(dash_xml, "swVersion") or ""
            safe_sw = re.sub(r"[^A-Za-z0-9._-]+", "", sw)
            if safe_sw:
                fw_tag = f"Stoneoim-{safe_sw}"
        except Exception:
            pass

        run_name = f"{fw_tag}-{ts}"
        run_dir = BACKUPS_DIR / run_name
        webui_dir = run_dir / "webui"
        webui_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(run_dir, 0o700)

        downloaded: dict[str, dict[str, Any]] = {}
        skipped: list[dict[str, str]] = []
        image_refs: set[str] = set()

        def save_asset(fetch_path: str, optional: bool = False) -> bool:
            rel = _normalize_backup_relpath(fetch_path)
            if rel in downloaded:
                return True
            try:
                data = router_get_bytes(gateway, fetch_path, timeout=4.5, retries=1)
            except Exception as exc:
                skipped.append({"path": fetch_path, "reason": str(exc)})
                return False
            if not data:
                skipped.append({"path": fetch_path, "reason": "empty response"})
                return False
            out_path = webui_dir / rel
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(data)
            sha = hashlib.sha256(data).hexdigest()
            downloaded[rel] = {"source": fetch_path, "bytes": len(data), "sha256": sha}
            if rel.endswith((".html", ".css", ".js", ".xml")):
                text = data.decode("utf-8", errors="ignore")
                for ref in RE_IMAGE_REF.findall(text):
                    image_refs.add(ref)
            return True

        for seed in WEBUI_SEED_PATHS:
            save_asset(seed)
            time.sleep(0.05)

        # Fetch referenced image assets (try plain path first, then ?webroot=true).
        for img_rel in sorted(image_refs):
            if img_rel in downloaded:
                continue
            if not save_asset(img_rel, optional=True):
                save_asset(f"{img_rel}?webroot=true", optional=True)
            time.sleep(0.03)

        # Read-only config snapshot (never call mutating endpoints).
        snapshot: dict[str, Any] = {
            "captured_at": datetime.now().isoformat(timespec="seconds"),
            "gateway": gateway,
            "firmware_tag": fw_tag,
            "endpoints": {},
        }
        for key, ep in READONLY_SNAPSHOT_ENDPOINTS:
            try:
                raw = router_get_text(gateway, ep, timeout=3.5, retries=1)
                snapshot["endpoints"][key] = {
                    "endpoint": ep,
                    "ok": True,
                    "payload": extract_jsonp_payload(raw),
                }
            except Exception as exc:
                snapshot["endpoints"][key] = {
                    "endpoint": ep,
                    "ok": False,
                    "error": str(exc),
                }
            time.sleep(0.05)

    snap_path = run_dir / "config_snapshot.json"
    snap_path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(snap_path, 0o600)

    total_bytes = sum(v["bytes"] for v in downloaded.values()) + snap_path.stat().st_size
    manifest = {
        "name": run_name,
        "firmware_tag": fw_tag,
        "gateway": gateway,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "file_count": len(downloaded),
        "skipped_count": len(skipped),
        "total_bytes": total_bytes,
        "files": downloaded,
        "skipped": skipped,
    }
    manifest_path = run_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(manifest_path, 0o600)

    archive_path = BACKUPS_DIR / f"{run_name}.tar.gz"
    with tarfile.open(archive_path, "w:gz") as tf:
        tf.add(run_dir, arcname=run_name)
    os.chmod(archive_path, 0o600)

    latest_link = BACKUPS_DIR / "Stoneoim-V1.6-latest-backup.tar.gz"
    if latest_link.is_symlink() or latest_link.exists():
        latest_link.unlink()
    latest_link.symlink_to(archive_path.name)

    return {
        "ok": True,
        "name": run_name,
        "backup_dir": str(run_dir),
        "archive": str(archive_path),
        "latest_link": str(latest_link),
        "file_count": len(downloaded),
        "skipped_count": len(skipped),
        "total_bytes": total_bytes,
        "archive_size_bytes": archive_path.stat().st_size,
    }


def _parse_devices_xml(xml_text: str) -> list[dict[str, Any]]:
    devices: list[dict[str, Any]] = []
    for m in re.finditer(r"<Item>(.*?)</Item>", xml_text, re.DOTALL):
        blk = m.group(1)
        ip = extract_xml_tag(blk, "m__ip") or ""
        mac = (extract_xml_tag(blk, "mac__address") or "").lower()
        blocked_raw = extract_xml_tag(blk, "blocked") or ""
        conn_raw = extract_xml_tag(blk, "connected") or ""
        if ip or mac:
            devices.append(
                {
                    "ip": ip or "--",
                    "mac": mac or "--",
                    "blocked": blocked_raw.lower() in ("1", "true"),
                    "connected": conn_raw.lower() not in ("0", "false") if conn_raw else True,
                }
            )
    return devices


def fetch_overview(full: bool = False) -> dict[str, Any]:
    global _LAST_SIM_SLOT
    conn = detect_connection()
    gw = conn["gateway"]
    st = load_state()
    disable_cmhk = bool(st.get("disable_cmhk", False))
    disable_ext = bool(st.get("disable_external", False))
    disabled_slots = get_disabled_sim_slots(st)
    auto_sw_locked = bool(disable_cmhk or disable_ext)
    saved_auto_sw = False if auto_sw_locked else bool(st.get("sim_auto_switch", False))
    result: dict[str, Any] = {
        "connection": {**conn, "reachable": False},
        "dashboard": {},
        "traffic": {},
        "sim": {
            "sim_slot": None,
            "sim_slot_label": "--",
            "auto_switch": saved_auto_sw,
            "disable_cmhk": disable_cmhk,
            "disable_external": disable_ext,
            "disabled_slots": sorted(disabled_slots),
            "auto_switch_locked": auto_sw_locked,
            "slots": [
                {"index": idx, "label": label, "disabled": idx in disabled_slots}
                for idx, label in SIM_SLOT_LABELS.items()
            ],
        },
        "mobile_net": {"data_open": True, "roaming": False, "net_type": 2},
        "apn": {},
        "wifi": {},
        "devices": [],
        "mac_filter": {"status": 0, "macs": []},
        "lan": {},
        "net_tuning": {
            "mtu_v4": int(st.get("mtu_v4") or 1500),
            "mtu_v6": int(st.get("mtu_v6") or 1500),
            "host_mtu": None,
            "device_mtus": {},
        },
        "firewall": {
            "chains": {"RX": 0, "INPUT": 0, "OUTPUT": 0, "FORWARD": 0, "TX": 0},
            "total": 0,
            "shield_enabled": bool(st.get("ipv6_shield_enabled", False)),
            "rules": list(st.get("firewall_rules") or []),
        },
        "engineering": {"available": False},
        "backups": list_backups(),
        "auth_error": None,
        "has_saved_password": bool(st.get("admin_password")),
        "admin_user": str(st.get("admin_user") or "admin"),
        "custom_gateway": str(st.get("custom_gateway") or ""),
    }

    with _ROUTER_LOCK:
        # 1. Public dashboard
        try:
            xml_dash = router_get_xml_locked(gw, "jsonp_dashboard?callback=cb")
            if "<deviceinfo>" in xml_dash:
                conn["reachable"] = True
                result["connection"]["reachable"] = True
                raw_net = extract_xml_tag(xml_dash, "networkType")
                rsrp = parse_int_token(extract_xml_tag(xml_dash, "strengthDbm"))
                if rsrp is not None and not (-140 <= rsrp <= -30):
                    rsrp = None
                quality, bars = signal_rating(rsrp)
                bat_pct = parse_int_token(extract_xml_tag(xml_dash, "batteryPercent"))
                if bat_pct is not None and not (0 <= bat_pct <= 100):
                    bat_pct = None
                result["dashboard"] = {
                    "network_label": normalize_network_type(raw_net) or "--",
                    "raw_network_type": re.sub(r"\s+", " ", raw_net or "").strip(),
                    "rsrp_dbm": rsrp,
                    "signal_bars": bars,
                    "signal_quality": quality,
                    "sinr_db": parse_int_token(extract_xml_tag(xml_dash, "dashSinr")),
                    "band": format_band(extract_xml_tag(xml_dash, "dashBand")) or "--",
                    "battery_pct": bat_pct,
                    "is_charging": (extract_xml_tag(xml_dash, "isCharge") or "").lower() == "true",
                    "client_count": parse_int_token(extract_xml_tag(xml_dash, "hotcount")),
                    "uptime_str": extract_xml_tag(xml_dash, "functionTimes") or "--",
                    "wan_ip": extract_xml_tag(xml_dash, "ipAddress") or "--",
                    "ssid": extract_xml_tag(xml_dash, "wifihotname") or "--",
                    "security": extract_xml_tag(xml_dash, "wifisafetype") or "--",
                    "sw_version": extract_xml_tag(xml_dash, "swVersion") or "--",
                    "hw_version": extract_xml_tag(xml_dash, "hwVersion") or "--",
                    "dev_version": extract_xml_tag(xml_dash, "devVersion") or "--",
                    "imei": extract_xml_tag(xml_dash, "imei") or "",
                    "imsi": extract_xml_tag(xml_dash, "imsi") or "",
                    "iccid": extract_xml_tag(xml_dash, "dashIccid") or "",
                    "sn": extract_xml_tag(xml_dash, "sn") or "",
                    "mac_address": extract_xml_tag(xml_dash, "macAddress") or "--",
                    "has_sim": (extract_xml_tag(xml_dash, "issim") or "").lower() == "true",
                }
        except Exception as exc:
            result["error"] = f"无法连接 {gw}: {exc}"
            return result

        # 2. Public statistics & three_sim & datausage
        try:
            xml_stats = router_get_xml_locked(gw, "jsonp_statistics?callback=cb")
            result["traffic"].update(
                {
                    "mifi_total": format_traffic_str(extract_xml_tag(xml_stats, "sumstatis")) or "--",
                    "lan_used": format_traffic_str(extract_xml_tag(xml_stats, "m__ip")) or "--",
                    "wifi_used": format_traffic_str(extract_xml_tag(xml_stats, "mac__address")) or "--",
                    "device_speed": extract_xml_tag(xml_stats, "speed") or "0 B/s",
                }
            )
        except Exception:
            pass

        try:
            xml_du = router_get_xml_locked(gw, "jsonp_datausagestatus?callback=cb")
            result["traffic"].update(
                {
                    "quota_limit_enabled": bool(parse_int_token(extract_xml_tag(xml_du, "dataLimit")) or 0),
                    "quota_used": extract_xml_tag(xml_du, "totalUsed") or "0.0K",
                    "quota_allowance": extract_xml_tag(xml_du, "allowanceData") or "0.0K",
                }
            )
        except Exception:
            pass

        try:
            xml_3sim = router_get_xml_locked(gw, "jsonp_three_sim?callback=cb")
            slot = parse_int_token(extract_xml_tag(xml_3sim, "simIndex"))
            if slot in SIM_SLOT_LABELS:
                result["sim"]["sim_slot"] = slot
                result["sim"]["sim_slot_label"] = SIM_SLOT_LABELS[slot]
                _LAST_SIM_SLOT = slot
            raw_as = extract_xml_tag(xml_3sim, "autoSwitch")
            if raw_as is not None and not auto_sw_locked:
                result["sim"]["auto_switch"] = raw_as.strip().lower() in ("true", "1")
        except Exception:
            pass

        # 3. Authenticated config getters (cached 15s unless full=True)
        now_cfg = time.time()
        cached_cfg = _AUTH_CONFIG_CACHE.get("data")
        use_cache = (
            not full
            and isinstance(cached_cfg, dict)
            and _AUTH_CONFIG_CACHE.get("gw") == gw
            and (now_cfg - float(_AUTH_CONFIG_CACHE.get("ts") or 0.0) < 15.0)
        )
        if use_cache:
            result["auth_error"] = cached_cfg.get("auth_error")
            result["mobile_net"] = dict(cached_cfg.get("mobile_net") or result["mobile_net"])
            result["apn"] = dict(cached_cfg.get("apn") or {})
            result["wifi"] = dict(cached_cfg.get("wifi") or {})
            result["devices"] = [dict(d) for d in (cached_cfg.get("devices") or [])]
            result["mac_filter"] = dict(cached_cfg.get("mac_filter") or result["mac_filter"])
            result["lan"] = dict(cached_cfg.get("lan") or {})
        else:
            try:
                login_ok, login_msg = router_login_locked(gw)
                if not login_ok:
                    result["auth_error"] = login_msg
            except Exception as exc:
                result["auth_error"] = str(exc)

            try:
                xml_net = router_get_xml_locked(gw, "jsonp_internetconn?callback=cb")
                nt = parse_int_token(extract_xml_tag(xml_net, "netType"))
                result["mobile_net"] = {
                    "data_open": (extract_xml_tag(xml_net, "isDataOpen") or "").lower() == "true",
                    "roaming": (extract_xml_tag(xml_net, "isRoaming") or "").lower() == "true",
                    "net_type": nt if nt in (1, 2) else 2,
                    "has_sim": (extract_xml_tag(xml_net, "issim") or "").lower() == "true",
                }
            except Exception:
                pass

            try:
                xml_apn = router_get_xml_locked(gw, "jsonp_pin_apn_setting?callback=cb")
                result["apn"] = {
                    "name": extract_xml_tag_raw(xml_apn, "mApnname"),
                    "apn": extract_xml_tag_raw(xml_apn, "mApnapn"),
                    "user": extract_xml_tag_raw(xml_apn, "mApnuser"),
                    "password": extract_xml_tag_raw(xml_apn, "mApnpassword"),
                    "auth_type": extract_xml_tag_raw(xml_apn, "mApnauthtype") or "0",
                    "protocol": extract_xml_tag_raw(xml_apn, "mApnp") or "IPV4V6",
                    "mcc": extract_xml_tag_raw(xml_apn, "mApnmcc"),
                    "mnc": extract_xml_tag_raw(xml_apn, "mApnmnc"),
                }
            except Exception:
                pass

            try:
                xml_wifi = router_get_xml_locked(gw, "jsonp_uapxb_wlan_security_settings?callback=cb")
                is_close = (extract_xml_tag(xml_wifi, "isClose") or "").lower() == "true"
                result["wifi"] = {
                    "ssid": unescape_wifi_field(extract_xml_tag_raw(xml_wifi, "m__ip")),
                    "password": unescape_wifi_field(extract_xml_tag_raw(xml_wifi, "mac__address")),
                    "max_clients": parse_int_token(extract_xml_tag(xml_wifi, "maxnum")) or 10,
                    "hide_ssid": (extract_xml_tag(xml_wifi, "isHide") or "").lower() == "true",
                    "wifi_enabled": not is_close,
                }
            except Exception:
                pass

            try:
                xml_dev = router_get_xml_locked(gw, "jsonp_device_management_all?callback=cb")
                result["devices"] = _parse_devices_xml(xml_dev)
            except Exception:
                pass

            try:
                xml_mac = router_get_xml_locked(gw, "jsonp_macfilterslist?callback=cb")
                mac_status = parse_int_token(extract_xml_tag(xml_mac, "macStatus")) or 0
                all_mac = extract_xml_tag_raw(xml_mac, "allMac")
                macs = [m.strip().lower() for m in all_mac.split(",") if m.strip()]
                result["mac_filter"] = {"status": 2 if mac_status == 2 else 0, "macs": macs[:10]}
            except Exception:
                pass

            try:
                xml_lan = router_get_xml_locked(gw, "jsonp_lan?callback=cb")
                result["lan"] = {
                    "gateway_ip": extract_xml_tag(xml_lan, "m__ip") or gw,
                    "dhcp_start": extract_xml_tag(xml_lan, "ipstart") or "192.168.0.2",
                    "dhcp_end": extract_xml_tag(xml_lan, "ipend") or "192.168.0.99",
                }
            except Exception:
                pass

            _AUTH_CONFIG_CACHE["ts"] = now_cfg
            _AUTH_CONFIG_CACHE["gw"] = gw
            _AUTH_CONFIG_CACHE["data"] = {
                "auth_error": result["auth_error"],
                "mobile_net": dict(result["mobile_net"]),
                "apn": dict(result["apn"]),
                "wifi": dict(result["wifi"]),
                "devices": [dict(d) for d in result["devices"]],
                "mac_filter": dict(result["mac_filter"]),
                "lan": dict(result["lan"]),
            }

    # Enforce slot-disable auto-evacuation back to slot 0 (内置移动 eSIM1).
    if result["connection"]["reachable"] and result["sim"]["sim_slot"] in disabled_slots:
        evac_ok, _ = _switch_sim_and_wait(gw, 0, max_wait=18.0, auto_switch=False)
        if evac_ok:
            result["sim"]["sim_slot"] = 0
            result["sim"]["sim_slot_label"] = SIM_SLOT_LABELS[0]

    # Feature 3: Merge monthly quota progress (exact 64-bit tracking in state.json)
    q_enabled = bool(st.get("quota_enabled", result["traffic"].get("quota_limit_enabled", False)))
    q_val = float(st.get("quota_value") or 1500)
    q_unit = str(st.get("quota_unit") or "GB").upper()
    if q_unit not in ("GB", "MB"):
        q_unit = "GB"
    q_bytes = int(st.get("quota_bytes") or 0)
    if q_bytes <= 0:
        fw_allow = parse_traffic_bytes(result["traffic"].get("quota_allowance"))
        q_bytes = fw_allow if fw_allow > 0 else int(round(q_val * (1024**3 if q_unit == "GB" else 1024**2)))
    used_bytes = max(
        parse_traffic_bytes(result["traffic"].get("mifi_total")),
        parse_traffic_bytes(result["traffic"].get("quota_used")),
    )
    q_pct = round(min(100.0, used_bytes * 100.0 / q_bytes), 2) if q_bytes > 0 else 0.0
    rem_bytes = max(0, q_bytes - used_bytes)
    quota_tripped = bool(q_enabled and q_bytes > 2147483647 and used_bytes >= q_bytes)
    if quota_tripped and result["mobile_net"].get("data_open"):
        try:
            with _ROUTER_LOCK:
                if router_login_locked(gw)[0]:
                    router_get_text(
                        gw,
                        f"postnetwork?callback=cb&postnetwork={urllib.parse.quote('{type:2,roaming:1,isdataopen:0}')}",
                        timeout=4.0,
                        retries=0,
                    )
                    result["mobile_net"]["data_open"] = False
        except Exception:
            pass
    result["traffic"].update(
        {
            "quota_limit_enabled": q_enabled,
            "quota_value": q_val,
            "quota_unit": q_unit,
            "quota_bytes": q_bytes,
            "used_bytes": used_bytes,
            "quota_pct": q_pct,
            "quota_tripped": quota_tripped,
            "quota_used_str": format_bytes_human(used_bytes),
            "quota_allowance_str": format_bytes_human(q_bytes),
            "quota_remaining_str": format_bytes_human(rem_bytes),
        }
    )

    if result["connection"]["mode"] == "usb":
        result["engineering"] = get_cached_engineering(sim_slot=result["sim"]["sim_slot"])
    else:
        result["engineering"] = {
            "available": False,
            "reason": "当前为纯 Wi-Fi 连接；插上 USB 数据线后自动解锁锁频、温度、USSD 与实体 eSIM 管理",
        }

    # Feature 3: Merge per-station traffic & rate limits into devices list
    eng = result["engineering"] if isinstance(result.get("engineering"), dict) else {}
    st_map: dict[str, dict[str, Any]] = {}
    for s_item in eng.get("stations") or []:
        mac_l = str(s_item.get("mac") or "").lower()
        if mac_l:
            st_map[mac_l] = s_item
    local_ip = conn.get("ipv4") or ""
    seen_dev_macs: set[str] = set()
    merged_devices: list[dict[str, Any]] = []
    for d in result["devices"]:
        mac_l = str(d.get("mac") or "").lower()
        seen_dev_macs.add(mac_l)
        extra = st_map.get(mac_l) or {}
        d_ip = d.get("ip") or extra.get("ip") or "--"
        merged_devices.append(
            {
                **d,
                "ip": d_ip,
                "down_bytes": int(extra.get("down_bytes") or 0),
                "up_bytes": int(extra.get("up_bytes") or 0),
                "up_limit": extra.get("up_limit"),
                "down_limit": extra.get("down_limit"),
                "is_self": bool(local_ip and d_ip == local_ip),
                "conn_type": "USB" if (local_ip and d_ip == local_ip and conn["mode"] == "usb") else "Wi-Fi",
            }
        )
    for mac_l, extra in st_map.items():
        if mac_l in seen_dev_macs:
            continue
        d_ip = extra.get("ip") or "--"
        merged_devices.append(
            {
                "ip": d_ip,
                "mac": mac_l,
                "blocked": False,
                "connected": True,
                "down_bytes": int(extra.get("down_bytes") or 0),
                "up_bytes": int(extra.get("up_bytes") or 0),
                "up_limit": extra.get("up_limit"),
                "down_limit": extra.get("down_limit"),
                "is_self": bool(local_ip and d_ip == local_ip),
                "conn_type": "USB" if (local_ip and d_ip == local_ip and conn["mode"] == "usb") else "Wi-Fi",
            }
        )
    result["devices"] = merged_devices

    # Feature 5: Populate live MTU & hardware firewall chain summary
    active_iface = conn.get("active_iface")
    if active_iface:
        mtu_p = Path(f"/sys/class/net/{active_iface}/mtu")
        if mtu_p.is_file():
            try:
                result["net_tuning"]["host_mtu"] = int(mtu_p.read_text().strip())
            except Exception:
                pass
    if eng.get("netinfo_mtus"):
        result["net_tuning"]["device_mtus"] = eng["netinfo_mtus"]
        rndis = eng["netinfo_mtus"].get("USB_RNDIS") or {}
        if rndis.get("mtu_v4"):
            result["net_tuning"]["mtu_v4"] = int(rndis["mtu_v4"])
        if rndis.get("mtu_v6"):
            result["net_tuning"]["mtu_v6"] = int(rndis["mtu_v6"])
    if eng.get("ipfilter_chains"):
        result["firewall"]["chains"] = eng["ipfilter_chains"]
        result["firewall"]["total"] = int(eng.get("ipfilter_total") or 0)

    # Reboot-persistent re-sync for RAM-only AT+IPFILTER and AT+MTU settings.
    if eng.get("available") and not eng.get("busy"):
        saved_fw_rules = list(st.get("firewall_rules") or [])
        if saved_fw_rules and int(eng.get("ipfilter_total") or 0) == 0:
            try:
                from diag_at import apply_ipfilter_rule

                restored = 0
                for rule in saved_fw_rules:
                    ok_r, _ = apply_ipfilter_rule("add", rule)
                    if ok_r:
                        restored += 1
                if restored > 0:
                    result["firewall"]["total"] = restored
                    invalidate_eng_cache()
            except Exception:
                pass
        s_v4 = int(st.get("mtu_v4") or 1500)
        s_v6 = int(st.get("mtu_v6") or 1500)
        rndis_now = (eng.get("netinfo_mtus") or {}).get("USB_RNDIS") or {}
        if (s_v4 != 1500 or s_v6 != 1500) and rndis_now:
            cur_v4 = int(rndis_now.get("mtu_v4") or 1500)
            cur_v6 = int(rndis_now.get("mtu_v6") or 1500)
            if cur_v4 == 1500 and cur_v6 == 1500:
                try:
                    from diag_at import set_mtu

                    ok_m, _ = set_mtu(s_v4, s_v6)
                    if ok_m:
                        result["net_tuning"]["mtu_v4"] = s_v4
                        result["net_tuning"]["mtu_v6"] = s_v6
                        invalidate_eng_cache()
                except Exception:
                    pass
    return result


def _read_dashboard_card_snapshot(gw: str) -> tuple[Optional[bool], str]:
    with _ROUTER_LOCK:
        try:
            xml_dash = router_get_xml_locked(gw, "jsonp_dashboard?callback=cb")
            raw_issim = extract_xml_tag(xml_dash, "issim")
            issim = None if raw_issim is None else (raw_issim.strip().lower() == "true")
            iccid = (extract_xml_tag(xml_dash, "dashIccid") or "").strip()
            return issim, iccid
        except Exception:
            return None, ""


def _switch_sim_and_wait(
    gw: str,
    slot: int,
    max_wait: float = 22.0,
    auto_switch: Optional[bool] = None,
    force_post: bool = False,
) -> tuple[bool, str]:
    as_flag = (
        bool(auto_switch)
        if auto_switch is not None
        else bool(load_state().get("sim_auto_switch", False))
    )
    as_int = 1 if as_flag else 0
    cur_slot = _read_current_sim_slot(gw)
    if cur_slot == slot and not force_post:
        return True, f"已处于 {SIM_SLOT_LABELS[slot]}"
    if cur_slot == slot and force_post:
        with _ROUTER_LOCK:
            ok, msg = router_login_locked(gw)
            if not ok:
                return False, msg
            param = compact_json({"index": str(slot), "autoswitch": as_int})
            try:
                res = router_call_json_locked(
                    gw, f"post3sim?callback=cb&post3sim={urllib.parse.quote(param)}"
                )
                if int(res.get("state", 0)) == 1:
                    try:
                        from diag_at import align_ssys_for_slot

                        align_ssys_for_slot(slot)
                    except Exception:
                        pass
                    return True, f"已更新自动回跳设置（{'开启' if as_flag else '关闭'}）"
            except Exception as exc:
                return False, f"更新自动回跳失败: {exc}"
        return False, "设备拒绝了自动回跳设置，请稍后重试"

    _, prev_iccid = _read_dashboard_card_snapshot(gw)
    switched = False
    for _ in range(8):
        if _read_current_sim_slot(gw) == slot:
            switched = True
            break
        with _ROUTER_LOCK:
            ok, msg = router_login_locked(gw)
            if not ok:
                return False, msg
            param = compact_json({"index": str(slot), "autoswitch": as_int})
            try:
                res = router_call_json_locked(
                    gw, f"post3sim?callback=cb&post3sim={urllib.parse.quote(param)}"
                )
                if int(res.get("state", 0)) == 1:
                    switched = True
                    break
            except Exception:
                pass
        time.sleep(1.5)
    if not switched:
        return False, "切卡指令繁忙或未生效，请稍后重试"

    deadline = time.monotonic() + max_wait
    reached = False
    while time.monotonic() < deadline:
        if _read_current_sim_slot(gw) == slot:
            reached = True
            break
        time.sleep(0.6)
    if not reached:
        return False, "等待卡槽切换完成超时"

    swap_deadline = time.monotonic() + 12.0
    empty_since: Optional[float] = None
    while time.monotonic() < swap_deadline:
        issim, cur_iccid = _read_dashboard_card_snapshot(gw)
        if issim is True and cur_iccid and cur_iccid != prev_iccid:
            break
        if issim is False or not cur_iccid:
            if empty_since is None:
                empty_since = time.monotonic()
            elif time.monotonic() - empty_since >= 4.0:
                break
        else:
            empty_since = None
        time.sleep(0.7)
    time.sleep(0.8)
    try:
        from diag_at import align_ssys_for_slot

        align_ssys_for_slot(slot)
    except Exception:
        pass
    invalidate_eng_cache()
    return True, f"已切换至 {SIM_SLOT_LABELS[slot]}"


def api_switch_sim(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    slot = body.get("slot")
    if not isinstance(slot, int) or slot not in SIM_SLOT_LABELS:
        return 400, {"ok": False, "error": "无效的卡槽编号"}
    st = load_state()
    disabled_slots = get_disabled_sim_slots(st)
    if slot in disabled_slots:
        return 403, {"ok": False, "error": f"{SIM_SLOT_LABELS[slot]} 已被禁用，请先关闭对应的禁用开关"}
    auto_sw_arg = body.get("auto_switch")
    force_post = False
    auto_sw: Optional[bool] = None
    if auto_sw_arg is not None:
        auto_sw = False if disabled_slots else bool(auto_sw_arg)
        prev_as = bool(st.get("sim_auto_switch", False))
        save_state({"sim_auto_switch": auto_sw})
        force_post = (auto_sw != prev_as)
    gw = detect_connection()["gateway"]
    ok, msg = _switch_sim_and_wait(
        gw, slot, max_wait=22.0, auto_switch=auto_sw, force_post=force_post
    )
    if not ok:
        code = 401 if "密码" in msg or "鉴权" in msg or "登录" in msg else 502
        return code, {"ok": False, "error": msg}
    return 200, {"ok": True, "message": msg}


def api_set_sim_policy(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    st = load_state()
    disable_cmhk = bool(body.get("disable_cmhk", st.get("disable_cmhk", False)))
    disable_ext = bool(body.get("disable_external", st.get("disable_external", False)))
    prev_auto_sw = bool(st.get("sim_auto_switch", False))
    any_disabled = disable_cmhk or disable_ext
    auto_sw = False if any_disabled else bool(body.get("auto_switch", prev_auto_sw))

    save_state(
        {
            "disable_cmhk": disable_cmhk,
            "disable_external": disable_ext,
            "sim_auto_switch": auto_sw,
        }
    )

    evacuated_to: Optional[int] = None
    conn = detect_connection()
    if conn["mode"] in ("usb", "wifi"):
        gw = conn["gateway"]
        cur_slot = _read_current_sim_slot(gw)
        if (cur_slot == 1 and disable_cmhk) or (cur_slot == 2 and disable_ext):
            ok_ev, err_ev = _switch_sim_and_wait(
                gw, 0, max_wait=20.0, auto_switch=False, force_post=True
            )
            if ok_ev:
                evacuated_to = 0
                return 200, {
                    "ok": True,
                    "evacuated_to": 0,
                    "disable_cmhk": disable_cmhk,
                    "disable_external": disable_ext,
                    "auto_switch": False,
                    "message": f"已禁用 {SIM_SLOT_LABELS[cur_slot]}，并自动切回 {SIM_SLOT_LABELS[0]}",
                }
            return 502, {"ok": False, "error": f"策略已保存，但自动切回失败：{err_ev}"}
        if cur_slot in SIM_SLOT_LABELS and (auto_sw != prev_auto_sw):
            _switch_sim_and_wait(gw, cur_slot, max_wait=8.0, auto_switch=auto_sw, force_post=True)
    invalidate_router_cache()

    parts = []
    parts.append("CMHK 已禁用" if disable_cmhk else "CMHK 已允许")
    parts.append("外置卡已禁用" if disable_ext else "外置卡已允许")
    return 200, {
        "ok": True,
        "evacuated_to": evacuated_to,
        "disable_cmhk": disable_cmhk,
        "disable_external": disable_ext,
        "auto_switch": auto_sw,
        "message": " · ".join(parts),
    }


def api_set_network(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    net_type = int(body.get("net_type", 2))
    if net_type not in (1, 2):
        return 400, {"ok": False, "error": "网络制式参数无效"}
    roaming = 1 if body.get("roaming") else 0
    data_open = 1 if body.get("data_open") else 0
    gw = detect_connection()["gateway"]
    with _ROUTER_LOCK:
        ok, msg = router_login_locked(gw)
        if not ok:
            return 401, {"ok": False, "error": msg}
        # Stock firmware expects unquoted JS object keys: {type:2,roaming:1,isdataopen:1}
        raw_obj = f"{{type:{net_type},roaming:{roaming},isdataopen:{data_open}}}"
        text = router_get_text(
            gw, f"postnetwork?callback=cb&postnetwork={urllib.parse.quote(raw_obj)}", timeout=4.0, retries=0
        )
    if data_open:
        try:
            from diag_at import ensure_data_service_enabled, find_diag_port

            if find_diag_port():
                ensure_data_service_enabled()
        except Exception:
            pass
    return 200, {"ok": True, "message": "移动网络设置已应用", "raw": text[:120]}


def api_set_apn(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    gw = detect_connection()["gateway"]
    with _ROUTER_LOCK:
        ok, msg = router_login_locked(gw)
        if not ok:
            return 401, {"ok": False, "error": msg}
        cur_xml = router_get_xml_locked(gw, "jsonp_pin_apn_setting?callback=cb")

        def keep(tag: str) -> str:
            return extract_xml_tag_raw(cur_xml, tag)

        proto = str(body.get("protocol", keep("mApnp") or "IPV4V6"))
        rowdata = {
            "mApnname": str(body.get("name", keep("mApnname"))).strip(),
            "mApnapn": str(body.get("apn", keep("mApnapn"))).strip(),
            "mApnproxy": keep("mApnproxy"),
            "mApnport": keep("mApnport") or "0",
            "mApnuser": str(body.get("user", keep("mApnuser"))).strip(),
            "mApnpassword": str(body.get("password", keep("mApnpassword"))),
            "mApnserver": keep("mApnserver"),
            "mApnmmsc": keep("mApnmmsc"),
            "mApnmmsproxy": keep("mApnmmsproxy"),
            "mApnmmsport": keep("mApnmmsport") or "0",
            "mApnmcc": str(body.get("mcc", keep("mApnmcc"))).strip(),
            "Apnmnc": str(body.get("mnc", keep("mApnmnc"))).strip(),
            "mApnauthtype": str(body.get("auth_type", keep("mApnauthtype") or "0")),
            "mApntype": keep("mApntype"),
            "mApnrp": proto,
            "apnroamtype": proto,
            "Apnmvnotype": keep("Apnmvnotype"),
        }
        if not rowdata["mApnapn"]:
            return 400, {"ok": False, "error": "APN 名称不能为空"}
        param = compact_json(rowdata)
        res = router_call_json_locked(
            gw, f"postApnList?callback=cb&apnList={urllib.parse.quote(param)}"
        )
        if int(res.get("state", 0)) != 1:
            return 502, {"ok": False, "error": "APN 设置未生效"}
    return 200, {"ok": True, "message": "APN 设置已保存"}


def api_set_wifi(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    ssid = str(body.get("ssid", "")).strip()
    password = str(body.get("password", ""))
    try:
        max_clients = int(body.get("max_clients", 32))
    except (TypeError, ValueError):
        return 400, {"ok": False, "error": "最大接入数必须是数字"}
    hide_ssid = bool(body.get("hide_ssid", False))
    wifi_enabled = bool(body.get("wifi_enabled", True))

    if not (1 <= len(ssid) <= 31):
        return 400, {"ok": False, "error": "Wi-Fi 名称长度需在 1–31 个字符之间"}
    if " " in ssid or RE_BAD_WIFI_CHARS.search(ssid):
        return 400, {"ok": False, "error": "Wi-Fi 名称不能包含空格或特殊符号"}
    if not (8 <= len(password) <= 60):
        return 400, {"ok": False, "error": "Wi-Fi 密码长度需在 8–60 个字符之间"}
    if " " in password or '"' in password or "'" in password:
        return 400, {"ok": False, "error": "Wi-Fi 密码不能包含空格或引号"}
    if not (1 <= max_clients <= 32):
        return 400, {"ok": False, "error": "最大接入数需在 1–32 之间"}

    gw = detect_connection()["gateway"]
    with _ROUTER_LOCK:
        ok, msg = router_login_locked(gw)
        if not ok:
            return 401, {"ok": False, "error": msg}
        # Stock firmware inversion: isClose=1 keeps Wi-Fi ON, isClose=0 turns Wi-Fi OFF.
        param = compact_json(
            {
                "username": ssid,
                "password": password,
                "maxcount": str(max_clients),
                "iswifihot": "1",
                "wifitype": 4,
                "bandtype": 0,
                "isHide": 1 if hide_ssid else 0,
                "isClose": 1 if wifi_enabled else 0,
            }
        )
        res = router_call_json_locked(
            gw, f"changeWifi?callback=cb&wifiparam={urllib.parse.quote(param)}", timeout=6.0
        )
        if int(res.get("state", 0)) != 1:
            return 502, {"ok": False, "error": "Wi-Fi 设置未生效"}
    return 200, {"ok": True, "message": "Wi-Fi 设置已保存，无线设备将短暂重连"}


def api_set_macfilter(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    try:
        status = int(body.get("status", 0))
    except (TypeError, ValueError):
        return 400, {"ok": False, "error": "过滤模式参数无效"}
    if status not in (0, 2):
        return 400, {"ok": False, "error": "仅支持停用 (0) 或黑名单拒绝 (2)"}
    raw_macs = body.get("macs", [])
    if not isinstance(raw_macs, list):
        return 400, {"ok": False, "error": "MAC 列表格式错误"}
    macs: list[str] = []
    seen: set[str] = set()
    for item in raw_macs:
        m = str(item).strip().lower()
        if not m:
            continue
        if not RE_MAC.match(m):
            return 400, {"ok": False, "error": f"非法的 MAC 地址: {m}"}
        if m in seen:
            continue
        seen.add(m)
        macs.append(m)
        if len(macs) >= 10:
            break

    payload_arr: list[dict[str, Any]] = []
    for i in range(10):
        payload_arr.append({"id": i, "mac": macs[i] if i < len(macs) else ""})
    payload_arr.append({"macstatus": status})

    gw = detect_connection()["gateway"]
    with _ROUTER_LOCK:
        ok, msg = router_login_locked(gw)
        if not ok:
            return 401, {"ok": False, "error": msg}
        param = compact_json(payload_arr)
        router_get_text(
            gw,
            f"wirelessmacfilters?callback=cb&macfiltersparm={urllib.parse.quote(param)}",
            timeout=4.0,
            retries=0,
        )
    return 200, {"ok": True, "message": "MAC 过滤规则已更新"}


def api_set_dhcp(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    gw_ip = str(body.get("gateway_ip", "")).strip()
    start_ip = str(body.get("dhcp_start", "")).strip()
    end_ip = str(body.get("dhcp_end", "")).strip()

    def parse_lan_ip(ip_s: str) -> Optional[list[int]]:
        parts = ip_s.split(".")
        if len(parts) != 4:
            return None
        try:
            nums = [int(x) for x in parts]
        except ValueError:
            return None
        if nums[0] != 192 or nums[1] != 168:
            return None
        if not (0 <= nums[2] <= 255) or not (1 <= nums[3] <= 254):
            return None
        return nums

    p_gw = parse_lan_ip(gw_ip)
    p_st = parse_lan_ip(start_ip)
    p_en = parse_lan_ip(end_ip)
    if not (p_gw and p_st and p_en):
        return 400, {"ok": False, "error": "仅支持 192.168.x.y 网段（末位 1–254）"}
    if not (p_gw[2] == p_st[2] == p_en[2]):
        return 400, {"ok": False, "error": "网关与 DHCP 地址池必须处于同一网段"}
    if p_st[3] > p_en[3]:
        return 400, {"ok": False, "error": "起始地址不能大于结束地址"}
    if p_st[3] <= p_gw[3] <= p_en[3]:
        return 400, {"ok": False, "error": "网关地址不能落在 DHCP 分配范围之内"}

    gw = detect_connection()["gateway"]
    with _ROUTER_LOCK:
        ok, msg = router_login_locked(gw)
        if not ok:
            return 401, {"ok": False, "error": msg}
        param = compact_json({"ipaddress": gw_ip, "ipstart": start_ip, "ipend": end_ip})
        res = router_call_json_locked(
            gw, f"dhcpdata?callback=cb&dhcp={urllib.parse.quote(param)}"
        )
        if int(res.get("state", 0)) != 1:
            return 502, {"ok": False, "error": "DHCP 设置未生效"}
    return 200, {"ok": True, "message": "局域网设置已保存，请重启随身 WiFi 使新网段生效"}


def api_get_sms(page: int) -> tuple[int, dict[str, Any]]:
    page = max(1, page)
    gw = detect_connection()["gateway"]
    with _ROUTER_LOCK:
        ok, msg = router_login_locked(gw)
        if not ok:
            return 401, {"ok": False, "error": msg}
        obj = router_call_json_locked(gw, f"PageList?callback=cb&pageIndex={page}", timeout=5.0)
    items = []
    for row in obj.get("data") or []:
        items.append(
            {
                "id": row.get("messageid"),
                "phone": str(row.get("phoneNumber") or ""),
                "content": str(row.get("smsContent") or ""),
                "date": str(row.get("smsDate") or ""),
            }
        )
    return 200, {
        "ok": True,
        "cur_page": int(obj.get("curPage", page)),
        "total_page": int(obj.get("totalPage", 1)),
        "total_records": int(obj.get("totalRecords", len(items))),
        "items": items,
    }


def api_send_sms(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    phone = str(body.get("phone", "")).strip()
    content = str(body.get("content", "")).strip()
    if not phone or not content:
        return 400, {"ok": False, "error": "收件号码和短信内容不能为空"}
    gw = detect_connection()["gateway"]
    with _ROUTER_LOCK:
        ok, msg = router_login_locked(gw)
        if not ok:
            return 401, {"ok": False, "error": msg}
        param = compact_json({"pnumber": phone, "content": content})
        res = router_call_json_locked(
            gw,
            f"PostMessageList?callback=cb&MessageList={urllib.parse.quote(param)}",
            timeout=5.0,
        )
        if int(res.get("state", 0)) != 1:
            return 502, {"ok": False, "error": "短信提交失败（可能该卡不支持发短信或号码无效）"}
    return 200, {"ok": True, "message": "短信已提交发送"}


def api_delete_sms(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    ids = body.get("ids", [])
    page = int(body.get("page", 1))
    if not isinstance(ids, list) or not ids:
        return 400, {"ok": False, "error": "请选择要删除的短信"}
    arr = [{"id": int(x), "curpage": max(1, page)} for x in ids]
    gw = detect_connection()["gateway"]
    with _ROUTER_LOCK:
        ok, msg = router_login_locked(gw)
        if not ok:
            return 401, {"ok": False, "error": msg}
        param = compact_json(arr)
        res = router_call_json_locked(
            gw, f"DeleteList?callback=cb&deleList={urllib.parse.quote(param)}", timeout=4.0
        )
        if int(res.get("state", 0)) != 1:
            return 502, {"ok": False, "error": "删除短信失败"}
    return 200, {"ok": True, "message": "已删除选中短信"}


def api_auth_login(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    username = str(body.get("username") or "admin").strip() or "admin"
    password = str(body.get("password") or "").strip()
    custom_gw = str(body.get("gateway") or "").strip()
    if not password:
        return 400, {"ok": False, "error": "请输入后台管理密码"}
    if custom_gw:
        try:
            ipaddress.IPv4Address(custom_gw)
        except ValueError:
            return 400, {"ok": False, "error": "网关 IPv4 地址格式无效"}
    gw = custom_gw or detect_connection()["gateway"]
    with _ROUTER_LOCK:
        try:
            ok, msg = router_login_locked(gw, user=username, password=password)
        except Exception:
            save_state(
                {
                    "admin_user": username,
                    "admin_password": password,
                    "custom_gateway": custom_gw,
                }
            )
            return 200, {
                "ok": True,
                "verified": False,
                "message": "凭据已保存，连接随身 WiFi 后将自动登录",
            }
    if not ok:
        return 401, {"ok": False, "error": msg or "后台登录密码错误，请重新确认"}
    save_state(
        {
            "admin_user": username,
            "admin_password": password,
            "custom_gateway": custom_gw,
        }
    )
    return 200, {
        "ok": True,
        "verified": True,
        "message": "后台登录验证通过，凭据已保存",
    }


def api_change_password(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    old_pw = str(body.get("old_password", "")).strip()
    new_pw = str(body.get("new_password", "")).strip()
    if not old_pw or not new_pw:
        return 400, {"ok": False, "error": "旧密码与新密码不能为空"}
    if not (RE_ALNUM.match(old_pw) and RE_ALNUM.match(new_pw)):
        return 400, {"ok": False, "error": "密码仅支持英文字母或数字"}
    if not (4 <= len(new_pw) <= 20):
        return 400, {"ok": False, "error": "新密码长度需在 4–20 位之间"}
    gw = detect_connection()["gateway"]
    with _ROUTER_LOCK:
        ok, msg = router_login_locked(gw, password=old_pw)
        if not ok:
            return 401, {"ok": False, "error": msg}
        param = compact_json({"olapsd": old_pw, "newpsd": new_pw})
        res = router_call_json_locked(
            gw, f"modifyUser?callback=cb&modifyparam={urllib.parse.quote(param)}"
        )
        if int(res.get("state", 0)) != 1:
            return 400, {"ok": False, "error": "旧密码错误或修改被拒绝"}
    save_state({"admin_password": new_pw})
    return 200, {"ok": True, "message": "后台密码已修改，并同步更新本地小组件凭据"}


def api_device_power(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    action = str(body.get("action", "")).strip()
    if action not in ("reboot", "poweroff"):
        return 400, {"ok": False, "error": "未知电源操作"}
    gw = detect_connection()["gateway"]
    endpoint = "jsonp_reset?callback=cb" if action == "reboot" else "jsonp_power_off?callback=cb"
    with _ROUTER_LOCK:
        ok, msg = router_login_locked(gw)
        if not ok:
            return 401, {"ok": False, "error": msg}
        try:
            router_get_text(gw, endpoint, timeout=3.0, retries=0)
        except Exception:
            pass
    label = "正在重启随身 WiFi" if action == "reboot" else "正在关机"
    return 200, {"ok": True, "message": label}


def _parse_lpa_activation_code(raw: str) -> tuple[str, str, Optional[str]]:
    s = raw.strip()
    if s.upper().startswith("LPA:1$"):
        parts = s.split("$")
        smdp = parts[1].strip() if len(parts) > 1 else ""
        matching_id = parts[2].strip() if len(parts) > 2 else ""
        return smdp, matching_id, None
    return "", "", None


def _read_current_sim_slot(gw: str) -> Optional[int]:
    with _ROUTER_LOCK:
        try:
            xml_3sim = router_get_xml_locked(gw, "jsonp_three_sim?callback=cb")
            val = parse_int_token(extract_xml_tag(xml_3sim, "simIndex"))
            if val in SIM_SLOT_LABELS:
                return val
        except Exception:
            pass
    return None


def _ensure_external_sim_slot(gw: str) -> tuple[bool, Optional[str]]:
    if _read_current_sim_slot(gw) == 2:
        return True, None
    ok, msg = _switch_sim_and_wait(gw, 2, max_wait=18.0, auto_switch=False)
    if not ok:
        return False, f"{msg}，已阻止操作以免误动内置卡"
    return True, None


def api_esim_status(force: bool = False) -> tuple[int, dict[str, Any]]:
    from diag_at import find_diag_port, run_lpac

    conn = detect_connection()
    gw = conn["gateway"]
    diag_port = find_diag_port()
    sim_slot: Optional[int] = None
    if not diag_port and _LAST_SIM_SLOT in SIM_SLOT_LABELS:
        sim_slot = _LAST_SIM_SLOT
    elif conn["mode"] in ("usb", "wifi"):
        sim_slot = _read_current_sim_slot(gw)

    ext_disabled = bool(load_state().get("disable_external", False))
    base: dict[str, Any] = {
        "ok": True,
        "usb_diag": bool(diag_port),
        "sim_slot": sim_slot,
        "sim_slot_label": SIM_SLOT_LABELS.get(sim_slot, "--"),
        "needs_external_slot": sim_slot != 2,
        "external_disabled": ext_disabled,
        "chip": None,
        "profiles": [],
    }
    if not diag_port:
        base["message"] = "未检测到 USB DIAG 端口（需插上 USB 数据线）"
        return 200, base
    if ext_disabled and sim_slot != 2 and not force:
        base["message"] = "外置插拔卡已被禁用；如需管理实体 eSIM，请先在「概览 → SIM 卡通道」关闭「禁用外置插拔卡」"
        return 200, base
    if sim_slot != 2 and not force:
        base["message"] = "当前未处于「外置插拔卡」通道，避免误操作内置贴片卡"
        return 200, base

    target_ssys = 0 if (force and sim_slot in (0, 1)) else 1
    chip_res = run_lpac(["chip", "info"], timeout=25.0, ssys=target_ssys)
    if not chip_res.get("ok"):
        base["is_euicc"] = False
        base["message"] = f"未在当前卡槽检测到可管理 eUICC：{chip_res.get('error') or '无响应'}"
        return 200, base

    chip_data = chip_res.get("data") or {}
    euicc2 = chip_data.get("EUICCInfo2") or chip_data.get("EuiccInfo2") or {}
    ext_res = euicc2.get("extCardResource") or {}
    base["is_euicc"] = True
    base["driver"] = chip_res.get("driver")
    base["chip"] = {
        "eid": chip_data.get("eidValue") or "",
        "free_nvm_bytes": ext_res.get("freeNonVolatileMemory"),
        "fw_ver": euicc2.get("euiccFirmwareVer") or "",
        "sas_ver": euicc2.get("sasAcreditationNumber") or "",
        "global_platform": euicc2.get("globalplatformVersion") or "",
    }

    prof_res = run_lpac(["profile", "list"], timeout=25.0, ssys=target_ssys)
    if prof_res.get("ok") and isinstance(prof_res.get("data"), list):
        profs = []
        for p in prof_res["data"]:
            profs.append(
                {
                    "iccid": str(p.get("iccid") or ""),
                    "state": str(p.get("profileState") or "disabled"),
                    "name": str(p.get("profileName") or ""),
                    "nickname": str(p.get("profileNickname") or ""),
                    "provider": str(p.get("serviceProviderName") or ""),
                    "class": str(p.get("profileClass") or ""),
                }
            )
        base["profiles"] = profs
    else:
        base["profile_error"] = prof_res.get("error")
    return 200, base


def api_esim_action(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    from diag_at import run_lpac

    action = str(body.get("action") or "").strip()
    if action not in ("enable", "disable", "delete", "nickname", "download"):
        return 400, {"ok": False, "error": "未知的 eSIM 操作"}

    if body.get("force_current_slot") is not True:
        if bool(load_state().get("disable_external", False)):
            return 403, {"ok": False, "error": "外置插拔卡已被禁用，请先解除禁用后再操作实体 eSIM"}
        gw = detect_connection()["gateway"]
        slot_ok, slot_err = _ensure_external_sim_slot(gw)
        if not slot_ok:
            return 502, {"ok": False, "error": slot_err or "未处于外置插拔卡通道"}

    if action in ("enable", "disable", "delete"):
        iccid = str(body.get("iccid") or "").strip()
        if not re.fullmatch(r"\d{18,22}", iccid):
            return 400, {"ok": False, "error": "ICCID 格式无效"}
        cmd = ["profile", action, iccid]
        res = run_lpac(cmd, timeout=35.0, ssys=1)
        if not res.get("ok"):
            return 502, {"ok": False, "error": res.get("error") or "eSIM 操作失败"}
        msg_map = {
            "enable": "已启用该 eSIM 套餐（若未自动驻网请重启设备）",
            "disable": "已禁用该 eSIM 套餐",
            "delete": "已永久删除该 eSIM 套餐",
        }
        return 200, {"ok": True, "message": msg_map[action]}

    if action == "nickname":
        iccid = str(body.get("iccid") or "").strip()
        nickname = str(body.get("nickname") or "").strip()[:64]
        if not re.fullmatch(r"\d{18,22}", iccid):
            return 400, {"ok": False, "error": "ICCID 格式无效"}
        res = run_lpac(["profile", "nickname", iccid, nickname], timeout=25.0, ssys=1)
        if not res.get("ok"):
            return 502, {"ok": False, "error": res.get("error") or "修改备注失败"}
        return 200, {"ok": True, "message": "备注已更新"}

    if action == "download":
        activation = str(body.get("activation_code") or "").strip()
        smdp = str(body.get("smdp") or "").strip()
        matching_id = str(body.get("matching_id") or "").strip()
        confirm_code = str(body.get("confirm_code") or "").strip()
        if activation:
            p_smdp, p_mid, _ = _parse_lpa_activation_code(activation)
            if p_smdp:
                smdp = p_smdp
            if p_mid:
                matching_id = p_mid
        if not smdp:
            return 400, {"ok": False, "error": "请填写 SM-DP+ 地址或粘贴完整的 LPA:1$... 激活码"}
        cmd = ["profile", "download", "-s", smdp]
        if matching_id:
            cmd.extend(["-m", matching_id])
        if confirm_code:
            cmd.extend(["-c", confirm_code])
        res = run_lpac(cmd, timeout=90.0, use_proxy=True, ssys=1)
        if not res.get("ok"):
            err_msg = str(res.get("error") or "下载写入 eSIM 失败")
            if "es9p" in err_msg.lower():
                err_msg += "（提示：若外置 eSIM 为空卡无网，请先将电脑连接家里 Wi-Fi 以访问服务器下载套餐）"
            return 502, {"ok": False, "error": err_msg}
        return 200, {"ok": True, "message": "新 eSIM 套餐已下载写入卡片"}


def api_eng_bands(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    from diag_at import set_band_lock

    if body.get("reset"):
        ok, msg = set_band_lock(None)
    else:
        bands = body.get("bands")
        if not isinstance(bands, list):
            return 400, {"ok": False, "error": "bands 参数必须为数组"}
        ok, msg = set_band_lock(bands)
    invalidate_eng_cache()
    return (200 if ok else 502), {"ok": ok, "message": msg, "error": None if ok else msg}


def api_eng_celllock(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    from diag_at import set_cell_lock

    if body.get("unlock"):
        ok, msg = set_cell_lock(None)
    else:
        raw_earfcn = body.get("earfcn")
        raw_pci = body.get("pci")
        if raw_earfcn in (None, ""):
            return 400, {"ok": False, "error": "请输入 EARFCN 频点"}
        try:
            earfcn = int(raw_earfcn)
            pci = int(raw_pci) if raw_pci not in (None, "") else None
        except (TypeError, ValueError):
            return 400, {"ok": False, "error": "EARFCN 与 PCI 必须是整数"}
        ok, msg = set_cell_lock(earfcn, pci)
    invalidate_eng_cache()
    return (200 if ok else 502), {"ok": ok, "message": msg, "error": None if ok else msg}


def api_eng_wifi_adv(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    from diag_at import set_wifi_advanced

    try:
        channel = int(body.get("channel", 0))
        ap_iso = bool(body.get("ap_isolation", False))
        auto_off = int(body.get("auto_off_sec", 0))
        dns1 = str(body.get("dns1", "192.168.0.1")).strip()
        dns2 = str(body.get("dns2", "192.168.0.1")).strip()
        country_code = str(body.get("country_code", "CN")).strip().upper()
    except (TypeError, ValueError):
        return 400, {"ok": False, "error": "参数格式错误"}
    ok, msg = set_wifi_advanced(channel, ap_iso, auto_off, dns1, dns2, country_code)
    invalidate_eng_cache()
    return (200 if ok else 400), {"ok": ok, "message": msg, "error": None if ok else msg}


def api_set_quota(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    enabled = bool(body.get("enabled", True))
    unit = str(body.get("unit") or "GB").strip().upper()
    if unit not in ("GB", "MB"):
        return 400, {"ok": False, "error": "单位仅支持 GB 或 MB"}
    try:
        amount = float(body.get("amount", 1500))
    except (TypeError, ValueError):
        return 400, {"ok": False, "error": "额度数值无效"}
    if not (0.1 <= amount <= 100000):
        return 400, {"ok": False, "error": "额度需在 0.1–100000 之间"}

    bytes_val = int(round(amount * (1024**3 if unit == "GB" else 1024**2)))
    save_state(
        {
            "quota_enabled": enabled,
            "quota_value": amount,
            "quota_unit": unit,
            "quota_bytes": bytes_val,
        }
    )

    # CRITICAL: Firmware datausage endpoint uses a signed 32-bit int (~2.00 GB max).
    # NEVER push dataLimit=true with a clamped 2GB limit when quota > 2GB, or the
    # modem immediately trips over-quota cutoff (AT+DATASRV=0).
    fw_synced = False
    gw = detect_connection()["gateway"]
    use_fw_limit = enabled and bytes_val <= 2147483647
    used_bytes = 0
    try:
        with _ROUTER_LOCK:
            ok_login, _ = router_login_locked(gw)
            if ok_login:
                if use_fw_limit:
                    param = compact_json({"dataLimit": True, "settingData": bytes_val})
                else:
                    param = compact_json({"dataLimit": False, "settingData": 0})
                res = router_call_json_locked(
                    gw, f"datausage?callback=cb&datausageparam={urllib.parse.quote(param)}"
                )
                fw_synced = int(res.get("state", 0)) == 1
                try:
                    xml_stats = router_get_xml_locked(gw, "jsonp_statistics?callback=cb")
                    used_bytes = parse_traffic_bytes(extract_xml_tag(xml_stats, "sumstatis"))
                except Exception:
                    used_bytes = 0
                if (not enabled) or (used_bytes < bytes_val):
                    try:
                        router_get_text(
                            gw,
                            f"postnetwork?callback=cb&postnetwork={urllib.parse.quote('{type:2,roaming:1,isdataopen:1}')}",
                            timeout=4.0,
                            retries=0,
                        )
                    except Exception:
                        pass
    except Exception:
        fw_synced = False

    if (not enabled) or (used_bytes < bytes_val):
        try:
            from diag_at import ensure_data_service_enabled, find_diag_port

            if find_diag_port():
                ensure_data_service_enabled()
        except Exception:
            pass

    if bytes_val > 2147483647:
        note = "（已使用本机精确 64 位配额追踪；已关闭原厂 32 位硬件断网以免误断）"
    elif fw_synced and use_fw_limit:
        note = "（已同步至路由器硬件上限）"
    else:
        note = ""
    return 200, {
        "ok": True,
        "message": f"月度配额已保存：{amount:g} {unit}{note}",
        "fw_synced": fw_synced,
    }


def api_eng_power_policy(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    from diag_at import set_power_policy

    auto_power_on = bool(body.get("auto_power_on", False))
    sleep_enabled = bool(body.get("sleep_enabled", False))
    ok, msg = set_power_policy(auto_power_on, sleep_enabled)
    invalidate_eng_cache()
    return (200 if ok else 502), {"ok": ok, "message": msg, "error": None if ok else msg}


def api_eng_ratelimit(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    from diag_at import set_station_ratelimit

    mac = str(body.get("mac") or "").strip().lower()
    raw_up = body.get("up_limit")
    raw_dn = body.get("down_limit")
    try:
        up_limit = int(raw_up) if raw_up not in (None, "", 0, "0") else None
        dn_limit = int(raw_dn) if raw_dn not in (None, "", 0, "0") else None
    except (TypeError, ValueError):
        return 400, {"ok": False, "error": "限速值必须为非负整数"}
    ok, msg = set_station_ratelimit(mac, up_limit, dn_limit)
    invalidate_eng_cache()
    return (200 if ok else 400), {"ok": ok, "message": msg, "error": None if ok else msg}


def api_eng_netscan(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    from diag_at import run_netscan

    try:
        max_cells = int(body.get("max_cells", 12))
        min_rssi = int(body.get("min_rssi", -120))
    except (TypeError, ValueError):
        max_cells, min_rssi = 12, -120
    res = run_netscan(max_cells=max_cells, min_rssi=min_rssi)
    return (200 if res.get("ok") else 502), res


def api_eng_bench_start(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    from diag_at import start_band_benchmark

    bands = body.get("bands")
    if not isinstance(bands, list) or not bands:
        return 400, {"ok": False, "error": "请至少勾选一个要测速的频段"}
    auto_lock_best = bool(body.get("auto_lock_best", True))
    conn = detect_connection()
    # Best-effort disable no-service SIM auto-switch before multi-band testing.
    gw = conn["gateway"]
    cur_slot = _read_current_sim_slot(gw)
    if cur_slot in SIM_SLOT_LABELS:
        _switch_sim_and_wait(gw, cur_slot, max_wait=6.0, auto_switch=False, force_post=True)
    ok, msg = start_band_benchmark(
        bands=bands,
        auto_lock_best=auto_lock_best,
        bind_ipv4=conn.get("ipv4"),
        bind_iface=conn.get("active_iface"),
        ssys=(1 if cur_slot == 2 else 0),
    )
    return (200 if ok else 409), {"ok": ok, "message": msg, "error": None if ok else msg}


def api_eng_bench_stop(_body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    from diag_at import stop_band_benchmark

    return 200, stop_band_benchmark()


def api_eng_mtu(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    from diag_at import set_mtu

    try:
        mtu_v4 = int(body["mtu_v4"]) if body.get("mtu_v4") not in (None, "") else None
        mtu_v6 = int(body["mtu_v6"]) if body.get("mtu_v6") not in (None, "") else None
    except (TypeError, ValueError):
        return 400, {"ok": False, "error": "MTU 必须是整数"}
    ok, msg = set_mtu(mtu_v4, mtu_v6)
    if ok:
        updates: dict[str, Any] = {}
        if mtu_v4 is not None:
            updates["mtu_v4"] = mtu_v4
        if mtu_v6 is not None:
            updates["mtu_v6"] = mtu_v6
        if updates:
            save_state(updates)
    invalidate_eng_cache()
    return (200 if ok else 400), {"ok": ok, "message": msg, "error": None if ok else msg}


def api_eng_firewall(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    from diag_at import apply_ipfilter_rule

    action = str(body.get("action") or "").strip()
    st = load_state()
    rules: list[dict[str, Any]] = list(st.get("firewall_rules") or [])

    if action == "toggle_ipv6_shield":
        enabled = bool(body.get("enabled", False))
        op = "add" if enabled else "del"
        for rule in IPV6_SHIELD_RULES:
            ok, msg = apply_ipfilter_rule(op, rule)
            if not ok and enabled:
                return 502, {"ok": False, "error": msg}
        non_preset = [r for r in rules if not r.get("preset")]
        new_rules = (list(IPV6_SHIELD_RULES) + non_preset) if enabled else non_preset
        save_state({"ipv6_shield_enabled": enabled, "firewall_rules": new_rules})
        invalidate_eng_cache()
        return 200, {
            "ok": True,
            "message": "已开启公网 IPv6 高危入站硬件拦截" if enabled else "已关闭公网 IPv6 高危入站拦截",
        }

    if action == "add_rule":
        try:
            family = str(body.get("family") or "ipv6").lower()
            proto = int(body.get("proto", 6))
            p_start = int(body.get("port_start", 1))
            p_end = int(body.get("port_end", p_start))
            act = str(body.get("rule_action") or "deny").lower()
            chain = str(body.get("chain") or "RX").upper()
        except (TypeError, ValueError):
            return 400, {"ok": False, "error": "规则参数格式无效"}
        rule_id = f"custom-{int(time.time() * 1000)}"
        rule = {
            "id": rule_id,
            "family": family,
            "proto": proto,
            "port_start": p_start,
            "port_end": p_end,
            "action": act,
            "chain": chain,
            "preset": False,
            "label": f"{family.upper()} {'TCP' if proto == 6 else ('UDP' if proto == 17 else 'ICMP')} {p_start}-{p_end}",
        }
        ok, msg = apply_ipfilter_rule("add", rule)
        if not ok:
            return 400, {"ok": False, "error": msg}
        rules.append(rule)
        save_state({"firewall_rules": rules})
        invalidate_eng_cache()
        return 200, {"ok": True, "message": "已添加硬件防火墙规则"}

    if action == "delete_rule":
        rid = str(body.get("id") or "").strip()
        target = next((r for r in rules if r.get("id") == rid), None)
        if not target:
            return 404, {"ok": False, "error": "未找到该规则"}
        ok, msg = apply_ipfilter_rule("del", target)
        if not ok:
            return 502, {"ok": False, "error": msg}
        rules = [r for r in rules if r.get("id") != rid]
        updates: dict[str, Any] = {"firewall_rules": rules}
        if target.get("preset") and not any(r.get("preset") for r in rules):
            updates["ipv6_shield_enabled"] = False
        save_state(updates)
        invalidate_eng_cache()
        return 200, {"ok": True, "message": "已删除防火墙规则"}

    return 400, {"ok": False, "error": "未知防火墙操作"}


def api_eng_ussd(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    from diag_at import send_ussd

    res = send_ussd(str(body.get("code") or ""))
    return (200 if res.get("ok") else 400), res


class PanelHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _send_json(self, code: int, data: dict[str, Any]) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(raw)

    def _send_file(self, path: Path, content_type: str) -> None:
        if not path.is_file():
            self._send_json(404, {"ok": False, "error": "Not found"})
            return
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        p = parsed.path
        if p in ("/", "/index.html"):
            return self._send_file(PANEL_UI_DIR / "index.html", "text/html; charset=utf-8")
        if p == "/styles.css":
            return self._send_file(PANEL_UI_DIR / "styles.css", "text/css; charset=utf-8")
        if p == "/app.js":
            return self._send_file(PANEL_UI_DIR / "app.js", "application/javascript; charset=utf-8")
        if p == "/icon.svg":
            return self._send_file(ICON_PATH, "image/svg+xml; charset=utf-8")
        if p == "/api/health":
            return self._send_json(200, {"ok": True, "app": PANEL_APP_NAME})
        if p == "/api/overview":
            qs = urllib.parse.parse_qs(parsed.query)
            full = qs.get("full", ["0"])[0] == "1"
            try:
                return self._send_json(200, fetch_overview(full=full))
            except Exception as exc:
                return self._send_json(500, {"ok": False, "error": str(exc)})
        if p == "/api/sms":
            qs = urllib.parse.parse_qs(parsed.query)
            try:
                page = int(qs.get("page", ["1"])[0])
            except ValueError:
                page = 1
            try:
                code, payload = api_get_sms(page)
                return self._send_json(code, payload)
            except Exception as exc:
                return self._send_json(502, {"ok": False, "error": f"读取短信失败: {exc}"})
        if p == "/api/esim/status":
            qs = urllib.parse.parse_qs(parsed.query)
            force = qs.get("force", ["0"])[0] == "1"
            try:
                code, payload = api_esim_status(force=force)
                return self._send_json(code, payload)
            except Exception as exc:
                return self._send_json(502, {"ok": False, "error": str(exc)})
        if p == "/api/eng/band_benchmark/status":
            from diag_at import get_band_benchmark_status

            return self._send_json(200, get_band_benchmark_status())
        return self._send_json(404, {"ok": False, "error": "Not found"})

    def do_POST(self) -> None:
        # Strict CSRF protection for localhost mutation routes.
        if self.headers.get("X-MiFi-Panel") != "1":
            return self._send_json(403, {"ok": False, "error": "缺少安全校验头 X-MiFi-Panel"})

        length_raw = self.headers.get("Content-Length", "0")
        try:
            length = min(int(length_raw), 65536)
        except ValueError:
            length = 0
        raw_body = self.rfile.read(length) if length > 0 else b"{}"
        try:
            body = json.loads(raw_body.decode("utf-8") or "{}")
            if not isinstance(body, dict):
                body = {}
        except Exception:
            return self._send_json(400, {"ok": False, "error": "JSON 请求体无效"})

        p = urllib.parse.urlparse(self.path).path
        routes = {
            "/api/sim/switch": api_switch_sim,
            "/api/sim/policy": api_set_sim_policy,
            "/api/network": api_set_network,
            "/api/apn": api_set_apn,
            "/api/wifi": api_set_wifi,
            "/api/macfilter": api_set_macfilter,
            "/api/dhcp": api_set_dhcp,
            "/api/sms/send": api_send_sms,
            "/api/sms/delete": api_delete_sms,
            "/api/auth/login": api_auth_login,
            "/api/password": api_change_password,
            "/api/device/power": api_device_power,
            "/api/esim/action": api_esim_action,
            "/api/eng/bands": api_eng_bands,
            "/api/eng/celllock": api_eng_celllock,
            "/api/eng/wifi_adv": api_eng_wifi_adv,
            "/api/eng/ussd": api_eng_ussd,
            "/api/quota": api_set_quota,
            "/api/eng/power_policy": api_eng_power_policy,
            "/api/eng/ratelimit": api_eng_ratelimit,
            "/api/eng/netscan": api_eng_netscan,
            "/api/eng/band_benchmark/start": api_eng_bench_start,
            "/api/eng/band_benchmark/stop": api_eng_bench_stop,
            "/api/eng/mtu": api_eng_mtu,
            "/api/eng/firewall": api_eng_firewall,
        }
        try:
            if p == "/api/backup":
                res = run_firmware_backup()
                return self._send_json(200, res)
            handler = routes.get(p)
            if handler is None:
                return self._send_json(404, {"ok": False, "error": "Unknown API endpoint"})
            code, payload = handler(body)
            invalidate_router_cache()
            return self._send_json(code, payload)
        except Exception as exc:
            return self._send_json(502, {"ok": False, "error": str(exc)})


def _panel_already_healthy(host: str, port: int) -> bool:
    opener = _make_opener()
    try:
        with opener.open(f"http://{host}:{port}/api/health", timeout=0.6) as resp:
            obj = json.loads(resp.read().decode("utf-8", errors="ignore"))
            return bool(obj.get("ok") and obj.get("app") == PANEL_APP_NAME)
    except Exception:
        return False


def start_panel_background_server(host: str = PANEL_HOST, port: int = PANEL_PORT) -> bool:
    """Start localhost panel HTTP server in a daemon thread; safe to call repeatedly."""
    global _SERVER_INSTANCE
    with _SERVER_LOCK:
        if _SERVER_INSTANCE is not None:
            return True
        if _panel_already_healthy(host, port):
            return True
        try:
            srv = ThreadingHTTPServer((host, port), PanelHandler)
        except OSError:
            return _panel_already_healthy(host, port)
        t = threading.Thread(target=srv.serve_forever, name="mifi-panel-http", daemon=True)
        t.start()
        _SERVER_INSTANCE = srv
        return True


def run_self_test() -> int:
    srv = ThreadingHTTPServer((PANEL_HOST, 0), PanelHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    opener = _make_opener()
    base = f"http://{PANEL_HOST}:{port}"
    checks: dict[str, Any] = {}
    ok_all = True
    try:
        for path in ["/", "/styles.css", "/app.js", "/icon.svg", "/api/health"]:
            with opener.open(f"{base}{path}", timeout=3) as r:
                body = r.read()
                checks[path] = {"status": r.status, "bytes": len(body)}
                if r.status != 200 or not body:
                    ok_all = False

        with opener.open(f"{base}/api/overview", timeout=10) as r:
            ov = json.loads(r.read().decode("utf-8"))
            conn_info = ov.get("connection", {}) if isinstance(ov, dict) else {}
            conn_mode = conn_info.get("mode")
            reachable = bool(conn_info.get("reachable"))
            has_pw = bool(ov.get("has_saved_password"))
            checks["/api/overview"] = {
                "status": r.status,
                "reachable": reachable,
                "mode": conn_mode,
                "network": ov.get("dashboard", {}).get("network_label"),
                "rsrp_dbm": ov.get("dashboard", {}).get("rsrp_dbm"),
                "band": ov.get("dashboard", {}).get("band"),
                "sim_slot": ov.get("sim", {}).get("sim_slot"),
                "has_wifi_ssid": bool(ov.get("wifi", {}).get("ssid")),
                "devices_count": len(ov.get("devices") or []),
                "backups_count": len(ov.get("backups") or []),
                "eng_available": ov.get("engineering", {}).get("available"),
                "cpu_temp_c": ov.get("engineering", {}).get("cpu_temp_c"),
                "serving_pci": (ov.get("engineering", {}).get("serving_cell") or {}).get("pci"),
                "enabled_bands": (ov.get("engineering", {}).get("band_lock") or {}).get("enabled_bands"),
                "auth_error": ov.get("auth_error"),
            }
            if r.status != 200 or "connection" not in ov:
                ok_all = False
            elif conn_mode in ("usb", "wifi") and not reachable:
                ok_all = False

        with opener.open(f"{base}/api/esim/status", timeout=8) as r:
            es = json.loads(r.read().decode("utf-8"))
            checks["/api/esim/status"] = {
                "status": r.status,
                "ok": es.get("ok"),
                "usb_diag": es.get("usb_diag"),
                "sim_slot": es.get("sim_slot"),
                "needs_external_slot": es.get("needs_external_slot"),
            }
            if r.status != 200 or not es.get("ok"):
                ok_all = False

        with opener.open(f"{base}/api/eng/band_benchmark/status", timeout=5) as r:
            bb = json.loads(r.read().decode("utf-8"))
            checks["/api/eng/band_benchmark/status"] = {
                "status": r.status,
                "ok": bb.get("ok"),
                "running": bb.get("running"),
            }
            if r.status != 200 or not bb.get("ok"):
                ok_all = False

        if reachable:
            try:
                with opener.open(f"{base}/api/sms?page=1", timeout=8) as r:
                    sms = json.loads(r.read().decode("utf-8"))
                    checks["/api/sms?page=1"] = {
                        "status": r.status,
                        "ok": sms.get("ok"),
                        "total_records": sms.get("total_records"),
                    }
                    if r.status != 200 or not sms.get("ok"):
                        ok_all = False
            except urllib.error.HTTPError as err:
                if err.code == 401 and not has_pw:
                    checks["/api/sms?page=1"] = {
                        "status": 401,
                        "auth_required": True,
                        "ok": True,
                    }
                else:
                    checks["/api/sms?page=1"] = {"status": err.code, "ok": False}
                    ok_all = False
        else:
            checks["/api/sms?page=1"] = {"skipped_offline": True, "ok": True}

        from diag_at import validate_safe_at

        def _is_at_allowed(cmd: str) -> bool:
            try:
                validate_safe_at(cmd)
                return True
            except ValueError:
                return False

        at_ok = (
            all(_is_at_allowed(c) for c in ("AT", "AT+CSQ", "AT^NETSCAN=20,-110,0"))
            and all(
                not _is_at_allowed(c)
                for c in ("ATDMZ?", "ATD*99#", "AT+SSYS=2", "AT+SSYS=3", "AT+FORMAT", "AT+EUICC=1")
            )
        )
        checks["at_safety_guard"] = {"ok": at_ok}
        if not at_ok:
            ok_all = False

        # CSRF check: POST without X-MiFi-Panel header MUST return 403
        req = urllib.request.Request(
            f"{base}/api/sim/switch",
            data=b'{"slot":0}',
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            opener.open(req, timeout=3)
            checks["csrf_guard"] = {"status": 200, "ok": False}
            ok_all = False
        except urllib.error.HTTPError as err:
            checks["csrf_guard"] = {"status": err.code, "ok": err.code == 403}
            if err.code != 403:
                ok_all = False
    finally:
        srv.shutdown()
        srv.server_close()

    print(json.dumps({"ok": ok_all, "checks": checks}, ensure_ascii=False, indent=2))
    return 0 if ok_all else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="联想随身 WiFi 本地备份与极简管理面板服务")
    parser.add_argument("--backup", action="store_true", help="完整备份原厂 WebUI 前端与当前配置快照")
    parser.add_argument("--open", action="store_true", help="确保服务运行并在浏览器打开管理面板")
    parser.add_argument("--self-test", action="store_true", help="运行本地 API 与安全校验自检")
    parser.add_argument("--host", default=PANEL_HOST, help=f"监听地址（默认 {PANEL_HOST}）")
    parser.add_argument("--port", type=int, default=PANEL_PORT, help=f"监听端口（默认 {PANEL_PORT}）")
    args = parser.parse_args()

    if args.backup:
        summary = run_firmware_backup()
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0

    if args.self_test:
        return run_self_test()

    if args.open:
        if not start_panel_background_server(args.host, args.port):
            print("错误：无法启动管理面板服务", file=sys.stderr)
            return 1
        url = f"http://{args.host}:{args.port}/"
        subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print(f"已打开管理面板: {url}")
        return 0

    srv = ThreadingHTTPServer((args.host, args.port), PanelHandler)
    print(f"随身网络管理面板已启动: http://{args.host}:{args.port}/")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
