"""AI Native Director for Albedo Civ Phase 2.

Connects Albedo Civ with AMKR LLM/Image APIs and Albedo's World Webhook (`/event`):
  1. Group-meme-driven dynamic council dilemmas (LLM writes story, engine locks balanced stats)
  2. Daily Chronicle Gazette editorial written in Yuebai's persona (`SOUL.md`)
  3. Milestone AI commemorative murals for Era transitions & Wonder completions
  4. Non-blocking Webhook announcer for Albedo (`POST /event`)

All features degrade gracefully with rich deterministic fallbacks when AMKR is offline.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .content import ERAS, ROLES, WONDERS
from .eco import EcoSnapshot
from .great_people import GreatPerson
from .models import ChronicleEntry, CivState, Player

log = logging.getLogger("civ-ai")


def _http_post_sync(url: str, *, body: bytes, headers: dict[str, str], timeout: float) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status), resp.read()
    except urllib.error.HTTPError as exc:
        return int(exc.code), exc.read()


def _http_get_sync(url: str, *, timeout: float) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": "AlbedoCiv/2.0"}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status), resp.read()
    except urllib.error.HTTPError as exc:
        return int(exc.code), exc.read()


def _extract_json_obj(raw: str) -> dict[str, Any] | None:
    text = (raw or "").strip()
    if not text:
        return None
    # Strip markdown fences if present
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if fence:
        text = fence.group(1)
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start:
            text = text[start : end + 1]
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


class CivAMKRClient:
    """Zero-dependency AMKR client aligned with mcp/gacha/amkr.py."""

    def __init__(
        self,
        *,
        base_url: str = "",
        api_key: str = "",
        chat_task: str = "response_generate",
        image_task: str = "image_generate",
        soul_path: Path | None = None,
    ) -> None:
        self.base_url = (base_url or "").rstrip("/")
        self.api_key = (api_key or "").strip()
        self.chat_task = (chat_task or "response_generate").strip()
        self.image_task = (image_task or "image_generate").strip()
        self.soul_path = soul_path

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.api_key)

    def read_soul(self) -> str:
        if self.soul_path and self.soul_path.is_file():
            try:
                return self.soul_path.read_text(encoding="utf-8").strip()[:4000]
            except OSError:
                return ""
        return ""

    async def chat(self, system_prompt: str, user_prompt: str, *, timeout: float = 60.0) -> str:
        if not self.configured:
            return ""
        soul = self.read_soul()
        full_sys = f"{soul}\n\n{system_prompt}" if soul else system_prompt
        payload = json.dumps(
            {
                "model": self.chat_task,
                "messages": [
                    {"role": "system", "content": full_sys},
                    {"role": "user", "content": user_prompt},
                ],
            },
            ensure_ascii=False,
        ).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        try:
            status, raw = await asyncio.to_thread(
                _http_post_sync,
                f"{self.base_url}/v1/chat/completions",
                body=payload,
                headers=headers,
                timeout=timeout,
            )
            if status >= 400:
                log.warning("AMKR chat HTTP %d: %s", status, raw[:200])
                return ""
            data = json.loads(raw.decode("utf-8", errors="replace"))
            choices = data.get("choices") or []
            if not choices:
                return ""
            return str((choices[0].get("message") or {}).get("content") or "").strip()
        except Exception as exc:
            log.warning("AMKR chat error: %s", exc)
            return ""

    async def generate_image(self, prompt: str, *, size: str = "1024x576", timeout: float = 150.0) -> bytes | None:
        if not self.configured:
            return None
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        for payload_dict in (
            {"model": self.image_task, "prompt": prompt, "size": size},
            {"model": self.image_task, "prompt": prompt},
        ):
            try:
                body = json.dumps(payload_dict, ensure_ascii=False).encode("utf-8")
                status, raw = await asyncio.to_thread(
                    _http_post_sync,
                    f"{self.base_url}/v1/images/generations",
                    body=body,
                    headers=headers,
                    timeout=timeout,
                )
                if status == 400 and "size" in payload_dict:
                    continue
                if status >= 400:
                    log.warning("AMKR image HTTP %d: %s", status, raw[:200])
                    return None
                data = json.loads(raw.decode("utf-8", errors="replace"))
                items = data.get("data") or []
                if not items:
                    return None
                first = items[0]
                if first.get("b64_json"):
                    return base64.b64decode(first["b64_json"])
                if first.get("url"):
                    gs, graw = await asyncio.to_thread(_http_get_sync, str(first["url"]), timeout=60.0)
                    if gs == 200 and len(graw) > 512:
                        return graw
                return None
            except Exception as exc:
                log.warning("AMKR image error: %s", exc)
                return None
        return None


async def post_world_webhook(
    webhook_url: str,
    secret: str,
    group_id: str,
    content: str,
    *,
    source: str = "civ",
) -> bool:
    """Push a world_change event to Albedo's webhook sensor (`POST /event`)."""
    url = (webhook_url or "").strip()
    if not url or not content.strip():
        return False
    ch = group_id if ":" in group_id else f"qq:group:{group_id}"
    headers = {"Content-Type": "application/json"}
    if secret.strip():
        headers["Authorization"] = f"Bearer {secret.strip()}"
    body = json.dumps({"source": source, "channel": ch, "content": content.strip()}, ensure_ascii=False).encode("utf-8")
    try:
        status, _ = await asyncio.to_thread(_http_post_sync, url, body=body, headers=headers, timeout=15.0)
        return 200 <= status < 300
    except Exception as exc:
        log.warning("world webhook failed: %s", exc)
        return False


