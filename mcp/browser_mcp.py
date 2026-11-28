#!/usr/bin/env python3
"""Lightweight, isolated Browser Use MCP server for Albedo.

Speaks MCP JSON-RPC 2.0 over Streamable HTTP (POST /mcp) using Playwright Chromium.
Features:
  - Interactive ref-based DOM snapshot ([e1], [e2], ...) + clean readable text
  - Persistent Chromium profile (survives container restarts)
  - Auto idle shutdown (frees RAM when unused, transparently relaunches on next call)
  - Automatic tab tracking (including target=_blank popups)
  - Standard MCP image content block for screenshots (JPEG for lean vision tokens)
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import ipaddress
import logging
import os
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import uvicorn
from playwright.async_api import BrowserContext, Page, Playwright, async_playwright
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [browser-mcp] %(message)s",
)
log = logging.getLogger("browser-mcp")

HOST = os.environ.get("BROWSER_MCP_HOST", "127.0.0.1")
PORT = int(os.environ.get("BROWSER_MCP_PORT", "8931"))
PROFILE_DIR = Path(os.environ.get("BROWSER_PROFILE_DIR", "/data/browser_profile"))
VIEWPORT_W = int(os.environ.get("BROWSER_VIEWPORT_WIDTH", "1280"))
VIEWPORT_H = int(os.environ.get("BROWSER_VIEWPORT_HEIGHT", "800"))
IDLE_CLOSE_SEC = int(os.environ.get("BROWSER_IDLE_CLOSE_SECONDS", "900"))

SNAPSHOT_JS = r"""(maxRefs) => {
  const prev = document.querySelectorAll('[data-albedo-ref]');
  for (const el of prev) el.removeAttribute('data-albedo-ref');

  const vh = window.innerHeight || 800;
  const vw = window.innerWidth || 1280;
  const isVisible = (el) => {
    const style = window.getComputedStyle(el);
    if (!style || style.display === 'none' || style.visibility === 'hidden' || parseFloat(style.opacity) === 0) return false;
    const rect = el.getBoundingClientRect();
    if (rect.width < 2 || rect.height < 2) return false;
    if (rect.bottom < -vh * 0.5 || rect.top > vh * 2.5) return false;
    if (rect.right < 0 || rect.left > vw * 1.5) return false;
    return true;
  };

  const selector = [
    'a[href]', 'button', 'input:not([type="hidden"])', 'textarea', 'select',
    '[role="button"]', '[role="link"]', '[role="tab"]', '[role="menuitem"]',
    '[role="textbox"]', '[role="searchbox"]', '[contenteditable="true"]'
  ].join(',');

  const refs = [];
  const seen = new Set();
  const candidates = Array.from(document.querySelectorAll(selector));
  for (const el of candidates) {
    if (refs.length >= maxRefs) break;
    if (!isVisible(el)) continue;
    const tag = el.tagName.toLowerCase();
    const role = (el.getAttribute('role') || '').toLowerCase();
    const inputType = (el.getAttribute('type') || '').toLowerCase();
    let label = (
      el.getAttribute('aria-label') ||
      el.getAttribute('title') ||
      el.getAttribute('placeholder') ||
      el.innerText ||
      el.textContent ||
      el.value ||
      ''
    ).replace(/\s+/g, ' ').trim();
    if (!label && tag === 'a') {
      const img = el.querySelector('img[alt]');
      if (img) label = (img.getAttribute('alt') || '').trim();
    }
    if (!label && !['input', 'textarea', 'select'].includes(tag)) continue;
    if (label.length > 72) label = label.slice(0, 72) + '…';

    const href = tag === 'a' ? (el.getAttribute('href') || '') : '';
    const key = `${tag}|${role}|${label}|${href}`;
    if (seen.has(key) && tag === 'a') continue;
    seen.add(key);

    const refId = `e${refs.length + 1}`;
    el.setAttribute('data-albedo-ref', refId);

    let kind = role || tag;
    if (tag === 'input' && inputType) kind = `input:${inputType}`;
    let extra = '';
    if (tag === 'a' && href && !href.startsWith('javascript:') && !href.startsWith('#')) {
      extra = href.length > 80 ? ` -> ${href.slice(0, 80)}…` : ` -> ${href}`;
    } else if ((tag === 'input' || tag === 'textarea') && el.value) {
      const val = String(el.value).slice(0, 40);
      extra = ` (当前值: ${val})`;
    }
    refs.push(`[${refId}] <${kind}> ${label || '(未命名输入)'}${extra}`);
  }

  const rawText = (document.body && document.body.innerText) ? document.body.innerText : '';
  const cleanLines = rawText
    .split('\n')
    .map(l => l.replace(/\s+/g, ' ').trim())
    .filter(l => l.length > 0);
  const deduped = [];
  for (const line of cleanLines) {
    if (deduped.length === 0 || deduped[deduped.length - 1] !== line) {
      deduped.push(line);
    }
  }
  return {
    title: document.title || '',
    url: location.href,
    scrollY: Math.round(window.scrollY || 0),
    scrollHeight: Math.round((document.documentElement && document.documentElement.scrollHeight) || 0),
    viewportHeight: vh,
    text: deduped.join('\n'),
    refs,
  };
}"""


def validate_url(raw: str) -> str:
    u = raw.strip()
    if not u:
        raise ValueError("url 不能为空")
    if not u.startswith(("http://", "https://")):
        u = "https://" + u
    parsed = urlparse(u)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"不支持的 URL: {raw}")
    host = parsed.hostname.lower()
    if host in ("169.254.169.254", "metadata.google.internal"):
        raise ValueError("禁止访问云元数据地址")
    with contextlib.suppress(ValueError):
        ip = ipaddress.ip_address(host)
        if ip.is_link_local:
            raise ValueError("禁止访问链路本地地址")
    return u


class BrowserSession:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._pw: Playwright | None = None
        self._ctx: BrowserContext | None = None
        self._page: Page | None = None
        self._last_used: float = 0.0

    async def _ensure_page(self) -> Page:
        self._last_used = time.monotonic()
        if self._ctx is not None:
            try:
                pages = self._ctx.pages
                if self._page is not None and not self._page.is_closed():
                    return self._page
                if pages:
                    self._page = pages[-1]
                    return self._page
                self._page = await self._ctx.new_page()
                return self._page
            except Exception:
                log.warning("browser context unhealthy, relaunching")
                await self._close_locked()

        PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        # Clear stale Chromium SingletonLock left by an unclean container kill
        for lock_name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
            lp = PROFILE_DIR / lock_name
            if lp.exists() or lp.is_symlink():
                with contextlib.suppress(OSError):
                    lp.unlink()

        self._pw = await async_playwright().start()
        self._ctx = await self._pw.chromium.launch_persistent_context(
            str(PROFILE_DIR),
            headless=True,
            viewport={"width": VIEWPORT_W, "height": VIEWPORT_H},
            locale="zh-CN",
            timezone_id="Asia/Shanghai",
            args=[
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--disable-blink-features=AutomationControlled",
            ],
        )
        self._ctx.set_default_timeout(20_000)

        def _on_new_page(p: Page) -> None:
            self._page = p

        self._ctx.on("page", _on_new_page)
        self._page = self._ctx.pages[0] if self._ctx.pages else await self._ctx.new_page()
        log.info("chromium persistent context launched profile=%s", PROFILE_DIR)
        return self._page

    async def _close_locked(self) -> None:
        if self._ctx is not None:
            with contextlib.suppress(Exception):
                await self._ctx.close()
        if self._pw is not None:
            with contextlib.suppress(Exception):
                await self._pw.stop()
        self._ctx = None
        self._pw = None
        self._page = None

    async def close(self) -> None:
        async with self._lock:
            await self._close_locked()

    async def idle_reaper(self) -> None:
        if IDLE_CLOSE_SEC <= 0:
            return
        while True:
            await asyncio.sleep(60)
            async with self._lock:
                if self._ctx is not None and (time.monotonic() - self._last_used) >= IDLE_CLOSE_SEC:
                    log.info("closing idle chromium after %ds", IDLE_CLOSE_SEC)
                    await self._close_locked()

    async def _format_snapshot(self, page: Page, max_chars: int = 3800) -> str:
        max_chars = max(500, min(12000, max_chars))
        try:
            data = await page.evaluate(SNAPSHOT_JS, 60)
        except Exception as exc:
            return f"标题: {await page.title()}\nURL: {page.url}\n(读取页面快照失败: {exc})"

        text = str(data.get("text") or "")
        if len(text) > max_chars:
            text = text[:max_chars] + "\n...(正文已截断，可用 scroll 往下翻看更多)"
        refs = data.get("refs") or []
        scroll_y = data.get("scrollY", 0)
        scroll_h = data.get("scrollHeight", 0)
        vh = data.get("viewportHeight", VIEWPORT_H)
        tabs_count = len(self._ctx.pages) if self._ctx else 1

        lines = [
            f"标题: {data.get('title') or '(无标题)'}",
            f"URL: {data.get('url') or page.url}",
            f"滚动位置: {scroll_y}/{scroll_h}px (视口高 {vh}px) | 标签页数: {tabs_count}",
            "",
            "--- 页面正文 ---",
            text or "(页面暂无可读正文)",
        ]
        if refs:
            lines.extend(["", "--- 可交互元素（可用 ref 点击/输入）---", *refs])
        return "\n".join(lines)

    async def _resolve_locator(self, page: Page, ref: str, selector: str):
        ref = (ref or "").strip().lstrip("[").rstrip("]")
        selector = (selector or "").strip()
        if ref:
            loc = page.locator(f'[data-albedo-ref="{ref}"]').first
            if await loc.count() == 0:
                raise ValueError(f"找不到元素 [{ref}]，请先调用 snapshot 刷新元素编号")
            return loc
        if selector:
            return page.locator(selector).first
        raise ValueError("必须提供 ref（如 e3）或 selector")

    async def call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        async with self._lock:
            self._last_used = time.monotonic()
            page = await self._ensure_page()

            if name == "open":
                url = validate_url(str(args.get("url") or ""))
                if args.get("new_tab") and self._ctx is not None:
                    page = await self._ctx.new_page()
                    self._page = page
                await page.goto(url, wait_until="domcontentloaded", timeout=25_000)
                with contextlib.suppress(Exception):
                    await page.wait_for_load_state("networkidle", timeout=4_000)
                snap = await self._format_snapshot(page)
                return {"content": [{"type": "text", "text": snap}]}

            if name == "snapshot":
                max_chars = int(args.get("max_chars") or 3800)
                snap = await self._format_snapshot(page, max_chars=max_chars)
                return {"content": [{"type": "text", "text": snap}]}

            if name == "click":
                loc = await self._resolve_locator(page, str(args.get("ref") or ""), str(args.get("selector") or ""))
                prev_pages = len(self._ctx.pages) if self._ctx else 1
                await loc.click(timeout=12_000)
                await asyncio.sleep(0.9)
                if self._ctx and len(self._ctx.pages) > prev_pages:
                    self._page = self._ctx.pages[-1]
                    page = self._page
                with contextlib.suppress(Exception):
                    await page.wait_for_load_state("domcontentloaded", timeout=6_000)
                snap = await self._format_snapshot(page)
                return {"content": [{"type": "text", "text": snap}]}

            if name == "type":
                text = str(args.get("text") or "")
                loc = await self._resolve_locator(page, str(args.get("ref") or ""), str(args.get("selector") or ""))
                clear = args.get("clear", True)
                if clear:
                    await loc.fill(text, timeout=12_000)
                else:
                    await loc.click(timeout=12_000)
                    await loc.type(text, delay=20)
                if args.get("submit"):
                    await loc.press("Enter")
                    await asyncio.sleep(1.0)
                    with contextlib.suppress(Exception):
                        await page.wait_for_load_state("domcontentloaded", timeout=6_000)
                snap = await self._format_snapshot(page)
                return {"content": [{"type": "text", "text": snap}]}

            if name == "scroll":
                direction = str(args.get("direction") or "down").lower().strip()
                amount = int(args.get("amount") or 650)
                if direction == "top":
                    await page.evaluate("window.scrollTo(0, 0)")
                elif direction == "bottom":
                    await page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
                elif direction == "up":
                    await page.evaluate("(dy) => window.scrollBy(0, -dy)", amount)
                else:
                    await page.evaluate("(dy) => window.scrollBy(0, dy)", amount)
                await asyncio.sleep(0.4)
                snap = await self._format_snapshot(page)
                return {"content": [{"type": "text", "text": snap}]}

            if name == "back":
                await page.go_back(wait_until="domcontentloaded", timeout=15_000)
                await asyncio.sleep(0.4)
                snap = await self._format_snapshot(page)
                return {"content": [{"type": "text", "text": snap}]}

            if name == "tabs":
                action = str(args.get("action") or "list").lower().strip()
                pages = self._ctx.pages if self._ctx else []
                if action == "switch":
                    idx = int(args.get("index", -1))
                    if idx < 0 or idx >= len(pages):
                        raise ValueError(f"标签页索引越界: {idx}（当前共 {len(pages)} 个）")
                    self._page = pages[idx]
                    await self._page.bring_to_front()
                    snap = await self._format_snapshot(self._page)
                    return {"content": [{"type": "text", "text": snap}]}
                if action == "close":
                    idx = int(args.get("index", len(pages) - 1))
                    if 0 <= idx < len(pages):
                        await pages[idx].close()
                    remaining = self._ctx.pages if self._ctx else []
                    self._page = remaining[-1] if remaining else None
                    return {"content": [{"type": "text", "text": f"已关闭标签页，当前剩余 {len(remaining)} 个。"}]}
                lines = []
                for i, p in enumerate(pages):
                    mark = "*" if p == self._page else " "
                    title = ""
                    with contextlib.suppress(Exception):
                        title = await p.title()
                    lines.append(f"{mark} [{i}] {title or '(无标题)'} — {p.url}")
                return {"content": [{"type": "text", "text": "\n".join(lines) or "当前没有打开的标签页"}]}

            if name == "screenshot":
                full_page = bool(args.get("full_page", False))
                raw = await page.screenshot(type="jpeg", quality=82, full_page=full_page)
                title = ""
                with contextlib.suppress(Exception):
                    title = await page.title()
                return {
                    "content": [
                        {"type": "text", "text": f"已截取页面画面：{title or '(无标题)'} ({page.url})"},
                        {"type": "image", "mimeType": "image/jpeg", "data": base64.b64encode(raw).decode("ascii")},
                    ]
                }

            raise ValueError(f"未知工具: {name}")


TOOLS = [
    {
        "name": "open",
        "description": "用真实浏览器打开一个网页（支持 JS 动态渲染站点），返回页面正文摘要与可交互元素编号 [e1], [e2]...",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "要打开的 http(s) 网址"},
                "new_tab": {"type": "boolean", "description": "是否在新标签页打开（默认 false）"},
            },
            "required": ["url"],
        },
    },
    {
        "name": "snapshot",
        "description": "重新读取当前浏览器页面的正文文本与可交互元素编号 [eN]（适合动态加载后刷新查看）",
        "inputSchema": {
            "type": "object",
            "properties": {
                "max_chars": {"type": "integer", "description": "正文最大字符数（默认 3800，最大 12000）"},
            },
        },
    },
    {
        "name": "click",
        "description": "点击页面上的链接、按钮或标签页（优先填 snapshot 返回的 ref，如 e5；也可填 CSS selector）",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ref": {"type": "string", "description": "元素编号，如 e5"},
                "selector": {"type": "string", "description": "可选：CSS 选择器"},
            },
        },
    },
    {
        "name": "type",
        "description": "在输入框或搜索框中输入文字，可选自动按回车提交",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ref": {"type": "string", "description": "输入框元素编号，如 e3"},
                "selector": {"type": "string", "description": "可选：CSS 选择器"},
                "text": {"type": "string", "description": "要输入的文本"},
                "submit": {"type": "boolean", "description": "输入后是否按回车提交（默认 false）"},
                "clear": {"type": "boolean", "description": "输入前是否先清空原内容（默认 true）"},
            },
            "required": ["text"],
        },
    },
    {
        "name": "scroll",
        "description": "上下滚动当前网页，查看折叠或下方的内容",
        "inputSchema": {
            "type": "object",
            "properties": {
                "direction": {"type": "string", "enum": ["down", "up", "top", "bottom"], "description": "滚动方向（默认 down）"},
                "amount": {"type": "integer", "description": "滚动像素高度（默认 650）"},
            },
        },
    },
    {
        "name": "back",
        "description": "浏览器后退到上一页",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "tabs",
        "description": "查看、切换或关闭当前打开的浏览器标签页",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "switch", "close"], "description": "操作类型（默认 list）"},
                "index": {"type": "integer", "description": "switch 或 close 时的标签页序号"},
            },
        },
    },
    {
        "name": "screenshot",
        "description": "截取当前网页画面（返回图片供你直接查看，同时自动保存到 ~/mcp_media/，如需分享到 QQ 可直接传给 send_message）",
        "inputSchema": {
            "type": "object",
            "properties": {
                "full_page": {"type": "boolean", "description": "是否截整页长图（默认 false，仅截当前视口）"},
            },
        },
    },
]

session = BrowserSession()
reaper_task: asyncio.Task[None] | None = None


async def handle_mcp(request: Request) -> JSONResponse:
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
                "serverInfo": {"name": "albedo-browser-mcp", "version": "0.1.0"},
            },
        })

    if method == "tools/list":
        return JSONResponse({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})

    if method == "tools/call":
        name = str(params.get("name") or "")
        args = params.get("arguments") or {}
        try:
            result = await session.call_tool(name, args)
            return JSONResponse({"jsonrpc": "2.0", "id": req_id, "result": result})
        except Exception as exc:
            log.warning("tool %s failed: %s", name, exc)
            return JSONResponse({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "isError": True,
                    "content": [{"type": "text", "text": f"浏览器操作失败: {exc}"}],
                },
            })

    return JSONResponse({
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"method not found: {method}"},
    })


async def handle_health(_request: Request) -> JSONResponse:
    return JSONResponse({"ok": True, "service": "albedo-browser-mcp"})


@contextlib.asynccontextmanager
async def lifespan(_app: Starlette):
    global reaper_task
    reaper_task = asyncio.create_task(session.idle_reaper())
    try:
        yield
    finally:
        if reaper_task:
            reaper_task.cancel()
        await session.close()


app = Starlette(
    routes=[
        Route("/mcp", handle_mcp, methods=["POST"]),
        Route("/health", handle_health, methods=["GET"]),
    ],
    lifespan=lifespan,
)

if __name__ == "__main__":
    uvicorn.run(app, host=HOST, port=PORT, log_level="info")
