"""Warm Playwright Chromium HTML-to-PNG renderer with idle auto-close and content-hash disk cache.

Falls back cleanly (returning None) when Playwright/Chromium is unavailable in offline test environments.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import re
import time
from pathlib import Path
from typing import Any

log = logging.getLogger("gacha-renderer.browser")

IDLE_CLOSE_SECONDS = max(300, int(os.environ.get("GACHA_RENDERER_IDLE_SECONDS", "21600")))
POOL_CONCURRENCY = max(1, min(6, int(os.environ.get("GACHA_RENDERER_CONCURRENCY", "3"))))
MAX_CACHE_FILES = 800
_VIRTUAL_ORIGIN = "http://gacha.local"
_SHELL_URL = f"{_VIRTUAL_ORIGIN}/shell"
_ASSET_DIRS = (
    Path(__file__).resolve().parent.parent / "assets",
    Path("/app/sirius_pulse/tools/builtin/_internal/assets"),
)
_FONT_BYTES_CACHE: dict[str, bytes] = {}
_STYLE_TAG_RE = re.compile(r"<style[^>]*>(.*?)</style>", re.I | re.S)
_BODY_TAG_RE = re.compile(r"<body[^>]*>(.*?)</body>", re.I | re.S)
_FONT_FACE_RE = re.compile(r"@font-face\s*\{[^}]*\}", re.I | re.S)


def _load_asset_bytes(name: str) -> bytes | None:
    safe = Path(name).name
    if not safe or safe != name:
        return None
    cached = _FONT_BYTES_CACHE.get(safe)
    if cached is not None:
        return cached
    for base in _ASSET_DIRS:
        p = base / safe
        if p.is_file():
            data = p.read_bytes()
            _FONT_BYTES_CACHE[safe] = data
            return data
    return None


def _build_shell_html() -> str:
    rules: list[str] = []
    if _load_asset_bytes("LXGWWenKai-Medium.ttf") is not None:
        rules.append(
            "@font-face { font-family: 'GachaWenKai'; "
            "src: local('LXGW WenKai Medium'), local('LXGW WenKai'), local('LXGWWenKai-Medium'), "
            "url('http://gacha.local/assets/LXGWWenKai-Medium.ttf') format('truetype'); "
            "font-weight: 400 700; font-display: block; }"
        )
    if _load_asset_bytes("ZCOOLKuaiLe-Regular.ttf") is not None:
        rules.append(
            "@font-face { font-family: 'GachaCute'; "
            "src: local('ZCOOL KuaiLe Regular'), local('ZCOOL KuaiLe'), local('ZCOOLKuaiLe-Regular'), "
            "url('http://gacha.local/assets/ZCOOLKuaiLe-Regular.ttf') format('truetype'); "
            "font-weight: 400; font-display: block; }"
        )
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<style id='gacha-fonts'>{' '.join(rules)}</style>"
        "<style id='gacha-dynamic-css'></style>"
        "</head><body></body></html>"
    )


def _extract_style_and_body(html: str) -> tuple[str, str] | None:
    m_body = _BODY_TAG_RE.search(html)
    if not m_body:
        return None
    styles = _STYLE_TAG_RE.findall(html)
    css = "\n".join(_FONT_FACE_RE.sub("", s) for s in styles)
    return css, m_body.group(1)


class BrowserRenderer:
    """Manages a warm headless Chromium instance with a bounded multi-page pool for fast parallel rendering."""

    def __init__(
        self,
        *,
        idle_seconds: int = IDLE_CLOSE_SECONDS,
        concurrency: int = POOL_CONCURRENCY,
    ) -> None:
        self._idle_seconds = idle_seconds
        self._concurrency = max(1, int(concurrency))
        self._loop: asyncio.AbstractEventLoop | None = None
        self._init_lock: asyncio.Lock | None = None
        self._sem: asyncio.Semaphore | None = None
        self._pw: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._free_pages: list[Any] = []
        self._active_renders: int = 0
        self._last_used: float = 0.0
        self._reaper_task: asyncio.Task[None] | None = None
        self._unavailable: bool = False

    def _ensure_sync_primitives(self) -> tuple[asyncio.Lock, asyncio.Semaphore]:
        cur_loop = asyncio.get_running_loop()
        if self._loop is not cur_loop or self._init_lock is None or self._sem is None:
            self._loop = cur_loop
            self._init_lock = asyncio.Lock()
            self._sem = asyncio.Semaphore(self._concurrency)
            self._free_pages = []
            self._active_renders = 0
            self._reaper_task = None
        return self._init_lock, self._sem

    async def _create_warm_page(self) -> Any:
        page = await self._context.new_page()
        await page.goto(_SHELL_URL, wait_until="load", timeout=20000)
        with contextlib.suppress(Exception):
            await page.evaluate(
                """async () => {
                    if (!document.fonts) return;
                    await Promise.all([
                        document.fonts.load("500 24px GachaWenKai"),
                        document.fonts.load("400 24px GachaCute"),
                    ]);
                    await document.fonts.ready;
                }"""
            )
        return page

    async def _ensure_browser_locked(self, *, scale: int = 2) -> bool:
        if self._unavailable:
            return False
        if self._browser is not None and self._context is not None:
            try:
                if self._browser.is_connected():
                    return True
            except Exception:
                pass
            await self._close_locked()

        try:
            from playwright.async_api import async_playwright
        except Exception as exc:
            log.info("Playwright unavailable (%s); using Pillow fallback", exc)
            self._unavailable = True
            return False

        try:
            self._pw = await async_playwright().start()
            self._browser = await self._pw.chromium.launch(
                headless=True,
                args=[
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                    "--disable-gpu",
                    "--font-render-hinting=none",
                ],
            )
            self._context = await self._browser.new_context(
                viewport={"width": 640, "height": 960},
                device_scale_factor=scale,
            )

            async def _route_handler(route: Any) -> None:
                url = str(route.request.url or "")
                if url == _SHELL_URL:
                    await route.fulfill(
                        status=200,
                        content_type="text/html; charset=utf-8",
                        body=_build_shell_html(),
                    )
                    return
                prefix = f"{_VIRTUAL_ORIGIN}/assets/"
                if url.startswith(prefix):
                    fname = url[len(prefix) :].split("?", 1)[0]
                    data = _load_asset_bytes(fname)
                    if data is not None:
                        ctype = "font/ttf" if fname.lower().endswith(".ttf") else "application/octet-stream"
                        await route.fulfill(
                            status=200,
                            content_type=ctype,
                            headers={"Cache-Control": "public, max-age=31536000, immutable"},
                            body=data,
                        )
                        return
                    await route.fulfill(status=404, body="")
                    return
                await route.abort()

            await self._context.route(f"{_VIRTUAL_ORIGIN}/**", _route_handler)
            self._free_pages = []
            self._last_used = time.monotonic()
            if self._reaper_task is None or self._reaper_task.done():
                self._reaper_task = asyncio.create_task(self._idle_reaper())
            return True
        except Exception as exc:
            log.warning("Chromium launch failed (%s); falling back to Pillow", exc)
            await self._close_locked()
            self._unavailable = True
            return False

    async def _acquire_page(self, *, scale: int = 2) -> Any:
        init_lock, _ = self._ensure_sync_primitives()
        async with init_lock:
            ok = await self._ensure_browser_locked(scale=scale)
            if not ok:
                return None
            while self._free_pages:
                p = self._free_pages.pop()
                try:
                    if not p.is_closed():
                        return p
                except Exception:
                    pass
            try:
                return await self._create_warm_page()
            except Exception as exc:
                log.warning("Failed to create warm Chromium page (%s); resetting browser", exc)
                await self._close_locked()
                return None

    async def _release_page(self, page: Any, *, broken: bool = False) -> None:
        init_lock, _ = self._ensure_sync_primitives()
        async with init_lock:
            if broken:
                with contextlib.suppress(Exception):
                    await page.close()
                if self._browser is not None:
                    try:
                        if not self._browser.is_connected():
                            await self._close_locked()
                    except Exception:
                        await self._close_locked()
                return
            try:
                if not page.is_closed() and len(self._free_pages) < self._concurrency:
                    self._free_pages.append(page)
                    self._last_used = time.monotonic()
                    return
            except Exception:
                pass
            with contextlib.suppress(Exception):
                await page.close()

    async def warmup(self) -> bool:
        """Pre-launch Chromium and warm one shell page so first user request has zero cold-start lag."""
        t0 = time.monotonic()
        page = await self._acquire_page(scale=2)
        if page is None:
            return False
        await self._release_page(page)
        log.info("Chromium renderer pre-warmed in %dms (pool=%d)", int((time.monotonic() - t0) * 1000), self._concurrency)
        return True

    async def _close_locked(self) -> None:
        for p in self._free_pages:
            with contextlib.suppress(Exception):
                await p.close()
        self._free_pages = []
        if self._context is not None:
            with contextlib.suppress(Exception):
                await self._context.close()
        if self._browser is not None:
            with contextlib.suppress(Exception):
                await self._browser.close()
        if self._pw is not None:
            with contextlib.suppress(Exception):
                await self._pw.stop()
        self._context = None
        self._browser = None
        self._pw = None

    async def _idle_reaper(self) -> None:
        while True:
            await asyncio.sleep(60)
            init_lock, _ = self._ensure_sync_primitives()
            async with init_lock:
                if self._browser is None:
                    return
                if self._active_renders > 0:
                    continue
                if (time.monotonic() - self._last_used) >= self._idle_seconds:
                    log.info("Closing idle gacha Chromium renderer after %ds", self._idle_seconds)
                    await self._close_locked()
                    return

    async def close(self) -> None:
        if self._reaper_task is not None and not self._reaper_task.done():
            self._reaper_task.cancel()
        if self._init_lock is not None:
            async with self._init_lock:
                await self._close_locked()
        else:
            await self._close_locked()

    async def render_html(
        self,
        html: str,
        *,
        width: int = 540,
        min_height: int = 810,
        scale: int = 2,
        omit_background: bool = False,
        image_format: str = "png",
        jpeg_quality: int = 91,
        cache_dir: Path | None = None,
        cache_tag: str = "",
    ) -> bytes | None:
        """Render `#card-root` inside `html` to a crisp PNG or JPEG, using disk cache if `cache_dir` is given."""
        fmt = "jpeg" if str(image_format or "").lower() in ("jpg", "jpeg") else "png"
        ext = "jpg" if fmt == "jpeg" else "png"
        digest = hashlib.sha256(
            f"{scale}:{width}:{int(omit_background)}:{fmt}:{jpeg_quality if fmt == 'jpeg' else 0}:{cache_tag}:{html}".encode("utf-8")
        ).hexdigest()[:24]
        cache_path: Path | None = None
        if cache_dir is not None:
            cache_dir.mkdir(parents=True, exist_ok=True)
            cache_path = cache_dir / f"{digest}.{ext}"
            if cache_path.is_file() and cache_path.stat().st_size > 200:
                with contextlib.suppress(OSError):
                    os.utime(cache_path, None)
                    return cache_path.read_bytes()

        _, sem = self._ensure_sync_primitives()
        img_bytes: bytes | None = None
        async with sem:
            self._active_renders += 1
            page = None
            broken = False
            try:
                page = await self._acquire_page(scale=scale)
                if page is None:
                    return None
                await page.set_viewport_size({"width": width, "height": max(min_height, 400)})
                extracted = _extract_style_and_body(html)
                if extracted is not None and page.url == _SHELL_URL:
                    css_text, body_html = extracted
                    await page.evaluate(
                        """async ([css, bodyHtml]) => {
                            const st = document.getElementById('gacha-dynamic-css');
                            if (st) st.textContent = css;
                            document.body.innerHTML = bodyHtml;
                            const imgs = Array.from(document.querySelectorAll('img'));
                            await Promise.all(imgs.map((img) => {
                                if (img.complete) return img.decode ? img.decode().catch(() => {}) : Promise.resolve();
                                return new Promise((res) => { img.onload = img.onerror = res; });
                            }));
                            if (document.fonts) await document.fonts.ready;
                        }""",
                        [css_text, body_html],
                    )
                else:
                    await page.set_content(html, wait_until="load", timeout=15000)
                    with contextlib.suppress(Exception):
                        await page.evaluate("() => document.fonts ? document.fonts.ready : true")

                shot_kwargs: dict[str, Any] = {"type": fmt, "timeout": 15000}
                if fmt == "jpeg":
                    shot_kwargs["quality"] = int(jpeg_quality)
                else:
                    shot_kwargs["omit_background"] = omit_background

                locator = page.locator("#card-root")
                if await locator.count() > 0:
                    img_bytes = await locator.first.screenshot(**shot_kwargs)
                else:
                    img_bytes = await page.screenshot(full_page=True, **shot_kwargs)
                self._last_used = time.monotonic()
            except Exception as exc:
                log.warning("Playwright HTML render failed (%s); recycling page", exc)
                broken = True
                img_bytes = None
            finally:
                self._active_renders = max(0, self._active_renders - 1)
                if page is not None:
                    await self._release_page(page, broken=broken)

        if cache_path is not None and img_bytes:
            with contextlib.suppress(OSError):
                cache_path.write_bytes(img_bytes)
                existing = sorted(
                    [p for p in cache_dir.iterdir() if p.is_file() and p.suffix in (".png", ".jpg")],
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )
                for old in existing[MAX_CACHE_FILES:]:
                    with contextlib.suppress(OSError):
                        old.unlink()
        return img_bytes


_default_renderer = BrowserRenderer()


def get_renderer() -> BrowserRenderer:
    return _default_renderer


async def shutdown_renderer() -> None:
    await _default_renderer.close()