# Locked balanced effect presets so LLM-written dilemmas NEVER break game balance
DYNAMIC_EFFECT_PRESETS: dict[str, dict[str, Any]] = {
    "pro_production": {
        "summary": "建材 +14%、国库 +10%，民心 -3（秩序+8，效率+8）",
        "effect": {
            "mods": {"materials_pct": 0.14, "wealth_pct": 0.10, "happiness_flat": -3.0},
            "instant": {"materials": 30},
            "ideology": {"order_freedom": -8, "efficiency_leisure": -8},
        },
    },
    "pro_science": {
        "summary": "科研 +16%，即时 +24 科研（唯物+8，正经+6）",
        "effect": {
            "mods": {"science_pct": 0.16},
            "instant": {"science": 24},
            "ideology": {"material_romance": -8, "serious_meme": -6},
        },
    },
    "pro_culture": {
        "summary": "文化 +16%、民心 +5，即时 +22 文化（浪漫+8，自由+6）",
        "effect": {
            "mods": {"culture_pct": 0.16, "happiness_flat": 5.0},
            "instant": {"culture": 22},
            "ideology": {"material_romance": 8, "order_freedom": 6},
        },
    },
    "pro_wealth": {
        "summary": "国库 +18%，即时 +32 储备，粮食 -4%（自由+6，效率+6）",
        "effect": {
            "mods": {"wealth_pct": 0.18, "food_pct": -0.04},
            "instant": {"wealth": 32},
            "ideology": {"order_freedom": 6, "efficiency_leisure": -6},
        },
    },
    "pro_happiness": {
        "summary": "民心 +8、粮食 +10%，即时 +25 粮食（享乐+10，浪漫+6）",
        "effect": {
            "mods": {"happiness_flat": 8.0, "food_pct": 0.10},
            "instant": {"food": 25},
            "ideology": {"efficiency_leisure": 10, "material_romance": 6},
        },
    },
    "chaotic_meme": {
        "summary": "文化 +20%、民心 +4，即时 +20 文化（抽象+12，自由+8）",
        "effect": {
            "mods": {"culture_pct": 0.20, "happiness_flat": 4.0},
            "instant": {"culture": 20},
            "ideology": {"serious_meme": 12, "order_freedom": 8},
        },
    },
}


def _ideology_vibe_text(civ: CivState) -> str:
    tags: list[str] = []
    pairs = (
        ("order_freedom", "铁律秩序", "自由放任"),
        ("efficiency_leisure", "实用卷王", "安逸摸鱼"),
        ("material_romance", "硬核唯物", "星河浪漫"),
        ("serious_meme", "庄严正经", "抽象乐子"),
    )
    for k, neg, pos in pairs:
        v = int(civ.ideology.get(k, 0))
        if v <= -15:
            tags.append(neg)
        elif v >= 15:
            tags.append(pos)
    return " · ".join(tags) if tags else "均衡中庸"


