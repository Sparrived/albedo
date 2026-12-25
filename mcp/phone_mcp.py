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
import posixpath
import re
import shlex
import shutil
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import uvicorn
from PIL import Image, ImageChops, ImageDraw, ImageFont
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
IMAGE_MAX_WIDTH = int(os.environ.get("PHONE_IMAGE_MAX_WIDTH", "480"))
IMAGE_QUALITY = int(os.environ.get("PHONE_IMAGE_QUALITY", "66"))
HOT_CACHE_SEC = float(os.environ.get("PHONE_HOT_CACHE_SECONDS", "30"))
HOME_DIR = os.environ.get("PHONE_HOME_DIR", "").strip()
ASSETS_DIR = os.environ.get("PHONE_ASSETS_DIR", "").strip()
MAX_TRANSFER_BYTES = int(os.environ.get("PHONE_MAX_TRANSFER_MB", "100")) * 1024 * 1024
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
    "应用商店": "com.xiaomi.market",
    "小米应用商店": "com.xiaomi.market",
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
    "media_play": 126,
    "media_pause": 127,
    "media_play_pause": 85,
}

BOUNDS_RE = re.compile(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")
OTP_RE = re.compile(r"(验证码|校验码|动态码|verification\s*code|otp|one[- ]time)", re.IGNORECASE)
MDNS_LINE_RE = re.compile(r"_adb-tls-connect\._tcp\S*\s+(\d+\.\d+\.\d+\.\d+:\d+)")
NOTIF_PKG_RE = re.compile(r"NotificationRecord\([^)]*\bpkg=([^\s)]+)")
NOTIF_TITLE_RE = re.compile(r"android\.title=(?:String|CharSequence)\s*\((.+)\)\s*$")
NOTIF_TEXT_RE = re.compile(r"android\.text=(?:String|CharSequence)\s*\((.+)\)\s*$")
RESUMED_ACT_RE = re.compile(r"ActivityRecord\{[^\s]+\s+\S+\s+([A-Za-z0-9_.-]+)/([A-Za-z0-9_.$-]+)")

# Sensitive tools kept restricted to Master or autonomous internal turns when GROUP_READONLY is enabled.
# Screen viewing, video watching, and interacting with non-blocked apps are allowed in group chat
# (sensitive system/payment/IM packages remain hard-blocked regardless of caller).
MASTER_ONLY_TOOLS = {"notifications", "file"}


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
    return name in MASTER_ONLY_TOOLS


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


def pick_storyboard_grid(num_frames: int, is_portrait: bool) -> tuple[int, int]:
    """Choose (cols, rows) for a crisp contact sheet (default 3x4 portrait / 4x3 landscape, 4x4 for 13~16)."""
    n = max(1, num_frames)
    if n >= 13:
        return (4, 4)
    if n >= 10:
        return (3, 4) if is_portrait else (4, 3)
    if n >= 7:
        return (3, 3)
    if n >= 5:
        return (3, 2) if is_portrait else (2, 3)
    if n >= 3:
        return (2, 2)
    return (n, 1)


def detect_video_player_crop(
    frames: list[tuple[float, Image.Image]],
) -> tuple[int, int, int, int] | None:
    """Detect an embedded non-fullscreen video player inside portrait phone frames via motion energy.

    Returns (left, top, right, bottom) to auto-zoom into the active player area (dropping static
    comment/recommendation feeds below it), or None if the video is already landscape or fullscreen.
    """
    if len(frames) < 3:
        return None
    w, h = frames[0][1].size
    if w <= 0 or h <= int(w * 1.2):
        return None

    w_s = 120
    h_s = max(16, int(round(h * (w_s / w))))
    grays = [im.convert("L").resize((w_s, h_s), Image.Resampling.BILINEAR) for _, im in frames]

    row_energy = [0.0] * h_s
    pairs = len(grays) - 1
    for i in range(pairs):
        diff = ImageChops.difference(grays[i], grays[i + 1])
        # BOX downscale to (1, h_s) computes exact horizontal row means in C.
        col = list(diff.resize((1, h_s), Image.Resampling.BOX).getdata())
        for y, v in enumerate(col):
            row_energy[y] += float(v)
    row_energy = [v / pairs for v in row_energy]

    # 3-row smoothing to suppress single-line UI jitter.
    smooth = [0.0] * h_s
    for y in range(h_s):
        lo = max(0, y - 1)
        hi = min(h_s, y + 2)
        smooth[y] = sum(row_energy[lo:hi]) / (hi - lo)

    peak = max(smooth)
    if peak < 5.0:
        return None
    thresh = max(3.5, peak * 0.12)

    # Merge contiguous active bands across tiny dark/letterbox gaps.
    max_gap = max(4, int(h_s * 0.025))
    bands: list[tuple[int, int]] = []
    cur_start: int | None = None
    cur_end = -1
    for y, val in enumerate(smooth):
        if val >= thresh:
            if cur_start is None:
                cur_start = y
                cur_end = y
            elif y - cur_end <= max_gap:
                cur_end = y
            else:
                bands.append((cur_start, cur_end))
                cur_start = y
                cur_end = y
    if cur_start is not None:
        bands.append((cur_start, cur_end))

    # Ignore tiny isolated status-bar clock ticks in the top 5%.
    valid_bands = [(a, b) for a, b in bands if not (b < int(h_s * 0.06) and (b - a + 1) < int(h_s * 0.05))]
    if not valid_bands:
        return None

    top_s, bot_s = max(valid_bands, key=lambda ab: ab[1] - ab[0])
    band_h = bot_s - top_s + 1
    if not (0.14 * h_s <= band_h <= 0.62 * h_s):
        return None

    orig_top = max(0, int(top_s * h / h_s) - 2)
    orig_bot = min(h, int((bot_s + 1) * h / h_s) + 2)
    crop_h = orig_bot - orig_top
    if crop_h <= 0:
        return None
    ar = w / crop_h
    if not (0.7 <= ar <= 2.8):
        return None
    return (0, orig_top, w, orig_bot)


def save_watch_snapshot(img: Image.Image, home_dir: str = HOME_DIR) -> str | None:
    """Save one clean single-frame JPEG under ~/phone_files/ for sharing, pruning old snapshots."""
    if not home_dir:
        return None
    out_dir = Path(home_dir) / "phone_files"
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        fname = f"watch_snap_{int(time.time() * 1000)}.jpg"
        data = compress_screenshot_jpeg(img, max_width=960, quality=84)
        (out_dir / fname).write_bytes(data)
        snaps = sorted(out_dir.glob("watch_snap_*.jpg"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in snaps[20:]:
            with contextlib.suppress(OSError):
                old.unlink()
        return f"~/phone_files/{fname}"
    except OSError as exc:
        log.warning("save_watch_snapshot failed: %s", exc)
        return None


def build_storyboard_jpeg(
    frames: list[tuple[float, Image.Image]],
    *,
    cell_width: int = 320,
    quality: int = 76,
) -> tuple[bytes, int, int]:
    """Stitch timestamped frames into a single grid JPEG. Returns (jpeg_bytes, cols, rows)."""
    if not frames:
        raise RuntimeError("没有可用视频帧用于拼接故事板。")
    first = frames[0][1]
    is_portrait = first.height >= first.width
    cols, rows = pick_storyboard_grid(len(frames), is_portrait)
    if cols >= 4:
        cell_width = min(cell_width, 300)
    cell_height = max(1, int(round(cell_width * (first.height / max(1, first.width)))))
    pad = 4
    canvas_w = cols * cell_width + (cols + 1) * pad
    canvas_h = rows * cell_height + (rows + 1) * pad
    canvas = Image.new("RGB", (canvas_w, canvas_h), color=(18, 18, 22))
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.load_default()

    for idx, (ts_sec, raw_img) in enumerate(frames[: cols * rows]):
        r = idx // cols
        c = idx % cols
        x0 = pad + c * (cell_width + pad)
        y0 = pad + r * (cell_height + pad)
        tile = raw_img.convert("RGB").resize((cell_width, cell_height), Image.Resampling.LANCZOS)
        canvas.paste(tile, (x0, y0))
        mins = int(ts_sec) // 60
        secs = int(ts_sec) % 60
        label = f"#{idx + 1:02d} {mins:02d}:{secs:02d}"
        bbox = draw.textbbox((0, 0), label, font=font)
        tw = (bbox[2] - bbox[0]) + 10
        th = (bbox[3] - bbox[1]) + 6
        draw.rectangle([x0 + 4, y0 + 4, x0 + 4 + tw, y0 + 4 + th], fill=(0, 0, 0))
        draw.text((x0 + 9, y0 + 6), label, fill=(255, 255, 255), font=font)

    buf = io.BytesIO()
    canvas.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue(), cols, rows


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


IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".heic"}
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi"}
AUDIO_EXTS = {".mp3", ".flac", ".wav", ".m4a", ".ogg", ".aac"}
ALBEDO_ANDROID_DIRS = (
    "/sdcard/Pictures/Albedo",
    "/sdcard/Movies/Albedo",
    "/sdcard/Music/Albedo",
    "/sdcard/Download/Albedo",
)
SENSITIVE_LOCAL_PREFIXES = (".config", ".ssh", ".gnupg", ".aws", ".kube")
SENSITIVE_LOCAL_NAMES = {".env", ".gitconfig", ".git-credentials", ".netrc", ".bash_history"}


def normalize_android_path(raw: str) -> str:
    """Validate and normalize an Android user-storage path strictly under /sdcard."""
    p = (raw or "").strip().replace("\\", "/")
    if not p:
        raise RuntimeError("remote_path 不能为空。")
    if p.startswith("/storage/emulated/0"):
        p = "/sdcard" + p[len("/storage/emulated/0"):]
    elif not p.startswith("/"):
        p = "/sdcard/" + p
    norm = posixpath.normpath(p)
    if norm != "/sdcard" and not norm.startswith("/sdcard/"):
        raise RuntimeError(f"仅允许访问 /sdcard/ 下的用户存储目录，拒绝路径: {raw}")
    lower = norm.lower()
    if lower == "/sdcard/android" or lower.startswith("/sdcard/android/"):
        raise RuntimeError(f"禁止访问应用私有目录: {norm}")
    return norm


def is_albedo_managed_android_path(remote_path: str) -> bool:
    norm = normalize_android_path(remote_path)
    return any(norm.startswith(base + "/") for base in ALBEDO_ANDROID_DIRS)


def default_android_dest(filename: str) -> str:
    safe_name = os.path.basename((filename or "").replace("\\", "/")).strip()
    if not safe_name or safe_name in (".", ".."):
        raise RuntimeError(f"非法文件名: {filename}")
    ext = os.path.splitext(safe_name)[1].lower()
    if ext in IMAGE_EXTS:
        return f"/sdcard/Pictures/Albedo/{safe_name}"
    if ext in VIDEO_EXTS:
        return f"/sdcard/Movies/Albedo/{safe_name}"
    if ext in AUDIO_EXTS:
        return f"/sdcard/Music/Albedo/{safe_name}"
    return f"/sdcard/Download/Albedo/{safe_name}"


def resolve_local_file(
    raw: str,
    *,
    for_write: bool,
    home_dir: str = HOME_DIR,
    assets_dir: str = ASSETS_DIR,
) -> tuple[Path, str]:
    """Resolve a ~/ or relative path strictly within Yuebai's home (or read-only assets).
    Returns (resolved_abs_path, display_tilde_or_assets_path).
    """
    p = (raw or "").strip().replace("\\", "/")
    if not p:
        raise RuntimeError("local_path 不能为空。")
    if not home_dir:
        raise RuntimeError("服务端未配置 PHONE_HOME_DIR，暂不支持文件传输。")

    home_root = Path(home_dir).resolve()
    assets_root = Path(assets_dir).resolve() if assets_dir else None

    # Allow read-only push from Albedo's portraits/stickers assets directory.
    if not for_write and assets_root is not None:
        asset_rel: str | None = None
        if p.startswith("/app/data/yuebai/assets/"):
            asset_rel = p[len("/app/data/yuebai/assets/"):]
        elif p.startswith("assets/"):
            asset_rel = p[len("assets/"):]
        if asset_rel is not None:
            cand = (assets_root / asset_rel).resolve()
            if cand != assets_root and assets_root not in cand.parents:
                raise RuntimeError(f"非法路径（越界）: {raw}")
            return cand, "assets/" + cand.relative_to(assets_root).as_posix()

    if p.startswith("~/"):
        rel = p[2:]
    elif p == "~":
        rel = ""
    elif p.startswith("/app/data/yuebai/home/"):
        rel = p[len("/app/data/yuebai/home/"):]
    elif p.startswith("/"):
        raise RuntimeError(f"请传 ~/ 开头的家目录路径或相对路径，拒绝绝对路径: {raw}")
    else:
        rel = p

    cand = (home_root / rel).resolve()
    if cand != home_root and home_root not in cand.parents:
        raise RuntimeError(f"路径必须位于你的家目录 (~/) 内: {raw}")

    rel_parts = cand.relative_to(home_root).parts
    if rel_parts:
        if rel_parts[0] in SENSITIVE_LOCAL_PREFIXES or rel_parts[-1] in SENSITIVE_LOCAL_NAMES:
            raise RuntimeError(f"拒绝传输敏感凭据或配置文件: {raw}")

    disp = "~/" + cand.relative_to(home_root).as_posix() if rel_parts else "~"
    return cand, disp


class PhoneSession:
    """Serialized controller for a single Android device over ADB + uiautomator2."""

    def __init__(
        self,
        target: str = ADB_TARGET,
        adb_bin: str | None = None,
        home_dir: str | None = None,
        assets_dir: str | None = None,
    ) -> None:
        self._target = target.strip()
        self._serial = target.strip()
        self._adb_bin = adb_bin or resolve_adb_bin()
        self._home_dir = HOME_DIR if home_dir is None else home_dir
        self._assets_dir = ASSETS_DIR if assets_dir is None else assets_dir
        self._device: Any = None
        self._lock = asyncio.Lock()
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="phone-cap")
        self._refs: dict[str, UIElement] = {}
        self._screen_w = 1220
        self._screen_h = 2712
        self._screen_size_known = False
        self._last_activity = 0.0
        self._last_verified_ok = 0.0
        self._asleep = False

    def _is_hot(self) -> bool:
        return (
            self._device is not None
            and bool(self._serial)
            and not self._asleep
            and (time.monotonic() - self._last_verified_ok) < HOT_CACHE_SEC
        )

    def _invalidate_cache(self) -> None:
        self._device = None
        self._last_verified_ok = 0.0
        self._screen_size_known = False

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

    def _ensure_connected_sync(self, force: bool = False) -> Any:
        if not force and self._is_hot():
            return self._device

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

        self._invalidate_cache()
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

    def _ensure_awake_sync(self, force: bool = False) -> None:
        if not force and self._is_hot():
            return
        awake, locked = self._is_awake_sync()
        if not awake or locked or self._asleep:
            self._run_adb(["shell", "input", "keyevent", "224"], timeout=5)
            self._run_adb(["shell", "wm", "dismiss-keyguard"], timeout=5)
            time.sleep(0.4)
            self._asleep = False
        self._last_verified_ok = time.monotonic()

    def _current_app_sync(self) -> tuple[str, str]:
        """Fast foreground app lookup (~0.09–0.22s). Avoids u2's d.app_current()
        which dumps massive window trees (~8.8s on HyperOS Android 16).
        """
        d = self._ensure_connected_sync()
        try:
            out = d.shell("dumpsys activity activities | grep -m1 ResumedActivity").output or ""
            m = RESUMED_ACT_RE.search(out)
            if m:
                return m.group(1), m.group(2)
        except Exception:
            pass
        try:
            info = d.info or {}
            pkg = str(info.get("currentPackageName") or "")
            if pkg:
                return pkg, ""
        except Exception:
            pass
        return "", ""

    def _guard_foreground_sync(self) -> str:
        pkg, _ = self._current_app_sync()
        if is_package_blocked(pkg):
            raise RuntimeError(
                f"当前前台位于受保护应用（{pkg}），已拦截操作以保护隐私与安全；请先调用 phone_key(name='home') 或 phone_key(name='back') 退出。"
            )
        return pkg

    def _capture_screen_sync(
        self,
        include_image: bool | None = True,
        max_refs: int = 80,
        skip_prechecks: bool = False,
    ) -> dict[str, Any]:
        d = self._ensure_connected_sync()
        if not skip_prechecks:
            self._ensure_awake_sync()

        if not self._screen_size_known:
            try:
                info = d.info or {}
                self._screen_w = int(info.get("displayWidth") or self._screen_w)
                self._screen_h = int(info.get("displayHeight") or self._screen_h)
                self._screen_size_known = True
            except Exception:
                pass

        pkg, act = self._current_app_sync()
        blocked_fg = is_package_blocked(pkg)

        def fetch_xml() -> str:
            try:
                return d.dump_hierarchy(compressed=True)
            except Exception as exc:
                log.warning("u2 dump_hierarchy failed, retrying once: %s", exc)
                try:
                    self._invalidate_cache()
                    d2 = self._ensure_connected_sync(force=True)
                    return d2.dump_hierarchy(compressed=True)
                except Exception as exc2:
                    log.warning("hierarchy unavailable: %s", exc2)
                    return ""

        jpeg_bytes: bytes | None = None
        if include_image is True and not blocked_fg:
            # Capture XML hierarchy and screenshot in parallel (~2x faster over Wi-Fi ADB).
            fut_xml = self._pool.submit(fetch_xml)
            fut_img = self._pool.submit(self._screenshot_jpeg_sync, d)
            xml_text = fut_xml.result()
            jpeg_bytes = fut_img.result()
        else:
            xml_text = fetch_xml()

        elements, readable = parse_hierarchy_xml(
            xml_text, screen_w=self._screen_w, screen_h=self._screen_h, max_refs=max(10, min(max_refs, 120))
        )
        self._refs = {el.ref: el for el in elements}
        self._last_verified_ok = time.monotonic()

        # Smart auto-image fallback: if caller didn't explicitly disable image and the
        # accessibility tree is sparse (e.g. game/canvas/image viewer), attach screenshot automatically.
        auto_attached = False
        if include_image is None and not blocked_fg and len(elements) < 3 and len(readable) < 3:
            jpeg_bytes = self._screenshot_jpeg_sync(d)
            auto_attached = jpeg_bytes is not None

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
                lines.append("\n可交互元素（用 phone_tap(ref=...) 或 phone_tap(text=...) 点击）:")
                for el in elements:
                    tag = f"[{el.ref}] ({el.kind}) {el.label} @({el.cx},{el.cy})"
                    lines.append("  " + tag)
            if readable:
                lines.append("\n页面文字:")
                lines.append("  " + " | ".join(readable))
            if jpeg_bytes is None and include_image is not False:
                lines.append("\n（提示：已省去截屏以提速；如需查看画面或截屏发群，可传 include_image=true 或调用 phone_screen）")
            elif auto_attached:
                lines.append("\n（检测到页面控件较少，已自动附带截屏）")

        content: list[dict[str, Any]] = [{"type": "text", "text": "\n".join(lines)}]

        if jpeg_bytes and not blocked_fg:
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
        raise RuntimeError("请提供控件编号 ref、按钮文字 text/contains，或坐标 (x, y)。")

    def _tap_by_text_sync(self, d: Any, exact: str, contains: str, long_press: bool, timeout_ms: int) -> None:
        deadline = time.monotonic() + max(0.3, min(10.0, timeout_ms / 1000.0))
        while True:
            selectors = (
                [d(text=exact), d(description=exact)]
                if exact
                else [d(textContains=contains), d(descriptionContains=contains)]
            )
            for sel in selectors:
                try:
                    if sel.exists:
                        if long_press:
                            sel.long_click(duration=0.8)
                        else:
                            sel.click()
                        return
                except Exception:
                    pass
            if time.monotonic() >= deadline:
                target = exact or contains
                raise RuntimeError(f"在 {timeout_ms}ms 内未找到包含文字 {target!r} 的控件。")
            time.sleep(0.18)

    def _do_tap_sync(self, args: dict[str, Any]) -> None:
        d = self._ensure_connected_sync()
        self._ensure_awake_sync()
        self._guard_foreground_sync()
        long_press = bool(args.get("long_press", False))
        exact = str(args.get("text") or "").strip()
        contains = str(args.get("contains") or "").strip()
        if exact or contains:
            timeout_ms = int(args.get("timeout_ms") or 2500)
            self._tap_by_text_sync(d, exact, contains, long_press, timeout_ms)
            self._last_verified_ok = time.monotonic()
            return
        x, y = self._resolve_xy(args)
        try:
            if long_press:
                d.long_click(x, y, duration=0.8)
            else:
                d.click(x, y)
            self._last_verified_ok = time.monotonic()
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

    def _ensure_adb_keyboard_sync(self) -> None:
        """Ensure ADBKeyboard is the active IME so manual keyboard switches never silently drop text."""
        now = time.monotonic()
        if (now - getattr(self, "_ime_verified_at", 0.0)) < 60.0:
            return
        d = self._ensure_connected_sync()
        try:
            cur = (d.shell("settings get secure default_input_method").output or "").strip()
        except Exception:
            cur = ""
        if cur != "com.android.adbkeyboard/.AdbIME":
            log.info("switching active IME from %r to ADBKeyboard", cur)
            self._run_adb(["shell", "ime", "enable", "com.android.adbkeyboard/.AdbIME"], timeout=5)
            self._run_adb(["shell", "ime", "set", "com.android.adbkeyboard/.AdbIME"], timeout=5)
            time.sleep(0.25)
        self._ime_verified_at = time.monotonic()

    def _do_type_sync(self, args: dict[str, Any]) -> None:
        self._ensure_connected_sync()
        self._ensure_awake_sync()
        self._guard_foreground_sync()
        text = str(args.get("text") or "")
        if not text:
            raise RuntimeError("text 不能为空。")
        self._ensure_adb_keyboard_sync()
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
                time.sleep(0.8)
                inc = args.get("include_image")
                return self._capture_screen_sync(
                    include_image=None if inc is None else bool(inc),
                    skip_prechecks=True,
                )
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

    def _scan_android_media_sync(self, remote_path: str) -> None:
        # Android 11–16 MediaProvider scan_file + legacy MEDIA_SCANNER_SCAN_FILE broadcast
        self._run_adb(
            ["shell", "content", "call", "--uri", "content://media", "--method", "scan_file", "--arg", remote_path],
            timeout=6,
        )
        self._run_adb(
            ["shell", "am", "broadcast", "-a", "android.intent.action.MEDIA_SCANNER_SCAN_FILE", "-d", f"file://{remote_path}"],
            timeout=6,
        )

    def _do_file_sync(self, args: dict[str, Any]) -> dict[str, Any]:
        self._ensure_connected_sync()
        action = str(args.get("action") or "").strip().lower()

        if action == "push":
            local_raw = str(args.get("local_path") or "").strip()
            local_path, disp_local = resolve_local_file(
                local_raw, for_write=False, home_dir=self._home_dir, assets_dir=self._assets_dir
            )
            if not local_path.is_file():
                raise RuntimeError(f"本地文件不存在: {disp_local}")
            size = local_path.stat().st_size
            if size > MAX_TRANSFER_BYTES:
                raise RuntimeError(f"文件过大（{size // (1024 * 1024)}MB），超过单次传输上限 {MAX_TRANSFER_BYTES // (1024 * 1024)}MB。")
            remote_raw = str(args.get("remote_path") or "").strip()
            if remote_raw:
                remote_path = normalize_android_path(remote_raw)
                if remote_raw.endswith("/"):
                    remote_path = posixpath.join(remote_path, local_path.name)
            else:
                remote_path = default_android_dest(local_path.name)
            remote_dir = posixpath.dirname(remote_path)
            self._run_adb(["shell", "mkdir", "-p", shlex.quote(remote_dir)], timeout=6)
            proc = self._run_adb(["push", str(local_path), remote_path], timeout=90)
            if proc.returncode != 0:
                raise RuntimeError(f"adb push 失败: {(proc.stderr or proc.stdout).strip()}")
            ext = local_path.suffix.lower()
            scanned = False
            if ext in IMAGE_EXTS or ext in VIDEO_EXTS or ext in AUDIO_EXTS:
                self._scan_android_media_sync(remote_path)
                scanned = True
            note = "（已刷新手机媒体库，相册/App 选图可直接看到）" if scanned else ""
            return {
                "content": [{
                    "type": "text",
                    "text": f"已将 {disp_local}（{size} 字节）传到手机：{remote_path} {note}".strip(),
                }]
            }

        if action == "pull":
            remote_path = normalize_android_path(str(args.get("remote_path") or ""))
            # Check remote file exists and size within limit
            st = self._run_adb(["shell", f"stat -c '%s' {shlex.quote(remote_path)}"], timeout=6)
            if st.returncode != 0 or not st.stdout.strip().isdigit():
                raise RuntimeError(f"手机上未找到文件: {remote_path}")
            size = int(st.stdout.strip())
            if size > MAX_TRANSFER_BYTES:
                raise RuntimeError(f"手机文件过大（{size // (1024 * 1024)}MB），超过上限。")
            local_raw = str(args.get("local_path") or "").strip()
            if not local_raw:
                local_raw = f"~/phone_files/{posixpath.basename(remote_path)}"
            local_path, disp_local = resolve_local_file(
                local_raw, for_write=True, home_dir=self._home_dir, assets_dir=self._assets_dir
            )
            local_path.parent.mkdir(parents=True, exist_ok=True)
            proc = self._run_adb(["pull", remote_path, str(local_path)], timeout=90)
            if proc.returncode != 0:
                raise RuntimeError(f"adb pull 失败: {(proc.stderr or proc.stdout).strip()}")
            return {
                "content": [{
                    "type": "text",
                    "text": f"已从手机拉取 {remote_path}（{size} 字节）到家目录：{disp_local}（可直接用 read_image / read_document / send_message 使用）",
                }]
            }

        if action == "list":
            remote_dir = normalize_android_path(str(args.get("remote_path") or "/sdcard/Pictures/Albedo"))
            limit = max(1, min(50, int(args.get("limit") or 30)))
            cmd = f"ls -ltA -- {shlex.quote(remote_dir)} 2>&1 | head -n {limit + 1}"
            proc = self._run_adb(["shell", cmd], timeout=8)
            out = proc.stdout.strip()
            if not out or "No such file" in out:
                return {"content": [{"type": "text", "text": f"目录 {remote_dir} 为空或不存在。"}]}
            return {"content": [{"type": "text", "text": f"手机目录 {remote_dir}（按时间倒序）：\n{out}"}]}

        if action == "delete":
            remote_path = normalize_android_path(str(args.get("remote_path") or ""))
            if not is_albedo_managed_android_path(remote_path):
                raise RuntimeError(
                    "为防止误删个人文件，仅允许删除 Albedo 专属目录（/sdcard/{Pictures,Movies,Music,Download}/Albedo/）下的文件。"
                )
            proc = self._run_adb(["shell", f"rm -f -- {shlex.quote(remote_path)}"], timeout=6)
            if proc.returncode != 0:
                raise RuntimeError(f"删除失败: {(proc.stderr or proc.stdout).strip()}")
            return {"content": [{"type": "text", "text": f"已删除手机文件：{remote_path}"}]}

        raise RuntimeError(f"不支持的 file action: {action}（可选: push / pull / list / delete）")

    def _do_watch_sync(self, args: dict[str, Any]) -> dict[str, Any]:
        """Record synchronized screen video + Android internal audio, stitch a 3x4/4x3
        timestamped storyboard JPEG, and attach compressed MP3 audio for native listening.
        """
        self._ensure_connected_sync()
        self._ensure_awake_sync()
        pkg = self._guard_foreground_sync()

        seconds = max(5, min(90, int(args.get("seconds") or 30)))
        num_frames = max(4, min(16, int(args.get("frames") or 12)))
        include_audio = bool(args.get("include_audio", True))
        resume_before = bool(args.get("resume_before", True))
        pause_after = bool(args.get("pause_after", True))

        ffmpeg_bin = shutil.which("ffmpeg")
        if not ffmpeg_bin:
            raise RuntimeError("容器内未安装 ffmpeg，无法抽取视频帧与音频。")
        ffprobe_bin = shutil.which("ffprobe")
        scrcpy_bin = shutil.which("scrcpy")

        if resume_before:
            self._run_adb(["shell", "input", "keyevent", "126"], timeout=4)

        with tempfile.TemporaryDirectory(prefix="phone_watch_") as tmpdir:
            tmp = Path(tmpdir)
            rec_path = tmp / "watch.mkv"
            audio_captured = False
            capture_method = "scrcpy"

            def run_scrcpy(with_audio: bool) -> bool:
                if not scrcpy_bin:
                    return False
                if rec_path.exists():
                    rec_path.unlink()
                cmd = [
                    scrcpy_bin,
                    "--serial", self._serial,
                    "--no-window",
                    "--no-playback",
                    "--video-source=display",
                    "--max-size=1080",
                    "--max-fps=10",
                    "--video-bit-rate=2M",
                    f"--time-limit={seconds}",
                    f"--record={rec_path}",
                ]
                if with_audio:
                    cmd += ["--audio-source=output", "--audio-bit-rate=48K"]
                else:
                    cmd += ["--no-audio"]
                env = {
                    **os.environ,
                    "ADB": self._adb_bin,
                    "SDL_VIDEODRIVER": "dummy",
                    "SDL_AUDIODRIVER": "dummy",
                }
                try:
                    proc = subprocess.run(
                        cmd,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=seconds + 25,
                        env=env,
                    )
                    if rec_path.is_file() and rec_path.stat().st_size > 4096:
                        return True
                    log.warning("scrcpy (audio=%s) failed rc=%d: %s", with_audio, proc.returncode, (proc.stderr or proc.stdout)[-300:])
                except Exception as exc:
                    log.warning("scrcpy (audio=%s) exception: %s", with_audio, exc)
                return False

            ok = False
            if include_audio and run_scrcpy(with_audio=True):
                ok = True
                audio_captured = True
            elif run_scrcpy(with_audio=False):
                ok = True
                audio_captured = False

            if not ok:
                # Fallback to adb shell screenrecord (video-only)
                capture_method = "screenrecord"
                rec_path = tmp / "watch.mp4"
                remote_tmp = "/sdcard/Download/Albedo/_watch_tmp.mp4"
                self._run_adb(["shell", "mkdir", "-p", "/sdcard/Download/Albedo"], timeout=6)
                self._run_adb(
                    ["shell", "screenrecord", "--time-limit", str(seconds), "--bit-rate", "2000000", remote_tmp],
                    timeout=seconds + 15,
                )
                pull = self._run_adb(["pull", remote_tmp, str(rec_path)], timeout=30)
                self._run_adb(["shell", "rm", "-f", remote_tmp], timeout=6)
                if pull.returncode != 0 or not rec_path.is_file() or rec_path.stat().st_size < 4096:
                    raise RuntimeError("录屏失败，未能获取到有效视频片段。")

            if pause_after:
                # Freeze playback immediately after recording so nothing is missed while the LLM thinks.
                self._run_adb(["shell", "input", "keyevent", "127"], timeout=4)

            # Determine actual recorded duration via ffprobe
            duration = float(seconds)
            if ffprobe_bin:
                try:
                    pr = subprocess.run(
                        [
                            ffprobe_bin, "-v", "error",
                            "-show_entries", "format=duration",
                            "-of", "default=noprint_wrappers=1:nokey=1",
                            str(rec_path),
                        ],
                        capture_output=True, text=True, timeout=8,
                    )
                    val = float(pr.stdout.strip())
                    if val > 0.5:
                        duration = val
                except Exception:
                    pass

            # Extract evenly-spaced frames across [0.4s, duration - 0.3s]
            frame_imgs: list[tuple[float, Image.Image]] = []
            start_t = min(0.4, duration * 0.05)
            end_t = max(start_t + 0.1, duration - 0.3)
            timestamps = [
                start_t + (end_t - start_t) * (i / max(1, num_frames - 1))
                for i in range(num_frames)
            ]
            # Fast single-pass fps extraction into numbered PNGs
            fps = num_frames / max(1.0, duration)
            frame_pattern = str(tmp / "f_%03d.png")
            subprocess.run(
                [
                    ffmpeg_bin, "-y", "-v", "error",
                    "-i", str(rec_path),
                    "-vf", f"fps={fps:.4f}",
                    "-vframes", str(num_frames),
                    frame_pattern,
                ],
                capture_output=True, timeout=35,
            )
            extracted = sorted(tmp.glob("f_*.png"))
            if not extracted:
                raise RuntimeError("视频帧抽取失败（画面可能完全静止或被防录屏保护）。")
            for idx, fp in enumerate(extracted[:num_frames]):
                ts = timestamps[idx] if idx < len(timestamps) else duration * (idx / max(1, len(extracted)))
                with Image.open(fp) as im:
                    frame_imgs.append((ts, im.copy()))

            crop_box = detect_video_player_crop(frame_imgs)
            cropped_note = ""
            if crop_box is not None:
                frame_imgs = [(ts, im.crop(crop_box)) for ts, im in frame_imgs]
                cropped_note = " | 已自动裁切放大播放画面"

            snap_rel = save_watch_snapshot(frame_imgs[len(frame_imgs) // 2][1])
            jpeg_bytes, cols, rows = build_storyboard_jpeg(frame_imgs)

            audio_bytes: bytes | None = None
            if include_audio and audio_captured:
                mp3_path = tmp / "watch.mp3"
                ar = subprocess.run(
                    [
                        ffmpeg_bin, "-y", "-v", "error",
                        "-i", str(rec_path),
                        "-vn", "-ac", "1", "-ar", "16000", "-b:a", "16k",
                        str(mp3_path),
                    ],
                    capture_output=True, timeout=30,
                )
                if ar.returncode == 0 and mp3_path.is_file() and mp3_path.stat().st_size > 1024:
                    audio_bytes = mp3_path.read_bytes()

        self._last_verified_ok = time.monotonic()
        alias = REVERSE_APP_ALIASES.get(pkg, "")
        app_disp = f"{alias} ({pkg})" if alias else (pkg or "unknown")
        audio_note = (
            f"已附带 {duration:.1f} 秒同步原声音频（{len(audio_bytes) // 1024} KB MP3，可直接聆听台词、语气、BGM 与音效）"
            if audio_bytes
            else "本次未捕获到音频（可能处于静音或当前应用限制内录），请结合画面字幕查看"
        )
        pause_note = (
            "已自动暂停（若视频还没看完，继续调 watch 即可无缝接看下一段；若拿到了视频链接/BV号，用 watch_video 可几秒一次看完完整全片）。"
            if pause_after
            else "播放保持进行中。"
        )
        snap_line = f"\n单帧清晰截图（发群分享用这张）: {snap_rel}" if snap_rel else ""
        text = (
            f"已连续观看手机画面 {duration:.1f} 秒（应用: {app_disp} | 采集: {capture_method} | "
            f"故事板: {cols}x{rows} 共 {len(frame_imgs)} 帧{cropped_note}，每格左上角标有 #序号 与时间点）。\n"
            f"声音：{audio_note}。\n"
            f"状态：{pause_note}{snap_line}"
        )
        content: list[dict[str, Any]] = [
            {"type": "text", "text": text},
            {
                "type": "image",
                "data": base64.b64encode(jpeg_bytes).decode("ascii"),
                "mimeType": "image/jpeg",
                "annotations": {"audience": ["assistant"]},
            },
        ]
        if audio_bytes:
            content.append({
                "type": "audio",
                "data": base64.b64encode(audio_bytes).decode("ascii"),
                "mimeType": "audio/mpeg",
            })
        return {"content": content}

    def _call_tool_sync(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        self._last_activity = time.monotonic()

        if name == "screen":
            return self._capture_screen_sync(
                include_image=bool(args.get("include_image", True)),
                max_refs=int(args.get("max_refs") or 80),
            )
        if name == "tap":
            self._do_tap_sync(args)
            wait_ms = max(0, min(5000, int(args.get("wait_ms") if args.get("wait_ms") is not None else 350)))
            if wait_ms > 0:
                time.sleep(wait_ms / 1000.0)
            inc = args.get("include_image")
            return self._capture_screen_sync(include_image=None if inc is None else bool(inc), skip_prechecks=True)
        if name == "swipe":
            self._do_swipe_sync(args)
            wait_ms = max(0, min(4000, int(args.get("wait_ms") if args.get("wait_ms") is not None else 350)))
            if wait_ms > 0:
                time.sleep(wait_ms / 1000.0)
            inc = args.get("include_image")
            return self._capture_screen_sync(include_image=None if inc is None else bool(inc), skip_prechecks=True)
        if name == "type":
            self._do_type_sync(args)
            time.sleep(0.25)
            inc = args.get("include_image")
            return self._capture_screen_sync(include_image=None if inc is None else bool(inc), skip_prechecks=True)
        if name == "key":
            msg = self._do_key_sync(args)
            if str(args.get("name") or "").strip().lower() == "sleep":
                return {"content": [{"type": "text", "text": msg}]}
            time.sleep(0.3)
            inc = args.get("include_image")
            return self._capture_screen_sync(include_image=False if inc is None else bool(inc), skip_prechecks=True)
        if name == "app":
            return self._do_app_sync(args)
        if name == "notifications":
            return self._do_notifications_sync(args)
        if name == "file":
            return self._do_file_sync(args)
        if name == "watch":
            return self._do_watch_sync(args)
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
                    lbl = step.get("text") or step.get("contains") or step.get("ref") or "xy"
                    step_log.append(f"#{idx} tap({lbl})")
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
                    ms = max(50, min(5000, int(step.get("ms") or 400)))
                    time.sleep(ms / 1000.0)
                    step_log.append(f"#{idx} wait({ms}ms)")
                else:
                    raise RuntimeError(f"batch 第 {idx} 步不支持的 action: {act}")
                if act != "wait":
                    time.sleep(0.15)
            inc = args.get("include_image")
            res = self._capture_screen_sync(include_image=None if inc is None else bool(inc), skip_prechecks=True)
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
                    "text": "通知栏和手机文件互传涉及隐私，群聊中仅临雀本人或月白自主空闲时可使用。",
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
        "description": "点击或长按手机控件（支持 ref 编号、按钮文字 text / contains 动态等待匹配，或坐标 x, y）。为提速默认只返回轻量控件树；需要看图或截屏发群时再传 include_image=true",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ref": {"type": "string", "description": "控件编号，如 e5"},
                "text": {"type": "string", "description": "按精确文字或无障碍描述查找并点击（支持等待新页面按钮出现）"},
                "contains": {"type": "string", "description": "按包含的部分文字查找并点击"},
                "timeout_ms": {"type": "integer", "description": "使用 text/contains 时的最大等待毫秒数（默认 2500）"},
                "x": {"type": "integer", "description": "可选：屏幕绝对横坐标"},
                "y": {"type": "integer", "description": "可选：屏幕绝对纵坐标"},
                "long_press": {"type": "boolean", "description": "是否长按（默认 false）"},
                "wait_ms": {"type": "integer", "description": "点击后等待毫秒数（默认 350）"},
                "include_image": {"type": "boolean", "description": "是否附带截屏（默认按需：文字控件充足时省去截屏以提速，传 true 强制带图）"},
            },
        },
    },
    {
        "name": "swipe",
        "description": "在手机屏幕上滑动（刷信息流、翻短视频、下拉刷新等），完成后返回最新控件树（需要看封面图时传 include_image=true）",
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
                "wait_ms": {"type": "integer", "description": "滑动后等待毫秒数（默认 350）"},
                "include_image": {"type": "boolean", "description": "是否附带截屏（默认 false；刷图文/视频需要看画面时传 true）"},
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
                "include_image": {"type": "boolean", "description": "是否附带截屏（默认 false）"},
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
        "description": "查看已安装应用、打开/关闭指定应用，或查看当前前台应用（支持 B站/小红书/微博/知乎/应用商店 等中文名或包名）",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "open", "stop", "current"], "description": "操作类型"},
                "query": {"type": "string", "description": "open / stop 时的应用名或包名"},
                "include_image": {"type": "boolean", "description": "open 后是否附带截屏（默认按需）"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "batch",
        "description": "多步操作链：一次按顺序执行最多 15 步手机操作，支持按文字(text/contains)动态点弹窗或下一题（如 tap(ref='e3') -> tap(text='确定') -> tap(text='下一题')），极大提速并省步数",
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
                            "text": {"type": "string", "description": "tap 时为目标按钮精确文字；type 时为要输入的文本"},
                            "contains": {"type": "string", "description": "tap 时按包含文字匹配按钮"},
                            "timeout_ms": {"type": "integer"},
                            "x": {"type": "integer"},
                            "y": {"type": "integer"},
                            "long_press": {"type": "boolean"},
                            "direction": {"type": "string", "enum": ["up", "down", "left", "right"]},
                            "distance": {"type": "number"},
                            "duration_ms": {"type": "integer"},
                            "clear": {"type": "boolean"},
                            "enter": {"type": "boolean"},
                            "name": {"type": "string"},
                            "ms": {"type": "integer"},
                        },
                        "required": ["action"],
                    },
                },
                "include_image": {"type": "boolean", "description": "最后是否附带截屏（默认按需；需看结果图时传 true）"},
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
    {
        "name": "file",
        "description": "在你的家目录 (~/) 与手机 /sdcard/ 之间双向传文件、列目录或清理专属目录文件。push 图片/音视频会自动刷新手机相册媒体库（换头像/发动态直接 1 秒传图，无需搭 HTTP 服务）；pull 拉回的文件保存在 ~/phone_files/ 可直接 read_image 或 send_message 发群",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["push", "pull", "list", "delete"], "description": "操作类型：push(家目录->手机) / pull(手机->家目录) / list(列手机目录) / delete(删 Albedo 专属目录文件)"},
                "local_path": {"type": "string", "description": "push 时的本地源文件（支持 ~/... 或 assets/portraits/...）；pull 时的本地目标路径（留空默认 ~/phone_files/<文件名>）"},
                "remote_path": {"type": "string", "description": "手机端 /sdcard/... 路径（push 留空按类型自动放到 /sdcard/Pictures|Movies|Music|Download/Albedo/；list 留空默认 /sdcard/Pictures/Albedo）"},
                "limit": {"type": "integer", "description": "list 时最多列出条数（默认 30）"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "watch",
        "description": "真正「看+听」手机正在播放的视频（B站/抖音/快手/小红书等）：默认连续观看 30 秒，录制前自动继续播放、录完自动暂停（连续调 watch 可无缝接看下一段），竖屏非全屏播放器会自动裁切放大播放画面；返回供你自己内部看的故事板图+同步原声，并另存一张干净的单帧截图方便发群分享",
        "inputSchema": {
            "type": "object",
            "properties": {
                "seconds": {"type": "integer", "description": "连续观看录制秒数，5~90（默认 30；短片可直接传 45~90 一次看完）"},
                "frames": {"type": "integer", "description": "故事板抽帧数量，4~16（默认 12）"},
                "include_audio": {"type": "boolean", "description": "是否附带手机内录原声音频（默认 true）"},
                "pause_after": {"type": "boolean", "description": "录完后是否自动暂停播放，防止思考时错过后续内容（默认 true；看直播时可传 false）"},
                "resume_before": {"type": "boolean", "description": "开录前是否自动发送继续播放键无缝续看（默认 true）"},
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
        is_master = (request.headers.get("x-albedo-master") or "").strip().lower() in ("1", "true", "yes")
        channel = (request.headers.get("x-albedo-channel") or "").strip()
        trace_id = (request.headers.get("x-albedo-trace-id") or "").strip()
        t0 = time.monotonic()
        try:
            result = await session.call_tool(name, args, is_master=is_master, channel=channel)
            is_err = bool(isinstance(result, dict) and result.get("isError"))
            log.info(
                "audit mcp_tool tool=%s trace_id=%s channel=%s master=%s status=%s elapsed_ms=%d",
                name, trace_id, channel, is_master, "error" if is_err else "ok", int((time.monotonic() - t0) * 1000),
            )
            return JSONResponse({"jsonrpc": "2.0", "id": req_id, "result": result})
        except Exception as exc:
            log.warning(
                "audit mcp_tool tool=%s trace_id=%s channel=%s master=%s status=error elapsed_ms=%d err=%s",
                name, trace_id, channel, is_master, int((time.monotonic() - t0) * 1000), exc,
            )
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
