#!/usr/bin/env python3
"""Lightweight, isolated Phone Use MCP server for Albedo (Android / HyperOS).

Speaks MCP JSON-RPC 2.0 over Streamable HTTP (POST /mcp) using uiautomator2 (>=3.2)
and ADB over Wi-Fi (tcpip 5555 or wireless debugging).

Features:
  - Dual-channel screen inspection: pruned interactive ref snapshot ([e1], [e2], ...)
    + readable text snippets + resized JPEG screenshot (MCP image content block)
  - Multi-step action batching (batch) to minimize LLM turns & preserve KV cache
  - Chinese / Unicode input via ADBKeyboard (ADB_INPUT_B64)
  - Auto-reconnect (tcpip + optional mDNS fallback) & auto-wake / idle auto-sleep
  - Strict trust boundary: Bearer auth, X-Albedo-Master / X-Albedo-Channel permission
    gating, and hardcoded + configurable sensitive package denylist
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hmac
import io
import logging
import os
import re
import shutil
import subprocess
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Any

import uvicorn
from PIL import Image
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [phone-mcp] %(message)s",
)
log = logging.getLogger("phone-mcp")

HOST = os.environ.get("PHONE_MCP_HOST", "127.0.0.1")
PORT = int(os.environ.get("PHONE_MCP_PORT", "8933"))
TOKEN = (
    os.environ.get("ALBEDO_PHONE_MCP_TOKEN")
    or os.environ.get("PHONE_MCP_TOKEN")
    or ""
).strip()
ADB_TARGET = (
    os.environ.get("ALBEDO_PHONE_ADB_TARGET")
    or os.environ.get("PHONE_ADB_TARGET")
    or ""
).strip()
ADB_BIN_OVERRIDE = os.environ.get("PHONE_ADB_BIN", "").strip()
IDLE_SLEEP_SEC = int(os.environ.get("PHONE_IDLE_SLEEP_SECONDS", "300"))
IMAGE_MAX_WIDTH = int(os.environ.get("PHONE_IMAGE_MAX_WIDTH", "540"))
IMAGE_QUALITY = int(os.environ.get("PHONE_IMAGE_QUALITY", "72"))
GROUP_READONLY = os.environ.get("PHONE_GROUP_READONLY", "1").strip() not in ("0", "false", "no")

DEFAULT_BLOCKED_PACKAGES: tuple[str, ...] = (
    # System & Xiaomi account / security / wallet
    "com.android.settings",
    "com.android.mms",
    "com.android.contacts",
    "com.android.incallui",
    "com.android.phone",
    "com.android.dialer",
    "com.android.packageinstaller",
    "com.miui.packageinstaller",
    "com.mipay.wallet",
    "com.xiaomi.account",
    "com.miui.securitycenter",
    "com.miui.backup",
    "com.miui.cloudservice",
    # Private IM, payment & banking
    "com.eg.android.AlipayGphone",
    "com.tencent.mm",
    "com.unionpay",
    "com.icbc",
    "com.chinamworld.main",
    "com.cmbchina",
    "com.bankcomm",
    "com.abchina",
    "com.boc",
    "cn.gov.tax.its",
    "cn.jsb.china",
    "com.greenpoint.android.mc10086",
    "com.android.email",
)

EXTRA_BLOCKED_PACKAGES: tuple[str, ...] = tuple(
    p.strip()
    for p in os.environ.get("PHONE_BLOCKED_PACKAGES", "").split(",")
    if p.strip()
)
ALLOWED_PACKAGES: tuple[str, ...] = tuple(
    p.strip().lower()
    for p in os.environ.get("PHONE_ALLOWED_PACKAGES", "").split(",")
    if p.strip()
)

APP_ALIASES: dict[str, str] = {
    "b站": "tv.danmaku.bili",
    "哔哩哔哩": "tv.danmaku.bili",
    "bilibili": "tv.danmaku.bili",
    "小红书": "com.xingin.xhs",
    "xhs": "com.xingin.xhs",
    "微博": "com.sina.weibo",
    "weibo": "com.sina.weibo",
    "知乎": "com.zhihu.android",
    "zhihu": "com.zhihu.android",
    "贴吧": "com.baidu.tieba",
    "百度贴吧": "com.baidu.tieba",
    "网易云": "com.netease.cloudmusic",
    "网易云音乐": "com.netease.cloudmusic",
    "qq音乐": "com.tencent.qqmusic",
    "酷安": "com.coolapk.market",
    "taptap": "com.taptap",
    "抖音": "com.ss.android.ugc.aweme",
    "快手": "com.smile.gifmaker",
    "豆瓣": "com.douban.frodo",
    "chrome": "com.android.chrome",
    "浏览器": "com.android.browser",
    "高德": "com.autonavi.minimap",
    "高德地图": "com.autonavi.minimap",
    "美团": "com.sankuai.meituan",
    "淘宝": "com.taobao.taobao",
    "京东": "com.jingdong.app.mall",
    "闲鱼": "com.taobao.idlefish",
    "github": "com.github.android",
    "x": "com.twitter.android",
    "twitter": "com.twitter.android",
    "telegram": "org.telegram.messenger",
    "youtube": "com.google.android.youtube",
    "spotify": "com.spotify.music",
    "reddit": "com.reddit.frontpage",
    "米游社": "com.mihoyo.hyperion",
    "森空岛": "com.hypergryph.skland",
}

REVERSE_APP_ALIASES: dict[str, str] = {}
for _alias, _pkg in APP_ALIASES.items():
    REVERSE_APP_ALIASES.setdefault(_pkg, _alias)

KEYCODE_MAP: dict[str, int] = {
    "back": 4,
    "home": 3,
    "recents": 187,
    "enter": 66,
    "wake": 224,
    "sleep": 223,
    "volume_up": 24,
    "volume_down": 25,
}

BOUNDS_RE = re.compile(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")
OTP_RE = re.compile(r"(验证码|校验码|动态码|verification\s*code|otp|one[- ]time)", re.IGNORECASE)
MDNS_LINE_RE = re.compile(r"_adb-tls-connect\._tcp\S*\s+(\d+\.\d+\.\d+\.\d+:\d+)")
NOTIF_PKG_RE = re.compile(r"NotificationRecord\([^)]*\bpkg=([^\s)]+)")
NOTIF_TITLE_RE = re.compile(r"android\.title=(?:String|CharSequence)\s*\((.+)\)\s*$")
NOTIF_TEXT_RE = re.compile(r"android\.text=(?:String|CharSequence)\s*\((.+)\)\s*$")

READONLY_TOOLS = {"screen"}


@dataclass
class UIElement:
    ref: str
    cx: int
    cy: int
    bounds: tuple[int, int, int, int]
    label: str
    kind: str
    editable: bool = False
    scrollable: bool = False


def resolve_adb_bin() -> str:
    if ADB_BIN_OVERRIDE:
        return ADB_BIN_OVERRIDE
    android_home = os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT") or ""
    if android_home:
        for name in ("adb", "adb.exe"):
            cand = os.path.join(android_home, "platform-tools", name)
            if os.path.isfile(cand):
                return cand
    found = shutil.which("adb")
    if found:
        return found
    try:
        import adbutils  # type: ignore
        return adbutils.adb_path()
    except Exception:
        return "adb"


def is_package_blocked(
    package: str,
    extra_blocked: tuple[str, ...] = EXTRA_BLOCKED_PACKAGES,
    allowlist: tuple[str, ...] = ALLOWED_PACKAGES,
) -> bool:
    pkg = (package or "").strip().lower()
    if not pkg:
        return False
    for blocked in DEFAULT_BLOCKED_PACKAGES + extra_blocked:
        b = blocked.strip().lower()
        if not b:
            continue
        if pkg == b or pkg.startswith(b + "."):
            return True
    if allowlist:
        return pkg not in allowlist
    return False


def caller_has_write_access(is_master: bool, channel: str, group_readonly: bool = GROUP_READONLY) -> bool:
    if is_master:
        return True
    ch = (channel or "").strip().lower()
    if ch == "" or ch == "internal":
        return True
    return not group_readonly


def tool_requires_write(name: str, args: dict[str, Any]) -> bool:
    if name in READONLY_TOOLS:
        return False
    if name == "app":
        action = str(args.get("action") or "current").strip().lower()
        return action not in ("current", "list")
    return True


def parse_bounds(raw: str) -> tuple[int, int, int, int] | None:
    m = BOUNDS_RE.match((raw or "").strip())
    if not m:
        return None
    x1, y1, x2, y2 = (int(m.group(i)) for i in range(1, 5))
    if x2 <= x1 or y2 <= y1:
        return None
    return x1, y1, x2, y2


def _collect_descendant_text(node: ET.Element, max_chars: int = 80) -> str:
    parts: list[str] = []
    total = 0
    for child in node.iter():
        if child is node:
            continue
        if child.attrib.get("clickable") == "true":
            continue
        for attr in ("text", "content-desc"):
            val = (child.attrib.get(attr) or "").strip()
            if val and val not in parts:
                parts.append(val)
                total += len(val)
                if total >= max_chars:
                    return " ".join(parts)[:max_chars]
    return " ".join(parts)[:max_chars]


def _short_class(cls: str) -> str:
    if not cls:
        return "View"
    short = cls.rsplit(".", 1)[-1]
    return short or cls


def parse_hierarchy_xml(
    xml_text: str,
    screen_w: int = 1220,
    screen_h: int = 2712,
    max_refs: int = 80,
) -> tuple[list[UIElement], list[str]]:
    """Parse Android UI hierarchy XML into concise interactive refs + readable text lines."""
    if not xml_text or not xml_text.strip():
        return [], []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        log.warning("hierarchy xml parse error: %s", exc)
        return [], []

    elements: list[UIElement] = []
    readable_texts: list[str] = []
    seen_centers: set[tuple[int, int, str]] = set()
    seen_text: set[str] = set()

    for node in root.iter():
        if node.tag != "node":
            continue
        attrib = node.attrib
        if attrib.get("enabled", "true") == "false":
            continue
        bounds = parse_bounds(attrib.get("bounds", ""))
        if bounds is None:
            continue
        x1, y1, x2, y2 = bounds
        if x2 <= 0 or y2 <= 0 or x1 >= screen_w or y1 >= screen_h:
            continue

        cls = attrib.get("class", "")
        short_cls = _short_class(cls)
        text = (attrib.get("text") or "").strip()
        desc = (attrib.get("content-desc") or "").strip()
        res_id = (attrib.get("resource-id") or "").strip()
        clickable = attrib.get("clickable") == "true"
        long_clickable = attrib.get("long-clickable") == "true"
        checkable = attrib.get("checkable") == "true"
        scrollable = attrib.get("scrollable") == "true"
        editable = "EditText" in cls or "SearchView" in cls or attrib.get("editable") == "true"

        label = text or desc
        if not label and (clickable or long_clickable or checkable):
            label = _collect_descendant_text(node)
        if not label and res_id and "/" in res_id:
            rid_tail = res_id.rsplit("/", 1)[-1]
            if rid_tail not in ("content", "container", "root", "layout", "frame"):
                label = rid_tail

        is_interactive = clickable or editable or checkable or (long_clickable and bool(label))
        if is_interactive and len(elements) < max_refs:
            cx = max(0, min(screen_w - 1, (x1 + x2) // 2))
            cy = max(0, min(screen_h - 1, (y1 + y2) // 2))
            norm_label = re.sub(r"\s+", " ", label).strip()[:80]
            # Skip unlabelled huge full-screen background containers
            area_ratio = ((x2 - x1) * (y2 - y1)) / max(1, screen_w * screen_h)
            if not norm_label and area_ratio > 0.7:
                continue
            dedup_key = (cx // 16, cy // 16, norm_label)
            if dedup_key in seen_centers:
                continue
            seen_centers.add(dedup_key)

            kind = "input" if editable else ("check" if checkable else short_cls)
            ref = f"e{len(elements) + 1}"
            elements.append(
                UIElement(
                    ref=ref,
                    cx=cx,
                    cy=cy,
                    bounds=bounds,
                    label=norm_label or f"({short_cls})",
                    kind=kind,
                    editable=editable,
                    scrollable=scrollable,
                )
            )
            if norm_label:
                seen_text.add(norm_label)
        elif label:
            norm = re.sub(r"\s+", " ", label).strip()[:120]
            if norm and norm not in seen_text and len(readable_texts) < 40:
                seen_text.add(norm)
                readable_texts.append(norm)

    return elements, readable_texts


def parse_mdns_endpoint(output: str, target_ip: str = "") -> str | None:
    """Extract an _adb-tls-connect._tcp host:port from `adb mdns services` output."""
    candidates: list[str] = []
    for line in (output or "").splitlines():
        m = MDNS_LINE_RE.search(line)
        if m:
            candidates.append(m.group(1))
    if not candidates:
        return None
    if target_ip:
        for cand in candidates:
            if cand.startswith(target_ip + ":"):
                return cand
    return candidates[0]


def parse_notifications_dump(
    dump_text: str,
    limit: int = 15,
    extra_blocked: tuple[str, ...] = EXTRA_BLOCKED_PACKAGES,
) -> list[dict[str, str]]:
    """Parse `dumpsys notification --noredact` into safe non-sensitive summaries."""
    items: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    cur_pkg = ""
    cur_title = ""
    cur_text = ""

    def flush() -> None:
        nonlocal cur_pkg, cur_title, cur_text
        if not cur_pkg or (not cur_title and not cur_text):
            return
        if is_package_blocked(cur_pkg, extra_blocked=extra_blocked, allowlist=()):
            return
        combined = f"{cur_title} {cur_text}"
        if OTP_RE.search(combined):
            return
        key = (cur_pkg, cur_title, cur_text)
        if key not in seen:
            seen.add(key)
            items.append({"package": cur_pkg, "title": cur_title[:80], "text": cur_text[:160]})

    for raw_line in (dump_text or "").splitlines():
        line = raw_line.strip()
        mp = NOTIF_PKG_RE.search(line)
        if mp:
            flush()
            cur_pkg = mp.group(1)
            cur_title = ""
            cur_text = ""
            continue
        if not cur_pkg:
            continue
        mt = NOTIF_TITLE_RE.search(line)
        if mt and not cur_title:
            cur_title = mt.group(1).strip()
            continue
        mx = NOTIF_TEXT_RE.search(line)
        if mx and not cur_text:
            cur_text = mx.group(1).strip()
            continue

    flush()
    return items[: max(1, min(limit, 30))]


def encode_adb_b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def compress_screenshot_jpeg(img: Image.Image, max_width: int = IMAGE_MAX_WIDTH, quality: int = IMAGE_QUALITY) -> bytes:
    rgb = img.convert("RGB")
    if max_width > 0 and rgb.width > max_width:
        new_h = max(1, int(rgb.height * (max_width / rgb.width)))
        rgb = rgb.resize((max_width, new_h), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    rgb.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue()


def resolve_app_package(query: str, installed_packages: list[str]) -> str | None:
    q = (query or "").strip()
    if not q:
        return None
    ql = q.lower()
    if ql in APP_ALIASES:
        return APP_ALIASES[ql]
    for pkg in installed_packages:
        if pkg.lower() == ql:
            return pkg
    for alias, pkg in APP_ALIASES.items():
        if ql in alias or alias in ql:
            return pkg
    for pkg in installed_packages:
        if ql in pkg.lower():
            return pkg
    if "." in q and " " not in q:
        return q
    return None


class PhoneSession:
    """Serialized controller for a single Android device over ADB + uiautomator2."""

    def __init__(self, target: str = ADB_TARGET, adb_bin: str | None = None) -> None:
        self._target = target.strip()
        self._serial = target.strip()
        self._adb_bin = adb_bin or resolve_adb_bin()
        self._device: Any = None
        self._lock = asyncio.Lock()
        self._refs: dict[str, UIElement] = {}
        self._screen_w = 1220
        self._screen_h = 2712
        self._last_activity = 0.0
        self._asleep = False

    def _run_adb(self, args: list[str], timeout: float = 10.0, with_serial: bool = True) -> subprocess.CompletedProcess[str]:
        cmd = [self._adb_bin]
        if with_serial and self._serial:
            cmd += ["-s", self._serial]
        cmd += args
        return subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout
        )

    def _run_adb_bytes(self, args: list[str], timeout: float = 10.0) -> bytes:
        cmd = [self._adb_bin]
        if self._serial:
            cmd += ["-s", self._serial]
        cmd += args
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.decode("utf-8", errors="replace").strip() or f"adb exit {proc.returncode}")
        return proc.stdout

    def _ensure_connected_sync(self) -> Any:
        import uiautomator2 as u2  # type: ignore

        def is_online(serial: str) -> bool:
            if not serial:
                return False
            p = subprocess.run(
                [self._adb_bin, "-s", serial, "get-state"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
            )
            return p.returncode == 0 and p.stdout.strip() == "device"

        if self._serial and is_online(self._serial):
            if self._device is None:
                self._device = u2.connect(self._serial)
            return self._device

        # Attempt reconnect to configured tcpip target first.
        if self._target:
            subprocess.run(
                [self._adb_bin, "connect", self._target],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=6,
            )
            if is_online(self._target):
                self._serial = self._target
                self._device = u2.connect(self._serial)
                return self._device

        # Fallback: try mDNS discovery for Android 11+ native wireless debugging.
        target_ip = self._target.split(":")[0] if ":" in self._target else self._target
        try:
            mdns = subprocess.run(
                [self._adb_bin, "mdns", "services"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
            )
            ep = parse_mdns_endpoint(mdns.stdout, target_ip=target_ip)
            if ep:
                subprocess.run(
                    [self._adb_bin, "connect", ep],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=6,
                )
                if is_online(ep):
                    self._serial = ep
                    self._device = u2.connect(self._serial)
                    log.info("reconnected phone via mDNS: %s", ep)
                    return self._device
        except Exception:
            pass

        self._device = None
        raise RuntimeError(
            f"手机暂时离线（目标 {self._target or '未配置'} 无法连接），可能重启了或 Wi-Fi 断开；"
            "若重启过需重新插线执行 adb tcpip 5555 或重新配对无线调试。"
        )

    def _is_awake_sync(self) -> tuple[bool, bool]:
        """Return (awake, dreaming_lockscreen) using HyperOS-reliable dumpsys fields."""
        awake = True
        locked = False
        try:
            p = self._run_adb(["shell", "dumpsys", "power"], timeout=5)
            if "mWakefulness=Dozing" in p.stdout or "mWakefulness=Asleep" in p.stdout:
                awake = False
        except Exception:
            pass
        try:
            w = self._run_adb(["shell", "dumpsys", "window"], timeout=5)
            if "mDreamingLockscreen=true" in w.stdout:
                locked = True
        except Exception:
            pass
        return awake, locked

    def _ensure_awake_sync(self) -> None:
        awake, locked = self._is_awake_sync()
        if not awake or locked or self._asleep:
            self._run_adb(["shell", "input", "keyevent", "224"], timeout=5)
            self._run_adb(["shell", "wm", "dismiss-keyguard"], timeout=5)
            time.sleep(0.45)
            self._asleep = False

    def _current_app_sync(self) -> tuple[str, str]:
        d = self._ensure_connected_sync()
        try:
            cur = d.app_current() or {}
            pkg = str(cur.get("package") or "")
            act = str(cur.get("activity") or "")
            if pkg:
                return pkg, act
        except Exception:
            pass
        p = self._run_adb(["shell", "dumpsys", "window"], timeout=5)
        m = re.search(r"mCurrentFocus=Window\{[^\s]+\s+\S+\s+([^/\s}]+)/([^}\s]+)", p.stdout)
        if m:
            return m.group(1), m.group(2)
        return "", ""

    def _guard_foreground_sync(self) -> str:
        pkg, _ = self._current_app_sync()
        if is_package_blocked(pkg):
            raise RuntimeError(
                f"当前前台位于受保护应用（{pkg}），已拦截操作以保护隐私与安全；请先调用 phone_key(name='home') 或 phone_key(name='back') 退出。"
            )
        return pkg

    def _capture_screen_sync(self, include_image: bool = True, max_refs: int = 80) -> dict[str, Any]:
        d = self._ensure_connected_sync()
        self._ensure_awake_sync()

        try:
            info = d.info or {}
            self._screen_w = int(info.get("displayWidth") or self._screen_w)
            self._screen_h = int(info.get("displayHeight") or self._screen_h)
        except Exception:
            pass

        pkg, act = self._current_app_sync()
        blocked_fg = is_package_blocked(pkg)

        xml_text = ""
        try:
            xml_text = d.dump_hierarchy(compressed=False)
        except Exception as exc:
            log.warning("u2 dump_hierarchy failed, retrying once: %s", exc)
            try:
                self._device = None
                d = self._ensure_connected_sync()
                xml_text = d.dump_hierarchy(compressed=False)
            except Exception as exc2:
                log.warning("hierarchy unavailable: %s", exc2)

        elements, readable = parse_hierarchy_xml(
            xml_text, screen_w=self._screen_w, screen_h=self._screen_h, max_refs=max(10, min(max_refs, 120))
        )
        self._refs = {el.ref: el for el in elements}

        alias = REVERSE_APP_ALIASES.get(pkg, "")
        app_disp = f"{alias} ({pkg})" if alias else (pkg or "unknown")
        lines = [
            f"当前应用: {app_disp}" + (f" / {act.rsplit('.', 1)[-1]}" if act else ""),
            f"屏幕尺寸: {self._screen_w}x{self._screen_h}",
        ]
        if blocked_fg:
            lines.append("⚠️ 当前处于受保护敏感应用，已隐藏截图并禁止点击/输入；请用 phone_key(home/back) 退出。")
        else:
            if elements:
                lines.append("\n可交互元素（用 phone_tap(ref=...) 点击）:")
                for el in elements:
                    tag = f"[{el.ref}] ({el.kind}) {el.label} @({el.cx},{el.cy})"
                    lines.append("  " + tag)
            if readable:
                lines.append("\n页面文字:")
                lines.append("  " + " | ".join(readable))

        content: list[dict[str, Any]] = [{"type": "text", "text": "\n".join(lines)}]

        if include_image and not blocked_fg:
            jpeg_bytes = self._screenshot_jpeg_sync(d)
            if jpeg_bytes:
                content.append({
                    "type": "image",
                    "data": base64.b64encode(jpeg_bytes).decode("ascii"),
                    "mimeType": "image/jpeg",
                })
        return {"content": content}

    def _screenshot_jpeg_sync(self, d: Any) -> bytes | None:
        try:
            img = d.screenshot()
            if img is not None:
                return compress_screenshot_jpeg(img)
        except Exception as exc:
            log.warning("u2 screenshot failed, falling back to adb screencap: %s", exc)
        try:
            raw_png = self._run_adb_bytes(["exec-out", "screencap", "-p"], timeout=10)
            if raw_png:
                img = Image.open(io.BytesIO(raw_png))
                return compress_screenshot_jpeg(img)
        except Exception as exc:
            log.warning("adb screencap fallback failed: %s", exc)
        return None

    def _resolve_xy(self, args: dict[str, Any]) -> tuple[int, int]:
        ref = str(args.get("ref") or "").strip()
        if ref:
            el = self._refs.get(ref)
            if el is None:
                raise RuntimeError(f"未找到控件编号 {ref}，请先调用 phone_screen 刷新当前屏幕。")
            return el.cx, el.cy
        if args.get("x") is not None and args.get("y") is not None:
            x = max(0, min(self._screen_w - 1, int(args["x"])))
            y = max(0, min(self._screen_h - 1, int(args["y"])))
            return x, y
        raise RuntimeError("请提供控件编号 ref 或坐标 (x, y)。")

    def _do_tap_sync(self, args: dict[str, Any]) -> None:
        d = self._ensure_connected_sync()
        self._ensure_awake_sync()
        self._guard_foreground_sync()
        x, y = self._resolve_xy(args)
        long_press = bool(args.get("long_press", False))
        try:
            if long_press:
                d.long_click(x, y, duration=0.8)
            else:
                d.click(x, y)
        except Exception:
            if long_press:
                self._run_adb(["shell", "input", "swipe", str(x), str(y), str(x), str(y), "800"], timeout=6)
            else:
                self._run_adb(["shell", "input", "tap", str(x), str(y)], timeout=6)

    def _do_swipe_sync(self, args: dict[str, Any]) -> None:
        d = self._ensure_connected_sync()
        self._ensure_awake_sync()
        self._guard_foreground_sync()
        duration_ms = max(80, min(2000, int(args.get("duration_ms") or 350)))

        if all(args.get(k) is not None for k in ("x1", "y1", "x2", "y2")):
            x1, y1 = int(args["x1"]), int(args["y1"])
            x2, y2 = int(args["x2"]), int(args["y2"])
        else:
            direction = str(args.get("direction") or "up").strip().lower()
            dist = max(0.15, min(0.85, float(args.get("distance") or 0.6)))
            w, h = self._screen_w, self._screen_h
            cx, cy = w // 2, h // 2
            dy = int(h * dist / 2)
            dx = int(w * dist / 2)
            if direction == "up":
                x1, y1, x2, y2 = cx, min(h - 120, cy + dy), cx, max(120, cy - dy)
            elif direction == "down":
                x1, y1, x2, y2 = cx, max(120, cy - dy), cx, min(h - 120, cy + dy)
            elif direction == "left":
                x1, y1, x2, y2 = min(w - 60, cx + dx), cy, max(60, cx - dx), cy
            elif direction == "right":
                x1, y1, x2, y2 = max(60, cx - dx), cy, min(w - 60, cx + dx), cy
            else:
                raise RuntimeError(f"不支持的滑动方向: {direction}")

        try:
            d.swipe(x1, y1, x2, y2, duration=duration_ms / 1000.0)
        except Exception:
            self._run_adb(
                ["shell", "input", "swipe", str(x1), str(y1), str(x2), str(y2), str(duration_ms)],
                timeout=6,
            )

    def _do_type_sync(self, args: dict[str, Any]) -> None:
        self._ensure_connected_sync()
        self._ensure_awake_sync()
        self._guard_foreground_sync()
        text = str(args.get("text") or "")
        if not text:
            raise RuntimeError("text 不能为空。")
        if args.get("ref"):
            self._do_tap_sync({"ref": args["ref"]})
            time.sleep(0.35)
        if args.get("clear"):
            self._run_adb(["shell", "am", "broadcast", "-a", "ADB_CLEAR_TEXT"], timeout=5)
            time.sleep(0.15)
        # Ensure ADBKeyboard is active so UTF-8 / Chinese / Emoji input works cleanly on Android 16.
        b64 = encode_adb_b64(text)
        proc = self._run_adb(
            ["shell", "am", "broadcast", "-a", "ADB_INPUT_B64", "--es", "msg", b64],
            timeout=6,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"ADBKeyboard 广播失败: {proc.stderr or proc.stdout}")
        if args.get("enter"):
            time.sleep(0.2)
            self._run_adb(["shell", "input", "keyevent", "66"], timeout=5)

    def _do_key_sync(self, args: dict[str, Any]) -> str:
        self._ensure_connected_sync()
        name = str(args.get("name") or "").strip().lower()
        code = KEYCODE_MAP.get(name)
        if code is None:
            raise RuntimeError(f"不支持的按键: {name}（可选: {', '.join(KEYCODE_MAP)}）")
        if name == "sleep":
            self._run_adb(["shell", "input", "keyevent", str(code)], timeout=5)
            self._asleep = True
            return "已息屏。"
        if name == "wake":
            self._ensure_awake_sync()
            return "已唤醒屏幕。"
        self._ensure_awake_sync()
        self._run_adb(["shell", "input", "keyevent", str(code)], timeout=5)
        return f"已按下 {name}。"

    def _list_third_party_packages_sync(self) -> list[str]:
        p = self._run_adb(["shell", "pm", "list", "packages", "-3"], timeout=8)
        pkgs: list[str] = []
        for line in p.stdout.splitlines():
            line = line.strip()
            if line.startswith("package:"):
                pkg = line[len("package:"):].strip()
                if pkg and not is_package_blocked(pkg):
                    pkgs.append(pkg)
        pkgs.sort()
        return pkgs

    def _do_app_sync(self, args: dict[str, Any]) -> dict[str, Any]:
        d = self._ensure_connected_sync()
        action = str(args.get("action") or "current").strip().lower()
        query = str(args.get("query") or args.get("package") or args.get("name") or "").strip()

        if action == "current":
            pkg, act = self._current_app_sync()
            alias = REVERSE_APP_ALIASES.get(pkg, "")
            label = f"{alias} ({pkg})" if alias else (pkg or "unknown")
            return {"content": [{"type": "text", "text": f"当前前台应用: {label} / {act}"}]}

        if action == "list":
            pkgs = self._list_third_party_packages_sync()
            lines = [f"已安装的可用第三方应用（共 {len(pkgs)} 个，已过滤受保护应用）:"]
            for pkg in pkgs[:80]:
                alias = REVERSE_APP_ALIASES.get(pkg, "")
                lines.append(f"- {alias} ({pkg})" if alias else f"- {pkg}")
            return {"content": [{"type": "text", "text": "\n".join(lines)}]}

        if action in ("open", "stop"):
            pkgs = self._list_third_party_packages_sync()
            pkg = resolve_app_package(query, pkgs)
            if not pkg:
                raise RuntimeError(f"未找到应用 {query!r}，请先用 phone_app(action='list') 查看已安装应用。")
            if is_package_blocked(pkg):
                raise RuntimeError(f"应用 {pkg} 属于受保护敏感应用，禁止打开或操作。")
            if action == "open":
                self._ensure_awake_sync()
                d.app_start(pkg, stop=False)
                time.sleep(1.2)
                return self._capture_screen_sync(include_image=bool(args.get("include_image", True)))
            d.app_stop(pkg)
            return {"content": [{"type": "text", "text": f"已关闭应用 {pkg}。"}]}

        raise RuntimeError(f"不支持的 action: {action}（可选: list / open / stop / current）")

    def _do_notifications_sync(self, args: dict[str, Any]) -> dict[str, Any]:
        self._ensure_connected_sync()
        limit = int(args.get("limit") or 15)
        p = self._run_adb(["shell", "dumpsys", "notification", "--noredact"], timeout=10)
        items = parse_notifications_dump(p.stdout, limit=limit)
        if not items:
            return {"content": [{"type": "text", "text": "当前没有可展示的通知。"}]}
        lines = [f"手机通知栏（共 {len(items)} 条，已自动过滤敏感应用与验证码）:"]
        for it in items:
            alias = REVERSE_APP_ALIASES.get(it["package"], it["package"])
            lines.append(f"- [{alias}] {it['title']}: {it['text']}")
        return {"content": [{"type": "text", "text": "\n".join(lines)}]}

    def _call_tool_sync(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        self._last_activity = time.monotonic()

        if name == "screen":
            return self._capture_screen_sync(
                include_image=bool(args.get("include_image", True)),
                max_refs=int(args.get("max_refs") or 80),
            )
        if name == "tap":
            self._do_tap_sync(args)
            wait_ms = max(0, min(5000, int(args.get("wait_ms") if args.get("wait_ms") is not None else 900)))
            if wait_ms > 0:
                time.sleep(wait_ms / 1000.0)
            return self._capture_screen_sync(include_image=bool(args.get("include_image", True)))
        if name == "swipe":
            self._do_swipe_sync(args)
            wait_ms = max(0, min(4000, int(args.get("wait_ms") if args.get("wait_ms") is not None else 700)))
            if wait_ms > 0:
                time.sleep(wait_ms / 1000.0)
            return self._capture_screen_sync(include_image=bool(args.get("include_image", True)))
        if name == "type":
            self._do_type_sync(args)
            time.sleep(0.5)
            return self._capture_screen_sync(include_image=bool(args.get("include_image", True)))
        if name == "key":
            msg = self._do_key_sync(args)
            if str(args.get("name") or "").strip().lower() == "sleep":
                return {"content": [{"type": "text", "text": msg}]}
            time.sleep(0.5)
            return self._capture_screen_sync(include_image=bool(args.get("include_image", False)))
        if name == "app":
            return self._do_app_sync(args)
        if name == "notifications":
            return self._do_notifications_sync(args)
        if name == "batch":
            actions = args.get("actions")
            if not isinstance(actions, list) or not actions:
                raise RuntimeError("actions 必须是非空数组。")
            if len(actions) > 15:
                raise RuntimeError("单次 batch 最多 15 步。")
            step_log: list[str] = []
            for idx, step in enumerate(actions, 1):
                act = str(step.get("action") or "").strip().lower()
                if act == "tap":
                    self._do_tap_sync(step)
                    step_log.append(f"#{idx} tap")
                elif act == "swipe":
                    self._do_swipe_sync(step)
                    step_log.append(f"#{idx} swipe({step.get('direction', 'xy')})")
                elif act == "type":
                    self._do_type_sync(step)
                    step_log.append(f"#{idx} type")
                elif act == "key":
                    self._do_key_sync(step)
                    step_log.append(f"#{idx} key({step.get('name', '')})")
                elif act == "wait":
                    ms = max(50, min(5000, int(step.get("ms") or 600)))
                    time.sleep(ms / 1000.0)
                    step_log.append(f"#{idx} wait({ms}ms)")
                else:
                    raise RuntimeError(f"batch 第 {idx} 步不支持的 action: {act}")
                if act != "wait":
                    time.sleep(0.35)
            res = self._capture_screen_sync(include_image=bool(args.get("include_image", True)))
            prefix = f"已完成 {len(step_log)} 步操作（{' -> '.join(step_log)}）。\n\n"
            if res.get("content") and res["content"][0].get("type") == "text":
                res["content"][0]["text"] = prefix + res["content"][0]["text"]
            return res

        raise RuntimeError(f"未知手机工具: {name}")

    async def call_tool(self, name: str, args: dict[str, Any], is_master: bool, channel: str) -> dict[str, Any]:
        if tool_requires_write(name, args) and not caller_has_write_access(is_master, channel):
            return {
                "isError": True,
                "content": [{
                    "type": "text",
                    "text": "这是月白的私人手机，群聊中仅临雀本人或月白自主空闲时可以操控它。",
                }],
            }
        async with self._lock:
            return await asyncio.to_thread(self._call_tool_sync, name, args)

    async def idle_reaper(self) -> None:
        if IDLE_SLEEP_SEC <= 0:
            return
        while True:
            await asyncio.sleep(30)
            if self._last_activity <= 0 or self._asleep:
                continue
            if time.monotonic() - self._last_activity < IDLE_SLEEP_SEC:
                continue
            async with self._lock:
                if self._asleep or time.monotonic() - self._last_activity < IDLE_SLEEP_SEC:
                    continue
                try:
                    await asyncio.to_thread(self._sleep_if_online_sync)
                except Exception as exc:
                    log.debug("idle auto-sleep skipped: %s", exc)

    def _sleep_if_online_sync(self) -> None:
        if not self._serial:
            return
        p = self._run_adb(["get-state"], timeout=4)
        if p.returncode == 0 and p.stdout.strip() == "device":
            self._run_adb(["shell", "input", "keyevent", "223"], timeout=5)
            self._asleep = True
            log.info("phone auto-slept after %ds idle", IDLE_SLEEP_SEC)


TOOLS: list[dict[str, Any]] = [
    {
        "name": "screen",
        "description": "查看手机当前屏幕：自动亮屏，返回当前应用、可交互控件列表 [e1]...[eN]、页面文字，以及压缩后的手机截屏（可直接视觉查看，也会自动落盘到 ~/mcp_media/ 方便用 send_message 分享到 QQ）",
        "inputSchema": {
            "type": "object",
            "properties": {
                "include_image": {"type": "boolean", "description": "是否附带屏幕截图（默认 true）"},
                "max_refs": {"type": "integer", "description": "最多返回的可交互元素数量（默认 80）"},
            },
        },
    },
    {
        "name": "tap",
        "description": "点击或长按手机屏幕上的控件（优先用 screen 返回的 ref，如 e5；也支持坐标 x, y），操作后自动返回最新画面",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ref": {"type": "string", "description": "控件编号，如 e5"},
                "x": {"type": "integer", "description": "可选：屏幕绝对横坐标"},
                "y": {"type": "integer", "description": "可选：屏幕绝对纵坐标"},
                "long_press": {"type": "boolean", "description": "是否长按（默认 false）"},
                "wait_ms": {"type": "integer", "description": "点击后等待毫秒数（默认 900）"},
                "include_image": {"type": "boolean", "description": "是否附带操作后截屏（默认 true）"},
            },
        },
    },
    {
        "name": "swipe",
        "description": "在手机屏幕上滑动（刷信息流、翻短视频、下拉刷新等），完成后返回最新画面",
        "inputSchema": {
            "type": "object",
            "properties": {
                "direction": {"type": "string", "enum": ["up", "down", "left", "right"], "description": "滑动方向（up=向上滑看下方内容，down=下拉刷新）"},
                "distance": {"type": "number", "description": "滑动距离占屏比例 0.15~0.85（默认 0.6）"},
                "duration_ms": {"type": "integer", "description": "滑动时长毫秒（默认 350）"},
                "x1": {"type": "integer"},
                "y1": {"type": "integer"},
                "x2": {"type": "integer"},
                "y2": {"type": "integer"},
                "wait_ms": {"type": "integer", "description": "滑动后等待毫秒数（默认 700）"},
                "include_image": {"type": "boolean", "description": "是否附带截屏（默认 true）"},
            },
        },
    },
    {
        "name": "type",
        "description": "在手机当前或指定输入框中输入中文/英文/Emoji（通过 ADBKeyboard），可选先清空或输入后回车搜索",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "要输入的文本"},
                "ref": {"type": "string", "description": "可选：先点击聚焦的输入框编号，如 e3"},
                "clear": {"type": "boolean", "description": "输入前是否清空原内容（默认 false）"},
                "enter": {"type": "boolean", "description": "输入后是否按回车提交（默认 false）"},
                "include_image": {"type": "boolean", "description": "是否附带截屏（默认 true）"},
            },
            "required": ["text"],
        },
    },
    {
        "name": "key",
        "description": "按手机系统键（返回、回桌面、多任务、回车、亮屏、息屏、音量）",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "enum": ["back", "home", "recents", "enter", "wake", "sleep", "volume_up", "volume_down"],
                    "description": "系统按键名",
                },
                "include_image": {"type": "boolean", "description": "是否附带按键后截屏（默认 false）"},
            },
            "required": ["name"],
        },
    },
    {
        "name": "app",
        "description": "查看已安装应用、打开/关闭指定应用，或查看当前前台应用（支持 B站/小红书/微博/知乎 等中文名或包名）",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "open", "stop", "current"], "description": "操作类型"},
                "query": {"type": "string", "description": "open / stop 时的应用名或包名"},
                "include_image": {"type": "boolean", "description": "open 后是否附带截屏（默认 true）"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "batch",
        "description": "多步操作链：一次按顺序执行多个手机操作（最多 15 步，如点搜索框 -> 输入词 -> 回车 -> 等待），结束时统一返回最新画面与截屏，大幅省步数",
        "inputSchema": {
            "type": "object",
            "properties": {
                "actions": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "action": {"type": "string", "enum": ["tap", "swipe", "type", "key", "wait"]},
                            "ref": {"type": "string"},
                            "x": {"type": "integer"},
                            "y": {"type": "integer"},
                            "long_press": {"type": "boolean"},
                            "direction": {"type": "string", "enum": ["up", "down", "left", "right"]},
                            "distance": {"type": "number"},
                            "duration_ms": {"type": "integer"},
                            "text": {"type": "string"},
                            "clear": {"type": "boolean"},
                            "enter": {"type": "boolean"},
                            "name": {"type": "string"},
                            "ms": {"type": "integer"},
                        },
                        "required": ["action"],
                    },
                },
                "include_image": {"type": "boolean", "description": "最后是否附带截屏（默认 true）"},
            },
            "required": ["actions"],
        },
    },
    {
        "name": "notifications",
        "description": "查看手机通知栏里的最新消息（已自动过滤支付/短信/验证码等隐私通知）",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "description": "最多返回条数（默认 15）"},
            },
        },
    },
]

session = PhoneSession()
reaper_task: asyncio.Task[None] | None = None


def check_bearer(request: Request) -> bool:
    if not TOKEN:
        return True
    auth = request.headers.get("authorization") or ""
    expected = f"Bearer {TOKEN}"
    return hmac.compare_digest(auth, expected)


async def handle_mcp(request: Request) -> JSONResponse:
    if not check_bearer(request):
        return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32001, "message": "unauthorized"}}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "invalid json"}}, status_code=400)

    req_id = body.get("id")
    method = str(body.get("method") or "")
    params = body.get("params") or {}

    if method == "notifications/initialized":
        return JSONResponse({}, status_code=202)

    if method == "initialize":
        return JSONResponse({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "albedo-phone-mcp", "version": "0.1.0"},
            },
        })

    if method == "tools/list":
        return JSONResponse({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})

    if method == "tools/call":
        name = str(params.get("name") or "")
        args = params.get("arguments") or {}
        is_master = (request.headers.get("x-albedo-master") or "").strip() == "1"
        channel = (request.headers.get("x-albedo-channel") or "").strip()
        try:
            result = await session.call_tool(name, args, is_master=is_master, channel=channel)
            return JSONResponse({"jsonrpc": "2.0", "id": req_id, "result": result})
        except Exception as exc:
            log.warning("tool %s failed: %s", name, exc)
            return JSONResponse({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "isError": True,
                    "content": [{"type": "text", "text": f"手机操作失败: {exc}"}],
                },
            })

    return JSONResponse({
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"method not found: {method}"},
    })


async def handle_health(_request: Request) -> JSONResponse:
    return JSONResponse({"ok": True, "service": "albedo-phone-mcp", "target": ADB_TARGET})


@contextlib.asynccontextmanager
async def lifespan(_app: Starlette):
    global reaper_task
    reaper_task = asyncio.create_task(session.idle_reaper())
    try:
        yield
    finally:
        if reaper_task:
            reaper_task.cancel()


app = Starlette(
    routes=[
        Route("/mcp", handle_mcp, methods=["POST"]),
        Route("/health", handle_health, methods=["GET"]),
    ],
    lifespan=lifespan,
)

if __name__ == "__main__":
    uvicorn.run(app, host=HOST, port=PORT, log_level="info")