async def compose_dynamic_dilemma(
    amkr: CivAMKRClient,
    civ: CivState,
    eco: EcoSnapshot,
) -> dict[str, Any] | None:
    """Create a group-chat-inspired council dilemma (LLM-authored with locked presets, or meme fallback)."""
    era = ERAS[civ.era]
    has_material = bool(eco.top_memes or eco.recent_snippets)
    if not has_material:
        return None

    if amkr.configured:
        memes_txt = "、".join(
            f"「{m['term']}」({m['meaning'] or m['vibe'] or '群热梗'})" for m in eco.top_memes[:3]
        ) or "暂无特定黑话"
        snippets_txt = "\n".join(eco.recent_snippets[-6:]) or "暂无摘录"
        sys_p = (
            "你是文明共建游戏「白银纪元」的银白大史官月白。请结合群聊里的真实梗或近期话题，"
            "为当前时代编撰一条充满群内笑点又不失文明史诗感的两难议会法案。"
            "只输出纯 JSON，不要任何多余解释。预设档位只能从以下 6 个键中各选一个不同项："
            "pro_production, pro_science, pro_culture, pro_wealth, pro_happiness, chaotic_meme。"
        )
        usr_p = (
            f"文明国号：{civ.name}｜当前纪元：第{era.roman}纪元【{era.name}】｜意识形态：{_ideology_vibe_text(civ)}\n"
            f"群内热梗：{memes_txt}\n"
            f"近24h群聊片段：\n{snippets_txt}\n\n"
            '请返回严格 JSON：{"title":"<=14字标题","description":"35-65字情境描述",'
            '"option_a_label":"<=8字A名","option_a_preset":"preset_key",'
            '"option_b_label":"<=8字B名","option_b_preset":"preset_key"}'
        )
        raw = await amkr.chat(sys_p, usr_p, timeout=45.0)
        obj = _extract_json_obj(raw)
        if obj:
            title = str(obj.get("title") or "").strip()[:22]
            desc = str(obj.get("description") or "").strip()[:110]
            a_lbl = str(obj.get("option_a_label") or "").strip()[:14]
            b_lbl = str(obj.get("option_b_label") or "").strip()[:14]
            pa = str(obj.get("option_a_preset") or "pro_culture").strip()
            pb = str(obj.get("option_b_preset") or "pro_production").strip()
            if pa not in DYNAMIC_EFFECT_PRESETS:
                pa = "pro_culture"
            if pb not in DYNAMIC_EFFECT_PRESETS or pb == pa:
                pb = "chaotic_meme" if pa != "chaotic_meme" else "pro_science"
            if title and desc and a_lbl and b_lbl:
                return {
                    "code": f"ai_{civ.era}_{civ.day}_{abs(hash(title)) % 10000}",
                    "title": title,
                    "description": desc,
                    "option_a_label": a_lbl,
                    "option_a_desc": DYNAMIC_EFFECT_PRESETS[pa]["summary"],
                    "option_a_effect": DYNAMIC_EFFECT_PRESETS[pa]["effect"],
                    "option_b_label": b_lbl,
                    "option_b_desc": DYNAMIC_EFFECT_PRESETS[pb]["summary"],
                    "option_b_effect": DYNAMIC_EFFECT_PRESETS[pb]["effect"],
                }

    # Deterministic meme-powered fallback when AMKR is offline
    if eco.top_memes:
        top = eco.top_memes[0]
        term = top["term"][:10]
        meaning = f"（{top['meaning'][:18]}）" if top.get("meaning") else ""
        pa, pb = "chaotic_meme", "pro_science"
        return {
            "code": f"meme_{civ.era}_{abs(hash(term)) % 10000}",
            "title": f"「{term}」入典之争",
            "description": f"最近群里都在刷「{term}」{meaning}，市民已开始把它刻在城墙上。议会需裁决是正式收入国典，还是引导大家专心科研。",
            "option_a_label": "正式载入国典",
            "option_a_desc": DYNAMIC_EFFECT_PRESETS[pa]["summary"],
            "option_a_effect": DYNAMIC_EFFECT_PRESETS[pa]["effect"],
            "option_b_label": "回归理性实学",
            "option_b_desc": DYNAMIC_EFFECT_PRESETS[pb]["summary"],
            "option_b_effect": DYNAMIC_EFFECT_PRESETS[pb]["effect"],
        }
    return None


