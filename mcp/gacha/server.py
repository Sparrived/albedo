#!/usr/bin/env python3
"""Standalone Albedo Gacha (群友图鉴) MCP Server.

Speaks MCP JSON-RPC 2.0 over Streamable HTTP (POST /mcp), parallel to albedo-browser and albedo-phone.
Reuses the complete legacy gacha SQLite state machine & Pillow renderer while integrating natively with:
  - Albedo's trusted MCP headers (X-Albedo-Channel, X-Albedo-Actor-Id, X-Albedo-Actor, X-Albedo-Master)
  - Albedo's read-only state.db for member statistics & moment detection
  - Albedo's $HOME/gacha_renders/ for zero-vision-token card sharing via send_message
  - Albedo's World Webhook (POST /event) for announcing completed SSR awakenings & UR moments
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
import os
import random
import re
import time
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from .amkr import AMKRClient, _http_get_sync, _http_post_sync
from .curator import (
    KIND_DECK_ART,
    LIAOZHAI_COOLDOWN_DAYS,
    MAX_ORGANIC_DECKS,
    ORGANIC_DECK_TTL_DAYS,
    _normalize_style,
    _slugify,
    card_features_persona,
    check_warming_decks,
    create_and_warm_deck,
    enforce_organic_deck_lifecycle,
    generate_checked_image,
    organic_deck_beat,
    paint_deck_art,
    resolve_card_art_refs,
    sync_bots_pool,
    sync_core_pool,
    sync_liaozhai_pool,
)
from .charges import (
    BOT_INTERACT_MAX,
    DAILY_CHAT_MAX,
    REGEN_INTERVAL,
    REGEN_MAX,
    SHARDS_PER_DRAW,
    ChargeState,
    compute_activity_since,
    format_charges_compact,
    format_duration_cn,
    local_day_str,
    settle_charges,
)
from .members import (
    Member,
    bare_qq_uid,
    canonical_user_id,
    clean_display_name,
    compute_stats,
    find_moment,
    format_topic_digest,
    gather_members,
    gather_topic_digest,
    recent_lines,
    resolve_person,
    user_bot_interaction_days,
    user_speech_days,
)
from .renderer import (
    ACTIVE_LAYOUTS,
    STYLE_CATALOG,
    deck_style_meta,
    extract_hue,
    get_renderer,
    render_card_v2,
    render_collection_v2,
    render_decks_v2,
    render_help,
    render_help_v2,
    render_pool_v2,
    resolve_deck_style_config,
    shutdown_renderer,
)
from .newyear_2027 import paint_ssp_upgrade, personal_sp_fields, prepare_personal_sp_fields
from .visual import BATCH_NAMES, render_draw_batch
from .rules import (
    PITY_AT,
    RARITIES,
    RATES,
    SP,
    SR,
    SSP,
    UR,
    DrawResult,
    compute_pool_odds,
    draw,
    draw_from_pool,
    has_high_rarity,
    local_today,
    normalize_rarity_rates,
    roll_card_in_entry,
)
from .store import (
    DECK_STATUS_ARCHIVED,
    DECK_STATUS_OPEN,
    DECK_STATUS_SEALED,
    DECK_STATUS_WARMING,
    KIND_AWAKENED,
    KIND_DUO,
    KIND_MEMBER,
    KIND_MOMENT,
    KIND_MOOD,
    KIND_PERSONAL_SP,
    KIND_RELIC,
    KIND_SPECIAL,
    KIND_SSP_UPGRADE,
    MAX_STARS,
    Card,
    Deck,
    GachaStore,
    NoCharges,
    Owned,
    SoldOut,
)
from .writer import (
    build_awaken_prompt,
    build_card_prompt_v2,
    build_image_prompt_v2,
    build_moment_prompt,
    build_prompt,
    build_scene_prompt,
    build_star_prompt,
    image_prompt,
    parse_awaken,
    parse_card_text,
    parse_card_text_v2,
    parse_line,
    parse_moment,
    parse_scene,
)

logging.basicConfig(
    level=os.environ.get("GACHA_LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s [gacha-mcp] %(message)s",
)
log = logging.getLogger("gacha-mcp")

HOST = os.environ.get("GACHA_MCP_HOST", "127.0.0.1")
PORT = int(os.environ.get("GACHA_MCP_PORT", "8935"))
TOKEN = os.environ.get("ALBEDO_GACHA_MCP_TOKEN", "").strip()

DATA_DIR = Path(os.environ.get("GACHA_DATA_DIR", "/data/gacha"))
HOME_DIR = Path(os.environ.get("GACHA_HOME_DIR", "/data/home"))
DB_DSN = (os.environ.get("GACHA_DB_DSN") or os.environ.get("GACHA_PG_DSN") or "").strip()
PG_SCHEMA = os.environ.get("GACHA_PG_SCHEMA", "").strip()
DB_INIT_SCHEMA = os.environ.get("GACHA_DB_INIT_SCHEMA", "1").strip().lower() not in ("0", "false", "no")
STATE_DB = Path(os.environ.get("GACHA_STATE_DB", "/data/yuebai/state.db"))
STATE_DSN = os.environ.get("GACHA_STATE_DSN", "").strip()
SOUL_PATH = Path(os.environ.get("GACHA_SOUL_PATH", "/data/yuebai/SOUL.md"))
CONFIG_PATH = Path(os.environ.get("GACHA_CONFIG_PATH", "/data/yuebai/config.yaml"))
PEOPLE_DIR = Path(os.environ.get("GACHA_PEOPLE_DIR", "/data/yuebai/memory/people"))
PORTRAITS_DIR = Path(os.environ.get("GACHA_PORTRAITS_DIR", "/data/assets/portraits"))
PERSONA_NAME = os.environ.get("GACHA_PERSONA_NAME", "月白").strip() or "月白"

AMKR_BASE_URL = os.environ.get("ALBEDO_AMKR_BASE_URL", "").strip()
AMKR_API_KEY = os.environ.get("ALBEDO_AMKR_API_KEY", "").strip()
AMKR_CHAT_TASK = os.environ.get("GACHA_CHAT_TASK", "response_generate").strip()
AMKR_IMAGE_TASK = os.environ.get("GACHA_IMAGE_TASK", "image_generate").strip()
AMKR_VISION_TASK = os.environ.get("GACHA_VISION_TASK", "image_caption").strip()

WEBHOOK_URL = os.environ.get("GACHA_WEBHOOK_URL", "http://127.0.0.1:8930/event").strip()
WEBHOOK_SECRET = os.environ.get("ALBEDO_WEBHOOK_SECRET", "").strip()

MIN_MESSAGES = max(1, int(os.environ.get("GACHA_MIN_MESSAGES", "20")))
CARDS_PER_BEAT = max(1, int(os.environ.get("GACHA_CARDS_PER_BEAT", "2")))
CARDS_PER_DAY = max(0, int(os.environ.get("GACHA_CARDS_PER_DAY", "20")))
MOMENT_SUPPLY = max(1, int(os.environ.get("GACHA_MOMENT_SUPPLY", "3")))
ART_PER_DAY = max(0, int(os.environ.get("GACHA_ART_PER_DAY", "3")))
DECK_ART_PER_DAY = max(0, int(os.environ.get("GACHA_DECK_ART_PER_DAY", "16")))
DECK_WARMUP_ART_LIMIT = max(0, int(os.environ.get("GACHA_DECK_WARMUP_ART_LIMIT", "8")))
ART_MAX_ATTEMPTS = max(1, int(os.environ.get("GACHA_ART_MAX_ATTEMPTS", "5")))
MINT_INTERVAL_SEC = max(60, int(os.environ.get("GACHA_MINT_INTERVAL_SECONDS", "900")))
ART_INTERVAL_SEC = max(30, int(os.environ.get("GACHA_ART_INTERVAL_SECONDS", "90")))
ORGANIC_COOLDOWN_DAYS = max(1, int(os.environ.get("GACHA_ORGANIC_COOLDOWN_DAYS", "14")))
ORGANIC_AUTONOMOUS = os.environ.get("GACHA_ORGANIC_AUTONOMOUS", "").strip().lower() in ("1", "true", "yes")
AUTO_MIGRATE_V2 = os.environ.get("GACHA_AUTO_MIGRATE_V2", "").strip().lower() in ("1", "true", "yes")

_OFFER_TTL = timedelta(minutes=10)
_SOLD_OUT_RETRIES = 6
_MOOD_COOLDOWN = timedelta(days=14)
_MOOD_BASE_GRACE = timedelta(days=7)
_REMINT_COOLDOWN = timedelta(days=7)
_MOMENT_COOLDOWN = timedelta(days=7)
_FAN_MILESTONES = (3, 5, 10, 20)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_iso(raw: str) -> datetime | None:
    if not raw:
        return None
    s = raw.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def extract_group_id(channel: str) -> str:
    ch = (channel or "").strip()
    if ch.startswith("qq:group:"):
        return ch[len("qq:group:") :].strip()
    return ""


def card_matches(card: Card, query: str) -> bool:
    q = str(query or "").strip()
    if not q:
        return False
    stripped = q.lstrip("#＃号").rstrip("号").strip()
    if stripped.isdigit() and int(stripped) == card.no:
        return True
    low = q.lower()
    return (
        low in (card.name or "").lower()
        or low in (card.subject_name or "").lower()
        or low in (card.title or "").lower()
        or low == card.label.lower()
    )


@dataclass
class FanNews:
    facts: list[str] = field(default_factory=list)
    mention_qq: str = ""


class DrawUnavailable(Exception):
    """Abort the entire draw transaction with a user-facing explanation."""


class GachaService:
    def __init__(
        self,
        *,
        data_dir: Path = DATA_DIR,
        home_dir: Path = HOME_DIR,
        db_dsn: str = DB_DSN,
        pg_schema: str = PG_SCHEMA,
        init_schema: bool = DB_INIT_SCHEMA,
        store: GachaStore | None = None,
        state_db: Path = STATE_DB,
        state_dsn: str = STATE_DSN,
        soul_path: Path = SOUL_PATH,
        config_path: Path = CONFIG_PATH,
        people_dir: Path | None = PEOPLE_DIR,
        portraits_dir: Path = PORTRAITS_DIR,
        persona_name: str = PERSONA_NAME,
        amkr: AMKRClient | None = None,
        rng: random.Random | None = None,
        webhook_url: str = WEBHOOK_URL,
        webhook_secret: str = WEBHOOK_SECRET,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.home_dir = Path(home_dir)
        self.state_db = Path(state_db)
        self.state_dsn = (state_dsn or "").strip()
        self.config_path = Path(config_path) if config_path else None
        self.people_dir = Path(people_dir) if people_dir else None
        self.portraits_dir = Path(portraits_dir)
        self.persona_name = persona_name
        self.cards_per_day = CARDS_PER_DAY
        self.art_per_day = ART_PER_DAY
        self.moment_supply = MOMENT_SUPPLY
        self.deck_warmup_art_limit = DECK_WARMUP_ART_LIMIT
        self.store = store or GachaStore(
            self.data_dir / "gacha.db",
            dsn=(db_dsn or "").strip(),
            pg_schema=(pg_schema or "").strip(),
            init_schema=init_schema,
        )
        self.amkr = amkr or AMKRClient(
            base_url=AMKR_BASE_URL,
            api_key=AMKR_API_KEY,
            chat_task=AMKR_CHAT_TASK,
            image_task=AMKR_IMAGE_TASK,
            vision_task=AMKR_VISION_TASK,
            soul_path=soul_path,
            portraits_dir=portraits_dir,
        )
        self.rng = rng or random.Random()
        self.webhook_url = webhook_url
        self.webhook_secret = webhook_secret
        self._mint_lock = asyncio.Lock()
        self._art_lock = asyncio.Lock()
        self._art_wake: asyncio.Event | None = None
        self._thumb_mem_cache: dict[str, bytes] = {}
        self._art_opt_mem_cache: dict[str, bytes] = {}
        log.info(
            "gacha store ready (backend=%s%s)",
            self.store.backend,
            f", schema={self.store.pg_schema}" if self.store.pg_schema else "",
        )
        self._quota_file = self.data_dir / "quotas.json"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        (self.data_dir / "art").mkdir(parents=True, exist_ok=True)
        (self.data_dir / "avatars").mkdir(parents=True, exist_ok=True)
        (self.data_dir / "render_cache").mkdir(parents=True, exist_ok=True)

    def _wake_art_loop(self) -> None:
        """Immediately wake the background art_beat loop so newly queued SSP/awakened jobs start at t=0s."""
        ev = self._art_wake
        if ev is not None:
            ev.set()

    # ── Daily quota persistence ───────────────────────────────────────

    def _take_quota(self, key: str, limit: int) -> bool:
        if limit <= 0:
            return False
        today = local_today(_now())
        data: dict[str, Any] = {}
        if self._quota_file.is_file():
            with contextlib.suppress(OSError, ValueError):
                data = json.loads(self._quota_file.read_text(encoding="utf-8"))
        if data.get("day") != today:
            data = {"day": today}
        used = int(data.get(key, 0) or 0)
        if used >= limit:
            return False
        data[key] = used + 1
        with contextlib.suppress(OSError):
            self._quota_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return True

    # ── Silent 3-bucket draw charges, art, avatars & rendering ────────

    def _sync_player_charges(
        self,
        group_id: str,
        owner_id: str,
        *,
        now: datetime,
        name: str = "",
        include_running: bool = False,
    ) -> ChargeState:
        """Silently settle regen (6h/1, cap 3), daily first chat (+1/day, cap 5), and daily 月白 interaction (+1/day, cap 5)."""
        enabled_at = self.store.ensure_charges_enabled_at(group_id, now.isoformat())
        cur = self.store.player(group_id, owner_id).charges
        chat_since = compute_activity_since(
            now=now,
            group_enabled_at=enabled_at,
            last_claimed_day=cur.last_chat_day if cur.initialized else "",
        )
        interact_since = compute_activity_since(
            now=now,
            group_enabled_at=enabled_at,
            last_claimed_day=cur.last_interact_day if cur.initialized else "",
        )
        chat_days = (
            user_speech_days(
                self.state_db,
                group_id,
                owner_id,
                since=chat_since,
                until=now,
                state_dsn=self.state_dsn,
            )
            if chat_since <= now
            else []
        )
        interact_days = (
            user_bot_interaction_days(
                self.state_db,
                group_id,
                owner_id,
                since=interact_since,
                until=now,
                include_running=include_running,
                state_dsn=self.state_dsn,
            )
            if interact_since <= now
            else []
        )
        # Activity queries may overlap a spend. Merge only into the locked state.
        with self.store.draw_transaction(group_id, owner_id):
            cur = self.store.player(group_id, owner_id).charges
            bonus_grants = self.store.group_bonus_grants(group_id)
            settled = settle_charges(
                cur,
                now=now,
                chat_days=chat_days,
                interact_days=interact_days,
                group_bonus_grants=bonus_grants,
            )
            self.store.save_player_charges(group_id, owner_id, settled, name=name)
            return settled

    def _find_portrait(self, name: str, *, uid: str = "") -> Path | None:
        bare = bare_qq_uid(uid)
        if bare:
            hit = self.amkr.find_portrait(bare)
            if hit is not None:
                return hit
        return self.amkr.find_portrait(name)

    def _resolve_art_bytes(self, card: Card) -> bytes | None:
        raw = (card.art or "").strip()
        if not raw:
            return None
        candidates = [
            Path(raw),
            self.data_dir / raw,
            self.data_dir / "art" / Path(raw).name,
        ]
        for p in candidates:
            if p.is_file():
                with contextlib.suppress(OSError):
                    return p.read_bytes()
        return None

    async def _fetch_avatar_by_uid(self, uid_raw: str) -> bytes | None:
        uid = bare_qq_uid(uid_raw)
        if not uid:
            return None
        cache = self.data_dir / "avatars" / f"{uid}.jpg"
        if cache.is_file() and cache.stat().st_size > 200:
            with contextlib.suppress(OSError):
                return cache.read_bytes()
        url = f"https://q1.qlogo.cn/g?b=qq&nk={uid}&s=640"
        try:
            status, content = await asyncio.to_thread(_http_get_sync, url, timeout=4.0)
            if status == 200 and len(content) > 200:
                with contextlib.suppress(OSError):
                    cache.write_bytes(content)
                return content
        except Exception:
            pass
        return None

    async def _fetch_avatar(self, card: Card) -> bytes | None:
        return await self._fetch_avatar_by_uid(card.subject_uid or card.subject_id)

    async def _find_avatar_path(self, uid_raw: str) -> Path | None:
        """Return local cached QQ avatar Path (preferring existing cache, fetching 640px QQ avatar if missing)."""
        uid = bare_qq_uid(uid_raw)
        if not uid:
            return None
        for ext in (".jpg", ".png", ".webp"):
            p = self.data_dir / "avatars" / f"{uid}{ext}"
            if p.is_file() and p.stat().st_size > 200:
                return p
        data = await self._fetch_avatar_by_uid(uid)
        cache = self.data_dir / "avatars" / f"{uid}.jpg"
        if data and cache.is_file() and cache.stat().st_size > 200:
            return cache
        return None

    def _resolve_portrait_bytes(self, card: Card) -> bytes | None:
        """Resolve a registered character portrait for V2 cards (respecting likeness_denied)."""
        p: Path | None = None
        if card.effective_type == KIND_SPECIAL and card.subject_name == self.persona_name:
            p = self.amkr.find_portrait(self.persona_name)
        elif card.effective_type in (KIND_MEMBER, KIND_MOOD) and card.subject_id:
            if not self.store.likeness_denied(card.group_id, card.subject_id):
                p = self._find_portrait(card.subject_name, uid=card.subject_uid or card.subject_id)
        if p is not None and p.is_file():
            with contextlib.suppress(OSError):
                return p.read_bytes()
        return None

    @staticmethod
    def _make_thumb_jpeg(raw_bytes: bytes, *, max_side: int = 300) -> bytes:
        """Downscale art/avatar bytes into a fast, crisp JPEG thumbnail for the open-book binder."""
        try:
            from io import BytesIO
            from PIL import Image

            with Image.open(BytesIO(raw_bytes)) as im:
                im = im.convert("RGB")
                if max(im.size) > max_side:
                    im.thumbnail((max_side, max_side))
                out = BytesIO()
                im.save(out, format="JPEG", quality=85)
                return out.getvalue()
        except Exception:
            return raw_bytes

    @staticmethod
    def _make_fullcard_thumb(raw_bytes: bytes, *, max_height: int = 660) -> bytes:
        """Trim outer transparent margin and downscale a full card PNG for crisp binder pockets."""
        try:
            from io import BytesIO
            from PIL import Image, features

            with Image.open(BytesIO(raw_bytes)) as src:
                im = src.convert("RGBA")
                # Trim Playwright 14px outer canvas margin (keep ~2px halo so 2★/3★ rim stays intact)
                if im.getpixel((0, 0))[3] < 24 and im.getpixel((im.width - 1, im.height - 1))[3] < 24:
                    pad_x = max(0, int(round(im.width * 11 / 540)))
                    pad_y = max(0, int(round(im.height * 11 / 810)))
                    if im.width > pad_x * 2 + 10 and im.height > pad_y * 2 + 10:
                        im = im.crop((pad_x, pad_y, im.width - pad_x, im.height - pad_y))
                if im.height > max_height:
                    nw = max(1, int(round(im.width * (max_height / im.height))))
                    im = im.resize((nw, max_height), Image.Resampling.LANCZOS)
                out = BytesIO()
                if features.check("webp"):
                    im.save(out, format="WEBP", quality=92, method=4)
                else:
                    im.save(out, format="PNG", compress_level=4)
                return out.getvalue()
        except Exception:
            return raw_bytes

    @staticmethod
    def _binder_tab_label(deck: Deck) -> str:
        tab_short = {"core": "常驻", "bots": "BOT", "liaozhai": "志异", "s0": "S0"}
        slug = (deck.slug or "").lower()
        if slug in tab_short:
            return tab_short[slug]
        nm = (deck.name or "").strip()
        yr_m = re.match(r"^\d{4}\s*(.+)$", nm)
        if yr_m and yr_m.group(1).strip():
            return yr_m.group(1).strip()[:2]
        return nm[:4] if re.match(r"^\d{4}\b", nm) else nm[:3]

    def _deck_render_context(self, group_id: str) -> tuple[dict[str, Deck], dict[str, int]]:
        decks_by_id = {d.deck_id: d for d in self.store.decks(group_id, include_warming=True)}
        deck_totals: dict[str, int] = {}
        for c in self.store.cards(group_id):
            if c.deck_id and c.kind not in {KIND_AWAKENED, KIND_PERSONAL_SP} and not c.dormant:
                deck_totals[c.deck_id] = deck_totals.get(c.deck_id, 0) + 1
        return decks_by_id, deck_totals

    def _optimize_art_for_card(self, raw_bytes: bytes | None, *, max_side: int = 1080) -> bytes | None:
        """Downscale oversized raw AI art PNGs to native 2x card resolution (cached on disk + RAM)."""
        if not raw_bytes or len(raw_bytes) <= 220_000:
            return raw_bytes
        key = hashlib.sha1(raw_bytes).hexdigest()[:24] + f"_{max_side}"
        hit = self._art_opt_mem_cache.get(key)
        if hit is not None:
            return hit
        cache_dir = self.data_dir / "render_cache" / "art_opt"
        cache_file = cache_dir / f"{key}.jpg"
        if cache_file.is_file() and cache_file.stat().st_size > 200:
            with contextlib.suppress(OSError):
                data = cache_file.read_bytes()
                if len(self._art_opt_mem_cache) >= 256:
                    self._art_opt_mem_cache.clear()
                self._art_opt_mem_cache[key] = data
                return data
        try:
            from io import BytesIO
            from PIL import Image

            with Image.open(BytesIO(raw_bytes)) as src:
                has_alpha = src.mode in ("RGBA", "LA") or (src.mode == "P" and "transparency" in src.info)
                if has_alpha:
                    return raw_bytes
                im = src.convert("RGB")
                if max(im.size) > max_side:
                    im.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
                out = BytesIO()
                im.save(out, format="JPEG", quality=92, subsampling=0)
                data = out.getvalue()
            if len(data) < len(raw_bytes):
                with contextlib.suppress(OSError):
                    cache_dir.mkdir(parents=True, exist_ok=True)
                    cache_file.write_bytes(data)
                if len(self._art_opt_mem_cache) >= 256:
                    self._art_opt_mem_cache.clear()
                self._art_opt_mem_cache[key] = data
                return data
        except Exception:
            pass
        return raw_bytes

    def _get_fullcard_thumb_sync(self, raw_bytes: bytes, *, max_height: int = 660) -> bytes:
        """Return cached binder WebP/PNG thumbnail for a rendered full card (disk + in-RAM LRU)."""
        key = f"{hashlib.sha1(raw_bytes).hexdigest()[:24]}_{max_height}"
        hit = self._thumb_mem_cache.get(key)
        if hit is not None:
            return hit
        cache_dir = self.data_dir / "render_cache" / "thumbs"
        cache_file = cache_dir / f"{key}.webp"
        if cache_file.is_file() and cache_file.stat().st_size > 200:
            with contextlib.suppress(OSError):
                data = cache_file.read_bytes()
                if len(self._thumb_mem_cache) >= 512:
                    self._thumb_mem_cache.clear()
                self._thumb_mem_cache[key] = data
                return data
        data = self._make_fullcard_thumb(raw_bytes, max_height=max_height)
        with contextlib.suppress(OSError):
            cache_dir.mkdir(parents=True, exist_ok=True)
            cache_file.write_bytes(data)
        if len(self._thumb_mem_cache) >= 512:
            self._thumb_mem_cache.clear()
        self._thumb_mem_cache[key] = data
        return data

    def _save_render(self, img_bytes: bytes, prefix: str = "card") -> str:
        out_dir = self.home_dir / "gacha_renders"
        out_dir.mkdir(parents=True, exist_ok=True)
        ext = "jpg" if img_bytes[:3] == b"\xff\xd8\xff" else "png"
        fname = f"{prefix}_{int(time.time() * 1000)}_{self.rng.randint(100, 999)}.{ext}"
        (out_dir / fname).write_bytes(img_bytes)
        # Keep latest 40 rendered images
        existing = sorted(
            [p for p in out_dir.iterdir() if p.is_file() and p.suffix in (".png", ".jpg")],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for old in existing[40:]:
            with contextlib.suppress(OSError):
                old.unlink()
        return f"~/gacha_renders/{fname}"

    async def _render_card_png(
        self,
        card: Card,
        owned: Owned | None = None,
        *,
        fans_line: str = "",
        decks_by_id: dict[str, Deck] | None = None,
        deck_totals: dict[str, int] | None = None,
    ) -> bytes:
        if decks_by_id is not None:
            deck = decks_by_id.get(card.deck_id) if card.deck_id else None
        else:
            deck = self.store.deck(card.group_id, card.deck_id) if card.deck_id else None
        deck_total = 0
        if deck is not None:
            if deck_totals is not None:
                deck_total = deck_totals.get(deck.deck_id, 0)
            else:
                deck_total = sum(
                    1
                    for c in self.store.cards(card.group_id, deck_id=deck.deck_id)
                    if c.kind not in {KIND_AWAKENED, KIND_PERSONAL_SP} and not c.dormant
                )
        raw_art = self._resolve_art_bytes(card)
        art = await asyncio.to_thread(self._optimize_art_for_card, raw_art) if raw_art else None
        # Portraits are strictly AI-art references (resolve_card_art_refs), NEVER pasted raw onto card faces.
        portrait = None
        avatar = None
        avatar_b = None
        if art is None:
            if card.effective_type == KIND_DUO and len(card.related_ids) >= 2:
                avatar, avatar_b = await asyncio.gather(
                    self._fetch_avatar_by_uid(card.related_ids[0]),
                    self._fetch_avatar_by_uid(card.related_ids[1]),
                )
            else:
                avatar = await self._fetch_avatar(card)
        return await render_card_v2(
            card,
            deck=deck,
            deck_total=deck_total,
            persona_name=self.persona_name,
            stars=owned.stars if owned else 1,
            extra_notes=list(owned.notes) if owned else None,
            art=art,
            portrait=portrait,
            avatar=avatar,
            avatar_b=avatar_b,
            fans=fans_line,
            cache_dir=self.data_dir / "render_cache",
        )

    async def warmup_render_cache(self) -> None:
        """Pre-warm Chromium on boot and gently cache active open-deck card faces + binder thumbs."""
        warmed_browser = await get_renderer().warmup()
        if not warmed_browser:
            return
        await asyncio.sleep(2.0)
        groups = self.store.playing_groups()
        warmed = 0
        t0 = time.monotonic()
        for gid in groups:
            decks_by_id, deck_totals = self._deck_render_context(gid)
            open_ids = {d.deck_id for d in decks_by_id.values() if d.drawable}
            if not open_ids:
                continue
            all_cards = self.store.cards(gid)
            cards_by_id = {c.card_id: c for c in all_cards}
            jobs: list[tuple[Card, Owned | None]] = [
                (c, None)
                for c in all_cards
                if c.deck_id in open_ids and not c.dormant
            ][:80]
            seen_var: set[tuple[str, int, tuple[str, ...]]] = set()
            for cid, cp, st, notes in self.store.high_star_owned(gid, limit=50):
                card_obj = cards_by_id.get(cid)
                if card_obj is None or card_obj.deck_id not in open_ids:
                    continue
                sig = (cid, st, tuple(notes))
                if sig in seen_var:
                    continue
                seen_var.add(sig)
                jobs.append((card_obj, Owned(card=card_obj, copies=cp, stars=st, notes=notes)))

            for i in range(0, len(jobs), 3):
                batch = jobs[i : i + 3]

                async def _warm_one(c: Card, ow: Owned | None) -> None:
                    png = await self._render_card_png(
                        c, ow, decks_by_id=decks_by_id, deck_totals=deck_totals
                    )
                    await asyncio.to_thread(self._get_fullcard_thumb_sync, png, max_height=660)

                results = await asyncio.gather(*(_warm_one(c, ow) for c, ow in batch), return_exceptions=True)
                warmed += sum(1 for r in results if not isinstance(r, Exception))
                await asyncio.sleep(0.05)
        if warmed:
            log.info("Pre-warmed %d active card faces & binder thumbs in %.1fs", warmed, time.monotonic() - t0)

    async def _render_card_to_home(
        self,
        card: Card,
        owned: Owned | None = None,
        *,
        fans_line: str = "",
        prefix: str = "card",
    ) -> str:
        png = await self._render_card_png(card, owned, fans_line=fans_line)
        return self._save_render(png, prefix=prefix)

    def _forget_art_files(self, cards: list[Card]) -> None:
        for card in cards:
            raw = (card.art or "").strip()
            if not raw:
                continue
            for p in (Path(raw), self.data_dir / raw, self.data_dir / "art" / Path(raw).name):
                if p.is_file() and str(self.data_dir) in str(p.resolve()):
                    with contextlib.suppress(OSError):
                        p.unlink()

    def _find_owned(self, group_id: str, owner_id: str, query: str) -> Owned | None:
        for item in self.store.collection(group_id, owner_id):
            if card_matches(item.card, query):
                return item
        return None

    def _fan_news(
        self,
        group_id: str,
        card: Card,
        collector_id: str,
        collector_name: str,
        extra: list[tuple[str, str]] | None = None,
    ) -> FanNews:
        news = FanNews()
        if card.kind == KIND_MOMENT or not card.subject_id or card.subject_id == collector_id:
            return news
        now_iso = _now().isoformat()
        collectors = self.store.collectors(group_id, card.subject_id)
        count = len(collectors)
        marks: list[tuple[str, str]] = []
        if count == 1:
            marks.append(("first", f"{card.subject_name} 第一次被人收藏进图鉴（首位收藏家：{collector_name}）"))
        for m in _FAN_MILESTONES:
            if count >= m:
                marks.append((f"fans_{m}", f"{card.subject_name} 的收藏家人数达到 {m} 人"))
        if collectors and collectors[0].owner_id == collector_id and count >= 2:
            marks.append((f"top:{collector_id}", f"{collector_name} 成了 {card.subject_name} 的新头号收藏家"))
        if extra:
            marks.extend(extra)

        for key, desc in marks:
            if self.store.claim_mark(group_id, card.subject_id, key, now_iso):
                news.facts.append(desc)

        return news

    def _compute_badges(
        self,
        group_id: str,
        owner_id: str,
        owned: list[Owned],
        pool: list[Card],
    ) -> list[str]:
        badges: list[str] = []
        got, total = len(owned), len(pool)
        if self.store.is_top_collector(group_id, owner_id, min_cards=3):
            badges.append("全群图鉴王")
        if total >= 5 and got >= total:
            badges.append("全图鉴制霸")
        elif total >= 4 and got * 2 >= total:
            badges.append("图鉴过半")
        if any(item.card.kind == KIND_AWAKENED for item in owned):
            badges.append("常驻满星典藏")
        if any(item.stars >= MAX_STARS for item in owned):
            badges.append("满星大师")
        if any(item.card.kind == KIND_MOMENT for item in owned):
            badges.append("名场面收藏家")
        return badges[:3]

    def _card_summary(self, card: Card, owned: Owned | None = None) -> str:
        lines = [
            f"编号：{card.label} | 稀有度：{card.rarity} | 类型：{card.kind}",
            f"卡名：{card.name}「{card.title}」",
        ]
        if card.skill_name:
            lines.append(f"技能：{card.skill_name} — {card.skill_text}")
        if card.quote:
            lines.append(f"名场面原话：「{card.quote}」")
        if card.note:
            lines.append(f"你写在卡角的批注：「{card.note}」")
        if owned is not None:
            lines.append(f"持有：{owned.stars}★ / 共 {owned.copies} 张")
            if owned.notes:
                lines.append(f"升星悄悄话：{' / '.join(owned.notes)}")
        return "\n".join(lines)

    # ── Main MCP Tool Dispatcher ──────────────────────────────────────

    async def handle_action(
        self,
        args: dict[str, Any],
        *,
        channel: str,
        actor_id: str,
        actor_name: str,
        is_master: bool,
        from_slash: bool = False,
    ) -> dict[str, Any]:
        action = str(args.get("action") or "draw").strip().lower()
        group_id = extract_group_id(channel)
        if not group_id:
            return _err("「群友图鉴」按群隔离，只能在 QQ 群里玩，私聊里不能使用哦。")

        raw_actor = str(actor_id or "").strip().lower()
        is_sensor_self = raw_actor in {"gacha", "self", "system", "sensor"}
        owner_id = canonical_user_id(actor_id)
        has_valid_qq = bool(owner_id and bare_qq_uid(owner_id))
        speaker = clean_display_name(actor_name or bare_qq_uid(owner_id) or owner_id)

        # Curator / system actions can be invoked by master OR by 月白 herself during sensor:gacha wake
        if action == "deck_inspect_topics":
            return self._act_deck_inspect_topics(group_id, int(args.get("days") or 21))
        if action == "deck_create":
            return await self._act_deck_create(
                group_id, args, can_manage=(is_master or is_sensor_self), is_master=is_master
            )
        if action == "deck_seal":
            return self._act_deck_seal(group_id, str(args.get("deck") or ""), can_manage=(is_master or is_sensor_self))
        if action == "deck_open":
            return await self._act_deck_open(group_id, str(args.get("deck") or ""), can_manage=(is_master or is_sensor_self))
        if action == "deck_rates":
            return self._act_deck_rates(group_id, args, can_manage=(is_master or is_sensor_self))
        if action == "mint_special":
            return await self._act_mint_special(group_id, args, can_manage=(is_master or is_sensor_self))
        if action == "style_list":
            return self._act_style_list(group_id, include_archived=bool(args.get("include_archived", False)))
        if action == "style_save":
            return self._act_style_save(group_id, args, can_manage=(is_master or is_sensor_self))
        if action == "card_update":
            return await self._act_card_update(
                group_id,
                args,
                can_edit=(not from_slash),
                is_master=is_master,
                actor_id=actor_id,
            )
        if action == "art_redraw":
            return await self._act_art_redraw(group_id, args, can_manage=(is_master or is_sensor_self))
        if action == "help":
            return await self._act_help(group_id)
        if action == "deck_list" and not has_valid_qq:
            return await self._act_deck_list(
                group_id,
                "",
                speaker or self.persona_name,
                scope=str(args.get("scope") or "open"),
                page=int(args.get("page") or 1),
            )

        if not has_valid_qq:
            return _err("未识别到当前发言人的 QQ 号，请确认是在群聊中触发的。")
        if from_slash and action in {"draw", "invalid_draw"}:
            count = args.get("count", 1)
            if action == "invalid_draw" or type(count) is not int or not 1 <= count <= 10:
                return _ok("用法：/抽卡 N 或 /抽卡 xN，N 为 1 到 10 的整数，省略则单抽。未扣次数。")
            if count > 1:
                return await self._act_draw_batch(group_id, owner_id, speaker, count)
        self.store.remember_name(group_id, owner_id, speaker)

        if action == "charges":
            return self._act_charges(group_id, owner_id, speaker, include_running=(not from_slash))
        if action == "deck_list":
            return await self._act_deck_list(
                group_id,
                owner_id,
                speaker,
                scope=str(args.get("scope") or "open"),
                page=int(args.get("page") or 1),
            )
        if action == "deck_switch":
            return self._act_deck_switch(group_id, owner_id, str(args.get("deck") or ""))
        if action == "draw":
            return await self._act_draw(
                group_id, owner_id, speaker, deck_q=str(args.get("deck") or ""), include_running=(not from_slash)
            )
        if action == "collection":
            return await self._act_collection(
                group_id,
                owner_id,
                speaker,
                deck_q=str(args.get("deck") or ""),
                page=int(args.get("page") or 1),
                filt=str(args.get("filter") or "all"),
            )
        if action == "card_search":
            return self._act_card_search(
                group_id,
                owner_id,
                str(args.get("query") or args.get("card") or ""),
                deck_q=str(args.get("deck") or ""),
                only_owned=bool(args.get("only_owned", False)),
            )
        if action == "view":
            return await self._act_view(
                group_id, owner_id, str(args.get("card") or ""), deck_q=str(args.get("deck") or "")
            )
        if action == "mine":
            return await self._act_mine(group_id, owner_id)
        if action == "fans":
            return self._act_fans(group_id, owner_id)
        if action == "gift":
            return self._act_gift(
                group_id, owner_id, speaker,
                str(args.get("target") or ""),
                str(args.get("card") or ""),
            )
        if action == "trade":
            return self._act_trade(
                group_id, owner_id, speaker,
                str(args.get("target") or ""),
                str(args.get("card") or ""),
                str(args.get("want_card") or ""),
            )
        if action == "accept":
            return self._act_accept(group_id, owner_id)
        if action == "reject":
            return self._act_reject(group_id, owner_id)
        if action == "star":
            return await self._act_star(
                group_id, owner_id, speaker,
                str(args.get("card") or ""),
                str(args.get("note") or ""),
            )
        if action == "awaken":
            return _ok("觉醒指令已移除啦～现在常驻群友卡池（core）的 R 卡升到满星 3★ 后，会自动获赠全群共享的对应 SSR 典藏卡！")
        if action == "remint":
            return await self._act_remint(group_id, owner_id, speaker, str(args.get("card") or ""), is_master)
        if action == "opt_out":
            return self._act_opt_out(group_id, owner_id)
        if action == "opt_in":
            return self._act_opt_in(group_id, owner_id)
        if action == "quiet":
            self.store.set_quiet(group_id, owner_id, True, _now().isoformat())
            return _ok("已关闭该群友的被收藏 @ 提醒（以后有人收藏他的卡不会再 @ 他）。")
        if action == "unquiet":
            self.store.set_quiet(group_id, owner_id, False, _now().isoformat())
            return _ok("已恢复该群友的被收藏里程碑 @ 提醒。")
        if action == "likeness_on":
            return self._act_likeness_on(group_id, owner_id, speaker)
        if action == "likeness_off":
            return self._act_likeness_off(group_id, owner_id)

        return _err(f"不支持的 gacha action: {action}")

    def _open_pool_inputs(
        self, group_id: str, owner_id: str, open_decks: list[Deck]
    ) -> list[tuple[Deck, list[Card]]]:
        return [
            (
                d,
                self.store.drawable_cards(
                    group_id,
                    deck_id=d.deck_id,
                    exclude_owned_limited_for=owner_id,
                ),
            )
            for d in open_decks
        ]

    @staticmethod
    def _deck_status_label(d: Deck, now: datetime) -> str:
        if d.drawable:
            rem = d.days_left(now)
            if d.kind == "core":
                if d.slug == "bots":
                    return "常驻BOT"
                if d.slug == "liaozhai":
                    return "常驻志异·SR+"
                return "常驻真人R"
            if rem is not None:
                return f"限时·剩{rem}天"
            if d.source == "curated":
                return "限定主题"
            return "开放中"
        if d.sealed:
            return "已封箱·仅可查"
        return "绝版典藏·仅可查"

    async def _act_deck_list(
        self,
        group_id: str,
        owner_id: str,
        speaker: str,
        *,
        scope: str = "open",
        page: int = 1,
    ) -> dict[str, Any]:
        now = _now()
        enforce_organic_deck_lifecycle(self, group_id, now=now)
        all_decks = self.store.decks(group_id, include_warming=False)
        if not all_decks:
            return _ok("本群当前还没有独立卡组，直接发 /抽卡 就可以抽全群卡池啦！")
        open_decks = [d for d in all_decks if d.drawable]
        closed_decks = [d for d in all_decks if not d.drawable]

        norm_scope = "all" if str(scope or "").strip().lower() in ("all", "全部", "历史", "封箱") else "open"
        owned_all = self.store.collection(group_id, owner_id) if owner_id else []
        owned_ids = {item.card.card_id for item in owned_all if item.copies > 0}

        pool_odds = (
            compute_pool_odds(self._open_pool_inputs(group_id, owner_id, open_decks))
            if open_decks
            else None
        )
        prob_by_deck = {e.deck.deck_id: e.deck_prob for e in pool_odds.entries} if pool_odds else {}

        unpainted_ids = set() if owner_id else self.store.unpainted_art_card_ids(group_id)
        owned_counts: dict[str, tuple[int, int]] = {}
        for d in all_decks:
            vis = (
                self.store.visible_cards(group_id, owner_id, deck_id=d.deck_id)
                if owner_id
                else [
                    c for c in self.store.cards(group_id, deck_id=d.deck_id)
                    if c.kind != KIND_AWAKENED and not c.dormant and c.card_id not in unpainted_ids
                ]
            )
            got = sum(1 for c in vis if c.card_id in owned_ids)
            owned_counts[d.deck_id] = (got, len(vis))

        # Default `/卡组` (scope="open"): unified open-pool nested-square ("方格套方格") probability poster
        if norm_scope == "open" and open_decks and pool_odds is not None:
            lines = [
                f"【当前开放卡池与概率】共 {len(pool_odds.entries)} 套可抽卡组 / {pool_odds.total_cards} 张可抽卡（直接发 /抽卡 从全部开放卡池统一抽取）："
            ]
            for idx, entry in enumerate(pool_odds.entries, 1):
                d = entry.deck
                got, vis_total = owned_counts.get(d.deck_id, (0, entry.total_cards))
                st = self._deck_status_label(d, now)
                rar_bits = " / ".join(
                    f"{r} {entry.in_deck_rates[r] * 100:.1f}%"
                    for r in RARITIES
                    if entry.in_deck_rates.get(r, 0.0) > 0 and entry.card_counts.get(r, 0) > 0
                )
                custom_mark = " [定制出率]" if entry.custom_rarity_rates else ""
                sp_mark = " [首抽必得专属SP]" if entry.has_personal_sp else ""
                lines.append(
                    f"{idx}. 《{d.name}》({d.slug}) · 抽中 {entry.deck_prob * 100:.1f}% · {st}{sp_mark}{custom_mark}"
                    f" — 已收集 {got}/{vis_total} | 组内：{rar_bits}"
                )
            if pool_odds.empty_decks:
                empty_names = "、".join(f"《{d.name}》" for d in pool_odds.empty_decks)
                lines.append(f"待铸卡开放卡组（暂未计入概率）：{empty_names}")
            eff_bits = " · ".join(
                f"{r} {pool_odds.effective_rarity_totals.get(r, 0.0) * 100:.1f}%"
                for r in RARITIES
            )
            lines.append(f"全池综合出率：{eff_bits}（{PITY_AT} 抽保底 SSR/UR）")
            if closed_decks:
                lines.append(f"另有 {len(closed_decks)} 套已封箱/典藏卡组，发 /卡组 全部 查看；发 /图鉴 <卡组名> 看卡组内卡牌。")
            else:
                lines.append("发 /图鉴 <卡组名> 可查看各卡组内卡牌与收集进度。")
            png = await render_pool_v2(
                owner_name=speaker,
                pool_odds=pool_odds,
                owned_counts_by_deck=owned_counts,
                persona_name=self.persona_name,
                pity_at=PITY_AT,
                hidden_closed_count=len(closed_decks),
                now=now,
                cache_dir=self.data_dir / "render_cache",
            )
            if png:
                rel = self._save_render(png, prefix="pool")
                lines.append(f"图片路径：{rel}")
                lines.append(f"请调用 send_message(images=[\"{rel}\"]) 把开放卡池概率图发到群里。")
            return _ok("\n".join(lines))

        # `/卡组 全部` (or when no open decks exist): paginated archive overview with live pool probabilities on open decks
        norm_scope = "all"
        display_decks = all_decks
        hidden_closed = 0
        per_page = 8
        total_pages = max(1, (len(display_decks) + per_page - 1) // per_page)
        page = max(1, min(int(page or 1), total_pages))
        start = (page - 1) * per_page
        page_decks = display_decks[start : start + per_page]

        deck_rows: list[dict[str, Any]] = []
        page_sfx = f"（第 {page}/{total_pages} 页）" if total_pages > 1 else ""
        lines = [f"【本群全部卡组】共 {len(display_decks)} 套{page_sfx}（发 /卡组 看开放卡池方格概率图 · 发 /图鉴 <卡组名> 看卡牌）："]
        for offset, d in enumerate(page_decks, 1):
            abs_idx = start + offset
            got, vis_total = owned_counts.get(d.deck_id, (0, 0))
            prob = prob_by_deck.get(d.deck_id)
            deck_rows.append({"index": abs_idx, "deck": d, "got": got, "total": vis_total, "prob": prob})
            st = self._deck_status_label(d, now)
            prob_txt = f" · 抽中 {prob * 100:.1f}%" if prob is not None and prob > 0 else ""
            lines.append(f"{abs_idx}. 《{d.name}》({d.slug}) · {st}{prob_txt} — 已收集 {got}/{vis_total}")
        png = await render_decks_v2(
            owner_name=speaker,
            deck_rows=deck_rows,
            active_deck_id="",
            persona_name=self.persona_name,
            scope=norm_scope,
            hidden_closed_count=hidden_closed,
            page=page,
            total_pages=total_pages,
            now=now,
            cache_dir=self.data_dir / "render_cache",
        )
        if png:
            rel = self._save_render(png, prefix="decks")
            lines.append(f"图片路径：{rel}")
            lines.append(f"请调用 send_message(images=[\"{rel}\"]) 把卡组总览发到群里。")
        return _ok("\n".join(lines))

    def _act_deck_switch(self, group_id: str, owner_id: str, query: str) -> dict[str, Any]:
        enforce_organic_deck_lifecycle(self, group_id, now=_now())
        q = query.strip()
        target = self.store.find_deck(group_id, q, include_warming=True, only_open=False) if q else None
        if target is not None:
            return _ok(
                f"现在 /抽卡 已改为从全部开放卡池统一抽取，不再需要切换卡组啦！"
                f"想翻看《{target.name}》里的卡牌可以直接发 /图鉴 {target.slug}，发 /卡组 可查看各卡组与稀有度概率图。"
            )
        return _ok(
            "现在 /抽卡 已改为从全部开放卡池统一抽取，不再需要切换卡组啦！"
            "直接发 /抽卡 开抽，发 /卡组 查看各卡组与稀有度概率图，发 /图鉴 <卡组名> 翻看具体卡组。"
        )

    def _act_deck_rates(self, group_id: str, args: dict[str, Any], *, can_manage: bool) -> dict[str, Any]:
        if not can_manage:
            return _ok("调整卡组权重与稀有度出率仅限临雀或月白操作哦。")
        query = str(args.get("deck") or args.get("slug") or args.get("name") or "").strip()
        if not query:
            return _ok("请指定要调整概率的卡组名或 slug。")
        d = self.store.find_deck(group_id, query, include_warming=True)
        if d is None:
            return _ok(f"未找到卡组「{query}」。")
        patch: dict[str, Any] = {}
        changed: list[str] = []
        if "draw_weight" in args and args.get("draw_weight") is not None:
            try:
                w = float(args["draw_weight"])
            except (TypeError, ValueError):
                return _ok("draw_weight 必须是大于 0 的数字哦。")
            if w <= 0:
                return _ok("draw_weight 必须大于 0。")
            patch["draw_weight"] = round(w, 3)
            changed.append(f"卡组基础权重={patch['draw_weight']}")
        if "pool_share" in args:
            raw_ps = args.get("pool_share")
            if raw_ps is None or str(raw_ps).strip() in ("", "0", "0.0", "none", "default"):
                patch["pool_share"] = None
                changed.append("固定占比=取消（恢复按权重分配）")
            else:
                try:
                    ps = float(raw_ps)
                except (TypeError, ValueError):
                    return _ok("pool_share 必须是 0~1（或 1~95 百分比）之间的数字哦。")
                if 1.0 < ps < 100.0:
                    ps = ps / 100.0
                if not (0.0 < ps < 1.0):
                    return _ok("pool_share 必须在 (0, 1) 之间（例如 0.80 表示 80%）。")
                patch["pool_share"] = round(ps, 4)
                changed.append(f"固定大池占比={ps * 100:.1f}%")
        if "rarity_rates" in args:
            raw_rr = args.get("rarity_rates")
            if raw_rr is None or raw_rr == {} or raw_rr == "default":
                patch["rarity_rates"] = None
                changed.append("组内稀有度=恢复默认(60/30/8/2)")
            else:
                norm = normalize_rarity_rates(raw_rr)
                if norm is None:
                    return _ok('rarity_rates 格式无效，请传如 {"R": 50, "SR": 35, "SSR": 12, "UR": 3}。')
                patch["rarity_rates"] = {r: round(norm[r] * 100.0, 2) for r in RARITIES}
                rr_txt = " / ".join(f"{r} {norm[r] * 100:.1f}%" for r in RARITIES if norm[r] > 0)
                changed.append(f"组内稀有度={rr_txt}")
        if not patch:
            return _ok("请至少提供 draw_weight 或 rarity_rates。")
        self.store.update_deck_caps(group_id, d.deck_id, patch)
        return _ok(
            f"已更新《{d.name}》({d.slug}) 的卡池概率配置：{'；'.join(changed)}。发 /卡组 可立即查看更新后的方格概率图。"
        )

    def _act_deck_inspect_topics(self, group_id: str, days: int = 21) -> dict[str, Any]:
        now = _now()
        opted = self.store.opted_out(group_id)
        digest = gather_topic_digest(
            self.state_db,
            group_id,
            now,
            days=max(3, min(60, days)),
            opted_out=opted,
            portraits_dir=self.portraits_dir,
            config_path=self.config_path,
            state_dsn=self.state_dsn,
        )
        existing = [
            f"{d.name}({d.slug}/{d.status}/{deck_style_meta(d, STYLE_CATALOG)['name']})"
            for d in self.store.decks(group_id, include_warming=True)
        ]
        db_styles = [
            f"{cs.style_id}:{cs.name}({cs.layout}/{cs.source})"
            for cs in self.store.list_card_styles(group_id, include_archived=False)
        ]
        bases = " / ".join(f"{k}({v['name']})" for k, v in STYLE_CATALOG.items()) + " / custom(自由HTML模板)"
        return _ok(
            format_topic_digest(digest)
            + "\n\n已有卡组：" + ("、".join(existing) if existing else "无")
            + "\n数据库已存卡面样式（card_styles）：" + (" / ".join(db_styles) if db_styles else "无")
            + "\n可用实体卡底座结构（新卡组需原创 style_name + style_spec，可选 custom_css / html_template，直接入库）：" + bases
        )

    def _act_style_list(self, group_id: str, *, include_archived: bool = False) -> dict[str, Any]:
        rows = self.store.list_card_styles(group_id, include_archived=include_archived)
        if not rows:
            return _ok("当前数据库 card_styles 中暂无可用样式。")
        lines = [f"【数据库卡面样式表 card_styles】共 {len(rows)} 套："]
        for cs in rows:
            cfg = cs.config or {}
            acc = cfg.get("accent") or ""
            bg = cfg.get("bg_primary") or ""
            flags: list[str] = []
            if cs.custom_css:
                flags.append("含CSS")
            if cs.html_template:
                flags.append("含HTML模板")
            if cs.archived:
                flags.append("已归档")
            flag_str = f" [{'·'.join(flags)}]" if flags else ""
            lines.append(
                f"- `{cs.style_id}` | {cs.name} | layout={cs.layout} | source={cs.source}"
                + (f" | bg={bg} accent={acc}" if (bg or acc) else "")
                + flag_str
            )
        return _ok("\n".join(lines))

    def _act_style_save(
        self,
        group_id: str,
        args: dict[str, Any],
        *,
        can_manage: bool,
    ) -> dict[str, Any]:
        if not can_manage:
            return _ok("修改或保存卡面样式表目前仅限临雀或月白操作哦。")
        now_iso = _now().isoformat()
        deck_q = str(args.get("deck") or "").strip()
        target_deck = self.store.find_deck(group_id, deck_q, include_warming=True) if deck_q else None
        if deck_q and target_deck is None:
            return _ok(f"未找到卡组「{deck_q}」，无法绑定样式。")

        raw_sid = str(args.get("style_id") or "").strip()
        if not raw_sid and target_deck is not None:
            raw_sid = target_deck.style_id or f"{group_id}:{target_deck.slug}"
        if not raw_sid:
            seed_name = str(args.get("style_name") or args.get("name") or args.get("slug") or "style").strip()
            raw_sid = f"{group_id}:{_slugify(seed_name, fallback_prefix='style')}"

        existing = self.store.card_style(raw_sid)
        base_cfg = dict(existing.config or {}) if existing else {}
        base_layout = existing.layout if existing else "starlight"
        base_name = existing.name if existing else ""
        base_css = existing.custom_css if existing else ""
        base_tpl = existing.html_template if existing else ""

        incoming_spec = dict(args.get("style_spec") or {}) if isinstance(args.get("style_spec"), dict) else {}
        merged_spec = {**base_cfg, **incoming_spec}
        req_layout_raw = str(args.get("style") or "").strip()
        req_layout = _normalize_style(req_layout_raw, default="") if req_layout_raw else base_layout
        new_name = str(args.get("style_name") or args.get("name") or incoming_spec.get("style_name") or base_name or raw_sid.split(":")[-1]).strip()
        new_art_style = str(args.get("art_style") or incoming_spec.get("art_style") or base_cfg.get("art_style") or "").strip()
        new_css = str(args["custom_css"]).strip() if "custom_css" in args and args["custom_css"] is not None else base_css
        new_tpl = str(args["html_template"]).strip() if "html_template" in args and args["html_template"] is not None else base_tpl
        archived_flag = bool(args["archived"]) if "archived" in args else (existing.archived if existing else False)

        # Normalize palette & contrast via bespoke resolver whenever spec/layout/template provided
        norm_layout, resolved_cfg = resolve_deck_style_config(
            style_catalog=STYLE_CATALOG,
            requested_style="custom" if new_tpl else req_layout,
            style_name=new_name,
            style_spec=merged_spec,
            art_style=new_art_style,
            custom_css=new_css,
            html_template=new_tpl,
            deck_name=target_deck.name if target_deck else new_name,
            deck_theme=target_deck.theme if target_deck else "",
            deck_slug=target_deck.slug if target_deck else raw_sid.split(":")[-1],
            force_bespoke=True,
        )
        # Preserve explicit style_name if caller set one explicitly
        resolved_cfg["style_name"] = new_name[:24]
        resolved_cfg["style_id"] = raw_sid

        saved = self.store.upsert_card_style(
            style_id=raw_sid,
            group_id=existing.group_id if existing else group_id,
            name=new_name[:24],
            layout=norm_layout,
            config=resolved_cfg,
            custom_css=new_css,
            html_template=new_tpl,
            source=existing.source if existing else "curated",
            archived=archived_flag,
            now=now_iso,
        )
        bound_note = ""
        if target_deck is not None:
            self.store.set_deck_style(
                group_id,
                target_deck.deck_id,
                style_id=saved.style_id,
                layout=saved.layout,
                style_config=saved.config,
            )
            bound_note = f"\n已实时绑定到卡组《{target_deck.name}》，下一次渲染将立即生效！"
        return _ok(
            f"【卡面样式已保存入库】style_id=`{saved.style_id}` | 名称：{saved.name} | 底座：{saved.layout}"
            f" | bg={saved.config.get('bg_primary','')} accent={saved.config.get('accent','')}"
            + (" | 已启用自定义HTML模板" if saved.html_template else "")
            + (" | 已附加自定义CSS" if saved.custom_css else "")
            + bound_note
        )

    async def _act_card_update(
        self,
        group_id: str,
        args: dict[str, Any],
        *,
        can_edit: bool,
        is_master: bool = False,
        actor_id: str = "",
    ) -> dict[str, Any]:
        if not can_edit:
            return _ok("单卡编辑仅限月白或临雀通过工具操作哦。")
        q = str(args.get("card") or "").strip()
        deck_q = str(args.get("deck") or "").strip()
        if not q:
            return _ok("请指定要编辑的卡片编号、组内序号或名字（card）。")
        pool: list[Card]
        if deck_q:
            d = self.store.find_deck(group_id, deck_q, include_warming=True)
            if d is None:
                return _ok(f"未找到卡组「{deck_q}」。")
            pool = self.store.cards(group_id, deck_id=d.deck_id)
        else:
            pool = self.store.cards(group_id)

        stripped = re.sub(r"^(?:no\.?|#|＃|号)+", "", q, flags=re.IGNORECASE).rstrip("号").strip()
        target: Card | None = None
        if stripped.isdigit():
            num = int(stripped)
            if deck_q:
                target = next((c for c in pool if c.deck_seq == num or c.no == num), None)
            else:
                target = next((c for c in pool if c.no == num), None)
        if target is None:
            matches = [c for c in pool if c.card_id == q or card_matches(c, q)]
            if len(matches) == 1:
                target = matches[0]
            elif len(matches) > 1:
                decks_by_id = {dk.deck_id: dk for dk in self.store.decks(group_id, include_warming=True)}
                # Prefer active (non-archived) V2 cards when user didn't specify deck or exact No.
                active_matches = [
                    c for c in matches
                    if not (c.deck_id in decks_by_id and decks_by_id[c.deck_id].archived)
                ]
                if len(active_matches) == 1:
                    target = active_matches[0]
                else:
                    show_list = active_matches or matches
                    opts = "\n".join(
                        f"- {c.label} [{decks_by_id[c.deck_id].name if c.deck_id in decks_by_id else '未分组'}] {c.rarity} {c.subject_name}「{c.title}」"
                        for c in show_list[:8]
                    )
                    return _ok(f"匹配到多张叫「{q}」的卡，请传具体编号（如 card=\"{show_list[0].no}\"）来避免改错：\n{opts}")
        if target is None:
            return _ok(f"未找到匹配「{q}」的卡片。")

        target_deck = self.store.deck(group_id, target.deck_id) if target.deck_id else None
        if target_deck is not None and target_deck.archived and not is_master:
            return _ok(
                f"{target.label}「{target.title}」属于《{target_deck.name}》绝版典藏老卡，默认锁定保持原样，仅限临雀本人授权修改哦。"
            )

        patch: dict[str, Any] = {}
        changed_fields: list[str] = []
        notes_extra: list[str] = []

        # 1) Editorial copy fields
        non_empty_text_limits = (
            ("subject_name", "卡名", 24),
            ("title", "标题", 32),
            ("skill_name", "技能名", 20),
            ("skill_text", "技能文案", 160),
        )
        for key, label, maxlen in non_empty_text_limits:
            if key in args and args[key] is not None:
                val = str(args[key]).strip()
                if not val:
                    return _ok(f"`{key}`（{label}）不能为空哦。")
                patch[key] = val[:maxlen]
                changed_fields.append(label)

        if "note" in args and args["note"] is not None:
            val = str(args["note"]).strip()
            if not val:
                return _ok(
                    f"`note`（{self.persona_name}写在卡面底部的话）不能清空成空白，否则卡面底部「—— {self.persona_name}：」会空掉哦！"
                    f"想撤掉旧批注时，请顺手用你自己的语气重写一句新的简短批注（10–35 字），或者不传 note 保留原句。"
                )
            patch["note"] = val[:160]
            changed_fields.append("卡角批注")

        if "quote" in args and args["quote"] is not None:
            val = str(args["quote"]).strip()
            patch["quote"] = val[:140]
            changed_fields.append("原话")

        if "tags" in args and args["tags"] is not None:
            raw_tags = args["tags"]
            if isinstance(raw_tags, str):
                parts = [p.strip() for p in re.split(r"[,，、/|\s]+", raw_tags) if p.strip()]
            elif isinstance(raw_tags, list):
                parts = [str(p).strip() for p in raw_tags if str(p).strip()]
            else:
                return _ok("`tags` 必须是字符串数组（例如 [\"跨城预警\", \"地震雷达\"]，传 [] 可清空）。")
            patch["tags"] = [p[:16] for p in parts[:4]]
            changed_fields.append("梗标签")

        # 2) Optional per-card visual style_override (full backwards compatibility)
        style_touched = False
        if "style_override" in args and args["style_override"] is not None:
            raw_ovr = args["style_override"]
            if not isinstance(raw_ovr, dict):
                return _ok("`style_override` 必须是 JSON 对象。")
            if not raw_ovr:
                merged_ovr: dict[str, Any] = {}
            else:
                merged_ovr = dict(target.style_override or {})
                for k, v in raw_ovr.items():
                    if v is None or v == "":
                        merged_ovr.pop(k, None)
                    else:
                        merged_ovr[k] = v
            patch["style_override"] = merged_ovr
            changed_fields.append("单卡样式")
            style_touched = True

        # 3) Optional cleanup of old star-up whispers stored on owned rows
        want_clear_whispers = bool(args.get("clear_owned_notes", False))
        whisper_kw = str(args.get("clear_owned_notes_keyword") or "").strip()
        if whisper_kw:
            want_clear_whispers = True

        if not patch and not want_clear_whispers:
            return _ok(
                "请至少提供一项要修改的内容：文案字段（title / subject_name / skill_name / skill_text / note / quote / tags）、"
                "单卡样式（style_override），或 clear_owned_notes=true（清理旧升星悄悄话）。"
            )

        req_rar = str(args.get("rarity") or "").strip().upper()
        if req_rar and req_rar != target.rarity:
            notes_extra.append("注：单卡编辑不改动稀有度、限量与持有数。")

        refreshed = self.store.edit_card_fields(group_id, target.card_id, patch=patch) or target
        cleared_whispers = 0
        if want_clear_whispers:
            cleared_whispers = self.store.clear_card_owned_notes(
                group_id, target.card_id, keyword=whisper_kw
            )
            changed_fields.append("升星悄悄话清理")

        log.info(
            "card_update group=%s card=%s id=%s actor_id=%s is_master=%s fields=%s cleared_whispers=%d",
            group_id,
            refreshed.label,
            refreshed.card_id,
            actor_id,
            is_master,
            ",".join(changed_fields),
            cleared_whispers,
        )

        prefix = "card_ovr" if (style_touched and len(patch) == 1 and not want_clear_whispers) else "card_edit"
        rel = await self._render_card_to_home(refreshed, None, prefix=prefix)

        if style_touched and len(patch) == 1 and not want_clear_whispers:
            return _ok(
                f"【单卡样式微调已入库】{refreshed.label}「{refreshed.title}」\n"
                f"当前覆盖参数：{json.dumps(refreshed.style_override, ensure_ascii=False)}\n"
                f"预览图路径：{rel}\n"
                f"图片路径：{rel}\n"
                f"请调用 send_message(images=[\"{rel}\"]) 把微调后的新版卡面展示给群友！"
            )

        out_lines = [
            f"【单卡编辑已入库】{refreshed.label}「{refreshed.title}」（已更新：{'、'.join(changed_fields)}）",
            self._card_summary(refreshed),
        ]
        if style_touched:
            out_lines.append(f"当前样式覆盖：{json.dumps(refreshed.style_override, ensure_ascii=False)}")
        if want_clear_whispers:
            out_lines.append(
                f"升星悄悄话清理：已清理 {cleared_whispers} 位持有人的匹配悄悄话"
                if cleared_whispers > 0
                else "升星悄悄话清理：当前没有需要清理的旧悄悄话"
            )
        out_lines.extend(notes_extra)
        out_lines.append(f"图片路径：{rel}")
        out_lines.append(
            f"请调用 send_message(images=[\"{rel}\"]) 把改好的新版卡面发到群里给群友过目！"
        )
        return _ok("\n".join(out_lines))

    async def _act_art_redraw(
        self,
        group_id: str,
        args: dict[str, Any],
        *,
        can_manage: bool,
    ) -> dict[str, Any]:
        if not can_manage:
            return _ok("重绘卡片插画目前仅限临雀或月白操作哦。")
        q = str(args.get("card") or "").strip()
        deck_q = str(args.get("deck") or "").strip()
        if not q:
            return _ok("请指定要重绘插画的卡片编号、组内序号或名字（card）。")
        pool: list[Card]
        if deck_q:
            d = self.store.find_deck(group_id, deck_q, include_warming=True)
            if d is None:
                return _ok(f"未找到卡组「{deck_q}」。")
            pool = self.store.cards(group_id, deck_id=d.deck_id)
        else:
            pool = self.store.cards(group_id)

        stripped = q.lstrip("#＃号").rstrip("号").strip()
        target: Card | None = None
        if stripped.isdigit():
            num = int(stripped)
            if deck_q:
                target = next((c for c in pool if c.deck_seq == num or c.no == num), None)
            else:
                target = next((c for c in pool if c.no == num), None)
        if target is None:
            target = next((c for c in pool if c.card_id == q or card_matches(c, q)), None)
        if target is None:
            return _ok(f"未找到匹配「{q}」的卡片。")

        scene_override = str(args.get("scene") or "").strip()
        fix_hint = str(args.get("fix_hint") or args.get("note") or "").strip()
        raw_refs = args.get("ref_names")
        extra_ref_names = (
            [str(x).strip() for x in raw_refs if str(x).strip()]
            if isinstance(raw_refs, list)
            else ([str(raw_refs).strip()] if isinstance(raw_refs, str) and raw_refs.strip() else None)
        )
        if scene_override:
            self.store.set_art_prompt(target.card_id, scene_override)

        old_art = target.art
        ok = False
        async with self._art_lock:
            ok = await paint_deck_art(
                self,
                {"group_id": group_id, "card_id": target.card_id, "kind": KIND_DECK_ART},
                force_redraw=True,
                scene_override=scene_override,
                fix_hint=fix_hint,
                extra_ref_names=extra_ref_names,
            )
        if not ok:
            return _ok(f"重绘 {target.label}「{target.title}」插画未通过质检或生图失败，已保留原图，请稍后重试或补充 fix_hint。")

        # Clean up replaced art file only after new art succeeded
        if old_art:
            old_p = self.data_dir / "art" / Path(old_art).name
            with contextlib.suppress(OSError):
                if old_p.is_file():
                    old_p.unlink()

        refreshed = self.store.card(group_id, target.card_id) or target
        qc_info = (refreshed.art_meta or {}).get("qc") or {}
        rel = await self._render_card_to_home(refreshed, None, prefix="redraw")
        qc_line = (
            f" | 质检评分={qc_info.get('score')}/10（第 {qc_info.get('attempts', 1)} 稿通过）"
            if qc_info.get("score")
            else ""
        )
        return _ok(
            f"【插画重绘完成】{refreshed.label} {refreshed.rarity}「{refreshed.title}」{qc_line}\n"
            f"图片路径：{rel}\n"
            f"请调用 send_message(images=[\"{rel}\"]) 把重绘后的新版卡面展示给群友！"
        )

    async def _act_deck_create(
        self,
        group_id: str,
        args: dict[str, Any],
        *,
        can_manage: bool,
        is_master: bool = False,
    ) -> dict[str, Any]:
        if not can_manage:
            return _ok("企划和创建新主题卡组目前由临雀或月白主持哦。")
        name = str(args.get("name") or args.get("deck") or "").strip()
        theme = str(args.get("theme") or "").strip()
        subtitle = str(args.get("subtitle") or "").strip()
        slug = str(args.get("slug") or "").strip()
        default_source = "curated" if is_master else "organic"
        source = str(args.get("source") or default_source).strip() or default_source
        raw_style = str(args.get("style") or "").strip()
        style = raw_style if raw_style else "auto"
        style_id = str(args.get("style_id") or "").strip()
        style_name = str(args.get("style_name") or "").strip()
        style_spec = args.get("style_spec") if isinstance(args.get("style_spec"), dict) else None
        art_style = str(args.get("art_style") or "").strip()
        specs = args.get("cards") if isinstance(args.get("cards"), list) else None
        make_default = bool(args.get("make_default", True))
        target_cards = int(args.get("target_cards") or 10)
        days = int(args.get("days") or 21)
        custom_css = str(args.get("custom_css") or "").strip()
        html_template = str(args.get("html_template") or "").strip()
        raw_ttl = args.get("ttl_days")
        ttl_days = int(raw_ttl) if raw_ttl is not None and str(raw_ttl).strip() != "" else None
        raw_weight = args.get("draw_weight")
        draw_weight: float | None = None
        if raw_weight is not None and str(raw_weight).strip() != "":
            try:
                fw = float(raw_weight)
                if fw > 0:
                    draw_weight = fw
            except (TypeError, ValueError):
                pass
        rarity_rates = args.get("rarity_rates") if isinstance(args.get("rarity_rates"), dict) else None
        if not name and not theme and not specs:
            return _ok("创建卡组需要至少提供 name / theme（或 cards 选题清单）。")
        async with self._mint_lock:
            deck, msg = await create_and_warm_deck(
                self,
                group_id,
                now=_now(),
                name=name,
                theme=theme,
                subtitle=subtitle,
                slug=slug,
                style=style,
                style_id=style_id,
                style_name=style_name,
                style_spec=style_spec,
                art_style=art_style,
                source=source,
                specs=specs,
                make_default=make_default,
                target_cards=target_cards,
                days=days,
                custom_css=custom_css,
                html_template=html_template,
                ttl_days=ttl_days,
                draw_weight=draw_weight,
                rarity_rates=rarity_rates,
            )
        if deck is None:
            return _ok(msg)
        return _ok(f"【卡组创建成功】slug={deck.slug} | style_id={deck.style_id} | source={deck.source} | status={deck.status}\n{msg}")

    def _act_deck_seal(self, group_id: str, query: str, *, can_manage: bool) -> dict[str, Any]:
        if not can_manage:
            return _ok("封箱卡组仅限临雀或月白操作哦。")
        d = self.store.find_deck(group_id, query, include_warming=True)
        if d is None:
            return _ok(f"未找到卡组「{query}」。")
        self.store.set_deck_status(group_id, d.deck_id, DECK_STATUS_SEALED, now=_now().isoformat())
        return _ok(f"已将《{d.name}》封箱定版（已退出可抽取卡组列表，原有卡片与图鉴永久保留可查，随时可用 /卡组 开池 复刻）。")

    async def _act_deck_open(self, group_id: str, query: str, *, can_manage: bool) -> dict[str, Any]:
        if not can_manage:
            return _ok("开池卡组仅限临雀或月白操作哦。")
        d = self.store.find_deck(group_id, query, include_warming=True)
        if d is None:
            return _ok(f"未找到卡组「{query}」。")
        updated = self.store.set_deck_status(group_id, d.deck_id, DECK_STATUS_OPEN, now=_now().isoformat(), make_default=True)
        if updated:
            self.store.mark_deck_announced(group_id, updated.deck_id)
        return _ok(f"已将《{d.name}》正式开池并设为本群默认卡组！")

    async def _act_mint_special(self, group_id: str, args: dict[str, Any], *, can_manage: bool) -> dict[str, Any]:
        if not can_manage:
            return _ok("收录共创特典卡仅限临雀或月白操作哦。")
        title = str(args.get("title") or "").strip()[:12]
        skill_name = str(args.get("skill_name") or "").strip()[:10]
        skill_text = str(args.get("skill_text") or "").strip()[:40]
        note = str(args.get("note") or "").strip()[:40]
        if not all((title, skill_name, skill_text, note)):
            return _ok("收录特典卡需要填写 title、skill_name、skill_text 和 note。")
        rarity = str(args.get("rarity") or "SSR").strip().upper()
        if rarity not in ("SR", "SSR", "UR"):
            rarity = "SSR"
        quote = str(args.get("quote") or "").strip()[:60]
        tags = [str(t).strip()[:6] for t in (args.get("tags") or []) if str(t).strip()][:3]
        raw_rel_ids = args.get("related_ids") or []
        raw_rel_names = args.get("related_names") or []
        if isinstance(raw_rel_ids, str):
            raw_rel_ids = [raw_rel_ids]
        if isinstance(raw_rel_names, str):
            raw_rel_names = [raw_rel_names]
        rel_ids = [canonical_user_id(str(x)) for x in raw_rel_ids if bare_qq_uid(str(x))]
        rel_names = [clean_display_name(str(x)) for x in raw_rel_names if clean_display_name(str(x))]

        deck_q = str(args.get("deck") or "").strip()
        if deck_q and deck_q.lower() in {"liaozhai", "聊斋", "志异", "聊斋志异"}:
            target_deck = self.store.ensure_liaozhai_deck(group_id, _now().isoformat())
        else:
            target_deck = self.store.find_deck(group_id, deck_q, include_warming=True) if deck_q else self.store.default_deck(group_id)
        if target_deck is None:
            target_deck = self.store.ensure_core_deck(group_id, _now().isoformat())

        is_liaozhai = target_deck.slug == "liaozhai"
        raw_ct = str(args.get("card_type") or (KIND_MOMENT if is_liaozhai else KIND_SPECIAL)).strip().lower()
        effective_ct = raw_ct if raw_ct in (KIND_MOMENT, KIND_RELIC, KIND_DUO, KIND_SPECIAL) else (KIND_MOMENT if is_liaozhai else KIND_SPECIAL)
        supply = int(args.get("supply") or (MOMENT_SUPPLY if rarity == "UR" else 0))
        now_iso = _now().isoformat()
        card = self.store.add_card(
            group_id=group_id,
            subject_id=rel_ids[0] if rel_ids else "",
            subject_name=rel_names[0] if rel_names else title,
            subject_uid=bare_qq_uid(rel_ids[0]) if rel_ids else "",
            rarity=rarity,
            title=title,
            skill_name=skill_name,
            skill_text=skill_text,
            note=note,
            stats={},
            now=now_iso,
            kind=KIND_MOMENT if effective_ct == KIND_MOMENT else KIND_SPECIAL,
            quote=quote,
            supply=supply,
            deck_id=target_deck.deck_id,
            card_type=effective_ct,
            related_ids=rel_ids,
            related_names=rel_names or [title],
            tags=tags,
            art_prompt=str(args.get("scene") or "").strip()[:140],
        )

        # Optional local image_path (resolved safely under home_dir, data_dir, or portraits_dir)
        img_raw = str(args.get("image_path") or "").strip()
        if img_raw:
            candidates: list[Path] = []
            if img_raw.startswith("~/"):
                candidates.append(self.home_dir / img_raw[2:])
            else:
                p = Path(img_raw)
                if p.is_absolute():
                    candidates.append(p)
                else:
                    candidates.extend([self.home_dir / img_raw, self.data_dir / img_raw, self.portraits_dir / img_raw])
            allowed_roots = [self.home_dir.resolve(), self.data_dir.resolve(), self.portraits_dir.resolve()]
            for cand in candidates:
                try:
                    resolved = cand.resolve()
                    if resolved.is_file() and any(str(resolved).startswith(str(rt)) for rt in allowed_roots):
                        art_name = f"special_{card.card_id[:8]}_{int(time.time())}{resolved.suffix or '.png'}"
                        (self.data_dir / "art" / art_name).write_bytes(resolved.read_bytes())
                        self.store.set_art(
                            card.card_id,
                            art_name,
                            likeness=False,
                            art_meta={
                                "kind": "special_upload",
                                "deck_id": target_deck.deck_id,
                                "source_file": resolved.name,
                                "painted_at": now_iso,
                            },
                        )
                        card = self.store.card(group_id, card.card_id) or card
                        break
                except OSError:
                    continue
        elif is_liaozhai and self.amkr.configured:
            self.store.add_art_job(
                group_id=group_id, card_id=card.card_id, kind=KIND_DECK_ART, now=now_iso
            )

        rel = await self._render_card_to_home(card, None, prefix="special")
        return _ok(
            f"【特典卡收录成功】已将 {card.label} {card.rarity}「{card.title}」收入卡组《{target_deck.name}》！\n"
            f"{self._card_summary(card)}\n"
            f"图片路径：{rel}\n"
            f"请调用 send_message(images=[\"{rel}\"]) 把新收录的特典卡展示给群友！"
        )

    def _act_charges(self, group_id: str, owner_id: str, speaker: str, *, include_running: bool = False) -> dict[str, Any]:
        now = _now()
        charges = self._sync_player_charges(
            group_id, owner_id, now=now, name=speaker, include_running=include_running
        )
        compact = format_charges_compact(charges, now=now, persona_name=self.persona_name)
        return _ok(
            f"{compact}\n"
            f"请用你自己的语气简洁告诉 {speaker} 当前剩余抽卡次数和各槽情况。"
        )

    async def _act_help(self, group_id: str) -> dict[str, Any]:
        now = _now()
        enforce_organic_deck_lifecycle(self, group_id, now=now)
        open_decks = [d for d in self.store.decks(group_id, include_warming=False) if d.drawable]
        hours = int(REGEN_INTERVAL.total_seconds() // 3600)
        sections = [
            ("抽卡与开放大池", [
                ("/抽卡 [N|xN|概率]", "默认单抽；N 为 1 到 10 的整数；概率看概率图"),
                ("/次数", f"查当前可用次数与恢复倒计时（也可直接问{self.persona_name}）"),
                ("/卡组 [全部|卡组名]", "看开放卡池方格概率图；加「全部」看封箱与 S0"),
                ("/图鉴 [卡组|缺|可升星|人名] [页]", "分页查看卡组进度、缺卡、可升星或某人跨卡组全卡集"),
                ("/卡 <编号|卡组 序号|名字>", "查看已抽到的实体卡面（重名自动列紧凑编号目录）"),
            ]),
            ("互动与养成", [
                ("/送卡 <人> <编号>", "把一张可转让卡送给群友"),
                ("/交换 <人> <我的> <他的>", "发起换卡（10 分钟内 /同意交换 或 /拒绝交换）"),
                ("/升星 <编号>", f"消耗重复卡升星解锁2★/3★卡面特效与悄悄话；常驻池R卡满3★自动赠对应SSR；满3★再抽自动转星象碎片({SHARDS_PER_DRAW}碎片=1抽)"),
            ]),
            ("我的卡与隐私", [
                ("/我的卡", "看画着你的卡与头号收藏家（/我的卡 收藏家）"),
                ("/我的卡 重铸", "按最近聊天与新梗重画自己的常驻卡（保留星级）"),
                ("/我的卡 不画我 / 画我", "已登记立绘默认可用于立绘/SSR插画，随时开关"),
                ("/我的卡 退出 / 加入", "退出并清理自己的卡 / 重新加入图鉴"),
            ]),
        ]
        facts = [
            f"每{hours}小时自然恢复1抽(上限{REGEN_MAX})",
            f"每日首言+1(上限{DAILY_CHAT_MAX})",
            f"每日互动{self.persona_name}+1(上限{BOT_INTERACT_MAX})",
            f"默认60/30/8/2 · {PITY_AT}抽保底",
        ]
        png = await render_help_v2(
            sections,
            persona_name=self.persona_name,
            facts=facts,
            regen_hours=hours,
            regen_max=REGEN_MAX,
            daily_chat_max=DAILY_CHAT_MAX,
            bot_interact_max=BOT_INTERACT_MAX,
            pity_at=PITY_AT,
            organic_ttl_days=ORGANIC_DECK_TTL_DAYS,
            max_organic_decks=MAX_ORGANIC_DECKS,
            active_decks=open_decks,
            now=now,
            cache_dir=self.data_dir / "render_cache",
        )
        rel = self._save_render(png, prefix="help")
        pool_summary = "、".join(f"《{d.name}》" for d in open_decks) if open_decks else "《常驻普通群友集》"
        return _ok(
            f"已生成群友图鉴玩法卡（当前开放大池：{pool_summary}；统一大池抽卡，默认 R60%/SR30%/SSR8%/UR2%，发 /卡组 看方格概率图）。\n"
            "/抽卡 默认单抽；/抽卡 N 或 /抽卡 xN 可抽 1 到 10 张。\n"
            f"抽卡次数获取（均静默入账，发 /次数 或直接问{self.persona_name}可查）："
            f"每 {hours} 小时自然恢复 1 次（上限 {REGEN_MAX}）；"
            f"每日首次发言 +1（上限 {DAILY_CHAT_MAX}）；"
            f"每日首次与{self.persona_name}互动 +1（上限 {BOT_INTERACT_MAX}）；{PITY_AT} 抽保底。\n"
            f"图片路径：{rel}\n"
            f"请调用 send_message(images=[\"{rel}\"]) 把玩法卡发到群里，顺口热情介绍一下怎么玩。"
        )

    def _pick_open(
        self, group_id: str, owner_id: str, pool_inputs: list[tuple[Deck, list[Card]]], pity: int,
    ) -> DrawResult | Deck | None:
        """Single and batch share rolls. A bare Deck requests the first personal SP mint."""
        odds = compute_pool_odds(pool_inputs)
        if not odds.entries:
            return None
        if pity + 1 >= PITY_AT and odds.has_high_rarity:
            return draw_from_pool(pool_inputs, self.rng, pity=pity)
        chosen = self.rng.choices(odds.entries, weights=[e.deck_prob for e in odds.entries], k=1)[0]
        if chosen.has_personal_sp:
            card = self.store.personal_sp_card(group_id, chosen.deck.deck_id, owner_id)
            if card is None:
                return chosen.deck
            owned = self.store.owned(group_id, owner_id, card.card_id)
            if owned is None:
                return DrawResult(card, SP, pity + 1, chosen.deck)
            rate = float((chosen.deck.caps or {}).get("personal_sp_dup_rate") or 0.14)
            needs_more = (
                (card.rarity or "").upper() != SSP
                and owned.stars + max(0, owned.copies - 1) < MAX_STARS
            )
            if needs_more and rate > 0 and self.rng.random() < rate:
                return DrawResult(card, SP, pity + 1, chosen.deck)
        card, rolled = roll_card_in_entry(chosen, self.rng)
        return DrawResult(card, rolled, 0 if card.rarity in ("SSR", "UR") else pity + 1, chosen.deck)

    def _settle_batch(
        self, group_id: str, owner_id: str, speaker: str, now: datetime, count: int,
    ) -> tuple[list[tuple[Card, int]], int, list[str], dict[str, int]]:
        label = BATCH_NAMES[count]
        rows: list[tuple[Card, int]] = []
        facts: list[str] = []
        shards_gained = 0
        draws_exchanged = 0
        with self.store.draw_transaction(group_id, owner_id):
            charges = self._sync_player_charges(group_id, owner_id, now=now, name=speaker)
            if charges.total < count:
                raise DrawUnavailable(f"{label}需要 {count} 次，当前只有 {charges.total} 次。")
            self.store.mark_playing(group_id, now.isoformat())
            enforce_organic_deck_lifecycle(self, group_id, now=now)
            decks = self.store.decks(group_id, include_warming=False)
            active = [deck for deck in decks if deck.drawable]
            if decks and not active:
                raise DrawUnavailable("当前没有开放抽取的卡组。")
            pity = self.store.player(group_id, owner_id).pity
            for _ in range(count):
                for _attempt in range(_SOLD_OUT_RETRIES):
                    # Re-read limited supply, ownership and SP progress after every award.
                    if active:
                        inputs = self._open_pool_inputs(group_id, owner_id, active)
                        pick = self._pick_open(group_id, owner_id, inputs, pity)
                        if isinstance(pick, Deck):
                            card = self.store.add_card(
                                group_id=group_id, deck_id=pick.deck_id, now=now.isoformat(),
                                **personal_sp_fields(owner_id, speaker),
                            )
                            pick = DrawResult(card, SP, pity + 1, pick)
                    else:
                        pool = self.store.drawable_cards(group_id, exclude_owned_limited_for=owner_id)
                        pick = draw(pool, self.rng, pity=pity, lucky=False)
                    if pick is None:
                        raise DrawUnavailable(f"当前卡池无法完成{label}。")
                    draw_meta: dict[str, Any] = {}
                    try:
                        copies, _, charges = self.store.record_draw(
                            group_id=group_id, owner_id=owner_id, card=pick.card,
                            pity_after=pick.pity_after, now=now.isoformat(), name=speaker,
                            out_meta=draw_meta,
                        )
                    except SoldOut:
                        continue
                    pity = pick.pity_after
                    if draw_meta.get("shard_converted"):
                        shards_gained += int(draw_meta.get("shards_gained") or 1)
                        draws_exchanged += int(draw_meta.get("draws_exchanged") or 0)
                        rows.append((pick.card, 0))
                    else:
                        rows.append((pick.card, copies))
                        facts.extend(self._fan_news(group_id, pick.card, owner_id, speaker).facts)
                    break
                else:
                    raise DrawUnavailable("限量卡库存发生变化，请重试。")
        shard_summary = {
            "shards_gained": shards_gained,
            "draws_exchanged": draws_exchanged,
            "shards_now": charges.astral_shards,
        }
        return rows, charges.total, facts, shard_summary

    async def _act_draw_batch(
        self, group_id: str, owner_id: str, speaker: str, count: int,
    ) -> dict[str, Any]:
        label = BATCH_NAMES[count]
        try:
            rows, remaining, facts, shard_summary = self._settle_batch(group_id, owner_id, speaker, _now(), count)
        except DrawUnavailable as exc:
            return _ok(f"{exc}未扣次数。")
        except NoCharges:
            return _ok(f"次数不足，{label}已取消，未扣次数。")

        shards_gained = shard_summary["shards_gained"]
        draws_exchanged = shard_summary["draws_exchanged"]
        shards_now = shard_summary["shards_now"]
        shard_suffix = ""
        if shards_gained > 0:
            if draws_exchanged > 0:
                shard_suffix = (
                    f" · 满星转化星象碎片 +{shards_gained}"
                    f"（已自动兑 +{draws_exchanged} 抽，当前碎片 {shards_now}/{SHARDS_PER_DRAW}）"
                )
            else:
                shard_suffix = (
                    f" · 满星转化星象碎片 +{shards_gained}"
                    f"（当前碎片 {shards_now}/{SHARDS_PER_DRAW}，满 {SHARDS_PER_DRAW} 兑 1 抽）"
                )

        # Deliver only committed results. A broken image must not invite a second spend.
        lines = [f"【{label}成功】新增 {sum(n == 1 for _, n in rows)} 张，剩余 {remaining} 抽{shard_suffix}"]
        if facts:
            lines.append("里程碑喜报：" + "；".join(facts))
        try:
            unique_cards: list[Card] = []
            seen_ids: set[str] = set()
            for card, _ in rows:
                if card.card_id not in seen_ids:
                    seen_ids.add(card.card_id)
                    unique_cards.append(card)
            decks_by_id, deck_totals = self._deck_render_context(group_id)
            owned_by_id = {c.card_id: self.store.owned(group_id, owner_id, c.card_id) for c in unique_cards}
            rendered_list = await asyncio.gather(
                *(
                    self._render_card_png(
                        card,
                        owned_by_id.get(card.card_id),
                        decks_by_id=decks_by_id,
                        deck_totals=deck_totals,
                    )
                    for card in unique_cards
                )
            )
            card_images = {c.card_id: png for c, png in zip(unique_cards, rendered_list)}
            png = await asyncio.to_thread(
                render_draw_batch,
                rows,
                remaining,
                self._resolve_art_bytes,
                shards_gained=shards_gained,
                draws_exchanged=draws_exchanged,
                shards_now=shards_now,
                card_images=card_images,
            )
            lines.append("图片路径：" + self._save_render(png, prefix=f"draw{count}"))
        except Exception:
            log.exception("%s image failed after settlement", label)
            for card, copies in rows:
                badge = "星象碎片 +1" if copies == 0 else ("NEW" if copies == 1 else f"持有 {copies} 张")
                lines.append(f"{card.label} {card.rarity} {card.name} · {badge}")
        return _ok("\n".join(lines))

    async def _act_draw(
        self,
        group_id: str,
        owner_id: str,
        speaker: str,
        *,
        deck_q: str = "",
        include_running: bool = False,
    ) -> dict[str, Any]:
        now = _now()
        charges = self._sync_player_charges(
            group_id, owner_id, now=now, name=speaker, include_running=include_running
        )
        if charges.total <= 0:
            today = local_day_str(now)
            rem = charges.next_regen_delta(now)
            tips: list[str] = []
            if charges.last_chat_day != today:
                tips.append("今天在群里发一句话还能静默 +1 次")
            if charges.last_interact_day != today:
                tips.append(f"今天和{self.persona_name}聊一句/戳一戳还能静默 +1 次")
            tip_line = f"提示：{'；'.join(tips)}。\n" if tips else ""
            return _ok(
                f"当前没有可用的抽卡次数啦（下次自然恢复：{format_duration_cn(rem)}后 +1）。\n"
                f"{format_charges_compact(charges, now=now, persona_name=self.persona_name)}\n"
                f"{tip_line}"
                f"请用你自己的语气告诉 {speaker} 次数用光啦，并顺口说明还有多久恢复。"
            )

        self.store.mark_playing(group_id, now.isoformat())
        enforce_organic_deck_lifecycle(self, group_id, now=now)

        # Guard if caller explicitly asked for a closed/warming deck so we don't silently spend a charge
        unified_hint = ""
        if deck_q.strip():
            q_deck = self.store.find_deck(group_id, deck_q.strip(), include_warming=True, only_open=False)
            if q_deck is not None:
                if q_deck.archived or q_deck.sealed:
                    st_txt = "已绝版归档" if q_deck.archived else "已封箱结束抽取"
                    return _ok(
                        f"《{q_deck.name}》{st_txt}，仅可发 /图鉴 {q_deck.slug} 查看，不能再抽啦！现在直接发 /抽卡 会从全部开放卡池统一抽取。"
                    )
                if q_deck.warming:
                    return _ok(
                        f"《{q_deck.name}》还在后台预热画插画中，画完后会自动并入开放大池通知大家！现在直接发 /抽卡 会从当前开放卡池统一抽取。"
                    )
            unified_hint = "（当前为全部开放卡池统一抽取，已为你从开放大池抽取；发 /卡组 可查看各卡组出率）"

        all_decks = self.store.decks(group_id, include_warming=False)
        open_decks = [d for d in all_decks if d.drawable]

        # Only preflight the pool here. All picks use fresh state after async work.
        if open_decks:
            if not any(cards for _, cards in self._open_pool_inputs(group_id, owner_id, open_decks)):
                async with self._mint_lock:
                    if any(d.kind == "core" for d in open_decks):
                        await sync_core_pool(self, group_id, now=now, mint_limit=1)
        elif all_decks:
            return _ok("本群当前还没有开放抽取的卡组（已有卡组均已封箱或归档，发 /卡组 全部 翻看）。")
        elif not self.store.drawable_cards(group_id, deck_id="", exclude_owned_limited_for=owner_id):
            async with self._mint_lock:
                if not self.store.drawable_cards(group_id, deck_id=""):
                    await self._mint_some(group_id, limit=1)

        prepared: dict[str, dict[str, Any]] = {}
        pending = ""
        retries = _SOLD_OUT_RETRIES
        while retries:
            if pending:
                prepared[pending] = await prepare_personal_sp_fields(
                    self, group_id, owner_id=owner_id, speaker=speaker,
                )
            try:
                with self.store.draw_transaction(group_id, owner_id):
                    player = self.store.player(group_id, owner_id)
                    if player.charges.total <= 0:
                        raise NoCharges()
                    pity = player.pity
                    decks = self.store.decks(group_id, include_warming=False)
                    active = [d for d in decks if d.drawable]
                    if active:
                        inputs = self._open_pool_inputs(group_id, owner_id, active)
                        odds = compute_pool_odds(inputs)
                        pool_has_high = odds.has_high_rarity
                        # Preserve the SP roll unless another draw claimed it or triggered pity.
                        reserved = next((e.deck for e in odds.entries
                                         if e.has_personal_sp and e.deck.deck_id == pending), None)
                        if (reserved and not (pity + 1 >= PITY_AT and pool_has_high)
                                and not self.store.personal_sp_card(group_id, pending, owner_id)):
                            pick = reserved
                        else:
                            pick = self._pick_open(group_id, owner_id, inputs, pity)
                        if isinstance(pick, Deck):
                            pending = pick.deck_id
                            if pending not in prepared:
                                continue  # leave the transaction before personalization
                            sp = self.store.add_card(group_id=group_id, deck_id=pending,
                                                     now=now.isoformat(), **prepared[pending])
                            pick = DrawResult(sp, SP, pity + 1, pick)
                        result = pick
                    elif decks:
                        return _ok("当前没有开放抽取的卡组。")
                    else:
                        pool = self.store.drawable_cards(group_id, deck_id="", exclude_owned_limited_for=owner_id)
                        pool_has_high = has_high_rarity(pool)
                        result = draw(pool, self.rng, pity=pity, lucky=False)
                    if result is None:
                        return _ok("当前卡池里还没有可抽的卡（群里大家多聊几句，后台很快就会铸出来啦）。")
                    draw_meta: dict[str, Any] = {}
                    copies, _, rem_charges = self.store.record_draw(
                        group_id=group_id, owner_id=owner_id, card=result.card,
                        pity_after=result.pity_after, now=now.isoformat(), name=speaker,
                        out_meta=draw_meta,
                    )
                    drawn_deck = result.deck or (self.store.deck(group_id, result.card.deck_id) if active else None)
                    owned = self.store.owned(group_id, owner_id, result.card.card_id)
                break
            except NoCharges:
                return _ok(
                    f"抽卡次数刚好用完啦！发 /次数 查看下次恢复倒计时。\n"
                    f"请用你自己的语气告诉 {speaker} 这次的次数刚好用光了。"
                )
            except SoldOut:
                pending = ""
                retries -= 1
        else:
            return _ok("刚才那张限量卡刚好被别人抢走最后一份啦，请让对方再试一次。")

        card = result.card
        rel = await self._render_card_to_home(card, owned, prefix="draw")
        news = FanNews() if draw_meta.get("shard_converted") else self._fan_news(group_id, card, owner_id, speaker)

        stars = owned.stars if owned else 1
        is_self = card.kind != KIND_MOMENT and card.subject_id == owner_id
        if draw_meta.get("shard_converted"):
            exchanged = int(draw_meta.get("draws_exchanged") or 0)
            shards_now = int(draw_meta.get("astral_shards") or 0)
            if exchanged > 0:
                status = (
                    f"满星转化！该卡已满 {MAX_STARS}★，直接转化为【星象碎片 +1】"
                    f"→ 集满 {SHARDS_PER_DRAW} 枚自动兑换【+{exchanged} 次抽卡机会】（当前碎片 {shards_now}/{SHARDS_PER_DRAW}）！"
                )
            else:
                status = (
                    f"满星转化！该卡已满 {MAX_STARS}★，直接转化为【星象碎片 +1】"
                    f"（当前 {shards_now}/{SHARDS_PER_DRAW}，集满 {SHARDS_PER_DRAW} 枚自动兑 1 抽）"
                )
        elif card.kind == KIND_PERSONAL_SP:
            if copies > 1:
                if stars >= MAX_STARS or (card.rarity or "").upper() == SSP:
                    status = f"元旦专属【SSP】已满星典藏（当前持有 {copies} 张）"
                else:
                    status = f"元旦专属【SP】重复卡（已持有 {copies} 张，发 /升星 {card.no} 升星，满 {MAX_STARS}★ 自动进阶【SSP】绘专属插画）"
            else:
                status = f"首抽必得！解锁你的 2027 元旦专属【SP】卡（升至满星 {MAX_STARS}★ 自动进阶【SSP】并绘专属主题插画）！"
        elif copies > 1:
            if stars >= MAX_STARS:
                dup_hint = f"已满 {MAX_STARS}★，当前持有 {copies} 张"
            else:
                dup_hint = f"已持有 {copies} 张，发 /升星 {card.no} 解锁高星特效与悄悄话"
            status = f"抽到了自己！（{dup_hint}）" if is_self else f"重复卡（{dup_hint}）"
        else:
            status = "抽到了自己！" if is_self else "全新解锁入图鉴！"
        rem_delta = rem_charges.next_regen_delta(now)
        if rem_charges.total > 0:
            extra_notes: list[str] = []
            if rem_charges.bonus > 0:
                extra_notes.append(f"含赠抽 {rem_charges.bonus}")
            if rem_charges.astral_shards > 0:
                extra_notes.append(f"星象碎片 {rem_charges.astral_shards}/{SHARDS_PER_DRAW}")
            extra_suffix = f"（{' · '.join(extra_notes)}）" if extra_notes else ""
            rem_line = f"剩余次数：剩 {rem_charges.total} 抽{extra_suffix}"
        else:
            shard_suffix = (
                f" · 星象碎片 {rem_charges.astral_shards}/{SHARDS_PER_DRAW}"
                if rem_charges.astral_shards > 0
                else ""
            )
            rem_line = f"剩余次数：剩 0 抽（{format_duration_cn(rem_delta)}后+1{shard_suffix}）"
        lines = [
            f"【抽卡成功】抽卡人：{speaker}" + (f" | 来自卡组：《{drawn_deck.name}》" if drawn_deck else ""),
            f"结果：{status}{unified_hint}",
            rem_line,
            self._card_summary(card, owned),
        ]
        if pool_has_high:
            if result.pity_after == 0:
                lines.append("保底进度：出高稀有卡啦，保底已重置")
            else:
                lines.append(f"保底进度：距离保底还有 {PITY_AT - result.pity_after} 抽")
        if news.facts:
            lines.append("里程碑喜报：" + "；".join(news.facts))
        lines.append(f"图片路径：{rel}")
        lines.append(
            f"请调用 send_message(images=[\"{rel}\"]) 把卡面发给群友，并结合卡面内容用你自己的语气自然点评一两句（不要 @ 卡上被画的群友）！"
        )
        return _ok("\n".join(lines))

    async def _act_collection(
        self,
        group_id: str,
        owner_id: str,
        speaker: str,
        *,
        deck_q: str = "",
        page: int = 1,
        filt: str = "all",
    ) -> dict[str, Any]:
        enforce_organic_deck_lifecycle(self, group_id, now=_now())
        page_size = 12
        filt_norm = str(filt or "all").strip().lower()
        if filt_norm in ("缺", "未拥有", "差", "missing"):
            filt_norm = "missing"
        elif filt_norm in ("已有", "已拥有", "owned"):
            filt_norm = "owned"
        elif filt_norm in ("可升星", "升星", "满星", "upgradable"):
            filt_norm = "upgradable"
        else:
            filt_norm = "all"

        target_deck: Deck | None = None
        person_query = ""
        q = deck_q.strip()
        if q and q.lower() not in {"全部", "all"}:
            target_deck = self.store.find_deck(group_id, q, include_warming=False, only_open=True)
            if target_deck is None:
                target_deck = self.store.find_deck(group_id, q, include_warming=False, only_open=False)
            if target_deck is None:
                # If user passed a bare page number like `/图鉴 2` and no deck #2 exists, flip current deck page
                if q.lstrip("#＃").isdigit() and page == 1:
                    page = max(1, int(q.lstrip("#＃")))
                    target_deck = self.store.resolve_active_deck(group_id, owner_id)
                else:
                    person_query = q
        elif not q:
            target_deck = self.store.resolve_active_deck(group_id, owner_id)

        owned_all = self.store.collection(group_id, owner_id)
        have_all = {item.card.card_id: item for item in owned_all if item.copies > 0}
        all_decks_map = {d.deck_id: d.name for d in self.store.decks(group_id, include_warming=True)}

        title_override = ""
        subtitle_override = ""
        deck_names_by_id: dict[str, str] | None = None

        if person_query:
            # Cross-deck person card gallery (`/图鉴 临雀` or `/图鉴 @xxx`)
            resolved = resolve_person(self.store, self.state_db, group_id, person_query, state_dsn=self.state_dsn)
            all_vis = self.store.visible_cards(group_id, owner_id)
            low_q = person_query.lstrip("@").strip().lower()
            if resolved is not None:
                pid, pname = resolved
                pool = [
                    c for c in all_vis
                    if c.involves(pid)
                    or low_q in (c.subject_name or "").lower()
                    or low_q in (c.name or "").lower()
                    or any(low_q in rn.lower() for rn in (c.related_names or ()))
                ]
                label_name = pname
            else:
                pool = [
                    c for c in all_vis
                    if low_q in (c.subject_name or "").lower()
                    or low_q in (c.name or "").lower()
                    or low_q in (c.title or "").lower()
                    or any(low_q in rn.lower() for rn in (c.related_names or ()))
                ]
                label_name = person_query.lstrip("@").strip()
            if not pool:
                return _ok(f"本群里找不到叫「{person_query}」的卡组或相关群友卡片，发 /卡组 看看有哪些卡组吧。")
            title_override = f"「{label_name}」跨卡组全卡集"
            subtitle_override = f"跨全部卡组共 {len(pool)} 张相关卡片（含已拥有与待解锁）"
            deck_names_by_id = all_decks_map
            owned_scope = [item for item in owned_all if item.card.card_id in {c.card_id for c in pool}]
        else:
            deck_id = target_deck.deck_id if target_deck is not None else ""
            pool = self.store.visible_cards(group_id, owner_id, deck_id=deck_id)
            if not pool:
                if target_deck is not None:
                    return _ok(f"卡组《{target_deck.name}》目前还是空的，发 /抽卡 试试或发 /卡组 看看其他卡组吧！")
                return _ok("本群图鉴还是空的，让群友先发 /抽卡 试试吧！")
            owned_scope = self.store.collection(group_id, owner_id, deck_id=deck_id) if deck_id else owned_all

        pool_ids = {c.card_id for c in pool}
        total_in_deck = len(pool)
        total_got = sum(1 for c in pool if c.card_id in have_all)

        # Compute upgradable (can /升星) badges
        upgradable_ids: set[str] = set()
        for c in pool:
            it = have_all.get(c.card_id)
            if not it:
                continue
            if it.copies >= 2 and it.stars < MAX_STARS and c.kind != KIND_AWAKENED:
                upgradable_ids.add(c.card_id)

        # Smart ordering: story decks preserve chronological chapter sequence (personal SP/SSP first, then CH.01..13);
        # regular decks sort owned first (SSP -> SP -> UR -> SSR -> SR -> R -> seq), then unowned (seq).
        rar_rank = {"SSP": 0, "SP": 1, "UR": 2, "SSR": 3, "SR": 4, "R": 5}
        is_story_deck = bool(target_deck and (target_deck.caps or {}).get("story_chapters"))
        if is_story_deck:
            ordered = sorted(
                pool,
                key=lambda c: (
                    0 if c.kind == KIND_PERSONAL_SP else 1,
                    c.deck_seq or c.no,
                    c.no,
                ),
            )
        else:
            ordered = sorted(
                pool,
                key=lambda c: (
                    0 if c.card_id in have_all else 1,
                    rar_rank.get((c.rarity or "R").upper(), 9) if c.card_id in have_all else 0,
                    c.deck_seq or c.no,
                    c.no,
                ),
            )

        # Apply optional sub-filter
        if filt_norm == "missing":
            filtered = [c for c in ordered if c.card_id not in have_all]
            if not filtered:
                scope_nm = f"《{target_deck.name}》" if target_deck else "该范围"
                return _ok(f"太强啦！{speaker} 已经把 {scope_nm} 全部 {total_in_deck}/{total_in_deck} 张卡集齐，没有缺卡啦！")
            subtitle_override = f"仅看未收集（还差 {len(filtered)} 张）"
        elif filt_norm == "owned":
            filtered = [c for c in ordered if c.card_id in have_all]
            if not filtered:
                return _ok(f"{speaker} 在这个范围里还没有抽到任何卡片，发 /抽卡 来一发吧！")
            subtitle_override = f"仅看已收集（共 {len(filtered)} 张）"
        elif filt_norm == "upgradable":
            filtered = [c for c in ordered if c.card_id in upgradable_ids]
            if not filtered:
                return _ok(f"{speaker} 当前没有可升星的卡片哦（抽到重复卡可 /升星，常驻池 R 卡满 3★ 会自动赠对应 SSR）。")
            subtitle_override = f"可升星清单（共 {len(filtered)} 张）"
        else:
            filtered = ordered

        total_pages = max(1, (len(filtered) + page_size - 1) // page_size)
        page = max(1, min(int(page or 1), total_pages))
        start = (page - 1) * page_size
        page_pool = filtered[start : start + page_size]

        badges = self._compute_badges(group_id, owner_id, owned_scope, pool) if not person_query else []

        next_cmd_target = person_query or (target_deck.slug if target_deck else "全部")
        filt_cmd_part = {"missing": " 缺", "owned": " 已有", "upgradable": " 可升星"}.get(filt_norm, "")
        if total_pages > 1:
            next_p = page + 1 if page < total_pages else 1
            footer_hint = f"发 /图鉴 {next_cmd_target}{filt_cmd_part} {next_p} 翻下册页 · /卡 <编号> 看实体卡面"
        else:
            footer_hint = "发 /卡 <编号> 看实体卡面 · /图鉴 缺 看空槽 · /图鉴 可升星 看可养成"

        # Render full physical card faces + cached WebP thumbs concurrently for owned cards on this spread
        decks_by_id, deck_totals = self._deck_render_context(group_id)
        owned_page_cards = [c for c in page_pool if c.card_id in have_all]

        async def _build_pocket_thumb(c: Card) -> tuple[str, dict[str, bytes]]:
            full_png = await self._render_card_png(
                c,
                have_all[c.card_id],
                decks_by_id=decks_by_id,
                deck_totals=deck_totals,
            )
            thumb = await asyncio.to_thread(self._get_fullcard_thumb_sync, full_png, max_height=660)
            return c.card_id, {"card_png": thumb}

        thumb_pairs = await asyncio.gather(*(_build_pocket_thumb(c) for c in owned_page_cards))
        card_thumbs: dict[str, dict[str, bytes]] = dict(thumb_pairs)

        # Build right-edge die-cut index tabs from group's decks
        group_decks = self.store.decks(group_id, include_warming=False)
        cur_deck_id = target_deck.deck_id if (target_deck and not person_query) else ""
        binder_tabs: list[tuple[str, bool]] = []
        for d_item in group_decks:
            binder_tabs.append((self._binder_tab_label(d_item), d_item.deck_id == cur_deck_id))
        if len(binder_tabs) > 5:
            # Always keep the active deck tab visible
            act_tabs = [t for t in binder_tabs if t[1]]
            other_tabs = [t for t in binder_tabs if not t[1]]
            binder_tabs = (act_tabs + other_tabs)[:5]

        png = await render_collection_v2(
            owner_name=speaker,
            owned=owned_scope,
            pool=page_pool,
            persona_name=self.persona_name,
            deck=target_deck if not person_query else None,
            badges=badges,
            page=page,
            total_pages=total_pages,
            total_got=total_got,
            total_in_deck=total_in_deck,
            title_override=title_override,
            subtitle_override=subtitle_override,
            deck_names_by_id=deck_names_by_id,
            upgradable_ids=upgradable_ids,
            awakenable_ids=set(),
            footer_hint=footer_hint,
            card_thumbs=card_thumbs,
            binder_tabs=binder_tabs,
            cache_dir=self.data_dir / "render_cache",
        )
        rel = self._save_render(png, prefix="collection")
        extra = []
        if title_override:
            extra.append(f"查询范围：{title_override}")
        elif target_deck is not None:
            extra.append(f"当前卡组：《{target_deck.name}》")
        if total_pages > 1:
            extra.append(f"分页：第 {page}/{total_pages} 页（发 /图鉴 {next_cmd_target}{filt_cmd_part} {min(page + 1, total_pages)} 翻页）")
        if upgradable_ids:
            extra.append(f"可养成：{len(upgradable_ids)} 张可升星（常驻 R 卡满 3★ 自动获赠对应 SSR）")
        if badges:
            extra.append("收集徽章：" + " / ".join(badges))
        extra_str = ("\n" + "\n".join(extra)) if extra else ""
        return _ok(
            f"【图鉴进度】{speaker} 已收集 {total_got}/{total_in_deck} 张。{extra_str}\n"
            f"图片路径：{rel}\n"
            f"请调用 send_message(images=[\"{rel}\"]) 发图鉴总览图，顺口提一句当前收集进度 {total_got}/{total_in_deck}。"
        )

    def _act_card_search(
        self,
        group_id: str,
        owner_id: str,
        query: str,
        *,
        deck_q: str = "",
        only_owned: bool = False,
    ) -> dict[str, Any]:
        """Structured card search across all decks or one deck (ideal for natural-language queries to 月白)."""
        target_deck: Deck | None = None
        if deck_q.strip():
            target_deck = self.store.find_deck(group_id, deck_q.strip(), include_warming=False, only_open=False)
            if target_deck is None:
                return _ok(f"本群里找不到叫「{deck_q.strip()}」的卡组。")

        deck_map = {d.deck_id: d.name for d in self.store.decks(group_id, include_warming=True)}
        owned_map = {item.card.card_id: item for item in self.store.collection(group_id, owner_id)}
        pool = self.store.visible_cards(group_id, owner_id, deck_id=target_deck.deck_id if target_deck else "")
        if only_owned:
            pool = [c for c in pool if c.card_id in owned_map]

        q = query.strip()
        ql = q.lstrip("@").lower()
        resolved_uid = ""
        if q:
            res = resolve_person(self.store, self.state_db, group_id, q, state_dsn=self.state_dsn)
            if res is not None:
                resolved_uid = res[0]

        rarity_filter = ql.upper() if ql.upper() in ("R", "SR", "SSR", "UR") else ""
        matched: list[Card] = []
        for c in pool:
            if not q:
                matched.append(c)
                continue
            if rarity_filter and (c.rarity or "").upper() == rarity_filter:
                matched.append(c)
                continue
            if resolved_uid and c.involves(resolved_uid):
                matched.append(c)
                continue
            if (
                card_matches(c, q)
                or any(ql in t.lower() for t in (c.tags or ()))
                or any(ql in rn.lower() for rn in (c.related_names or ()))
            ):
                matched.append(c)

        if not matched:
            return _ok(f"没有找到与「{q or '当前条件'}」匹配的卡片。")

        rar_rank = {"UR": 0, "SSR": 1, "SR": 2, "R": 3}
        matched.sort(key=lambda c: (0 if c.card_id in owned_map else 1, rar_rank.get(c.rarity, 9), c.no))
        lines = [f"【卡片检索】共找到 {len(matched)} 张（展示前 {min(len(matched), 12)} 张，发 /卡 <编号> 查看实体卡面）："]
        for c in matched[:12]:
            dname = deck_map.get(c.deck_id, "默认池")
            it = owned_map.get(c.card_id)
            if it:
                lines.append(f"- {c.label} [{dname}·{c.rarity}] {c.name}「{c.title}」({it.stars}★/×{it.copies})")
            else:
                seq = f"#{c.deck_seq:02d}" if c.deck_seq > 0 else c.label
                lines.append(f"- {seq} [{dname}·{c.rarity}] 未解锁（{c.effective_type}）")
        return _ok("\n".join(lines))

    async def _act_view(self, group_id: str, owner_id: str, query: str, *, deck_q: str = "") -> dict[str, Any]:
        q = query.strip()
        if not q:
            return _ok("缺少要查看的卡编号或名字，用法：/卡 <编号或名字> 或 /卡 <卡组名> <组内序号>")
        owned_map = {item.card.card_id: item for item in self.store.collection(group_id, owner_id)}
        mine = self.store.card_of(group_id, owner_id)
        seen_ids: set[str] = set()
        candidates: list[Card] = []
        for item in owned_map.values():
            if item.card.card_id not in seen_ids:
                seen_ids.add(item.card.card_id)
                candidates.append(item.card)
        if mine and mine.card_id not in seen_ids:
            seen_ids.add(mine.card_id)
            candidates.append(mine)

        # 1) Direct deck + in-deck sequence lookup (e.g. `/卡 元旦 3` or `/卡 s0 5`)
        if deck_q.strip():
            d = self.store.find_deck(group_id, deck_q.strip(), include_warming=False, only_open=False)
            if d is None:
                return _ok(f"本群里找不到叫「{deck_q.strip()}」的卡组，发 /卡组 看看有哪些吧。")
            stripped_seq = q.lstrip("#＃号").rstrip("号").strip()
            deck_cands = [c for c in candidates if c.deck_id == d.deck_id]
            hit: Card | None = None
            if stripped_seq.isdigit():
                seq_num = int(stripped_seq)
                hit = next((c for c in deck_cands if c.deck_seq == seq_num or c.no == seq_num), None)
            if hit is None:
                hit = next((c for c in deck_cands if card_matches(c, q)), None)
            if hit is not None:
                rel = await self._render_card_to_home(hit, owned_map.get(hit.card_id), prefix="view")
                return _ok(
                    f"【查看卡片】\n{self._card_summary(hit, owned_map.get(hit.card_id))}\n"
                    f"图片路径：{rel}\n"
                    f"请调用 send_message(images=[\"{rel}\"]) 把这张卡发出去并顺口聊一句。"
                )
            vis_deck = self.store.visible_cards(group_id, owner_id, deck_id=d.deck_id)
            if stripped_seq.isdigit() and any(c.deck_seq == int(stripped_seq) or c.no == int(stripped_seq) for c in vis_deck):
                return _ok(f"《{d.name}》里有 #{int(stripped_seq):02d}，但你还没抽到这张卡，所以还看不到卡面哦。")
            return _ok(f"《{d.name}》里找不到「{q}」对应的已拥有卡片。")

        # 2) Exact global number lookup (`/卡 44`) -> always unambiguous
        stripped_no = q.lstrip("#＃号").rstrip("号").strip()
        if stripped_no.isdigit():
            num = int(stripped_no)
            for card in candidates:
                if card.no == num:
                    rel = await self._render_card_to_home(card, owned_map.get(card.card_id), prefix="view")
                    return _ok(
                        f"【查看卡片】\n{self._card_summary(card, owned_map.get(card.card_id))}\n"
                        f"图片路径：{rel}\n"
                        f"请调用 send_message(images=[\"{rel}\"]) 把这张卡发出去并顺口聊一句。"
                    )

        # 3) Fuzzy name / title / related-member match with clean multi-match disambiguation
        ql = q.lstrip("@").strip().lower()
        res_person = resolve_person(self.store, self.state_db, group_id, q, state_dsn=self.state_dsn)
        resolved_uid = res_person[0] if res_person else ""
        matches = [
            c for c in candidates
            if card_matches(c, q)
            or (resolved_uid and c.involves(resolved_uid))
            or any(ql in rn.lower() for rn in (c.related_names or ()))
        ]
        if len(matches) == 1:
            card = matches[0]
            rel = await self._render_card_to_home(card, owned_map.get(card.card_id), prefix="view")
            return _ok(
                f"【查看卡片】\n{self._card_summary(card, owned_map.get(card.card_id))}\n"
                f"图片路径：{rel}\n"
                f"请调用 send_message(images=[\"{rel}\"]) 把这张卡发出去并顺口聊一句。"
            )
        if len(matches) > 1:
            deck_map = {d.deck_id: d.name for d in self.store.decks(group_id, include_warming=True)}
            rar_rank = {"UR": 0, "SSR": 1, "SR": 2, "R": 3}
            matches.sort(key=lambda c: (rar_rank.get(c.rarity, 9), c.no))
            bits = []
            for c in matches[:8]:
                dname = deck_map.get(c.deck_id, "默认池")
                it = owned_map.get(c.card_id)
                st = f"{it.stars}★" if it else "本人"
                bits.append(f"#{c.no} [{dname}·{c.rarity}] {c.title}({st})")
            more = f" 等共 {len(matches)} 张" if len(matches) > 8 else ""
            return _ok(
                f"你拥有多张「{q}」相关卡片{more}：{' · '.join(bits)} —— 发 /卡 <编号> 查看实体卡面"
            )

        if any(card_matches(card, q) for card in self.store.visible_cards(group_id, owner_id)):
            return _ok(f"图鉴里有「{q}」，但对方还没抽到这张卡，所以还看不到详情哦。")
        return _ok(f"本群图鉴里找不到叫「{q}」的卡。")

    async def _act_mine(self, group_id: str, owner_id: str) -> dict[str, Any]:
        card = self.store.card_of(group_id, owner_id)
        if card is None:
            return _ok("你目前还没给这位群友画好卡呢（多在群里聊天，后台很快就会给他画出来啦）。")
        collectors = self.store.collectors(group_id, owner_id)
        fans_line = ""
        fans_summary = "目前还没有人收藏这张卡"
        if collectors:
            top = collectors[0]
            fans_line = f"{len(collectors)} 人收藏 · 头号收藏家：{top.name}"
            fans_summary = f"共有 {len(collectors)} 人收藏了他的卡，头号收藏家是 {top.name}（{top.stars}★/{top.copies}张）"
        owned = self.store.owned(group_id, owner_id, card.card_id)
        rel = await self._render_card_to_home(card, owned, fans_line=fans_line, prefix="mine")
        return _ok(
            f"【我的卡】\n{self._card_summary(card, owned)}\n"
            f"人气：{fans_summary}\n"
            f"图片路径：{rel}\n"
            f"请调用 send_message(images=[\"{rel}\"]) 发给对方并自然说一句。"
        )

    def _act_fans(self, group_id: str, owner_id: str) -> dict[str, Any]:
        collectors = self.store.collectors(group_id, owner_id)
        if not collectors:
            return _ok("目前还没有人收藏他的卡哦。")
        lines = [f"共有 {len(collectors)} 位群友收藏了他的卡（按星级/张数排序）："]
        for i, c in enumerate(collectors[:15], 1):
            badge = "（头号收藏家）" if i == 1 else ""
            lines.append(f"{i}. {c.name}{badge} — {c.stars}★ / {c.copies} 张")
        return _ok("\n".join(lines))

    def _act_gift(self, group_id: str, owner_id: str, speaker: str, target_q: str, card_q: str) -> dict[str, Any]:
        if not target_q.strip() or not card_q.strip():
            return _ok("参数不足，请提醒用法：/送卡 <群友名字或@> <卡编号>")
        target = resolve_person(self.store, self.state_db, group_id, target_q, state_dsn=self.state_dsn)
        if target is None:
            return _ok(f"没找到叫「{target_q}」的群友。")
        if target[0] == owner_id:
            return _ok("不能把卡送给自己哦。")
        item = self._find_owned(group_id, owner_id, card_q)
        if item is None:
            return _ok(f"{speaker} 手里没有「{card_q}」这张卡。")
        if item.card.kind == KIND_AWAKENED:
            return _ok("满星赠予的专属 SSR 典藏卡为个人绑定卡，不能赠送哦。")
        if item.card.kind == KIND_PERSONAL_SP:
            return _ok("元旦专属 SP/SSP 卡是本人专属绑定卡，不能赠送哦。")
        self.store.give(
            group_id=group_id,
            from_id=owner_id,
            to_id=target[0],
            card_id=item.card.card_id,
            now=_now().isoformat(),
        )
        self.store.remember_name(group_id, target[0], target[1])
        news = self._fan_news(group_id, item.card, target[0], target[1])
        lines = [f"【送卡成功】{speaker} 把 {item.card.label}（{item.card.name}「{item.card.title}」）送给了 {target[1]}！"]
        if news.facts:
            lines.append("里程碑喜报：" + "；".join(news.facts))
        return _ok("\n".join(lines))

    def _act_trade(
        self,
        group_id: str,
        owner_id: str,
        speaker: str,
        target_q: str,
        give_q: str,
        want_q: str,
    ) -> dict[str, Any]:
        if not all((target_q.strip(), give_q.strip(), want_q.strip())):
            return _ok("参数不足，请提醒用法：/交换 <群友> <我的编号> <对方的编号>")
        target = resolve_person(self.store, self.state_db, group_id, target_q, state_dsn=self.state_dsn)
        if target is None:
            return _ok(f"没找到叫「{target_q}」的群友。")
        if target[0] == owner_id:
            return _ok("不能和自己交换卡哦。")
        give = self._find_owned(group_id, owner_id, give_q)
        if give is None:
            return _ok(f"{speaker} 手里没有「{give_q}」这张卡。")
        want = self._find_owned(group_id, target[0], want_q)
        if want is None:
            return _ok(f"{target[1]} 手里没有「{want_q}」这张卡。")
        if {give.card.kind, want.card.kind} & {KIND_AWAKENED, KIND_PERSONAL_SP}:
            return _ok("满星赠予的 SSR 典藏卡与元旦专属 SP/SSP 卡均为个人绑定卡，不能拿来交换哦。")
        self.store.offer(
            group_id=group_id,
            from_id=owner_id,
            from_name=speaker,
            to_id=target[0],
            give_card=give.card.card_id,
            want_card=want.card.card_id,
            now=_now().isoformat(),
        )
        target_qq = bare_qq_uid(target[0])
        lines = [
            f"【换卡提议已发出】{speaker} 想用自己的 {give.card.label}({give.card.name}) 换 {target[1]} 的 {want.card.label}({want.card.name})。",
            "请在 10 分钟内让对方发 /同意交换 或 /拒绝交换。",
        ]
        if target_qq:
            lines.append(f"可 @ 对方 QQ：{target_qq}")
        return _ok("\n".join(lines))

    def _act_accept(self, group_id: str, owner_id: str) -> dict[str, Any]:
        offer = self.store.pending_offer(group_id, owner_id, now=_now(), ttl=_OFFER_TTL)
        if offer is None:
            return _ok("当前没有待你确认的换卡提议（可能已过期或取消）。")
        give = self.store.card(group_id, offer.give_card)
        want = self.store.card(group_id, offer.want_card)
        if give is None or want is None or not self.store.swap(offer, _now().isoformat()):
            return _ok("换卡失败（有一方的卡片已不在手里了）。")
        lines = [f"【换卡成功】你和 {offer.from_name} 完成了交换：{give.label}({give.name}) ⇄ {want.label}({want.name})！"]
        return _ok("\n".join(lines))

    def _act_reject(self, group_id: str, owner_id: str) -> dict[str, Any]:
        offer = self.store.pending_offer(group_id, owner_id, now=_now(), ttl=_OFFER_TTL)
        if offer is None:
            return _ok("当前没有待你确认的换卡提议。")
        self.store.close_offer(offer.offer_id)
        return _ok(f"已拒绝 {offer.from_name} 的换卡提议。")

    async def _act_star(
        self,
        group_id: str,
        owner_id: str,
        speaker: str,
        card_q: str,
        custom_note: str,
    ) -> dict[str, Any]:
        if not card_q.strip():
            return _ok("请告诉我要升哪张卡，用法：/升星 <编号或名字>")
        item = self._find_owned(group_id, owner_id, card_q)
        if item is None:
            return _ok(f"{speaker} 手里还没有「{card_q}」这张卡。")
        if item.stars >= MAX_STARS:
            if item.card.kind == KIND_PERSONAL_SP:
                return _ok(f"{item.card.label}({item.card.name}) 已经满 {MAX_STARS} 星进阶为【SSP】啦！")
            return _ok(f"{item.card.label}({item.card.name}) 已经满 {MAX_STARS} 星啦！后续再抽到它会自动转化为星象碎片（每 {SHARDS_PER_DRAW} 枚兑 1 抽）哦～")
        if item.copies < 2:
            return _ok(f"{item.card.label}({item.card.name}) 目前只有 1 张，至少需要 2 张重复卡才能升星哦。")

        card = item.card
        note = parse_line(custom_note)
        if not note:
            raw = await self.amkr.chat(
                build_star_prompt(
                    owner=speaker,
                    card_name=card.name,
                    title=card.title,
                    note=card.note,
                    stars=item.stars + 1,
                ),
                "（请直接写下那句悄悄话）",
            )
            note = parse_line(raw)
        if not note:
            note = f"都升到 {item.stars + 1} 星啦，看来你真的很喜欢这张卡喵～"

        stars = self.store.star_up(group_id=group_id, owner_id=owner_id, card_id=card.card_id, note=note)
        if not stars:
            return _ok("升星失败，请确认手里有重复卡且未满星。")

        now_iso = _now().isoformat()
        ssp_upgraded = False
        ssp_art_queued = False
        gifted_ssr: Card | None = None
        ssr_art_queued = False
        ssr_art_in_flight = False

        if card.kind == KIND_PERSONAL_SP and stars >= MAX_STARS and (card.rarity or "").upper() != SSP:
            new_tags = ["2027元旦", "满星SSP", "初晓典藏"]
            card = (
                self.store.upgrade_card_rarity(
                    group_id, card.card_id, rarity=SSP, tags=new_tags
                )
                or card
            )
            ssp_upgraded = True
            if (ART_PER_DAY > 0 or DECK_ART_PER_DAY > 0) and not (card.art or "").strip():
                if not self.store.pending_art_job(group_id, owner_id, card.card_id):
                    self.store.add_art_job(
                        group_id=group_id,
                        kind=KIND_SSP_UPGRADE,
                        card_id=card.card_id,
                        owner_id=owner_id,
                        owner_name=speaker,
                        now=now_iso,
                    )
                    ssp_art_queued = True
                    self._wake_art_loop()
        elif stars >= MAX_STARS and card.kind in {KIND_MEMBER, KIND_MOOD} and (card.rarity or "").upper() == "R":
            card_deck = self.store.deck(group_id, card.deck_id) if card.deck_id else None
            is_core_r = (
                card_deck is not None
                and (card_deck.slug == "core" or card_deck.kind == "core")
                and (card_deck.slug or "").lower() not in ("bots", "liaozhai", "s0")
            )
            if is_core_r:
                existing_ssr = self.store.ssr_for_base(group_id, card.card_id)
                if existing_ssr is not None:
                    if self.store.owned(group_id, owner_id, existing_ssr.card_id) is None:
                        self.store.grant(group_id=group_id, owner_id=owner_id, card_id=existing_ssr.card_id, now=now_iso)
                    gifted_ssr = existing_ssr
                elif self.amkr.configured and (ART_PER_DAY > 0 or DECK_ART_PER_DAY > 0):
                    if not self.store.pending_art_job_for_card(group_id, card.card_id, kind=KIND_AWAKENED):
                        self.store.add_art_job(
                            group_id=group_id,
                            kind=KIND_AWAKENED,
                            card_id=card.card_id,
                            owner_id=owner_id,
                            owner_name=speaker,
                            now=now_iso,
                        )
                        self._wake_art_loop()
                        ssr_art_queued = True
                    else:
                        ssr_art_in_flight = True
                else:
                    created_ssr = self.store.add_card(
                        group_id=group_id,
                        subject_id=card.subject_id,
                        subject_name=card.subject_name,
                        subject_uid=card.subject_uid,
                        rarity="SSR",
                        title=f"{card.title}·星耀" if len(card.title) <= 10 else card.title,
                        skill_name=card.skill_name or "星辉共鸣",
                        skill_text=card.skill_text or f"常驻群友 {card.name} 满星解锁的共享 SSR 典藏卡。",
                        note=card.note or f"送给每一位把 {card.name} 升满三星的收藏家～",
                        stats=card.stats,
                        now=now_iso,
                        kind=KIND_AWAKENED,
                        base_card=card.card_id,
                        deck_id=card.deck_id,
                        card_type=card.card_type or KIND_MEMBER,
                        related_ids=list(card.related_ids),
                        related_names=list(card.related_names),
                    )
                    self.store.grant(group_id=group_id, owner_id=owner_id, card_id=created_ssr.card_id, now=now_iso)
                    gifted_ssr = created_ssr

        upgraded = self.store.owned(group_id, owner_id, card.card_id)
        news = FanNews()
        if stars >= MAX_STARS:
            news = self._fan_news(
                group_id, card, owner_id, speaker,
                extra=[(f"maxed:{owner_id}:{card.card_id}", f"{speaker} 把画着 {card.subject_name} 的卡升到了满星")],
            )
        lines = [
            f"【升星成功】{card.label}({card.name}) 升到了 {stars}★！"
            + (" 已自动进阶为【SSP】！" if ssp_upgraded else ""),
            f"新解锁的悄悄话：「{note}」",
        ]
        if ssp_upgraded and ssp_art_queued:
            lines.append(
                f"已满星！你的元旦专属 SP 卡正式升级为【SSP】！"
                f"{self.persona_name}已立刻开画你的专属 2027 元旦主题插画（有立绘优先参考立绘，其次头像），"
                f"约 40～60 秒画好后直接把完整 SSP 卡面发到群里！"
            )
            if news.facts:
                lines.append("里程碑喜报：" + "；".join(news.facts))
            lines.append(
                f"请用你自己的语气简短祝贺 {speaker} 满星进阶【SSP】，告诉对方已经立刻开画专属 2027 插画，约 1 分钟后画好直接发完整卡面到群里。"
            )
            return _ok("\n".join(lines))

        rel = await self._render_card_to_home(card, upgraded, prefix="star")
        rel_ssr = ""
        if gifted_ssr is not None:
            ssr_owned = self.store.owned(group_id, owner_id, gifted_ssr.card_id)
            rel_ssr = await self._render_card_to_home(gifted_ssr, ssr_owned, prefix="ssr")

        if ssp_upgraded:
            lines.append("已满星！你的元旦专属 SP 卡正式升级为【SSP】！你的 2027 元旦专属 SSP 典藏卡已完成进阶！")
        elif gifted_ssr is not None:
            lines.append(
                f"已满星！常驻 R 卡满 {MAX_STARS}★ 自动获赠对应共享 SSR 典藏卡【{gifted_ssr.label} {gifted_ssr.name}「{gifted_ssr.title}」】！"
            )
        elif ssr_art_queued:
            lines.append(
                f"已满星！你是全群首位将这张常驻 R 卡升满 {MAX_STARS}★ 的群友，"
                f"{self.persona_name}已立刻开画全群唯一的对应 SSR 典藏卡，画好后会自动送入你的图鉴并来群里展示！"
            )
        elif ssr_art_in_flight:
            lines.append(
                f"已满星！这张常驻 R 卡对应的共享 SSR 典藏卡正在后台绘制中，画好后会自动送入你的图鉴并来群里展示！"
            )
        elif card.kind == KIND_PERSONAL_SP:
            lines.append(f"再升至满星 {MAX_STARS}★ 即可自动升级为【SSP】并解锁专属 2027 元旦主题插画哦！")
        elif stars >= MAX_STARS:
            lines.append(
                f"已满星！3★ 星耀全息卡面特效已解锁，之后再抽到这张卡会自动转化为星象碎片（每 {SHARDS_PER_DRAW} 枚自动兑 1 抽）！"
            )
        if news.facts:
            lines.append("里程碑喜报：" + "；".join(news.facts))
        lines.append(f"图片路径：{rel}")
        if rel_ssr:
            lines.append(f"图片路径：{rel_ssr}")
            lines.append(
                f"请调用 send_message(images=[\"{rel}\", \"{rel_ssr}\"]) 把升星后的 3★ 卡与自动获赠的对应 SSR 典藏卡一起发出去（不要 @ 卡上被画的群友）！"
            )
        else:
            lines.append(
                f"请调用 send_message(images=[\"{rel}\"]) 把升星后的卡发出去（不要 @ 卡上被画的群友）！"
            )
        return _ok("\n".join(lines))

    def _act_opt_out(self, group_id: str, owner_id: str) -> dict[str, Any]:
        doomed = [c for c in self.store.cards(group_id) if c.involves(owner_id)]
        self.store.opt_out(group_id, owner_id, _now().isoformat())
        self._forget_art_files(doomed)
        return _ok("已帮你退出本群图鉴：与你相关的卡和插画都已清理干净，以后也不会再画你（想回来随时发 /我的卡 加入）。")

    def _act_opt_in(self, group_id: str, owner_id: str) -> dict[str, Any]:
        self.store.opt_in(group_id, owner_id)
        return _ok("欢迎回到本群图鉴！以后聊天活跃时就会重新为你画卡啦。")

    def _act_likeness_on(self, group_id: str, owner_id: str, speaker: str) -> dict[str, Any]:
        self.store.clear_likeness_consent(group_id, owner_id)
        portrait = self._find_portrait(speaker, uid=owner_id)
        if portrait is None:
            card = self.store.card_of(group_id, owner_id)
            if card:
                portrait = self._find_portrait(card.subject_name, uid=card.subject_uid or card.subject_id)
        if portrait is not None:
            return _ok(f"已恢复「画我」权限！立绘库里已有你的参考图（{portrait.parent.name}/{portrait.name}），以后绘制你的主题插画或满星 SSR 卡时会直接照你的形象来画。")
        return _ok("已恢复「画我」权限（只要在立绘库里登记了你的设图，以后绘制插画或满星 SSR 卡时就会默认照着画啦）。")

    def _act_likeness_off(self, group_id: str, owner_id: str) -> dict[str, Any]:
        self.store.set_likeness_denied(group_id, owner_id, _now().isoformat())
        art_cards = self.store.likeness_art(group_id, owner_id)
        self._forget_art_files(art_cards)
        for c in art_cards:
            self.store.set_art(c.card_id, "", likeness=False)
        return _ok("已关闭你的「画我」权限，并清除了之前照你本人形象画的插画（卡片本身保留，以后绘制只画象征物）。")

    async def _act_remint(
        self,
        group_id: str,
        owner_id: str,
        speaker: str,
        card_q: str,
        is_master: bool,
    ) -> dict[str, Any]:
        target_card: Card | None = None
        if card_q.strip():
            if not is_master:
                mine = self.store.card_of(group_id, owner_id)
                if mine and card_matches(mine, card_q):
                    target_card = mine
                else:
                    return _ok("普通群友只能重铸画着自己的常驻卡（发 /我的卡 重铸），重铸其他群友的卡仅限临雀操作哦。")
            else:
                for c in self.store.cards(group_id):
                    if c.kind == KIND_MEMBER and card_matches(c, card_q):
                        target_card = c
                        break
                if target_card is None:
                    person = resolve_person(self.store, self.state_db, group_id, card_q, state_dsn=self.state_dsn)
                    if person:
                        target_card = self.store.card_of(group_id, person[0])
        else:
            target_card = self.store.card_of(group_id, owner_id)

        if target_card is None:
            return _ok("还没找到对应的常驻群友卡可以重铸哦。")

        now = _now()
        if not is_master:
            last_dt = _parse_iso(target_card.minted_at)
            if last_dt and (now - last_dt) < _REMINT_COOLDOWN:
                days_left = max(1, int((_REMINT_COOLDOWN - (now - last_dt)).total_seconds() // 86400) + 1)
                return _ok(f"这张卡刚更新没多久，每 7 天可以重铸一次（大约 {days_left} 天后再来找本猫重画新版吧～）。")

        if not self.amkr.configured:
            return _ok("当前未配置 AMKR 写卡模型，暂时无法重铸新文案。")

        everyone = gather_members(self.state_db, group_id, min_messages=1, state_dsn=self.state_dsn)
        member = next((m for m in everyone if m.user_id == target_card.subject_id), None)
        if member is None:
            member = Member(
                user_id=target_card.subject_id,
                name=target_card.subject_name,
                uid=target_card.subject_uid or bare_qq_uid(target_card.subject_id),
                messages=20,
                engagement=0.5,
                first_at=target_card.minted_at,
            )
            everyone = everyone + [member]
        recent_lines(self.state_db, group_id, member, state_dsn=self.state_dsn)
        stats = compute_stats(member, everyone, now)
        target_deck = self.store.deck(group_id, target_card.deck_id) if target_card.deck_id else None
        if target_deck is not None and target_deck.archived and not is_master:
            return _ok(f"这张卡属于已绝版归档的《{target_deck.name}》，会保留原样不再重铸哦。")

        if target_deck is not None and target_deck.style != "legacy_classic":
            sys_p, usr_p = build_card_prompt_v2(
                deck_name=target_deck.name,
                deck_theme=target_deck.theme or "按近期群聊新梗重画",
                card_type=target_card.effective_type,
                rarity=target_card.rarity,
                subject_name=member.name or target_card.subject_name,
                related_names=target_card.related_names or [member.name or target_card.subject_name],
                lines=member.lines,
                angle=f"旧称号是「{target_card.title}」，换一个最近的新梗视角",
            )
            parsed_v2 = parse_card_text_v2(await self.amkr.chat(sys_p, usr_p), source_lines=member.lines)
            if parsed_v2 is None:
                return _ok("刚才灵感稍微卡壳了，重铸没写成，等会儿再试试吧。")
            old_title = target_card.title
            self.store.update_card_copy(
                target_card.card_id,
                subject_name=member.name or target_card.subject_name,
                title=parsed_v2.title,
                skill_name=parsed_v2.skill_name,
                skill_text=parsed_v2.skill_text,
                note=parsed_v2.note,
                stats=stats,
                quote=parsed_v2.quote,
                tags=list(parsed_v2.tags),
                now=now.isoformat(),
            )
        else:
            sys_p, usr_p = build_prompt(member, stats, previous_title=target_card.title)
            parsed = parse_card_text(await self.amkr.chat(sys_p, usr_p))
            if parsed is None:
                return _ok("刚才灵感稍微卡壳了，重铸没写成，等会儿再试试吧。")
            old_title = target_card.title
            self.store.update_card_copy(
                target_card.card_id,
                subject_name=member.name or target_card.subject_name,
                title=parsed.title,
                skill_name=parsed.skill_name,
                skill_text=parsed.skill_text,
                note=parsed.note,
                stats=stats,
                now=now.isoformat(),
            )
        updated = self.store.card(group_id, target_card.card_id) or target_card
        owned = self.store.owned(group_id, owner_id, updated.card_id)
        rel = await self._render_card_to_home(updated, owned, prefix="remint")
        return _ok(
            f"【卡面重铸成功】{updated.label}({updated.name}) 已按近期新梗更新（旧称号「{old_title}」→ 新称号「{updated.title}」），大家手里的星级和张数全部保留！\n"
            f"{self._card_summary(updated, owned)}\n"
            f"图片路径：{rel}\n"
            f"请调用 send_message(images=[\"{rel}\"]) 把焕然一新的卡面发到群里！"
        )

    # ── Background Minting, Organic Deck Emergence & Art Loops ────────

    async def mint_beat(self) -> None:
        if not self.amkr.configured or CARDS_PER_DAY <= 0:
            return
        now = _now()
        async with self._mint_lock:
            for group_id in self.store.playing_groups():
                with contextlib.suppress(Exception):
                    if AUTO_MIGRATE_V2:
                        self.store.migrate_legacy_to_v2(group_id, now.isoformat())
                    enforce_organic_deck_lifecycle(self, group_id, now=now)
                    await sync_core_pool(
                        self,
                        group_id,
                        now=now,
                        mint_limit=CARDS_PER_BEAT,
                        min_messages=MIN_MESSAGES,
                    )
                    await sync_bots_pool(
                        self,
                        group_id,
                        now=now,
                        mint_limit=max(1, CARDS_PER_BEAT),
                    )
                    await sync_liaozhai_pool(
                        self,
                        group_id,
                        now=now,
                        cooldown_days=LIAOZHAI_COOLDOWN_DAYS,
                    )
                    await check_warming_decks(self, group_id)
                    await organic_deck_beat(
                        self,
                        group_id,
                        now=now,
                        cooldown_days=ORGANIC_COOLDOWN_DAYS,
                        autonomous=ORGANIC_AUTONOMOUS,
                    )

    async def _mint_some(self, group_id: str, *, limit: int) -> int:
        if not self.amkr.configured:
            return 0
        everyone = gather_members(self.state_db, group_id, min_messages=MIN_MESSAGES, state_dsn=self.state_dsn)
        if not everyone:
            return 0
        existing = self.store.subjects_with_cards(group_id)
        opted_out = self.store.opted_out(group_id)
        candidates = [m for m in everyone if m.user_id not in existing and m.user_id not in opted_out]
        candidates.sort(key=lambda m: m.messages, reverse=True)
        minted = 0
        now = _now()
        for member in candidates:
            if minted >= limit or not self._take_quota("cards", CARDS_PER_DAY):
                break
            recent_lines(self.state_db, group_id, member, state_dsn=self.state_dsn)
            stats = compute_stats(member, everyone, now)
            sys_p, usr_p = build_prompt(member, stats)
            raw = await self.amkr.chat(sys_p, usr_p)
            parsed = parse_card_text(raw)
            if parsed is None:
                continue
            self.store.add_card(
                group_id=group_id,
                subject_id=member.user_id,
                subject_name=member.name,
                subject_uid=member.uid,
                rarity="R",
                title=parsed.title,
                skill_name=parsed.skill_name,
                skill_text=parsed.skill_text,
                note=parsed.note,
                stats=stats,
                now=now.isoformat(),
                kind=KIND_MEMBER,
            )
            minted += 1
            log.info("minted R card for %s (%s) in group %s", member.name, member.user_id, group_id)
        return minted

    async def _mint_mood(self, group_id: str) -> None:
        now = _now()
        last_mood = _parse_iso(self.store.last_minted(group_id, KIND_MOOD) or "")
        if last_mood and (now - last_mood) < timedelta(hours=20):
            return
        everyone = gather_members(self.state_db, group_id, min_messages=MIN_MESSAGES, state_dsn=self.state_dsn)
        opted_out = self.store.opted_out(group_id)
        eligible: list[tuple[Member, Card]] = []
        for m in everyone:
            if m.user_id in opted_out:
                continue
            base = self.store.card_of(group_id, m.user_id)
            if base is None:
                continue
            # Avoid minting an SR mood card right after minting/reminting their R card with the same chat lines
            base_dt = _parse_iso(base.minted_at)
            if base_dt and (now - base_dt) < _MOOD_BASE_GRACE:
                continue
            # Per-member cooldown for SR mood cards
            recent_sr = [
                c for c in self.store.cards(group_id)
                if c.kind == KIND_MOOD and c.subject_id == m.user_id
                and (_parse_iso(c.minted_at) or datetime.min.replace(tzinfo=timezone.utc)) > (now - _MOOD_COOLDOWN)
            ]
            if not recent_sr:
                eligible.append((m, base))
        if not eligible or not self._take_quota("cards", CARDS_PER_DAY):
            return
        member, base = self.rng.choice(eligible)
        recent_lines(self.state_db, group_id, member, state_dsn=self.state_dsn)
        stats = compute_stats(member, everyone, now)
        sys_p, usr_p = build_prompt(member, stats, previous_title=base.title)
        parsed = parse_card_text(await self.amkr.chat(sys_p, usr_p))
        if parsed is None:
            return
        self.store.add_card(
            group_id=group_id,
            subject_id=member.user_id,
            subject_name=member.name,
            subject_uid=member.uid,
            rarity=SR,
            title=parsed.title,
            skill_name=parsed.skill_name,
            skill_text=parsed.skill_text,
            note=parsed.note,
            stats=stats,
            now=now.isoformat(),
            kind=KIND_MOOD,
        )
        log.info("minted SR mood card for %s in group %s", member.name, group_id)

    async def _mint_moment(self, group_id: str) -> None:
        now = _now()
        last_moment = _parse_iso(self.store.last_minted(group_id, KIND_MOMENT) or "")
        if last_moment and (now - last_moment) < _MOMENT_COOLDOWN:
            return
        opted_out = self.store.opted_out(group_id)
        moment = find_moment(self.state_db, group_id, now, opted_out=opted_out, state_dsn=self.state_dsn)
        if moment is None or not self._take_quota("cards", CARDS_PER_DAY):
            return
        sys_p, usr_p = build_moment_prompt(moment)
        parsed = parse_moment(await self.amkr.chat(sys_p, usr_p), line_count=len(moment.lines))
        if parsed is None:
            return
        chosen = moment.lines[parsed.line]
        cast_ids = moment.cast()
        cast_names = list(dict.fromkeys(item.name for item in moment.lines if item.name))
        card = self.store.add_card(
            group_id=group_id,
            subject_id="",
            subject_name=parsed.title,
            subject_uid="",
            rarity=UR,
            title=parsed.title,
            skill_name=parsed.skill_name,
            skill_text=parsed.skill_text,
            note=parsed.note,
            stats={},
            now=now.isoformat(),
            kind=KIND_MOMENT,
            quote=chosen.text,
            cast_ids=cast_ids,
            cast_names=cast_names,
            supply=MOMENT_SUPPLY,
        )
        if ART_PER_DAY > 0:
            self.store.add_art_job(
                group_id=group_id,
                kind=KIND_MOMENT,
                card_id=card.card_id,
                owner_id="",
                owner_name="",
                now=now.isoformat(),
            )
        log.info("minted UR moment card %s (%s) in group %s", card.label, card.title, group_id)

    def _is_art_job_already_done(self, job: dict[str, Any]) -> bool:
        group_id = str(job["group_id"])
        card_id = str(job["card_id"])
        kind = str(job.get("kind") or "")
        if kind == KIND_AWAKENED:
            base = self.store.card(group_id, card_id)
            if base is None:
                return True
            existing = self.store.ssr_for_base(group_id, base.card_id)
            if existing is None:
                return False
            owner_id = str(job.get("owner_id") or "")
            recipients = set(self.store.max_star_owner_ids(group_id, base.card_id))
            if owner_id:
                recipients.add(owner_id)
            return all(self.store.owned(group_id, uid, existing.card_id) is not None for uid in recipients)
        if kind in (KIND_MOMENT, KIND_DECK_ART, KIND_SSP_UPGRADE):
            card = self.store.card(group_id, card_id)
            return card is None or bool((card.art or "").strip())
        return False

    async def art_beat(self) -> None:
        if not self.amkr.configured or (ART_PER_DAY <= 0 and DECK_ART_PER_DAY <= 0):
            return
        async with self._art_lock:
            job = self.store.next_art_job()
            if job is None:
                return
            if self._is_art_job_already_done(job):
                log.info("art_beat job %s already fulfilled; marking done", job.get("job_id"))
                self.store.finish_art_job(job["job_id"], "done")
                if job.get("kind") == KIND_DECK_ART:
                    await check_warming_decks(self, str(job["group_id"]))
                return
            use_deck_quota = job.get("kind") in (KIND_DECK_ART, KIND_SSP_UPGRADE, KIND_AWAKENED) and DECK_ART_PER_DAY > 0
            quota_key = "deck_art" if use_deck_quota else "art"
            quota_limit = DECK_ART_PER_DAY if use_deck_quota else ART_PER_DAY
            if not self._take_quota(quota_key, quota_limit):
                return
            try:
                if job["kind"] == KIND_AWAKENED:
                    ok = await self._paint_awakened(job)
                elif job["kind"] == KIND_MOMENT:
                    ok = await self._paint_moment(job)
                elif job["kind"] == KIND_DECK_ART:
                    ok = await paint_deck_art(self, job)
                elif job["kind"] == KIND_SSP_UPGRADE:
                    ok = await paint_ssp_upgrade(self, job)
                else:
                    ok = True
                if ok:
                    self.store.finish_art_job(job["job_id"], "done")
                    if job.get("kind") == KIND_DECK_ART:
                        await check_warming_decks(self, str(job["group_id"]))
                    if self.store.next_art_job() is not None:
                        self._wake_art_loop()
                else:
                    attempts = int(job.get("attempts") or 0) + 1
                    next_status = "failed" if attempts >= ART_MAX_ATTEMPTS else "pending"
                    self.store.art_job_tried(job["job_id"], status=next_status)
                    if next_status == "failed" and job.get("kind") == KIND_DECK_ART:
                        await check_warming_decks(self, str(job["group_id"]))
            except Exception as exc:
                log.warning("art_beat job %s failed: %s", job.get("job_id"), exc)
                attempts = int(job.get("attempts") or 0) + 1
                next_status = "failed" if attempts >= ART_MAX_ATTEMPTS else "pending"
                self.store.art_job_tried(job["job_id"], status=next_status)
                if next_status == "failed" and job.get("kind") == KIND_DECK_ART:
                    await check_warming_decks(self, str(job["group_id"]))

    async def _paint_awakened(self, job: dict[str, Any]) -> bool:
        """Paint the ONE shared corresponding SSR card for a permanent Core R card maxed to 3★, and grant it to all 3★ owners."""
        group_id = str(job["group_id"])
        owner_id = str(job.get("owner_id") or "")
        owner_name = str(job.get("owner_name") or owner_id)
        base = self.store.card(group_id, str(job["card_id"]))
        if base is None:
            return True

        now_iso = _now().isoformat()
        recipients = list(
            dict.fromkeys(
                ([owner_id] if owner_id else []) + self.store.max_star_owner_ids(group_id, base.card_id)
            )
        )

        # Shared-once guarantee: if another job or existing record already created this base_card's SSR, reuse it!
        existing_ssr = self.store.ssr_for_base(group_id, base.card_id)
        if existing_ssr is not None:
            for uid in recipients:
                if self.store.owned(group_id, uid, existing_ssr.card_id) is None:
                    self.store.grant(group_id=group_id, owner_id=uid, card_id=existing_ssr.card_id, now=now_iso)
            return True

        # Follow universal 3 art rules: unified deck art_style, card-related subject only, portrait -> avatar -> symbolic
        plan = await resolve_card_art_refs(self, group_id, base, allow_avatar_fallback=True)
        ref_mode = (
            "portrait"
            if (plan["portrait_names"] or plan["has_self_ref"])
            else ("avatar" if plan["avatar_names"] else "symbolic")
        )
        uses_likeness = bool(plan["portrait_names"] or plan["avatar_names"])

        art_canvas = plan.get("art_canvas")
        raw = await self.amkr.chat(
            build_awaken_prompt(
                owner=owner_name,
                card_name=base.name,
                title=base.title,
                skill=base.skill_name,
                note=base.note,
                likeness=bool(plan["portrait_names"]),
                ref_mode=ref_mode,
                art_style=plan["art_style"],
                art_canvas=art_canvas,
            ),
            "（请输出常驻满星 SSR 典藏卡 JSON）",
        )
        aw = parse_awaken(raw)
        if aw is None:
            return False

        prompt_final = build_image_prompt_v2(
            aw.scene,
            art_style=plan["art_style"],
            persona_name=self.persona_name,
            has_self_ref=plan["has_self_ref"],
            likeness_names=plan["portrait_names"],
            avatar_names=plan["avatar_names"],
            is_relic=plan["is_relic"],
            art_canvas=art_canvas,
        )
        art_bytes, qc_meta = await generate_checked_image(
            self,
            prompt=prompt_final,
            scene=aw.scene,
            reference_paths=plan["refs"],
            card_label=base.label,
            card_title=aw.title,
            is_relic=plan["is_relic"],
            art_canvas=art_canvas,
        )
        if not art_bytes:
            return False

        art_name = f"awakened_{base.card_id[:8]}_{int(time.time())}.png"
        art_file = self.data_dir / "art" / art_name
        art_file.write_bytes(art_bytes)

        now_iso = _now().isoformat()
        ssr = self.store.add_card(
            group_id=group_id,
            subject_id=base.subject_id,
            subject_name=base.subject_name,
            subject_uid=base.subject_uid,
            rarity="SSR",
            title=aw.title,
            skill_name=aw.skill_name,
            skill_text=aw.skill_text,
            note=aw.note,
            stats=base.stats,
            now=now_iso,
            kind=KIND_AWAKENED,
            base_card=base.card_id,
            deck_id=base.deck_id,
            card_type=base.card_type or KIND_MEMBER,
            related_ids=list(base.related_ids),
            related_names=list(base.related_names),
        )
        self.store.set_art(
            ssr.card_id,
            art_name,
            likeness=uses_likeness,
            art_meta={
                "kind": KIND_AWAKENED,
                "base_card": base.card_id,
                "deck_id": base.deck_id,
                "deck_style_id": plan["deck"].style_id if plan.get("deck") else "",
                "art_style": plan["art_style"],
                "art_aspect": (art_canvas or {}).get("aspect", ""),
                "art_size": (art_canvas or {}).get("size", ""),
                "portrait_names": list(plan["portrait_names"]),
                "avatar_names": list(plan["avatar_names"]),
                "has_self_ref": bool(plan["has_self_ref"]),
                "is_relic": bool(plan["is_relic"]),
                "scene": aw.scene[:300],
                "prompt_final": prompt_final[:600],
                "qc": qc_meta,
                "painted_at": now_iso,
            },
        )
        ssr = self.store.card(group_id, ssr.card_id) or ssr
        recipients = list(
            dict.fromkeys(
                ([owner_id] if owner_id else []) + self.store.max_star_owner_ids(group_id, base.card_id)
            )
        )
        for uid in recipients:
            if self.store.owned(group_id, uid, ssr.card_id) is None:
                self.store.grant(group_id=group_id, owner_id=uid, card_id=ssr.card_id, now=now_iso)

        owned = self.store.owned(group_id, owner_id, ssr.card_id) if owner_id else None
        rel = await self._render_card_to_home(ssr, owned, prefix="ssr")
        mention_qqs = [bare_qq_uid(uid) for uid in recipients if bare_qq_uid(uid)]
        mention_arg = (
            f", mentions={json.dumps(mention_qqs, ensure_ascii=False)}" if mention_qqs else ""
        )
        await self._notify_webhook(
            group_id=group_id,
            content=(
                f"常驻 R 卡 {base.label}（{base.name}）满星解锁的共享 SSR 典藏卡终于画好啦！已自动送入 {owner_name} 等满星收藏家的图鉴！\n"
                f"{self._card_summary(ssr, owned)}\n"
                f"卡面图片路径：{rel}\n"
                f"请用 send_message(channel=\"qq:group:{group_id}\", images=[\"{rel}\"]{mention_arg}) "
                "兴冲冲地发到群里展示这张全群首次解锁的常驻满星 SSR 典藏卡！"
            ),
        )
        return True

    async def _paint_moment(self, job: dict[str, Any]) -> bool:
        group_id = str(job["group_id"])
        card = self.store.card(group_id, str(job["card_id"]))
        if card is None or (card.art or "").strip():
            return True
        plan = await resolve_card_art_refs(self, group_id, card, allow_avatar_fallback=True)
        art_canvas = plan.get("art_canvas")
        scene = parse_scene(
            await self.amkr.chat(
                build_scene_prompt(
                    title=card.title,
                    quote=card.quote,
                    cast=len(card.cast_ids) or len(card.related_ids) or 3,
                    art_style=plan["art_style"],
                    related_names=list(card.related_names),
                    art_canvas=art_canvas,
                ),
                "（请输出画面描述）",
            )
        )
        if not scene:
            return False
        prompt_final = build_image_prompt_v2(
            scene,
            art_style=plan["art_style"],
            persona_name=self.persona_name,
            has_self_ref=plan["has_self_ref"],
            likeness_names=plan["portrait_names"],
            avatar_names=plan["avatar_names"],
            is_relic=False,
            art_canvas=art_canvas,
        )
        art_bytes, qc_meta = await generate_checked_image(
            self,
            prompt=prompt_final,
            scene=scene,
            reference_paths=plan["refs"],
            card_label=card.label,
            card_title=card.title,
            is_relic=False,
            art_canvas=art_canvas,
        )
        if not art_bytes:
            return False
        art_name = f"moment_{card.card_id[:8]}_{int(time.time())}.png"
        (self.data_dir / "art" / art_name).write_bytes(art_bytes)
        self.store.set_art(
            card.card_id,
            art_name,
            likeness=bool(plan["portrait_names"] or plan["avatar_names"]),
            art_meta={
                "kind": KIND_MOMENT,
                "deck_id": card.deck_id,
                "deck_style_id": plan["deck"].style_id if plan.get("deck") else "",
                "art_style": plan["art_style"],
                "art_aspect": (art_canvas or {}).get("aspect", ""),
                "art_size": (art_canvas or {}).get("size", ""),
                "portrait_names": list(plan["portrait_names"]),
                "avatar_names": list(plan["avatar_names"]),
                "has_self_ref": bool(plan["has_self_ref"]),
                "is_relic": False,
                "scene": scene[:300],
                "prompt_final": prompt_final[:600],
                "qc": qc_meta,
                "painted_at": _now().isoformat(),
            },
        )
        refreshed = self.store.card(group_id, card.card_id) or card
        rel = await self._render_card_to_home(refreshed, None, prefix="ur")
        await self._notify_webhook(
            group_id=group_id,
            content=(
                f"你刚把群里的名场面画成了一张限量 {refreshed.supply} 份的 UR 超级卡！\n"
                f"{self._card_summary(refreshed)}\n"
                f"卡面图片路径：{rel}\n"
                f"请用 send_message(channel=\"qq:group:{group_id}\", images=[\"{rel}\"]) 发到群里跟大家宣布新 UR 名场面卡进池啦！"
            ),
        )
        return True

    async def _notify_webhook(self, *, group_id: str, content: str) -> None:
        if not self.webhook_url:
            return
        headers = {"Content-Type": "application/json"}
        if self.webhook_secret:
            headers["Authorization"] = f"Bearer {self.webhook_secret}"
        payload = json.dumps(
            {
                "source": "gacha",
                "channel": f"qq:group:{group_id}",
                "content": content,
            },
            ensure_ascii=False,
        ).encode("utf-8")
        try:
            await asyncio.to_thread(
                _http_post_sync,
                self.webhook_url,
                body=payload,
                headers=headers,
                timeout=10.0,
            )
        except Exception as exc:
            log.warning("webhook notify failed: %s", exc)


def _ok(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}]}


def _err(text: str) -> dict[str, Any]:
    return {"isError": True, "content": [{"type": "text", "text": text}]}


TOOLS: list[dict[str, Any]] = [
    {
        "name": "gacha",
        "description": (
            "群友图鉴 V2（统一开放大池两阶段概率/多卡组独立画风/数据库驱动卡面样式/抽卡/收藏/交换/升星/常驻满星赠共享SSR/月白自主策展与单卡编辑）统一入口：仅限 QQ 群聊。"
            "支持 /抽卡、/卡组（开放卡池方格概率图）、/图鉴、/卡、/送卡、/交换、/同意交换、/拒绝交换、/升星、/我的卡 及口语请求；"
            "月白可直接调用 card_update 编辑任意活跃 V2 卡片的标题/卡名/技能/批注/原话/梗标签/单卡样式微调并清理旧升星悄悄话（不可改稀有度/限量/持有数，S0 绝版老卡默认锁定需临雀授权）；"
            "同时开放给临雀与月白巡检：deck_inspect_topics(看近期群聊热梗/黑话素材)、deck_create(策展并入库原创风格主题卡组，支持 draw_weight/rarity_rates)、"
            "deck_rates(调整各卡组基础抽中权重与组内稀有度分布)、style_list/style_save(查看与热更新数据库 card_styles 样式/CSS/HTML模板)、art_redraw(带视觉质检重绘插画)、"
            "deck_seal/deck_open(封箱/开池)、mint_special(把群里共创的好画收录为特典 SSR/UR 卡)。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "draw",
                        "charges",
                        "collection",
                        "card_search",
                        "deck_list",
                        "deck_switch",
                        "deck_rates",
                        "deck_inspect_topics",
                        "deck_create",
                        "deck_seal",
                        "deck_open",
                        "mint_special",
                        "style_list",
                        "style_save",
                        "card_update",
                        "art_redraw",
                        "view",
                        "mine",
                        "fans",
                        "gift",
                        "trade",
                        "accept",
                        "reject",
                        "star",
                        "remint",
                        "help",
                        "opt_out",
                        "opt_in",
                        "quiet",
                        "unquiet",
                        "likeness_on",
                        "likeness_off",
                    ],
                    "description": (
                        "操作类型：draw(从全部开放卡池统一抽一张，不需要传 deck)/charges(查剩余抽卡次数与恢复倒计时)/collection(分页看卡组图鉴或某人跨卡组全卡集)/"
                        "card_search(按人名/稀有度/标签/卡组检索卡片列表)/deck_list(默认 scope='open' 生成开放卡池方格套方格概率图；scope='all' 看全部含封箱与S0)/"
                        "deck_rates(调整卡组基础权重 draw_weight 与组内稀有度概率 rarity_rates)/deck_inspect_topics(查近期群聊热梗素材)/deck_create(策展并创建主题卡组，样式入库)/"
                        "style_list(查数据库 card_styles 卡面样式)/style_save(新增或热更新卡面样式/CSS/HTML模板并可绑定卡组)/"
                        "card_update(月白可直接编辑活跃卡的标题/卡名/技能/批注/原话/梗标签/单卡样式，并可选清理旧升星悄悄话；自动返回新卡面预览)/"
                        "art_redraw(带视觉质检重绘某张卡的插画)/"
                        "deck_seal(封箱)/deck_open(开池)/mint_special(收录共创画作特典卡，或传 deck='liaozhai' 收录聊斋志异 SR+ 小事件卡)/view(看某张实体卡面，支持卡组+组内序号)/"
                        "mine(看画自己的卡)/fans(看收藏家)/gift(送卡)/trade(提议换卡)/accept(同意交换)/reject(拒绝交换)/"
                        "star(升星，常驻池 R 卡满 3★ 自动获赠共享 SSR)/remint(重铸新版卡)/help(玩法卡)/opt_out/opt_in/likeness_on/likeness_off"
                    ),
                },
                "deck": {"type": "string", "description": "卡组名、slug（常驻池：core 真人群友R / bots 熟悉BOT三阶 / liaozhai 聊斋志异小事件）、序号，或 collection 时的群友名"},
                "scope": {"type": "string", "enum": ["open", "all"], "description": "deck_list：'open'看当前开放卡池方格概率图(默认)，'all'看全部含已封箱与S0典藏"},
                "draw_weight": {"type": "number", "description": "deck_create / deck_rates：该卡组在统一开放大池中的基础抽中权重（正数，默认 core=30/bots=20/liaozhai=15/organic=25/curated=30）"},
                "pool_share": {"type": "number", "description": "deck_rates：可选固定大池占比（如 0.80 表示主打池精准占 80% 出率，其余卡组按权重分摊剩余 20%；传 0 或 null 恢复按权重分配）"},
                "rarity_rates": {"type": "object", "description": "deck_create / deck_rates：该卡组自定义稀有度出率（如 {\"R\": 50, \"SR\": 35, \"SSR\": 12, \"UR\": 3}，缺档自动按比例归一；传 null 或 {} 恢复默认 60/30/8/2）"},
                "page": {"type": "integer", "description": "collection / deck_list 分页页码（默认 1，图鉴双页卡册每册页 12 张）"},
                "filter": {"type": "string", "enum": ["all", "missing", "owned", "upgradable"], "description": "collection 筛选：all(全部)/missing(缺卡)/owned(已拥有)/upgradable(可升星)"},
                "query": {"type": "string", "description": "card_search 关键词（人名、称号、标签、或稀有度如 SSR）"},
                "only_owned": {"type": "boolean", "description": "card_search 是否仅查自己已拥有的卡"},
                "ttl_days": {"type": "integer", "description": "deck_create 可选：限时开放天数（自动卡组默认 15 天，手动主题卡组默认永久开放直到封箱）"},
                "card": {"type": "string", "description": "卡编号（如 '118' 或 'No.118'）、组内序号或群友名/称号（view/gift/star/trade/card_update/art_redraw 时必填）"},
                "scene": {"type": "string", "description": "art_redraw 可选：覆盖重绘使用的画面描述"},
                "fix_hint": {"type": "string", "description": "art_redraw 可选：针对上一稿瑕疵的专项修正指令（如 '只画一只单头猫，手自然连在身上'）"},
                "target": {"type": "string", "description": "对方群友昵称或 QQ 号（gift/trade 时必填）"},
                "want_card": {"type": "string", "description": "想要换取的对方的卡编号或名字（trade 时必填）"},
                "subject_name": {"type": "string", "description": "card_update 可选：修改卡面展示的人物/卡名"},
                "note": {"type": "string", "description": "可选：card_update 修改月白写在卡面底部「—— 月白：」后面的那句话（不可传空串 ''，想删旧批注请重写一句新的月白点评）；或升星(star)悄悄话 / mint_special 卡角批注"},
                "name": {"type": "string", "description": "deck_create / style_save：卡组名称或样式名称"},
                "subtitle": {"type": "string", "description": "deck_create：副标题"},
                "theme": {"type": "string", "description": "deck_create：卡组主题说明"},
                "slug": {"type": "string", "description": "deck_create：简短英文代号（如 '2027-newyear'）"},
                "style": {
                    "type": "string",
                    "enum": ["auto", "starlight", "cyber_terminal", "museum_relic", "custom"],
                    "description": "deck_create / style_save：实体卡底座结构（默认 auto，或选三大常驻底座 / custom 自由HTML模板）",
                },
                "style_id": {"type": "string", "description": "deck_create / style_save：数据库 card_styles 的样式 ID（可复用或热更新已有样式）"},
                "style_name": {"type": "string", "description": "deck_create / style_save：本卡组原创专属风格名称"},
                "style_spec": {
                    "type": "object",
                    "description": "deck_create / style_save：卡面视觉配置 {bg_primary, bg_secondary, accent, accent_secondary, frame_material, texture, emblem}",
                },
                "custom_css": {"type": "string", "description": "deck_create / style_save：可选，存入数据库的自定义安全 CSS 片段"},
                "html_template": {"type": "string", "description": "deck_create / style_save：可选，存入数据库的自定义 540×810 卡面 HTML 模板（支持 {{display_name}} / {{hero_html}} / {{skill_name}} 等占位符）"},
                "style_override": {
                    "type": "object",
                    "description": "card_update 可选：单卡级样式覆盖参数 {object_position, accent, accent_secondary, frame_material, badge, custom_css, html_template}，传 {} 清空覆盖",
                },
                "clear_owned_notes": {"type": "boolean", "description": "card_update 可选：传 true 时清理该卡持有人旧的升星悄悄话（配合 clear_owned_notes_keyword 可仅清理含关键词的条）"},
                "clear_owned_notes_keyword": {"type": "string", "description": "card_update 可选：仅清理包含该关键词的旧升星悄悄话"},
                "include_archived": {"type": "boolean", "description": "style_list：是否包含已归档样式"},
                "archived": {"type": "boolean", "description": "style_save：是否将目标样式标记为归档"},
                "art_style": {"type": "string", "description": "deck_create / style_save：可选，自定义本卡组统一 AI 插画画风词"},
                "cards": {"type": "array", "description": "deck_create：可选，直接指定选题列表（留空则自动根据群聊记录策展）"},
                "target_cards": {"type": "integer", "description": "deck_create：目标卡数（默认 10）"},
                "days": {"type": "integer", "description": "deck_inspect_topics / deck_create：回溯聊天记录天数（默认 21）"},
                "title": {"type": "string", "description": "card_update / mint_special：卡片标题/称号"},
                "skill_name": {"type": "string", "description": "card_update / mint_special：技能名"},
                "skill_text": {"type": "string", "description": "card_update / mint_special：技能效果文案"},
                "rarity": {"type": "string", "description": "mint_special：稀有度（SR/SSR/UR，默认 SSR；card_update 不可修改稀有度）"},
                "quote": {"type": "string", "description": "card_update / mint_special：可选原话（card_update 传 '' 清空）"},
                "tags": {"type": "array", "description": "card_update / mint_special：可选 2-3 个梗标签（card_update 传 [] 清空）"},
                "related_ids": {"type": "array", "description": "mint_special：关联群友 QQ 号列表"},
                "related_names": {"type": "array", "description": "mint_special：关联群友名字列表"},
                "image_path": {"type": "string", "description": "mint_special：已生成的本地图片路径（如 ~/generated_images/...png）"},
            },
            "required": ["action"],
        },
    }
]


service = GachaService()
_bg_tasks: list[asyncio.Task[None]] = []


def check_bearer(request: Request) -> bool:
    if not TOKEN:
        return True
    auth = request.headers.get("authorization") or ""
    return hmac.compare_digest(auth, f"Bearer {TOKEN}")


async def handle_mcp(request: Request) -> JSONResponse:
    if not check_bearer(request):
        return JSONResponse(
            {"jsonrpc": "2.0", "id": None, "error": {"code": -32001, "message": "unauthorized"}},
            status_code=401,
        )
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(
            {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "invalid json"}},
            status_code=400,
        )

    req_id = body.get("id")
    method = str(body.get("method") or "")
    params = body.get("params") or {}

    if method == "notifications/initialized":
        return JSONResponse({}, status_code=202)
    if method == "initialize":
        return JSONResponse(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "albedo-gacha-mcp", "version": "0.1.0"},
                },
            }
        )
    if method == "tools/list":
        return JSONResponse({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
    if method == "tools/call":
        name = str(params.get("name") or "")
        if name != "gacha":
            return JSONResponse(
                {"jsonrpc": "2.0", "id": req_id, "result": _err(f"未知工具: {name}")}
            )
        args = params.get("arguments") or {}
        channel = (request.headers.get("x-albedo-channel") or "").strip()
        actor_id = (request.headers.get("x-albedo-actor-id") or "").strip()
        actor_name = urllib.parse.unquote_plus((request.headers.get("x-albedo-actor") or "").strip())
        is_master = (request.headers.get("x-albedo-master") or "").strip().lower() in ("1", "true", "yes")
        trace_id = (request.headers.get("x-albedo-trace-id") or "").strip()
        action = str(args.get("action") or "") if isinstance(args, dict) else ""
        t0 = time.monotonic()
        try:
            result = await service.handle_action(
                args,
                channel=channel,
                actor_id=actor_id,
                actor_name=actor_name,
                is_master=is_master,
            )
            is_err = bool(isinstance(result, dict) and result.get("isError"))
            log.info(
                "audit mcp_tool tool=%s action=%s trace_id=%s channel=%s actor_id=%s status=%s elapsed_ms=%d",
                name, action, trace_id, channel, actor_id, "error" if is_err else "ok", int((time.monotonic() - t0) * 1000),
            )
            return JSONResponse({"jsonrpc": "2.0", "id": req_id, "result": result})
        except Exception as exc:
            log.exception("audit mcp_tool tool=%s action=%s trace_id=%s channel=%s status=error elapsed_ms=%d", name, action, trace_id, channel, int((time.monotonic() - t0) * 1000))
            return JSONResponse(
                {"jsonrpc": "2.0", "id": req_id, "result": _err(f"群友图鉴处理失败: {exc}")}
            )

    return JSONResponse(
        {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"method not found: {method}"}},
        status_code=400,
    )


async def _loop_forever(
    coro_fn,
    interval: int,
    label: str,
    *,
    wake_event: asyncio.Event | None = None,
    initial_delay: float = 15.0,
) -> None:
    async def _sleep_or_wake(timeout: float) -> None:
        if wake_event is None:
            await asyncio.sleep(timeout)
            return
        if not wake_event.is_set():
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(wake_event.wait(), timeout=timeout)
        wake_event.clear()

    await _sleep_or_wake(initial_delay)
    while True:
        try:
            await coro_fn()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("%s loop error: %s", label, exc)
        await _sleep_or_wake(float(interval))


@contextlib.asynccontextmanager
async def lifespan(_app: Starlette):
    _bg_tasks.append(asyncio.create_task(service.warmup_render_cache()))
    if AMKR_BASE_URL and AMKR_API_KEY:
        service._art_wake = asyncio.Event()
        _bg_tasks.append(asyncio.create_task(_loop_forever(service.mint_beat, MINT_INTERVAL_SEC, "mint_beat")))
        _bg_tasks.append(
            asyncio.create_task(
                _loop_forever(service.art_beat, ART_INTERVAL_SEC, "art_beat", wake_event=service._art_wake)
            )
        )
        log.info("gacha background loops started (mint=%ds, art=%ds, instant_wake=true)", MINT_INTERVAL_SEC, ART_INTERVAL_SEC)
    else:
        log.info("gacha AMKR not configured; background mint/art loops disabled")
    try:
        yield
    finally:
        for task in _bg_tasks:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        _bg_tasks.clear()
        await shutdown_renderer()
        service.store.close()


_COMPACT_SLASH_RE = re.compile(r"^(/升星|/卡组|/卡|/图鉴)(#?\d+.*)$")


def parse_slash_command(text: str) -> dict[str, Any] | None:
    """Parse an explicit `/...` gacha command into `gacha` tool arguments, or None if not a gacha command."""
    raw = str(text or "").strip()
    if not raw.startswith("/"):
        return None
    # Forgive missing space before card/deck numbers (e.g. `/升星16`, `/觉醒6`, `/卡44`, `/卡组2`)
    m_compact = _COMPACT_SLASH_RE.match(raw)
    if m_compact:
        raw = f"{m_compact.group(1)} {m_compact.group(2)}"
    parts = raw.split()
    cmd = parts[0].lower()
    rest = parts[1:]

    if cmd in {"/次数", "/抽卡次数", "/我的次数"}:
        return {"action": "charges"}
    if cmd == "/抽卡":
        if not rest:
            return {"action": "draw"}
        if len(rest) != 1:
            return {"action": "invalid_draw"}
        sub = rest[0].lower()
        match = re.fullmatch(r"x?([1-9]|10)", sub)
        if match:
            count = int(match[1])
            return {"action": "draw"} if count == 1 else {"action": "draw", "count": count}
        if sub in {"帮助", "help", "?"}:
            return {"action": "help"}
        if sub in {"次数", "查询", "余额", "charges"}:
            return {"action": "charges"}
        if sub in {"概率", "卡池", "池", "出率", "概率图", "odds", "pool"}:
            return {"action": "deck_list", "scope": "open"}
        return {"action": "invalid_draw"}
    if cmd == "/卡组":
        if not rest:
            return {"action": "deck_list", "scope": "open"}
        sub = rest[0].lower()
        if sub in {"概率", "卡池", "池", "出率", "概率图", "odds", "pool"}:
            return {"action": "deck_list", "scope": "open"}
        if sub in {"全部", "all", "历史", "封箱列表", "典藏"}:
            page = int(rest[1]) if len(rest) >= 2 and rest[1].isdigit() else 1
            return {"action": "deck_list", "scope": "all", "page": page}
        if sub in {"封箱", "seal"} and len(rest) >= 2:
            return {"action": "deck_seal", "deck": " ".join(rest[1:])}
        if sub in {"开池", "open"} and len(rest) >= 2:
            return {"action": "deck_open", "deck": " ".join(rest[1:])}
        if sub in {"选", "切换", "switch"} and len(rest) >= 2:
            return {"action": "deck_switch", "deck": " ".join(rest[1:])}
        return {"action": "collection", "deck": " ".join(rest)}
    if cmd == "/图鉴":
        if not rest:
            return {"action": "collection"}
        filt_map = {
            "缺": "missing", "未拥有": "missing", "差": "missing", "missing": "missing",
            "已有": "owned", "已拥有": "owned", "owned": "owned",
            "可升星": "upgradable", "升星": "upgradable", "满星": "upgradable", "upgradable": "upgradable",
        }
        page = 1
        filt = "all"
        deck_tokens: list[str] = []
        for idx_tok, tok in enumerate(rest):
            tl = tok.lower()
            if tl in filt_map:
                filt = filt_map[tl]
                continue
            m_page = re.match(r"^(?:p|page|第)(\d+)(?:页)?$", tl)
            if m_page:
                page = max(1, int(m_page.group(1)))
                continue
            # Trailing bare number after a deck/filter token is always a page number (e.g. `/图鉴 s0 2`, `/图鉴 缺 2`)
            if tok.isdigit() and (idx_tok > 0 or filt != "all"):
                page = max(1, int(tok))
                continue
            deck_tokens.append(tok)
        out: dict[str, Any] = {"action": "collection"}
        if deck_tokens:
            out["deck"] = " ".join(deck_tokens)
        if filt != "all":
            out["filter"] = filt
        if page != 1:
            out["page"] = page
        return out
    if cmd == "/卡":
        if len(rest) >= 2 and rest[-1].lstrip("#＃号").rstrip("号").isdigit():
            return {"action": "view", "deck": " ".join(rest[:-1]), "card": rest[-1]}
        return {"action": "view", "card": " ".join(rest)}
    if cmd == "/我的卡":
        if not rest:
            return {"action": "mine"}
        sub = rest[0].lower()
        if sub.lstrip("#＃").isdigit():
            return {"action": "view", "card": " ".join(rest)}
        if sub == "收藏家":
            return {"action": "fans"}
        if sub == "重铸":
            return {"action": "remint"}
        if sub == "画我":
            return {"action": "likeness_on"}
        if sub == "不画我":
            return {"action": "likeness_off"}
        if sub in {"退出", "不要", "删除"}:
            return {"action": "opt_out"}
        if sub == "加入":
            return {"action": "opt_in"}
        if sub == "别叫我":
            return {"action": "quiet"}
        if sub == "叫我":
            return {"action": "unquiet"}
        return {"action": "mine"}
    if cmd == "/送卡":
        if len(rest) >= 2:
            return {"action": "gift", "target": rest[0], "card": " ".join(rest[1:])}
        return {"action": "gift"}
    if cmd in {"/交换", "/换卡"}:
        filtered = [a for a in rest if a != "换"]
        if len(filtered) >= 3:
            return {"action": "trade", "target": filtered[0], "card": filtered[1], "want_card": " ".join(filtered[2:])}
        return {"action": "trade"}
    if cmd == "/同意交换":
        return {"action": "accept"}
    if cmd == "/拒绝交换":
        return {"action": "reject"}
    if cmd == "/升星":
        return {"action": "star", "card": " ".join(rest)}
    if cmd == "/重铸":
        q = " ".join(rest).strip()
        if q in {"我的卡", "我的", "自己"}:
            return {"action": "remint", "card": ""}
        return {"action": "remint", "card": q}
    return None


def _format_slash_reply(raw_text: str) -> dict[str, Any]:
    """Convert internal tool text into a crisp direct reply with actionable captions and real @mentions."""
    images: list[str] = []
    mentions: list[str] = []
    milestone_notes: list[str] = []
    clean_lines: list[str] = []

    action_kind = ""
    draw_status = ""
    charges_note = ""
    pity_note = ""
    star_headline = ""
    star_maxed_hint = ""
    remint_headline = ""

    for line in (raw_text or "").splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("图片路径："):
            img = s[len("图片路径：") :].strip()
            if img:
                images.append(img)
            continue
        if s.startswith("可 @ 对方 QQ："):
            qq = bare_qq_uid(s[len("可 @ 对方 QQ：") :].strip())
            if qq and qq not in mentions:
                mentions.append(qq)
            continue
        if s.startswith(("请调用 send_message", "请用你自己的语气")):
            continue

        if s.startswith("【抽卡成功】"):
            action_kind = "draw"
        elif s.startswith("【升星成功】"):
            action_kind = "star"
            star_headline = s[len("【升星成功】") :].strip()
        elif s.startswith("【卡面重铸成功】"):
            action_kind = "remint"
            remint_headline = s[len("【卡面重铸成功】") :].strip()

        if s.startswith("结果："):
            draw_status = s[len("结果：") :].strip()
        elif s.startswith("剩余次数："):
            charges_note = s[len("剩余次数：") :].strip()
        elif s.startswith("保底进度："):
            pity_note = s[len("保底进度：") :].strip()
        elif s.startswith("已满星！"):
            star_maxed_hint = s
        elif s.startswith("里程碑喜报："):
            facts = s[len("里程碑喜报：") :].strip()
            if facts:
                milestone_notes.append("🏆 " + facts)

        clean_lines.append(s)

    summary = " | ".join(clean_lines[:3])
    if images:
        caption_parts: list[str] = []
        if clean_lines and any(clean_lines[0].startswith(f"【{label}成功】") for label in BATCH_NAMES.values()):
            caption_parts.append(clean_lines[0])
        elif action_kind == "draw":
            head_bits: list[str] = []
            if draw_status:
                if draw_status.startswith("满星转化"):
                    head_bits.append("💠 " + draw_status.rstrip("！!"))
                elif draw_status.startswith("全新"):
                    head_bits.append("✨ " + draw_status.rstrip("！!"))
                elif draw_status.startswith("抽到了自己"):
                    head_bits.append("🪞 " + draw_status.rstrip("！!"))
                else:
                    head_bits.append("♻️ " + draw_status.rstrip("！!"))
            if charges_note:
                head_bits.append(charges_note)
            if pity_note:
                head_bits.append(pity_note)
            if head_bits:
                caption_parts.append(" · ".join(head_bits))
        elif action_kind == "star":
            if star_maxed_hint:
                caption_parts.append("🌟 " + star_maxed_hint.rstrip("。"))
            elif star_headline:
                caption_parts.append("⭐ " + star_headline.rstrip("！!") + "，悄悄话已写在卡角")
        elif action_kind == "remint" and remint_headline:
            caption_parts.append("✨ " + remint_headline.rstrip("！!"))

        caption_parts.extend(milestone_notes)

        return {
            "handled": True,
            "text": " ｜ ".join(caption_parts),
            "images": images,
            "mentions": mentions,
            "history_summary": f"{summary} [发了 {len(images)} 张图]".strip(),
        }
    return {
        "handled": True,
        "text": "\n".join(clean_lines),
        "images": [],
        "mentions": mentions,
        "history_summary": summary,
    }


async def handle_slash(request: Request) -> JSONResponse:
    if not check_bearer(request):
        return JSONResponse({"handled": False, "error": "unauthorized"}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"handled": False, "error": "invalid json"}, status_code=400)

    text = str(body.get("text") or "").strip()
    args = parse_slash_command(text)
    if args is None:
        return JSONResponse({"handled": False})

    channel = (request.headers.get("x-albedo-channel") or "").strip()
    actor_id = (request.headers.get("x-albedo-actor-id") or "").strip()
    actor_name = urllib.parse.unquote_plus((request.headers.get("x-albedo-actor") or "").strip())
    is_master = (request.headers.get("x-albedo-master") or "").strip().lower() in ("1", "true", "yes")
    trace_id = (request.headers.get("x-albedo-trace-id") or "").strip()
    action = str(args.get("action") or "") if isinstance(args, dict) else ""
    t0 = time.monotonic()
    try:
        res = await service.handle_action(
            args,
            channel=channel,
            actor_id=actor_id,
            actor_name=actor_name,
            is_master=is_master,
            from_slash=True,
        )
        raw_text = ""
        if res.get("content") and isinstance(res["content"], list):
            raw_text = str(res["content"][0].get("text") or "")
        log.info(
            "audit slash action=%s trace_id=%s channel=%s actor_id=%s status=ok elapsed_ms=%d",
            action, trace_id, channel, actor_id, int((time.monotonic() - t0) * 1000),
        )
        return JSONResponse(_format_slash_reply(raw_text))
    except Exception as exc:
        log.exception("audit slash action=%s trace_id=%s channel=%s actor_id=%s status=error elapsed_ms=%d", action, trace_id, channel, actor_id, int((time.monotonic() - t0) * 1000))
        return JSONResponse({"handled": True, "text": f"群友图鉴处理失败：{exc}", "images": []})


app = Starlette(
    routes=[
        Route("/mcp", handle_mcp, methods=["POST"]),
        Route("/slash", handle_slash, methods=["POST"]),
    ],
    lifespan=lifespan,
)

if __name__ == "__main__":
    uvicorn.run(app, host=HOST, port=PORT, log_level="info")
