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
import hmac
import json
import logging
import os
import random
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
from .members import (
    Member,
    bare_qq_uid,
    canonical_user_id,
    compute_stats,
    find_bonds,
    find_moment,
    gather_members,
    recent_lines,
    resolve_person,
)
from .refresh import (
    DEFAULT_TIMES,
    Schedule,
    describe_next,
    format_times,
    parse_times,
)
from .rules import (
    PITY_AT,
    RARITIES,
    SR,
    UR,
    draw,
    has_high_rarity,
    local_today,
)
from .store import (
    KIND_AWAKENED,
    KIND_MEMBER,
    KIND_MOMENT,
    KIND_MOOD,
    MAX_STARS,
    Bond,
    Card,
    GachaStore,
    Owned,
    SoldOut,
)
from .visual import render_bonds, render_card, render_collection, render_help
from .writer import (
    build_awaken_prompt,
    build_bond_prompt,
    build_moment_prompt,
    build_prompt,
    build_scene_prompt,
    build_star_prompt,
    image_prompt,
    parse_awaken,
    parse_bond_text,
    parse_card_text,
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
STATE_DB = Path(os.environ.get("GACHA_STATE_DB", "/data/yuebai/state.db"))
STATE_DSN = os.environ.get("GACHA_STATE_DSN", "").strip()
SOUL_PATH = Path(os.environ.get("GACHA_SOUL_PATH", "/data/yuebai/SOUL.md"))
PORTRAITS_DIR = Path(os.environ.get("GACHA_PORTRAITS_DIR", "/data/assets/portraits"))
PERSONA_NAME = os.environ.get("GACHA_PERSONA_NAME", "月白").strip() or "月白"

AMKR_BASE_URL = os.environ.get("ALBEDO_AMKR_BASE_URL", "").strip()
AMKR_API_KEY = os.environ.get("ALBEDO_AMKR_API_KEY", "").strip()
AMKR_CHAT_TASK = os.environ.get("GACHA_CHAT_TASK", "response_generate").strip()
AMKR_IMAGE_TASK = os.environ.get("GACHA_IMAGE_TASK", "image_generate").strip()

WEBHOOK_URL = os.environ.get("GACHA_WEBHOOK_URL", "http://127.0.0.1:8930/event").strip()
WEBHOOK_SECRET = os.environ.get("ALBEDO_WEBHOOK_SECRET", "").strip()

DRAWS_PER_DAY = max(1, min(20, int(os.environ.get("GACHA_DRAWS_PER_DAY", "1"))))
DEFAULT_REFRESH_STR = os.environ.get("GACHA_REFRESH_TIMES", "00:00").strip()
MIN_MESSAGES = max(1, int(os.environ.get("GACHA_MIN_MESSAGES", "20")))
CARDS_PER_BEAT = max(1, int(os.environ.get("GACHA_CARDS_PER_BEAT", "2")))
CARDS_PER_DAY = max(0, int(os.environ.get("GACHA_CARDS_PER_DAY", "20")))
MOMENT_SUPPLY = max(1, int(os.environ.get("GACHA_MOMENT_SUPPLY", "3")))
ART_PER_DAY = max(0, int(os.environ.get("GACHA_ART_PER_DAY", "3")))
ART_MAX_ATTEMPTS = max(1, int(os.environ.get("GACHA_ART_MAX_ATTEMPTS", "5")))
MINT_INTERVAL_SEC = max(60, int(os.environ.get("GACHA_MINT_INTERVAL_SECONDS", "900")))
ART_INTERVAL_SEC = max(30, int(os.environ.get("GACHA_ART_INTERVAL_SECONDS", "120")))

_OFFER_TTL = timedelta(minutes=10)
_SOLD_OUT_RETRIES = 6
_MOOD_COOLDOWN = timedelta(days=14)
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


class GachaService:
    def __init__(
        self,
        *,
        data_dir: Path = DATA_DIR,
        home_dir: Path = HOME_DIR,
        state_db: Path = STATE_DB,
        state_dsn: str = STATE_DSN,
        soul_path: Path = SOUL_PATH,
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
        self.portraits_dir = Path(portraits_dir)
        self.persona_name = persona_name
        self.store = GachaStore(self.data_dir / "gacha.db")
        self.amkr = amkr or AMKRClient(
            base_url=AMKR_BASE_URL,
            api_key=AMKR_API_KEY,
            chat_task=AMKR_CHAT_TASK,
            image_task=AMKR_IMAGE_TASK,
            soul_path=soul_path,
            portraits_dir=portraits_dir,
        )
        self.rng = rng or random.Random()
        self.webhook_url = webhook_url
        self.webhook_secret = webhook_secret
        self._mint_lock = asyncio.Lock()
        self._art_lock = asyncio.Lock()
        self._quota_file = self.data_dir / "quotas.json"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        (self.data_dir / "art").mkdir(parents=True, exist_ok=True)
        (self.data_dir / "avatars").mkdir(parents=True, exist_ok=True)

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

    # ── Schedule, art, avatars & rendering ────────────────────────────

    def _schedule(self, group_id: str) -> Schedule:
        settings = self.store.group_settings(group_id)
        times = parse_times(settings.refresh_times) or parse_times(DEFAULT_REFRESH_STR)
        return Schedule(times=times or DEFAULT_TIMES, manual_at=_parse_iso(settings.manual_refresh_at))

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

    async def _fetch_avatar(self, card: Card) -> bytes | None:
        uid = bare_qq_uid(card.subject_uid or card.subject_id)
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

    def _save_render(self, png_bytes: bytes, prefix: str = "card") -> str:
        out_dir = self.home_dir / "gacha_renders"
        out_dir.mkdir(parents=True, exist_ok=True)
        fname = f"{prefix}_{int(time.time() * 1000)}_{self.rng.randint(100, 999)}.png"
        (out_dir / fname).write_bytes(png_bytes)
        # Keep latest 40 rendered images
        existing = sorted(out_dir.glob("*.png"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in existing[40:]:
            with contextlib.suppress(OSError):
                old.unlink()
        return f"~/gacha_renders/{fname}"

    async def _render_card_to_home(
        self,
        card: Card,
        owned: Owned | None = None,
        *,
        fans_line: str = "",
        prefix: str = "card",
    ) -> str:
        art = self._resolve_art_bytes(card)
        avatar = None if art is not None else await self._fetch_avatar(card)
        png = await asyncio.to_thread(
            render_card,
            card,
            avatar=avatar,
            persona_name=self.persona_name,
            stars=owned.stars if owned else 1,
            extra_notes=list(owned.notes) if owned else None,
            art=art,
            fans=fans_line,
        )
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

    def _unlocked_bonds_for(self, group_id: str, owned: list[Owned]) -> tuple[list[Bond], list[Bond]]:
        """Return (unlocked_bonds, all_group_bonds) for a collector based on owned subject IDs."""
        all_bonds = self.store.bonds(group_id)
        if not all_bonds:
            return [], []
        owned_subjects = {
            item.card.subject_id
            for item in owned
            if item.copies > 0 and item.card.subject_id
        }
        unlocked = [b for b in all_bonds if b.user_a in owned_subjects and b.user_b in owned_subjects]
        return unlocked, all_bonds

    def _newly_unlocked_bonds(self, group_id: str, owner_id: str, new_subject_id: str) -> list[Bond]:
        if not new_subject_id:
            return []
        owned = self.store.collection(group_id, owner_id)
        unlocked, _ = self._unlocked_bonds_for(group_id, owned)
        fresh: list[Bond] = []
        now_iso = _now().isoformat()
        for b in unlocked:
            if new_subject_id in (b.user_a, b.user_b):
                if self.store.claim_mark(group_id, owner_id, f"bond:{b.bond_id}", now_iso):
                    fresh.append(b)
        return fresh

    def _compute_badges(
        self,
        group_id: str,
        owner_id: str,
        owned: list[Owned],
        pool: list[Card],
        unlocked_bonds: list[Bond],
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
            badges.append("觉醒见证者")
        if any(item.stars >= MAX_STARS for item in owned):
            badges.append("满星大师")
        if any(item.card.kind == KIND_MOMENT for item in owned):
            badges.append("名场面收藏家")
        if unlocked_bonds:
            badges.append("羁绊达人")
        return badges[:3]

    async def _ensure_bonds(
        self,
        group_id: str,
        *,
        force_refresh: bool = False,
        allow_llm: bool = False,
    ) -> list[Bond]:
        existing = self.store.bonds(group_id)
        if existing and not force_refresh:
            return existing
        eligible = self.store.subjects_with_cards(group_id)
        if len(eligible) < 2:
            return existing
        opted = self.store.opted_out(group_id)
        candidates = find_bonds(
            self.state_db, group_id, _now(), eligible_ids=eligible, opted_out=opted, limit=6, state_dsn=self.state_dsn
        )
        if not candidates:
            return existing
        existing_map = {(b.user_a, b.user_b): b for b in existing}
        now_iso = _now().isoformat()

        async def _title_for(cand) -> tuple[str, str]:
            pair = (cand.user_a, cand.user_b) if cand.user_a < cand.user_b else (cand.user_b, cand.user_a)
            old = existing_map.get(pair)
            if old and old.title and old.title != "默契搭档":
                return old.title, old.desc
            if allow_llm and self.amkr.configured:
                sys_p, usr_p = build_bond_prompt(cand.name_a, cand.name_b, cand.snippets)
                parsed = parse_bond_text(await self.amkr.chat(sys_p, usr_p, timeout=30.0))
                if parsed is not None:
                    return parsed.title, parsed.desc
            return (old.title if old else "默契搭档"), (old.desc if old else "经常在群里互相接话的好搭档")

        titles = await asyncio.gather(*(_title_for(c) for c in candidates))
        for cand, (title, desc) in zip(candidates, titles):
            self.store.upsert_bond(
                group_id=group_id,
                user_a=cand.user_a,
                name_a=cand.name_a,
                user_b=cand.user_b,
                name_b=cand.name_b,
                title=title,
                desc=desc,
                score=cand.score,
                now=now_iso,
            )
        return self.store.bonds(group_id)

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
    ) -> dict[str, Any]:
        action = str(args.get("action") or "draw").strip().lower()
        group_id = extract_group_id(channel)
        if not group_id:
            return _err("「群友图鉴」按群隔离，只能在 QQ 群里玩，私聊里不能使用哦。")

        owner_id = canonical_user_id(actor_id)
        if not owner_id:
            return _err("未识别到当前发言人的 QQ 号，请确认是在群聊中触发的。")
        speaker = (actor_name or bare_qq_uid(owner_id) or owner_id).strip()
        self.store.remember_name(group_id, owner_id, speaker)

        if action == "help":
            return await self._act_help(group_id)
        if action == "draw":
            return await self._act_draw(group_id, owner_id, speaker)
        if action == "collection":
            return await self._act_collection(group_id, owner_id, speaker)
        if action == "view":
            return await self._act_view(group_id, owner_id, str(args.get("card") or ""))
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
            return self._act_awaken(group_id, owner_id, speaker, str(args.get("card") or ""))
        if action == "remint":
            return await self._act_remint(group_id, owner_id, speaker, str(args.get("card") or ""), is_master)
        if action == "bonds":
            return await self._act_bonds(group_id, owner_id, speaker)
        if action == "refresh_times":
            return self._act_refresh_times(group_id, str(args.get("times") or ""), is_master)
        if action == "refresh_now":
            return self._act_refresh_now(group_id, is_master)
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

    async def _act_help(self, group_id: str) -> dict[str, Any]:
        schedule = self._schedule(group_id)
        sections = [
            ("抽卡与图鉴", [
                ("/抽卡", "抽一张本群群友卡，也可直接口语喊月白抽卡"),
                ("/图鉴", "查看本群收集进度与已解锁卡片"),
                ("/卡 <编号或名字>", "查看已抽到的某张卡片详情"),
                ("/抽卡 刷新时间", "查看本群抽卡刷新时间"),
            ]),
            ("互动与养成", [
                ("/送卡 <人> <编号>", "把一张非觉醒卡送给群友"),
                ("/交换 <人> <我的> <他的>", "发起换卡（10 分钟内 /同意交换 或 /拒绝交换）"),
                ("/升星 <编号>", "消耗重复卡升星（最高 3 星）解锁专属悄悄话"),
                ("/觉醒 <编号>", "满星卡觉醒成专属 SSR 插画超级卡"),
                ("/羁绊", "查看已点亮的群友搭档羁绊与隐藏羁绊数"),
            ]),
            ("我的卡与隐私", [
                ("/我的卡", "看画着你的卡与头号收藏家（/我的卡 收藏家）"),
                ("/我的卡 重铸", "按最近聊天与新梗重画自己的卡面（保留星级）"),
                ("/我的卡 不画我 / 画我", "已登记立绘默认可画觉醒图，随时可关闭或恢复"),
                ("/我的卡 退出 / 加入", "退出并清理自己的卡 / 重新加入图鉴"),
            ]),
        ]
        facts = [
            f"每轮 {DRAWS_PER_DAY} 抽",
            f"刷新 {format_times(schedule.times)}",
            f"{PITY_AT} 抽保底",
        ]
        png = await asyncio.to_thread(
            render_help,
            sections,
            persona_name=self.persona_name,
            facts=facts,
        )
        rel = self._save_render(png, prefix="help")
        return _ok(
            f"已生成群友图鉴玩法卡。\n"
            f"本群规则：每轮 {DRAWS_PER_DAY} 抽，刷新时间 {format_times(schedule.times)}，下次刷新：{describe_next(schedule, _now())}，{PITY_AT} 抽保底。\n"
            f"图片路径：{rel}\n"
            f"请调用 send_message(images=[\"{rel}\"]) 把玩法卡发到群里，顺口热情介绍一下怎么玩。"
        )

    async def _act_draw(self, group_id: str, owner_id: str, speaker: str) -> dict[str, Any]:
        now = _now()
        schedule = self._schedule(group_id)
        period = schedule.period_start(now)
        player = self.store.player(group_id, owner_id)
        if player.draws_left(period, DRAWS_PER_DAY) <= 0:
            upcoming = describe_next(schedule, now)
            return _ok(
                f"抽卡次数已用完（本轮上限 {DRAWS_PER_DAY} 次）。\n"
                f"下次刷新：{upcoming}（本群刷新时间：{format_times(schedule.times)}）。\n"
                f"请用你自己的语气告诉 {speaker} 这次的次数用光啦，并顺便提醒下次刷新时间。"
            )

        self.store.mark_playing(group_id, now.isoformat())
        pool = self.store.cards(group_id)
        if not pool:
            async with self._mint_lock:
                pool = self.store.cards(group_id)
                if not pool:
                    await self._mint_some(group_id, limit=1)
                    pool = self.store.cards(group_id)

        result = None
        copies = 0
        for _ in range(_SOLD_OUT_RETRIES):
            result = draw(pool, self.rng, pity=player.pity, lucky=False)
            if result is None:
                return _ok("当前群卡池里还没有可抽的卡（群里大家多聊几句，后台就会陆续画出来啦）。")
            try:
                copies = self.store.record_draw(
                    group_id=group_id,
                    owner_id=owner_id,
                    card=result.card,
                    period=period,
                    pity_after=result.pity_after,
                    now=now.isoformat(),
                    name=speaker,
                )
                break
            except SoldOut:
                pool = self.store.cards(group_id)
        else:
            return _ok("刚才那张限量卡刚好被别人抢走最后一份啦，请让对方再试一次。")

        assert result is not None
        card = result.card
        owned = self.store.owned(group_id, owner_id, card.card_id)
        rel = await self._render_card_to_home(card, owned, prefix="draw")
        news = self._fan_news(group_id, card, owner_id, speaker)

        status = (
            "抽到了自己！"
            if (card.kind != KIND_MOMENT and card.subject_id == owner_id)
            else (f"重复卡（已持有 {copies} 张，攒够 2 张可 /升星）" if copies > 1 else "全新解锁入图鉴！")
        )
        lines = [
            f"【抽卡成功】抽卡人：{speaker}",
            f"结果：{status}",
            self._card_summary(card, owned),
        ]
        if has_high_rarity(pool):
            lines.append(f"保底进度：距离保底还有 {PITY_AT - result.pity_after} 抽")
        if news.facts:
            lines.append("里程碑喜报：" + "；".join(news.facts))
        new_bonds = self._newly_unlocked_bonds(group_id, owner_id, card.subject_id)
        if new_bonds:
            btxt = "、".join(f"【{b.pair_label} · {b.title}】" for b in new_bonds)
            lines.append(f"点亮新羁绊！{btxt}")
        lines.append(f"图片路径：{rel}")
        lines.append(
            f"请调用 send_message(images=[\"{rel}\"]) 把卡面发给群友，并结合卡面内容用你自己的语气自然点评一两句（不要 @ 卡上被画的群友）！"
        )
        return _ok("\n".join(lines))

    async def _act_collection(self, group_id: str, owner_id: str, speaker: str) -> dict[str, Any]:
        pool = self.store.visible_cards(group_id, owner_id)
        if not pool:
            return _ok("本群图鉴还是空的，让群友先发 /抽卡 试试吧！")
        owned = self.store.collection(group_id, owner_id)
        await self._ensure_bonds(group_id)
        unlocked_bonds, all_bonds = self._unlocked_bonds_for(group_id, owned)
        badges = self._compute_badges(group_id, owner_id, owned, pool, unlocked_bonds)
        png = await asyncio.to_thread(
            render_collection,
            owner_name=speaker,
            owned=owned,
            pool=pool,
            persona_name=self.persona_name,
            badges=badges,
            unlocked_bonds=[(b.pair_label, b.title) for b in unlocked_bonds],
            total_bonds=len(all_bonds),
        )
        rel = self._save_render(png, prefix="collection")
        got, total = len(owned), len(pool)
        extra = []
        if badges:
            extra.append("收集徽章：" + " / ".join(badges))
        if all_bonds:
            extra.append(f"群友羁绊：已点亮 {len(unlocked_bonds)}/{len(all_bonds)}")
        extra_str = ("\n" + "\n".join(extra)) if extra else ""
        return _ok(
            f"【图鉴进度】{speaker} 已收集 {got}/{total} 张。{extra_str}\n"
            f"图片路径：{rel}\n"
            f"请调用 send_message(images=[\"{rel}\"]) 发图鉴总览图，顺口提一句当前收集进度 {got}/{total}。"
        )

    async def _act_view(self, group_id: str, owner_id: str, query: str) -> dict[str, Any]:
        q = query.strip()
        if not q:
            return _ok("缺少要查看的卡编号或名字，请提醒群友用法：/卡 <名字或编号>")
        owned_map = {item.card.card_id: item for item in self.store.collection(group_id, owner_id)}
        mine = self.store.card_of(group_id, owner_id)
        candidates = [item.card for item in owned_map.values()] + ([mine] if mine else [])
        for card in candidates:
            if card_matches(card, q):
                rel = await self._render_card_to_home(card, owned_map.get(card.card_id), prefix="view")
                return _ok(
                    f"【查看卡片】\n{self._card_summary(card, owned_map.get(card.card_id))}\n"
                    f"图片路径：{rel}\n"
                    f"请调用 send_message(images=[\"{rel}\"]) 把这张卡发出去并顺口聊一句。"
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
            return _ok("觉醒后的 SSR 超级卡是专属绑定卡，不能赠送哦。")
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
        new_bonds = self._newly_unlocked_bonds(group_id, target[0], item.card.subject_id)
        if new_bonds:
            btxt = "、".join(f"【{b.pair_label} · {b.title}】" for b in new_bonds)
            lines.append(f"{target[1]} 顺带点亮了新羁绊：{btxt}")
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
        if KIND_AWAKENED in {give.card.kind, want.card.kind}:
            return _ok("觉醒后的 SSR 超级卡不能拿来交换哦。")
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
        b1 = self._newly_unlocked_bonds(group_id, owner_id, give.subject_id)
        b2 = self._newly_unlocked_bonds(group_id, offer.from_id, want.subject_id)
        if b1:
            lines.append("你点亮了新羁绊：" + "、".join(f"【{b.pair_label} · {b.title}】" for b in b1))
        if b2:
            lines.append(f"{offer.from_name} 点亮了新羁绊：" + "、".join(f"【{b.pair_label} · {b.title}】" for b in b2))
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
            return _ok(f"{item.card.label}({item.card.name}) 已经满 {MAX_STARS} 星啦！满星的卡可以发 /觉醒 {item.card.no} 觉醒成专属 SSR 超级卡。")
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

        upgraded = self.store.owned(group_id, owner_id, card.card_id)
        rel = await self._render_card_to_home(card, upgraded, prefix="star")
        news = FanNews()
        if stars >= MAX_STARS:
            news = self._fan_news(
                group_id, card, owner_id, speaker,
                extra=[(f"maxed:{owner_id}:{card.card_id}", f"{speaker} 把画着 {card.subject_name} 的卡升到了满星")],
            )
        lines = [
            f"【升星成功】{card.label}({card.name}) 升到了 {stars}★！",
            f"新解锁的悄悄话：「{note}」",
        ]
        if stars >= MAX_STARS:
            lines.append(f"已满星！现在可以发 /觉醒 {card.no} 为它画一张专属 SSR 觉醒插画。")
        if news.facts:
            lines.append("里程碑喜报：" + "；".join(news.facts))
        lines.append(f"图片路径：{rel}")
        lines.append(
            f"请调用 send_message(images=[\"{rel}\"]) 把升星后的卡发出去（不要 @ 卡上被画的群友）！"
        )
        return _ok("\n".join(lines))

    def _act_awaken(self, group_id: str, owner_id: str, speaker: str, card_q: str) -> dict[str, Any]:
        if not card_q.strip():
            return _ok("请告诉我要觉醒哪张卡，用法：/觉醒 <编号或名字>")
        if ART_PER_DAY <= 0:
            return _ok("当前未开启插画绘制功能，暂时无法觉醒。")
        item = self._find_owned(group_id, owner_id, card_q)
        if item is None:
            return _ok(f"{speaker} 手里没有「{card_q}」这张卡。")
        card = item.card
        if card.kind not in {KIND_MEMBER, KIND_MOOD}:
            return _ok("只有普通群友卡或心情卡可以觉醒哦（名场面卡和已觉醒卡不能再觉醒）。")
        if item.stars < MAX_STARS:
            return _ok(f"{card.label}({card.name}) 目前只有 {item.stars}★，需要升到满 {MAX_STARS}★ 才能觉醒。")
        if self.store.awakened_from(group_id, owner_id, card.card_id) is not None:
            return _ok(f"你已经觉醒过 {card.label}({card.name}) 啦，每张卡只能觉醒一次。")
        if self.store.pending_art_job(group_id, owner_id, card.card_id):
            return _ok(f"{card.label}({card.name}) 正在后台画插画中，画好后会自动来群里喊你的！")
        self.store.add_art_job(
            group_id=group_id,
            kind=KIND_AWAKENED,
            card_id=card.card_id,
            owner_id=owner_id,
            owner_name=speaker,
            now=_now().isoformat(),
        )
        return _ok(
            f"【觉醒任务已排入画板】即将为 {speaker} 的满星卡 {card.label}({card.name}「{card.title}」) 专门创作 SSR 觉醒插画，"
            "画好后会自动来群里叫你领卡！"
        )

    def _act_refresh_times(self, group_id: str, raw_times: str, is_master: bool) -> dict[str, Any]:
        schedule = self._schedule(group_id)
        t = raw_times.strip()
        if not t:
            return _ok(
                f"本群抽卡刷新时间：{format_times(schedule.times)}（中国时间），"
                f"下次刷新：{describe_next(schedule, _now())}，每轮 {DRAWS_PER_DAY} 抽。"
            )
        if not is_master:
            return _ok("修改群抽卡刷新时间仅限临雀（主人）操作哦。")
        if t in {"默认", "default"}:
            self.store.set_refresh_times(group_id, "")
            schedule = self._schedule(group_id)
            return _ok(f"已恢复本群默认刷新时间：{format_times(schedule.times)}。")
        parsed = parse_times(t)
        if not parsed:
            return _ok("时间格式没看懂哦，请用 24 小时制如 `08:00 20:00` 或 `默认`。")
        self.store.set_refresh_times(group_id, format_times(parsed))
        schedule = self._schedule(group_id)
        return _ok(
            f"已把本群刷新时间设为：{format_times(schedule.times)}，下次刷新：{describe_next(schedule, _now())}。"
        )

    def _act_refresh_now(self, group_id: str, is_master: bool) -> dict[str, Any]:
        if not is_master:
            return _ok("手动立即刷新全群抽卡次数仅限临雀（主人）操作哦。")
        self.store.refresh_now(group_id, _now().isoformat())
        return _ok("已立即刷新本群所有人的抽卡次数（保底进度不变），大家现在都可以再抽一轮啦！")

    def _act_opt_out(self, group_id: str, owner_id: str) -> dict[str, Any]:
        doomed = [c for c in self.store.cards(group_id) if c.involves(owner_id)]
        self.store.opt_out(group_id, owner_id, _now().isoformat())
        self.store.delete_bonds_involving(group_id, owner_id)
        self._forget_art_files(doomed)
        return _ok("已帮你退出本群图鉴：与你相关的卡、羁绊和插画都已清理干净，以后也不会再画你（想回来随时发 /我的卡 加入）。")

    def _act_opt_in(self, group_id: str, owner_id: str) -> dict[str, Any]:
        self.store.opt_in(group_id, owner_id)
        return _ok("欢迎回到本群图鉴！以后聊天活跃时就会重新为你画卡啦。")

    def _act_likeness_on(self, group_id: str, owner_id: str, speaker: str) -> dict[str, Any]:
        self.store.clear_likeness_consent(group_id, owner_id)
        portrait = self.amkr.find_portrait(speaker)
        if portrait is None:
            card = self.store.card_of(group_id, owner_id)
            if card:
                portrait = self.amkr.find_portrait(card.subject_name)
        if portrait is not None:
            return _ok(f"已恢复「画我」权限！立绘库里已有你的参考图（{portrait.parent.name}/{portrait.name}），以后你的卡觉醒时会直接照你的形象来画。")
        return _ok("已恢复「画我」权限（只要在立绘库里登记了你的设图，以后觉醒时就会默认照着画啦）。")

    def _act_likeness_off(self, group_id: str, owner_id: str) -> dict[str, Any]:
        self.store.set_likeness_denied(group_id, owner_id, _now().isoformat())
        art_cards = self.store.likeness_art(group_id, owner_id)
        self._forget_art_files(art_cards)
        for c in art_cards:
            self.store.set_art(c.card_id, "", likeness=False)
        return _ok("已关闭你的「画我」权限，并清除了之前照你本人形象画的觉醒插画（卡片本身保留，以后觉醒只画象征物）。")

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

    async def _act_bonds(self, group_id: str, owner_id: str, speaker: str) -> dict[str, Any]:
        all_bonds = await self._ensure_bonds(group_id)
        if not all_bonds:
            return _ok("本群目前还在积累互动数据，等大家多互相搭几句话就会诞生隐藏羁绊啦！")
        owned = self.store.collection(group_id, owner_id)
        unlocked, _ = self._unlocked_bonds_for(group_id, owned)
        png = await asyncio.to_thread(
            render_bonds,
            owner_name=speaker,
            unlocked=[(b.pair_label, b.title, b.desc) for b in unlocked],
            total_bonds=len(all_bonds),
            persona_name=self.persona_name,
        )
        rel = self._save_render(png, prefix="bonds")
        lines = [f"【群友羁绊】{speaker} 已点亮 {len(unlocked)}/{len(all_bonds)} 组隐藏羁绊："]
        if unlocked:
            for b in unlocked:
                desc = f" — {b.desc}" if b.desc else ""
                lines.append(f"- ✦ {b.pair_label} · 「{b.title}」{desc}")
        else:
            lines.append("目前还没点亮任何一组，同时集齐一对默契搭档的两张卡就会自动点亮哦！")
        if len(unlocked) < len(all_bonds):
            lines.append(f"（还有 {len(all_bonds) - len(unlocked)} 组隐藏羁绊等你发现～）")
        lines.append(f"图片路径：{rel}")
        lines.append(f"请调用 send_message(images=[\"{rel}\"]) 发羁绊总览图给群友。")
        return _ok("\n".join(lines))

    # ── Background Minting & Awakening Art Loops ──────────────────────

    async def mint_beat(self) -> None:
        if not self.amkr.configured or CARDS_PER_DAY <= 0:
            return
        async with self._mint_lock:
            for group_id in self.store.playing_groups():
                with contextlib.suppress(Exception):
                    await self._mint_some(group_id, limit=CARDS_PER_BEAT)
                    await self._mint_mood(group_id)
                    await self._mint_moment(group_id)
                    await self._ensure_bonds(group_id, force_refresh=True, allow_llm=True)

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
            # 30-day cooldown per member for SR mood cards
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
            owner_id = str(job["owner_id"])
            return self.store.awakened_from(group_id, owner_id, base.card_id) is not None
        if kind == KIND_MOMENT:
            card = self.store.card(group_id, card_id)
            return card is None or bool((card.art or "").strip())
        return False

    async def art_beat(self) -> None:
        if not self.amkr.configured or ART_PER_DAY <= 0:
            return
        async with self._art_lock:
            job = self.store.next_art_job()
            if job is None:
                return
            if self._is_art_job_already_done(job):
                log.info("art_beat job %s already fulfilled; marking done", job.get("job_id"))
                self.store.finish_art_job(job["job_id"], "done")
                return
            if not self._take_quota("art", ART_PER_DAY):
                return
            try:
                if job["kind"] == KIND_AWAKENED:
                    ok = await self._paint_awakened(job)
                elif job["kind"] == KIND_MOMENT:
                    ok = await self._paint_moment(job)
                else:
                    ok = True
                if ok:
                    self.store.finish_art_job(job["job_id"], "done")
                else:
                    attempts = int(job.get("attempts") or 0) + 1
                    next_status = "failed" if attempts >= ART_MAX_ATTEMPTS else "pending"
                    self.store.art_job_tried(job["job_id"], status=next_status)
            except Exception as exc:
                log.warning("art_beat job %s failed: %s", job.get("job_id"), exc)
                attempts = int(job.get("attempts") or 0) + 1
                next_status = "failed" if attempts >= ART_MAX_ATTEMPTS else "pending"
                self.store.art_job_tried(job["job_id"], status=next_status)

    async def _paint_awakened(self, job: dict[str, Any]) -> bool:
        group_id = str(job["group_id"])
        owner_id = str(job["owner_id"])
        owner_name = str(job["owner_name"] or owner_id)
        base = self.store.card(group_id, str(job["card_id"]))
        if base is None:
            return True
        if self.store.awakened_from(group_id, owner_id, base.card_id) is not None:
            return True

        # Any character with a registered portrait in assets/portraits/ is allowed by default,
        # unless the member explicitly opted out via `/我的卡 不画我`.
        likeness_portrait: Path | None = None
        if base.subject_id and not self.store.likeness_denied(group_id, base.subject_id):
            likeness_portrait = self.amkr.find_portrait(base.subject_name)
        uses_likeness = likeness_portrait is not None

        raw = await self.amkr.chat(
            build_awaken_prompt(
                owner=owner_name,
                card_name=base.name,
                title=base.title,
                skill=base.skill_name,
                note=base.note,
                likeness=uses_likeness,
            ),
            "（请输出觉醒卡 JSON）",
        )
        aw = parse_awaken(raw)
        if aw is None:
            return False

        refs: list[Path] = []
        self_portrait = self.amkr.find_portrait(self.persona_name)
        if self_portrait:
            refs.append(self_portrait)
        if likeness_portrait and likeness_portrait not in refs:
            refs.append(likeness_portrait)

        art_bytes = await self.amkr.generate_image(
            image_prompt(
                aw.scene,
                persona_name=self.persona_name,
                has_reference=self_portrait is not None,
                likeness_name=base.subject_name if uses_likeness else "",
            ),
            reference_paths=refs,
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
        )
        self.store.set_art(ssr.card_id, art_name, likeness=uses_likeness)
        ssr = self.store.card(group_id, ssr.card_id) or ssr
        self.store.grant(group_id=group_id, owner_id=owner_id, card_id=ssr.card_id, now=now_iso)
        owned = self.store.owned(group_id, owner_id, ssr.card_id)
        rel = await self._render_card_to_home(ssr, owned, prefix="ssr")
        owner_qq = bare_qq_uid(owner_id)
        await self._notify_webhook(
            group_id=group_id,
            content=(
                f"你给 {owner_name} 专门画的 SSR 觉醒超级卡终于画好啦！\n"
                f"{self._card_summary(ssr, owned)}\n"
                f"卡面图片路径：{rel}\n"
                + (f"请用 send_message(channel=\"qq:group:{group_id}\", images=[\"{rel}\"], mentions=[\"{owner_qq}\"]) "
                   if owner_qq
                   else f"请用 send_message(channel=\"qq:group:{group_id}\", images=[\"{rel}\"]) ")
                + "兴冲冲地发到群里喊他来领卡！"
            ),
        )
        return True

    async def _paint_moment(self, job: dict[str, Any]) -> bool:
        group_id = str(job["group_id"])
        card = self.store.card(group_id, str(job["card_id"]))
        if card is None or (card.art or "").strip():
            return True
        scene = parse_scene(
            await self.amkr.chat(
                build_scene_prompt(title=card.title, quote=card.quote, cast=len(card.cast_ids) or 3),
                "（请输出画面描述）",
            )
        )
        if not scene:
            return False
        refs: list[Path] = []
        self_portrait = self.amkr.find_portrait(self.persona_name)
        if self_portrait:
            refs.append(self_portrait)
        art_bytes = await self.amkr.generate_image(
            image_prompt(
                scene,
                persona_name=self.persona_name,
                has_reference=self_portrait is not None,
                likeness_name="",
            ),
            reference_paths=refs,
        )
        if not art_bytes:
            return False
        art_name = f"moment_{card.card_id[:8]}_{int(time.time())}.png"
        (self.data_dir / "art" / art_name).write_bytes(art_bytes)
        self.store.set_art(card.card_id, art_name, likeness=False)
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
            "群友图鉴（抽卡/收藏/交换/升星/觉醒）统一入口：仅限 QQ 群聊。支持 /抽卡、/图鉴、/卡、/送卡、/交换、"
            "/同意交换、/拒绝交换、/升星、/觉醒、/我的卡 以及自然语言口语请求；返回结果和渲染好的卡面图片路径（~/gacha_renders/...png），"
            "拿到图片路径后直接用 send_message(images=[...]) 发到群里并用你自己的语气聊一两句即可。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "draw",
                        "collection",
                        "view",
                        "mine",
                        "fans",
                        "gift",
                        "trade",
                        "accept",
                        "reject",
                        "star",
                        "awaken",
                        "remint",
                        "bonds",
                        "help",
                        "refresh_times",
                        "refresh_now",
                        "opt_out",
                        "opt_in",
                        "quiet",
                        "unquiet",
                        "likeness_on",
                        "likeness_off",
                    ],
                    "description": (
                        "操作类型：draw(抽卡)/collection(看图鉴)/view(看某张卡)/mine(看画自己的卡)/fans(看收藏家)/"
                        "gift(送卡)/trade(提议换卡)/accept(同意交换)/reject(拒绝交换)/star(升星)/awaken(满星觉醒SSR)/"
                        "remint(按近期聊天重铸新版卡)/bonds(查看群友羁绊)/help(玩法卡)/refresh_times(查或改刷新时间)/refresh_now(主人立即刷新)/"
                        "opt_out(退出图鉴)/opt_in(重新加入)/likeness_on(恢复画我)/likeness_off(关闭画我)"
                    ),
                },
                "card": {"type": "string", "description": "卡编号（如 '3'）或群友名/称号（view/gift/star/awaken/trade 时必填）"},
                "target": {"type": "string", "description": "对方群友昵称或 QQ 号（gift/trade 时必填）"},
                "want_card": {"type": "string", "description": "想要换取的对方的卡编号或名字（trade 时必填）"},
                "note": {"type": "string", "description": "可选：升星(star)时你亲自写给对方的一句 40 字以内悄悄话"},
                "times": {"type": "string", "description": "可选：refresh_times 改刷新时间时填写（如 '08:00 20:00' 或 '默认'，仅主人）"},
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


async def _loop_forever(coro_fn, interval: int, label: str) -> None:
    await asyncio.sleep(15)
    while True:
        try:
            await coro_fn()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("%s loop error: %s", label, exc)
        await asyncio.sleep(interval)


@contextlib.asynccontextmanager
async def lifespan(_app: Starlette):
    if AMKR_BASE_URL and AMKR_API_KEY:
        _bg_tasks.append(asyncio.create_task(_loop_forever(service.mint_beat, MINT_INTERVAL_SEC, "mint_beat")))
        _bg_tasks.append(asyncio.create_task(_loop_forever(service.art_beat, ART_INTERVAL_SEC, "art_beat")))
        log.info("gacha background loops started (mint=%ds, art=%ds)", MINT_INTERVAL_SEC, ART_INTERVAL_SEC)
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


def parse_slash_command(text: str) -> dict[str, Any] | None:
    """Parse an explicit `/...` gacha command into `gacha` tool arguments, or None if not a gacha command."""
    raw = str(text or "").strip()
    if not raw.startswith("/"):
        return None
    parts = raw.split()
    cmd = parts[0].lower()
    rest = parts[1:]

    if cmd == "/抽卡":
        if not rest:
            return {"action": "draw"}
        sub = rest[0].lower()
        if sub in {"帮助", "help", "?"}:
            return {"action": "help"}
        if sub == "刷新":
            return {"action": "refresh_now"}
        if sub == "刷新时间":
            return {"action": "refresh_times", "times": " ".join(rest[1:])}
        return {"action": "draw"}
    if cmd == "/图鉴":
        return {"action": "collection"}
    if cmd == "/卡":
        return {"action": "view", "card": " ".join(rest)}
    if cmd == "/我的卡":
        if not rest:
            return {"action": "mine"}
        sub = rest[0].lower()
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
    if cmd == "/交换":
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
    if cmd == "/觉醒":
        return {"action": "awaken", "card": " ".join(rest)}
    if cmd == "/重铸":
        return {"action": "remint", "card": " ".join(rest)}
    if cmd == "/羁绊":
        return {"action": "bonds"}
    return None


def _format_slash_reply(raw_text: str) -> dict[str, Any]:
    """Convert internal tool text into a crisp direct reply: image-only when a card PNG exists."""
    images: list[str] = []
    bond_notes: list[str] = []
    clean_lines: list[str] = []
    for line in (raw_text or "").splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("图片路径："):
            img = s[len("图片路径：") :].strip()
            if img:
                images.append(img)
            continue
        if s.startswith(("请调用 send_message", "请用你自己的语气")):
            continue
        if s.startswith("点亮新羁绊"):
            bond_notes.append("✦ " + s)
        clean_lines.append(s)

    summary = " | ".join(clean_lines[:3])
    if images:
        # Direct image output; attach only a short 1-line note if a brand-new bond just unlocked.
        return {
            "handled": True,
            "text": "\n".join(bond_notes),
            "images": images,
            "history_summary": f"{summary} [发了 {len(images)} 张图]".strip(),
        }
    return {
        "handled": True,
        "text": "\n".join(clean_lines),
        "images": [],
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
