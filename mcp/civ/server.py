#!/usr/bin/env python3
"""Standalone Albedo Civ (白银纪元) MCP & Slash Fast-Path Server (Phase 1 + Phase 2).

Speaks:
  - POST /slash : Zero-LLM fast-path for /文明 /建 /研 /探 /议会 /投 /提案 /史书 /伟人 /公报 /壁画
  - POST /mcp   : Streamable HTTP MCP JSON-RPC 2.0 (`civ` tool for Albedo advisor & natural-language decrees)
  - GET /health : Liveness check

Background Loops (Phase 2):
  - mural_beat   : Renders pending milestone AI murals via AMKR `image_generate` and announces via Webhook
  - gazette_beat : Publishes Daily Chronicle Gazette (《白银纪元公报》) at `CIV_GAZETTE_HOUR` via Webhook
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import logging
import os
import re
import time
import urllib.parse
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from .ai_director import (
    CivAMKRClient,
    compose_dynamic_dilemma,
    compose_gazette_copy,
    post_world_webhook,
)
from .engine import CivEngine
from .hexmap import normalize_coord
from .models import ActionOutcome
from .store import CivStore
from .visual import render_outcome

logging.basicConfig(
    level=os.environ.get("CIV_LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s [civ-mcp] %(message)s",
)
log = logging.getLogger("civ-mcp")

SHANGHAI_TZ = timezone(timedelta(hours=8))

HOST = os.environ.get("CIV_MCP_HOST", "127.0.0.1")
PORT = int(os.environ.get("CIV_MCP_PORT", "8937"))
TOKEN = os.environ.get("ALBEDO_CIV_MCP_TOKEN", "").strip()

DATA_DIR = Path(os.environ.get("CIV_DATA_DIR", "/data/civ"))
HOME_DIR = Path(os.environ.get("CIV_HOME_DIR", "/data/home"))
STATE_DB = Path(os.environ.get("CIV_STATE_DB", "/data/yuebai/state.db"))
STATE_DSN = os.environ.get("CIV_STATE_DSN", "").strip()
GACHA_DB = Path(os.environ.get("CIV_GACHA_DB", "/data/gacha/gacha.db"))
SOUL_PATH = Path(os.environ.get("CIV_SOUL_PATH", "/data/yuebai/SOUL.md"))

AMKR_BASE_URL = os.environ.get("ALBEDO_AMKR_BASE_URL", "").strip()
AMKR_API_KEY = os.environ.get("ALBEDO_AMKR_API_KEY", "").strip()
AMKR_CHAT_TASK = os.environ.get("CIV_CHAT_TASK", "response_generate").strip()
AMKR_IMAGE_TASK = os.environ.get("CIV_IMAGE_TASK", "image_generate").strip()

WEBHOOK_URL = os.environ.get("CIV_WEBHOOK_URL", "http://127.0.0.1:8930/event").strip()
WEBHOOK_SECRET = os.environ.get("ALBEDO_WEBHOOK_SECRET", "").strip()
GAZETTE_HOUR = max(0, min(23, int(os.environ.get("CIV_GAZETTE_HOUR", "9"))))
BG_INTERVAL_SEC = max(30, int(os.environ.get("CIV_BG_INTERVAL_SEC", "120")))

RENDER_SUBDIR = "civ_renders"
MAX_CACHED_RENDERS = 140

SLASH_PREFIXES: tuple[str, ...] = (
    "/文明",
    "/地图",
    "/疆域",
    "/建",
    "/建造",
    "/研",
    "/科技",
    "/探",
    "/探索",
    "/议会",
    "/法案",
    "/投",
    "/投票",
    "/提案",
    "/史书",
    "/编年史",
    "/伟人",
    "/公报",
    "/早报",
    "/壁画",
    "/开干",
    "/快玩",
    "/下一步",
)

_SAFE_SLUG_RE = re.compile(r"[^a-zA-Z0-9_-]+")


def _extract_group_id(channel: str) -> str:
    ch = (channel or "").strip()
    if not ch:
        return "default"
    if ch.startswith("qq:group:"):
        return ch[len("qq:group:") :].strip() or "default"
    return _SAFE_SLUG_RE.sub("_", ch).strip("_") or "default"


def parse_slash_command(text: str) -> dict[str, Any] | None:
    """Parse an explicit `/...` civilization command into structured action arguments."""
    raw = str(text or "").strip()
    if not raw.startswith("/"):
        return None
    parts = raw.split()
    cmd = parts[0].lower()
    rest = parts[1:]

    if cmd in ("/文明", "/地图", "/疆域"):
        if not rest:
            return {"action": "overview"}
        sub = rest[0].lower()
        tail = " ".join(rest[1:]).strip()
        if sub in ("帮助", "help", "?", "指南"):
            return {"action": "help"}
        if sub in ("采集", "统筹", "收集", "gather"):
            return {"action": "gather"}
        if sub in ("职业", "专精", "role"):
            return {"action": "role", "role": tail}
        if sub in ("改名", "国号", "rename"):
            return {"action": "rename", "name": tail}
        if sub in ("晋升", "升级", "时代", "advance"):
            return {"action": "advance_era"}
        if sub in ("状态", "简报", "status"):
            return {"action": "status_text"}
        if sub in ("推荐", "开干", "快玩", "下一步", "quick"):
            return {"action": "quick_play"}
        return {"action": "overview"}

    if cmd in ("/开干", "/快玩", "/下一步"):
        return {"action": "quick_play"}

    if cmd in ("/建", "/建造"):
        if not rest:
            return {"action": "build_catalog"}
        first = rest[0].lower()
        if first in ("奇观", "wonder"):
            return {"action": "wonder"}
        if first in ("拆", "拆除", "demolish"):
            return {"action": "demolish", "coord": rest[1] if len(rest) > 1 else ""}
        if len(rest) == 1:
            # Allow `/建 2` or `/建 狩猎林场` to auto-select the highest-synergy empty tile!
            return {"action": "build", "building": rest[0], "coord": "自动"}
        a, b = rest[0], rest[1]
        if normalize_coord(a) and not normalize_coord(b):
            return {"action": "build", "building": b, "coord": a}
        return {"action": "build", "building": a, "coord": b}

    if cmd in ("/研", "/科技"):
        if not rest:
            return {"action": "tech_tree"}
        if rest[0].lower() in ("自动", "auto", "推荐", "随便"):
            return {"action": "research_auto"}
        return {"action": "research", "tech": " ".join(rest)}

    if cmd in ("/探", "/探索"):
        if not rest:
            return {"action": "explore", "target": ""}
        return {"action": "explore", "target": " ".join(rest)}

    if cmd in ("/议会", "/法案"):
        if rest and rest[0].lower() in ("动态", "梗", "ai", "特案"):
            return {"action": "council", "dynamic": True}
        return {"action": "council"}

    if cmd in ("/投", "/投票"):
        return {"action": "vote", "choice": rest[0] if rest else ""}

    if cmd == "/提案":
        payload = raw[len(parts[0]) :].strip().replace("｜", "|")
        segs = [s.strip() for s in payload.split("|")]
        if len(segs) >= 3:
            return {"action": "propose", "title": segs[0], "option_a": segs[1], "option_b": segs[2]}
        return {"action": "propose", "title": "", "option_a": "", "option_b": ""}

    if cmd in ("/史书", "/编年史"):
        return {"action": "chronicle"}

    if cmd == "/伟人":
        if not rest:
            return {"action": "great_people"}
        sub = rest[0].lower()
        if sub in ("招募", "礼聘", "recruit"):
            return {"action": "recruit_genius"}
        if sub in ("撤回", "卸任", "recall"):
            return {"action": "recall_gp", "coord": rest[1] if len(rest) > 1 else ""}
        if sub in ("派驻", "任命", "上岗", "station"):
            if len(rest) >= 3:
                a, b = rest[1], rest[2]
                if normalize_coord(a) and not normalize_coord(b):
                    return {"action": "station_gp", "person": b, "coord": a}
                return {"action": "station_gp", "person": a, "coord": b}
            return {"action": "great_people"}
        # Shorthand: `/伟人 1 A1`
        if len(rest) >= 2:
            a, b = rest[0], rest[1]
            if normalize_coord(a) and not normalize_coord(b):
                return {"action": "station_gp", "person": b, "coord": a}
            if normalize_coord(b):
                return {"action": "station_gp", "person": a, "coord": b}
        return {"action": "great_people"}

    if cmd in ("/公报", "/早报"):
        return {"action": "gazette"}

    if cmd == "/壁画":
        return {"action": "mural"}

    return None


class CivService:
    """Connects CivEngine + visual renderer + AMKR AI director + Webhook announcer."""

    def __init__(
        self,
        data_dir: Path,
        home_dir: Path,
        *,
        state_db: Path | None = None,
        state_dsn: str = "",
        gacha_db: Path | None = None,
        amkr: CivAMKRClient | None = None,
        webhook_url: str = "",
        webhook_secret: str = "",
    ) -> None:
        self.data_dir = Path(data_dir)
        self.home_dir = Path(home_dir)
        self.mural_dir = self.data_dir / "murals"
        self.mural_dir.mkdir(parents=True, exist_ok=True)
        self.store = CivStore(self.data_dir / "civ.db")
        self.engine = CivEngine(
            self.store,
            state_db_path=state_db,
            state_dsn=state_dsn,
            gacha_db_path=gacha_db,
        )
        self.amkr = amkr or CivAMKRClient(
            base_url=AMKR_BASE_URL,
            api_key=AMKR_API_KEY,
            chat_task=AMKR_CHAT_TASK,
            image_task=AMKR_IMAGE_TASK,
            soul_path=SOUL_PATH,
        )
        self.webhook_url = webhook_url
        self.webhook_secret = webhook_secret

    def _save_render(self, group_id: str, view: str, png_bytes: bytes) -> str:
        render_dir = self.home_dir / RENDER_SUBDIR
        render_dir.mkdir(parents=True, exist_ok=True)
        slug = _SAFE_SLUG_RE.sub("_", group_id)[:24] or "civ"
        fname = f"{slug}_{view}_{uuid.uuid4().hex[:8]}.png"
        fpath = render_dir / fname
        fpath.write_bytes(png_bytes)
        self._prune_old_renders(render_dir)
        return f"{RENDER_SUBDIR}/{fname}"

    @staticmethod
    def _prune_old_renders(render_dir: Path) -> None:
        try:
            files = sorted(render_dir.glob("*.png"), key=lambda p: p.stat().st_mtime, reverse=True)
            for old in files[MAX_CACHED_RENDERS:]:
                old.unlink(missing_ok=True)
        except Exception:
            pass

    async def _build_gazette_outcome(self, group_id: str, uid: str, uname: str) -> ActionOutcome:
        ov = self.engine.overview(group_id, uid, uname)
        d = ov.data
        copy = await compose_gazette_copy(
            self.amkr,
            d["civ"],
            d["players"],
            d["chronicles"],
            d["eco"],
            list((d.get("stationed") or {}).values()),
        )
        d["gazette_copy"] = copy
        return ActionOutcome(
            ok=True,
            title=f"《{d['civ'].name} · 白银纪元公报》第 {d['civ'].day} 期",
            summary=copy.get("headline") or "今日公报已刊印",
            view="gazette",
            tone="info",
            data=d,
        )

    async def dispatch(
        self,
        args: dict[str, Any],
        *,
        channel: str,
        actor_id: str,
        actor_name: str,
    ) -> dict[str, Any]:
        action = str(args.get("action") or "overview").strip().lower()
        group_id = _extract_group_id(channel)
        uid = (actor_id or "guest").strip()
        uname = (actor_name or uid).strip()

        if action == "status_text":
            txt = self.engine.status_text(group_id, uid, uname)
            return {
                "ok": True,
                "text": txt,
                "images": [],
                "history_summary": "查看了白银纪元文明简报",
            }
        if action == "gm_brief":
            txt = self.engine.gm_brief(group_id, uid, uname)
            return {
                "ok": True,
                "text": txt,
                "mcp_text": txt,
                "images": [],
                "history_summary": "月白查阅了白银纪元大史官主持手卡",
            }

        if action == "help":
            ov = self.engine.overview(group_id, uid, uname)
            outcome = ActionOutcome(ok=True, title="白银纪元 · 快速指南", summary="查看执政官上手指南", view="help", data=ov.data)
        elif action == "overview":
            outcome = self.engine.overview(group_id, uid, uname)
        elif action == "build_catalog":
            outcome = self.engine.build_catalog(group_id, uid, uname)
        elif action == "build":
            outcome = self.engine.build(
                group_id,
                uid,
                uname,
                str(args.get("building") or ""),
                str(args.get("coord") or ""),
            )
        elif action == "demolish":
            outcome = self.engine.demolish(group_id, uid, uname, str(args.get("coord") or ""))
        elif action == "wonder":
            outcome = self.engine.build_wonder(group_id, uid, uname)
        elif action == "tech_tree":
            outcome = self.engine.tech_tree(group_id, uid, uname)
        elif action == "research":
            outcome = self.engine.research(group_id, uid, uname, str(args.get("tech") or ""))
        elif action == "research_auto":
            outcome = self.engine.research_auto(group_id, uid, uname)
        elif action == "quick_play":
            outcome = self.engine.quick_play(group_id, uid, uname)
        elif action == "explore":
            outcome = self.engine.explore(group_id, uid, uname, str(args.get("target") or ""))
        elif action == "gather":
            outcome = self.engine.gather(group_id, uid, uname)
        elif action == "role":
            outcome = self.engine.set_role(group_id, uid, uname, str(args.get("role") or ""))
        elif action == "rename":
            outcome = self.engine.rename_civ(group_id, uid, uname, str(args.get("name") or ""))
        elif action == "council":
            dyn_dict = None
            prefer_dynamic = bool(args.get("dynamic"))
            if not self.engine.has_open_proposal(group_id):
                ov = self.engine.overview(group_id, uid, uname)
                eco = ov.data["eco"]
                if prefer_dynamic or (eco.top_memes or (self.amkr.configured and eco.recent_snippets)):
                    dyn_dict = await compose_dynamic_dilemma(self.amkr, ov.data["civ"], eco)
            outcome = self.engine.council(group_id, uid, uname, dynamic_dilemma=dyn_dict)
        elif action == "propose":
            outcome = self.engine.propose_custom(
                group_id,
                uid,
                uname,
                str(args.get("title") or ""),
                str(args.get("option_a") or ""),
                str(args.get("option_b") or ""),
            )
        elif action == "vote":
            outcome = self.engine.vote(group_id, uid, uname, str(args.get("choice") or ""))
        elif action == "advance_era":
            outcome = self.engine.advance_era(group_id, uid, uname)
        elif action == "chronicle":
            outcome = self.engine.chronicle(group_id, uid, uname)
        elif action == "great_people":
            outcome = self.engine.great_people_view(group_id, uid, uname)
        elif action == "recruit_genius":
            outcome = self.engine.recruit_genius(group_id, uid, uname)
        elif action == "station_gp":
            outcome = self.engine.station_great_person(
                group_id,
                uid,
                uname,
                str(args.get("person") or ""),
                str(args.get("coord") or ""),
            )
        elif action == "recall_gp":
            outcome = self.engine.recall_great_person(group_id, uid, uname, str(args.get("coord") or ""))
        elif action == "gazette":
            outcome = await self._build_gazette_outcome(group_id, uid, uname)
        elif action == "mural":
            outcome = self.engine.mural_gallery(group_id, uid, uname)
        else:
            outcome = ActionOutcome(
                ok=False,
                title="未知指令",
                summary=f"不支持的操作「{action}」，发送 `/文明 帮助` 查看全部玩法指令。",
                tone="warn",
            )

        png = render_outcome(outcome)
        rel_img = self._save_render(group_id, outcome.view, png)
        summary = f"{outcome.title}：{outcome.summary}".strip("：")
        caption = f"✦ {outcome.title}" if (outcome.tone == "epic" and outcome.ok) else ""
        gm_cue = self.engine.build_gm_cue(outcome)
        details_txt = ("\n细节：" + "；".join(outcome.details)) if outcome.details else ""
        return {
            "ok": outcome.ok,
            "tone": outcome.tone,
            "title": outcome.title,
            "text": caption,
            "images": [rel_img],
            "mcp_text": (
                f"{summary}{details_txt}\n"
                f"图片路径：~/{rel_img}\n"
                f"【大史官主持提示】{gm_cue}\n"
                f"（请调用 send_message(images=[\"~/{rel_img}\"]) 把图发到群里，并用你月白自己的语气自然引导下一步）"
            ),
            "history_summary": f"{summary} [发了 1 张图]",
        }

    async def notify_milestone_if_epic(self, group_id: str, actor_name: str, res: dict[str, Any]) -> bool:
        """When a slash fast-path triggers an epic milestone, lightly ping Yuebai via Webhook to host & celebrate."""
        if not (res.get("ok") and res.get("tone") == "epic"):
            return False
        notice = (
            f"【白银纪元 · 重大里程碑刚发生】\n"
            f"执政官 {actor_name} 刚刚通过快捷指令触发了：{res.get('history_summary', '')}\n"
            f"图卡已经发出，不需要重复发图；请你以银白大史官月白的身份用 1~2 句鲜活的话出来祝贺点评，并自然引导群友下一步往哪推进！"
        )
        return await post_world_webhook(self.webhook_url, self.webhook_secret, group_id, notice)

    async def director_beat(self, *, now: datetime | None = None, force: bool = False) -> int:
        """Gentle daytime Game-Master nudge (max once/day/group, 10:00-22:00) for Yuebai to steer the story."""
        ts = (now or datetime.now(timezone.utc)).astimezone(SHANGHAI_TZ)
        if not force and not (10 <= ts.hour < 22):
            return 0
        today = ts.strftime("%Y-%m-%d")
        nudged = 0
        with self.store.transaction() as conn:
            group_ids = self.store.list_group_ids(conn)
        for gid in group_ids:
            if not gid.isdigit() and not force:
                continue
            nudge = self.engine.find_director_nudge(gid, now=ts)
            if not nudge:
                continue
            self.engine.mark_director_nudged(gid, today)
            notice = (
                f"【白银纪元 · 大史官主动推进契机】\n"
                f"看点：{nudge['headline']}\n"
                f"{nudge['prompt_hint']}\n"
                f"（如需发最新地图或议会卡片，可先调用 civ 工具获取图片再发群）"
            )
            if await post_world_webhook(self.webhook_url, self.webhook_secret, gid, notice):
                nudged += 1
        return nudged

    # --- Phase 2 Background Beats ---

    async def mural_beat(self) -> int:
        """Process pending commemorative mural jobs via AMKR image_generate and notify via Webhook."""
        if not self.amkr.configured:
            return 0
        pending = self.engine.list_pending_murals()
        completed = 0
        for group_id, job in pending[:2]:
            mural_id = str(job.get("mural_id") or "")
            prompt = str(job.get("prompt") or "")
            if not mural_id or not prompt:
                continue
            raw_img = await self.amkr.generate_image(prompt)
            if not raw_img:
                self.engine.update_mural_status(group_id, mural_id, "failed")
                continue
            saved_path = self.mural_dir / f"{_SAFE_SLUG_RE.sub('_', group_id)}_{mural_id}.png"
            saved_path.write_bytes(raw_img)
            self.engine.update_mural_status(group_id, mural_id, "ready", str(saved_path))
            completed += 1

            gal = self.engine.mural_gallery(group_id, "system", "月白")
            rel_img = self._save_render(group_id, "mural", render_outcome(gal))
            notice = (
                f"【白银纪元 · 史诗纪念壁画绘成】\n"
                f"主题：《{job.get('title', '文明丰碑')}》\n"
                f"详情：{job.get('detail', '')}\n"
                f"画作卡片已生成：~/{rel_img}\n"
                f"请用你银白大史官月白的语气向群友展示这幅刚绘好的纪念壁画，并调用 send_message(images=[\"~/{rel_img}\"]) 发到群里。"
            )
            await post_world_webhook(self.webhook_url, self.webhook_secret, group_id, notice)
        return completed

    async def gazette_beat(self, *, now: datetime | None = None, force: bool = False) -> int:
        """Publish Daily Chronicle Gazette once per day at GAZETTE_HOUR via Albedo World Webhook."""
        ts = (now or datetime.now(timezone.utc)).astimezone(SHANGHAI_TZ)
        if not force and ts.hour < GAZETTE_HOUR:
            return 0
        today = ts.strftime("%Y-%m-%d")
        due_groups = self.engine.list_groups_due_gazette(today)
        sent = 0
        for gid in due_groups:
            if not gid.isdigit() and not force:
                # Avoid pushing automated gazettes to local CLI / non-QQ scratch rooms
                continue
            outcome = await self._build_gazette_outcome(gid, "system", "月白")
            rel_img = self._save_render(gid, "gazette", render_outcome(outcome))
            self.engine.mark_gazette_sent(gid, today)
            copy = outcome.data.get("gazette_copy") or {}
            notice = (
                f"【白银纪元 · 每日公报出刊】\n"
                f"头条：{copy.get('headline', '')}\n"
                f"图片路径：~/{rel_img}\n"
                f"请用你银白大史官月白简短俏皮的语气在群里吆喝一声今天的《白银纪元公报》出炉啦，并调用 send_message(images=[\"~/{rel_img}\"]) 把报纸发进群。"
            )
            if await post_world_webhook(self.webhook_url, self.webhook_secret, gid, notice):
                sent += 1
        return sent


_service: CivService | None = None
_bg_tasks: list[asyncio.Task[Any]] = []


def get_service() -> CivService:
    global _service
    if _service is None:
        _service = CivService(
            DATA_DIR,
            HOME_DIR,
            state_db=STATE_DB,
            state_dsn=STATE_DSN,
            gacha_db=GACHA_DB,
            webhook_url=WEBHOOK_URL,
            webhook_secret=WEBHOOK_SECRET,
        )
    return _service


async def _bg_loop() -> None:
    await asyncio.sleep(20)
    while True:
        try:
            svc = get_service()
            await svc.mural_beat()
            await svc.gazette_beat()
            await svc.director_beat()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("civ background beat error: %s", exc)
        await asyncio.sleep(BG_INTERVAL_SEC)


@contextlib.asynccontextmanager
async def lifespan(_app: Starlette):
    task = asyncio.create_task(_bg_loop())
    _bg_tasks.append(task)
    log.info("civ background loop started (interval=%ds, gazette_hour=%d)", BG_INTERVAL_SEC, GAZETTE_HOUR)
    try:
        yield
    finally:
        for t in _bg_tasks:
            t.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await t
        _bg_tasks.clear()


MCP_TOOL_SCHEMA: dict[str, Any] = {
    "name": "civ",
    "description": (
        "你是群聊大型跨时代文明共建游戏「白银纪元（Albedo Civ）」的【银白大史官 / 唯一游戏主持人（GM）】。"
        "群友完全不需要背诵任何斜杠指令——他们用自然语言聊天、提问、做决定、或让你帮忙盖房/研科技/探迷雾/投票/派伟人时，"
        "都由你主动调用本工具推进游戏进程！\n"
        "主持原则：\n"
        "1. 开场、冷场、或不确定下一步该怎么引导时，优先调用 action='gm_brief' 获取主持人手卡（含当前幕次、缺口、谁还有 AP、推荐剧情钩子）；\n"
        "2. 群友口头表达意图（如“帮我在林地建个林场”“帮我投A”“开张新图”“咱们能升级时代了吗”），直接替他调用对应 action（build 时 coord 可传 '自动' 智能选最优地形；quick_play 可一键代走最优步），然后把返回的图片发进群；\n"
        "3. 每次执行完操作，用你月白自然灵动的猫猫史官语气点评战果、抛出 1~2 个好懂的下一步选择，或顺口 Q 一下还有行动力的群友接棒。"
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "gm_brief",
                    "status_text",
                    "overview",
                    "build_catalog",
                    "build",
                    "demolish",
                    "wonder",
                    "tech_tree",
                    "research",
                    "research_auto",
                    "quick_play",
                    "explore",
                    "gather",
                    "role",
                    "rename",
                    "council",
                    "propose",
                    "vote",
                    "advance_era",
                    "chronicle",
                    "great_people",
                    "recruit_genius",
                    "station_gp",
                    "recall_gp",
                    "gazette",
                    "mural",
                    "help",
                ],
                "description": "要执行的文明操作",
            },
            "building": {"type": "string", "description": "建筑编号或名称（action=build 时）"},
            "coord": {"type": "string", "description": "地块坐标，如 C0、A1、B3（build/demolish/station_gp/recall_gp 时）"},
            "tech": {"type": "string", "description": "科技编号或名称（action=research 时）"},
            "target": {"type": "string", "description": "探索坐标或 '巡逻'（action=explore 时）"},
            "role": {"type": "string", "description": "执政官专精：工匠/学者/开拓/财长（action=role 时）"},
            "name": {"type": "string", "description": "新文明国号（action=rename 时）"},
            "choice": {"type": "string", "description": "投票选项 A 或 B（action=vote 时）"},
            "title": {"type": "string", "description": "自定义提案标题（action=propose 时）"},
            "option_a": {"type": "string", "description": "自定义提案选项 A"},
            "option_b": {"type": "string", "description": "自定义提案选项 B"},
            "person": {"type": "string", "description": "待派驻伟人的编号或名称（action=station_gp 时）"},
            "dynamic": {"type": "boolean", "description": "是否优先结合群聊热梗起草动态法案（action=council 时）"},
        },
        "required": ["action"],
    },
}


def check_bearer(request: Request) -> bool:
    if not TOKEN:
        return True
    auth = (request.headers.get("authorization") or "").strip()
    if not auth.lower().startswith("bearer "):
        return False
    supplied = auth[7:].strip()
    return hmac.compare_digest(supplied, TOKEN)


def _actor_headers(request: Request) -> tuple[str, str, str]:
    channel = (request.headers.get("x-albedo-channel") or "").strip()
    actor_id = (request.headers.get("x-albedo-actor-id") or "").strip()
    actor_name = urllib.parse.unquote_plus((request.headers.get("x-albedo-actor") or "").strip())
    return channel, actor_id, actor_name


async def handle_health(_request: Request) -> JSONResponse:
    return JSONResponse({"ok": True, "service": "albedo-civ", "phase": 2})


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

    channel, actor_id, actor_name = _actor_headers(request)
    trace_id = (request.headers.get("x-albedo-trace-id") or "").strip()
    action = str(args.get("action") or "") if isinstance(args, dict) else ""
    t0 = time.monotonic()
    try:
        svc = get_service()
        res = await svc.dispatch(args, channel=channel, actor_id=actor_id, actor_name=actor_name)
        if res.get("tone") == "epic" and res.get("ok"):
            asyncio.create_task(svc.notify_milestone_if_epic(_extract_group_id(channel), actor_name or actor_id, res))
        log.info(
            "audit slash action=%s trace_id=%s channel=%s actor_id=%s ok=%s elapsed_ms=%d",
            action, trace_id, channel, actor_id, bool(res.get("ok", True)), int((time.monotonic() - t0) * 1000),
        )
        return JSONResponse(
            {
                "handled": True,
                "text": res["text"],
                "images": res["images"],
                "history_summary": res["history_summary"],
            }
        )
    except Exception as exc:
        log.exception("audit slash action=%s trace_id=%s channel=%s actor_id=%s status=error elapsed_ms=%d", action, trace_id, channel, actor_id, int((time.monotonic() - t0) * 1000))
        return JSONResponse({"handled": True, "text": f"白银纪元处理失败：{exc}", "images": []})


async def handle_mcp(request: Request) -> JSONResponse:
    if not check_bearer(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(
            {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}},
            status_code=400,
        )

    req_id = body.get("id")
    method = str(body.get("method") or "")
    params = body.get("params") or {}

    if method == "initialize":
        return JSONResponse(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "albedo-civ", "version": "2.0.0"},
                },
            }
        )
    if method == "notifications/initialized":
        return JSONResponse({"jsonrpc": "2.0", "id": req_id, "result": {}})
    if method == "tools/list":
        return JSONResponse({"jsonrpc": "2.0", "id": req_id, "result": {"tools": [MCP_TOOL_SCHEMA]}})
    if method == "tools/call":
        name = str(params.get("name") or "")
        arguments = params.get("arguments") or {}
        if name != "civ":
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": f"unknown tool: {name}"},
                },
                status_code=400,
            )
        channel, actor_id, actor_name = _actor_headers(request)
        trace_id = (request.headers.get("x-albedo-trace-id") or "").strip()
        action = str(arguments.get("action") or "") if isinstance(arguments, dict) else ""
        t0 = time.monotonic()
        try:
            res = await get_service().dispatch(arguments, channel=channel, actor_id=actor_id, actor_name=actor_name)
            txt = res.get("mcp_text") or res.get("text") or ""
            log.info(
                "audit mcp_tool tool=%s action=%s trace_id=%s channel=%s actor_id=%s ok=%s elapsed_ms=%d",
                name, action, trace_id, channel, actor_id, bool(res.get("ok", True)), int((time.monotonic() - t0) * 1000),
            )
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": txt}],
                        "isError": False,
                    },
                }
            )
        except Exception as exc:
            log.exception("audit mcp_tool tool=%s action=%s trace_id=%s channel=%s actor_id=%s status=error elapsed_ms=%d", name, action, trace_id, channel, actor_id, int((time.monotonic() - t0) * 1000))
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": f"白银纪元工具执行异常：{exc}"}],
                        "isError": True,
                    },
                }
            )

    return JSONResponse(
        {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"method not found: {method}"}},
        status_code=400,
    )


app = Starlette(
    routes=[
        Route("/health", handle_health, methods=["GET"]),
        Route("/mcp", handle_mcp, methods=["POST"]),
        Route("/slash", handle_slash, methods=["POST"]),
    ],
    lifespan=lifespan,
)

if __name__ == "__main__":
    uvicorn.run(app, host=HOST, port=PORT, log_level="info")
