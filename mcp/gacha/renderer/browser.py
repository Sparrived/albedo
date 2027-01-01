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

IDLE_CLOSE_SECONDS = max(60, int(os.environ.get("GACHA_RENDERER_IDLE_SECONDS", "600")))
MAX_CACHE_FILES = 800
_VIRTUAL_ORIGIN = "http://gacha.local"
_SHELL_URL = f"{_VIRTUAL_ORIGIN}/shell"
_RENDER_URL = f"{_VIRTUAL_ORIGIN}/render"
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
            "src: url('http://gacha.local/assets/LXGWWenKai-Medium.ttf') format('truetype'); "
            "font-weight: 400 700; font-display: block; }"
        )
    if _load_asset_bytes("ZCOOLKuaiLe-Regular.ttf") is not None:
        rules.append(
            "@font-face { font-family: 'GachaCute'; "
            "src: url('http://gacha.local/assets/ZCOOLKuaiLe-Regular.ttf') format('truetype'); "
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
    """Manages one warm headless Chromium instance for fast (~180ms) 2x Retina card rendering."""

    def __init__(self, *, idle_seconds: int = IDLE_CLOSE_SECONDS) -> None:
        self._idle_seconds = idle_seconds
        self._lock = asyncio.Lock()
        self._pw: Any = None
        self._browser: Any = None
        self._page: Any = None
        self._current_html: str = "<!doctype html><html><body></body></html>"
        self._last_used: float = 0.0
        self._reaper_task: asyncio.Task[None] | None = None
        self._unavailable: bool = False

    async def _ensure_page(self, *, scale: int = 2) -> Any:
        if self._unavailable:
            return None
        if self._page is not None:
            try:
                if not self._page.is_closed():
                    return self._page
            except Exception:
                pass
            await self._close_locked()

        try:
            from playwright.async_api import async_playwright
        except Exception as exc:
            log.info("Playwright unavailable (%s); using Pillow fallback", exc)
            self._unavailable = True
            return None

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
            context = await self._browser.new_context(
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
                if url == _RENDER_URL or url.startswith(f"{_RENDER_URL}?"):
                    await route.fulfill(
                        status=200,
                        content_type="text/html; charset=utf-8",
                        body=self._current_html,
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

            await context.route(f"{_VIRTUAL_ORIGIN}/**", _route_handler)
            self._page = await context.new_page()
            # Load shell once so heavy local CJK TTF fonts are decoded once per browser lifetime
            await self._page.goto(_SHELL_URL, wait_until="load", timeout=20000)
            with contextlib.suppress(Exception):
                await self._page.evaluate(
                    """async () => {
                        if (!document.fonts) return;
                        await Promise.all([
                            document.fonts.load("500 24px GachaWenKai"),
                            document.fonts.load("400 24px GachaCute"),
                        ]);
                        await document.fonts.ready;
                    }"""
                )
            self._last_used = time.monotonic()
            if self._reaper_task is None or self._reaper_task.done():
                self._reaper_task = asyncio.create_task(self._idle_reaper())
            return self._page
        except Exception as exc:
            log.warning("Chromium launch failed (%s); falling back to Pillow", exc)
            await self._close_locked()
            self._unavailable = True
            return None

    async def _close_locked(self) -> None:
        if self._page is not None:
            with contextlib.suppress(Exception):
                await self._page.close()
        if self._browser is not None:
            with contextlib.suppress(Exception):
                await self._browser.close()
        if self._pw is not None:
            with contextlib.suppress(Exception):
                await self._pw.stop()
        self._page = None
        self._browser = None
        self._pw = None

    async def _idle_reaper(self) -> None:
        while True:
            await asyncio.sleep(60)
            async with self._lock:
                if self._browser is None:
                    return
                if (time.monotonic() - self._last_used) >= self._idle_seconds:
                    log.info("Closing idle gacha Chromium renderer after %ds", self._idle_seconds)
                    await self._close_locked()
                    return

    async def close(self) -> None:
        if self._reaper_task is not None and not self._reaper_task.done():
            self._reaper_task.cancel()
        async with self._lock:
            await self._close_locked()

    async def render_html(
        self,
        html: str,
        *,
        width: int = 540,
        min_height: int = 810,
        scale: int = 2,
        omit_background: bool = False,
        cache_dir: Path | None = None,
        cache_tag: str = "",
    ) -> bytes | None:
        """Render `#card-root` inside `html` to a crisp PNG, using disk cache if `cache_dir` is given."""
        digest = hashlib.sha256(
            f"{scale}:{width}:{int(omit_background)}:{cache_tag}:{html}".encode("utf-8")
        ).hexdigest()[:24]
        cache_path: Path | None = None
        if cache_dir is not None:
            cache_dir.mkdir(parents=True, exist_ok=True)
            cache_path = cache_dir / f"{digest}.png"
            if cache_path.is_file() and cache_path.stat().st_size > 200:
                with contextlib.suppress(OSError):
                    os.utime(cache_path, None)
                    return cache_path.read_bytes()

        async with self._lock:
            page = await self._ensure_page(scale=scale)
            if page is None:
                return None
            try:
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
                    self._current_html = html
                    await page.goto(_RENDER_URL, wait_until="load", timeout=15000)
                    with contextlib.suppress(Exception):
                        await page.evaluate("() => document.fonts ? document.fonts.ready : true")
                locator = page.locator("#card-root")
                if await locator.count() > 0:
                    png = await locator.first.screenshot(
                        type="png", omit_background=omit_background, timeout=15000
                    )
                else:
                    png = await page.screenshot(
                        type="png", full_page=True, omit_background=omit_background, timeout=15000
                    )
                self._last_used = time.monotonic()
            except Exception as exc:
                log.warning("Playwright HTML render failed (%s); resetting browser", exc)
                await self._close_locked()
                return None

        if cache_path is not None and png:
            with contextlib.suppress(OSError):
                cache_path.write_bytes(png)
                existing = sorted(cache_dir.glob("*.png"), key=lambda p: p.stat().st_mtime, reverse=True)
                for old in existing[MAX_CACHE_FILES:]:
                    with contextlib.suppress(OSError):
                        old.unlink()
        return png


_default_renderer = BrowserRenderer()


def get_renderer() -> BrowserRenderer:
    return _default_renderer


async def shutdown_renderer() -> None:
    await _default_renderer.close()