async def compose_gazette_copy(
    amkr: CivAMKRClient,
    civ: CivState,
    players: list[Player],
    chronicles: list[ChronicleEntry],
    eco: EcoSnapshot,
    stationed: list[GreatPerson],
) -> dict[str, str]:
    """Generate Daily Chronicle Gazette editorial in Yuebai's persona (with rich offline fallback)."""
    era = ERAS[civ.era]
    wonder = WONDERS[civ.wonder_id]
    recent_lines = [f"[第{c.day}天] {c.title}（{c.actor_name}）" for c in chronicles[:5]]
    top_player = players[0].user_name if players else "各位执政官"
    gp_sample = stationed[0] if stationed else None

    if amkr.configured:
        sys_p = (
            "你是「白银纪元」的银白大史官月白，正在为今天的《白银纪元公报》撰稿。"
            "语气灵动、略带俏皮毒舌又护短，像熟悉每位群友的猫猫史官。绝不要出现 emoji 字符（纯中文标点即可）。"
            "只输出严格 JSON。"
        )
        gp_txt = (
            "、".join(f"{g.name}({g.rarity},驻守{g.stationed_coord},技能:{g.skill_name})" for g in stationed[:4])
            if stationed
            else "暂无在岗伟人"
        )
        eco_txt = (
            f"24h群聊{eco.msg_count_24h}条/{eco.active_speakers}人，"
            f"熬夜消息{eco.night_owl_msgs}条(熬夜之星:{eco.night_owl_name or '无'})，"
            f"热梗:{','.join(m['term'] for m in eco.top_memes[:2]) or '无'}"
        )
        usr_p = (
            f"文明：{civ.name}｜第{era.roman}纪元【{era.name}】第{civ.day}天｜人口{civ.population}/{civ.pop_cap}｜民心{civ.happiness}\n"
            f"奇观：{wonder.name}({civ.wonder_progress}/{civ.wonder_target})｜意识形态：{_ideology_vibe_text(civ)}\n"
            f"近期史料：\n" + ("\n".join(recent_lines) or "风平浪静") + "\n"
            f"群聊生态：{eco_txt}\n"
            f"在岗伟人：{gp_txt}\n\n"
            '返回严格 JSON：{"headline":"<=18字头版大标题","editorial":"65-105字月白亲笔社评（可点名真实执政官或熬夜之星）",'
            '"rumor":"<=45字在岗伟人或市井八卦花絮","weather":"<=22字今日城邦天象"}'
        )
        raw = await amkr.chat(sys_p, usr_p, timeout=45.0)
        obj = _extract_json_obj(raw)
        if obj and obj.get("headline") and obj.get("editorial"):
            return {
                "headline": str(obj.get("headline"))[:24].strip(),
                "editorial": str(obj.get("editorial"))[:140].strip(),
                "rumor": str(obj.get("rumor") or "街头巷尾都在打听下一座奇观什么时候封顶。")[:60].strip(),
                "weather": str(obj.get("weather") or f"银月微晴 · {era.name}风物正宜")[:28].strip(),
                "authored_by": "AI",
            }

    # Rich deterministic Yuebai-style fallback
    if eco.night_owl_name:
        owl_note = f"顺带表扬（兼吐槽）昨晚凌晨还在仰望星空的{eco.night_owl_name}，硬生生给本城点亮了【不眠灯火】科研加成。"
    elif eco.top_memes:
        owl_note = f"全城最近都在念叨「{eco.top_memes[0]['term']}」，文化局表示干脆顺水推舟收进典籍喵。"
    else:
        owl_note = f"目前{top_player}暂列开国功勋榜首，各位执政官今天记得花掉手里的 AP 别让国库生灰。"

    if gp_sample is not None:
        rumor = f"驻守 {gp_sample.stationed_coord} 的 {gp_sample.rarity} 伟人「{gp_sample.name}」施展【{gp_sample.skill_name}】，路过市民纷纷围观。"
    else:
        rumor = "历史伟人馆目前空席以待，发送 /伟人 即可派驻群友卡或招募本土天才上岗。"

    headline = chronicles[0].title[:20] if chronicles else f"{civ.name}步入第{civ.day}日新章"
    editorial = (
        f"喵，这里是银白大史官月白。{civ.name}已在第{era.roman}纪元【{era.name}】稳步走过 {civ.day} 天，"
        f"当前民心 {civ.happiness}、奇观【{wonder.name}】进度 {civ.wonder_progress}/{civ.wonder_target}。{owl_note}"
    )
    weather = "星辉朗照 · 黄金盛世" if any(b.id == "golden_chat" for b in eco.buffs) else f"银月微风 · {era.name}"
    return {
        "headline": headline,
        "editorial": editorial,
        "rumor": rumor,
        "weather": weather,
        "authored_by": "template",
    }


def build_mural_prompt(civ: CivState, milestone_title: str, milestone_detail: str) -> str:
    era_visuals = {
        1: "primitive starlight campfire settlement, timber huts, glowing hearth altar, snow-dusted mountains under silver moonlight",
        2: "grand classical bronze-age coastal city-state, marble colonnades, glowing starlight library dome, harbor lighthouse at twilight",
        3: "majestic Victorian steampunk silver metropolis, giant brass clocktower, elevated steam railway viaduct, observatory dome under starry sky",
    }
    scene = era_visuals.get(civ.era, era_visuals[1])
    vibe = _ideology_vibe_text(civ)
    return (
        f"Epic painterly commemorative mural painting for a fantasy civilization named '{civ.name}', "
        f"celebrating: {milestone_title} ({milestone_detail}). "
        f"Setting: {scene}. Cultural mood: {vibe}. "
        "Include a tiny graceful silver-white cat silhouette perched subtly overlooking the city as a poetic signature. "
        "Rich oil-and-watercolor concept art style, luminous silver moonlight and warm gold highlights, museum-grade composition, NO text, NO letters, NO watermark."
    )
