"""V2 Deck Curation Engine: live core pool sync, AI-curated themed decks, warmup art, and organic emergence.

Supports BOTH:
- Co-creation by 月白 herself (via MCP `deck_inspect_topics` / `deck_create` / Webhook inspiration wake)
- Fully autonomous curation via AMKR (with SOUL.md) when triggered by brief or standalone organic loop
"""

from __future__ import annotations

import inspect
import logging
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .charges import parse_utc
from .members import (
    Member,
    bare_qq_uid,
    canonical_user_id,
    clean_display_name,
    compute_stats,
    format_topic_digest,
    gather_members,
    gather_small_event_bursts,
    gather_topic_digest,
    is_bot_member,
    load_known_bot_ids,
    load_people_notes,
    recent_active_user_ids,
    recent_lines,
    user_interaction_counts,
)
from .renderer import (
    ACTIVE_LAYOUTS,
    STYLE_CATALOG,
    deck_style_meta,
    extract_hue,
    resolve_art_canvas,
    resolve_deck_style_config,
)
from .store import (
    DECK_KIND_CORE,
    DECK_KIND_THEMED,
    DECK_STATUS_OPEN,
    DECK_STATUS_SEALED,
    DECK_STATUS_WARMING,
    KIND_DUO,
    KIND_MEMBER,
    KIND_MOMENT,
    KIND_RELIC,
    KIND_SPECIAL,
    Card,
    Deck,
)
from .writer import (
    _first_object,
    build_card_prompt_v2,
    build_deck_plan_prompt,
    build_image_prompt_v2,
    build_liaozhai_event_prompt,
    parse_card_text_v2,
)

log = logging.getLogger("gacha-curator")

KIND_DECK_ART = "deck_art"
ORGANIC_DECK_TTL_DAYS = max(1, int(os.environ.get("GACHA_ORGANIC_TTL_DAYS", "15")))
MAX_ORGANIC_DECKS = max(1, int(os.environ.get("GACHA_MAX_ORGANIC_DECKS", "3")))
CORE_MIN_INTERACTIONS = max(1, int(os.environ.get("GACHA_CORE_MIN_INTERACTIONS", "3")))
LIAOZHAI_COOLDOWN_DAYS = max(1, int(os.environ.get("GACHA_LIAOZHAI_COOLDOWN_DAYS", "3")))
BOT_FAMILIAR_MIN_MESSAGES = max(5, int(os.environ.get("GACHA_BOT_MIN_MESSAGES", "25")))
BOT_FAMILIAR_MIN_LINES = max(3, int(os.environ.get("GACHA_BOT_MIN_LINES", "10")))
ART_QC_ENABLED = os.environ.get("GACHA_ART_QC_ENABLED", "1").strip().lower() not in ("0", "false", "no")
ART_QC_MAX_ATTEMPTS = max(1, min(4, int(os.environ.get("GACHA_ART_QC_MAX_ATTEMPTS", "3"))))
ART_QC_MIN_PASS_SCORE = max(1, min(10, int(os.environ.get("GACHA_ART_QC_MIN_PASS_SCORE", "6"))))
ART_QC_MIN_FALLBACK_SCORE = max(1, min(10, int(os.environ.get("GACHA_ART_QC_MIN_FALLBACK_SCORE", "5"))))
_SLUG_RE = re.compile(r"[^a-z0-9-]+")
_DEV_PAREN_RE = re.compile(r"[（(][^()（）]*开发[^()（）]*[）)]")


def card_features_persona(card: Card, persona_name: str) -> bool:
    """Return True ONLY when the persona (e.g. 月白) herself is genuinely a subject of this card.

    Strips `（xxx开发）` parentheses so human devs like `临雀（月白开发）` never trigger persona reference injection.
    """
    p = (persona_name or "").strip().lower()
    if not p:
        return False
    sid = (card.subject_id or "").strip().lower()
    if sid in {"bot_yuebai", "self", f"bot_{p}"}:
        return True

    def _matches(raw: str) -> bool:
        cleaned = _DEV_PAREN_RE.sub("", clean_display_name(raw)).strip().lower()
        if not cleaned:
            return False
        if cleaned == p or cleaned.startswith(f"{p}_"):
            return True
        tokens = [t for t in re.split(r"[\s×xX/·&、,，+]+", cleaned) if t]
        return p in tokens

    if _matches(card.subject_name):
        return True
    return any(_matches(rn) for rn in (card.related_names or ()))


def _slugify(raw: str, *, fallback_prefix: str = "deck") -> str:
    s = _SLUG_RE.sub("-", str(raw or "").strip().lower()).strip("-")
    if len(s) >= 2:
        return s[:32]
    return f"{fallback_prefix}-{int(time.time()) % 100000}"


def _normalize_style(raw: str, *, default: str = "") -> str:
    s = str(raw or "").strip().lower()
    if not s or s in ("auto", "bespoke"):
        return default
    if s == "custom":
        return "custom"
    if s in STYLE_CATALOG:
        return s
    aliases = {
        "星轨": "starlight",
        "月夜": "starlight",
        "赛博": "cyber_terminal",
        "终端": "cyber_terminal",
        "极客": "cyber_terminal",
        "bot": "cyber_terminal",
        "博物": "museum_relic",
        "典藏": "museum_relic",
        "梗物": "museum_relic",
        "圣遗物": "museum_relic",
        "聊斋": "museum_relic",
        "青灯": "museum_relic",
        "自定义": "custom",
        "模板": "custom",
    }
    for kw, target in aliases.items():
        if kw in s:
            return target
    return default or "starlight"


def _collect_used_deck_styles(
    service: Any, group_id: str
) -> tuple[list[str], set[str], set[str], list[float]]:
    """Collect active layout skeletons, palette keys, style names, and HSL hues from decks + DB `card_styles`."""
    all_decks = service.store.decks(group_id, include_warming=True)
    db_styles = service.store.list_card_styles(group_id, include_archived=False)
    used_layouts: list[str] = []
    used_palettes: set[str] = set()
    used_names: set[str] = set()
    used_hues: list[float] = []

    def _add_hue(cfg: dict[str, Any]) -> None:
        h = extract_hue(str(cfg.get("bg_primary") or cfg.get("accent") or ""))
        if h is not None:
            used_hues.append(h)

    for d in all_decks:
        if d.status in (DECK_STATUS_OPEN, DECK_STATUS_WARMING) and d.style in ACTIVE_LAYOUTS:
            used_layouts.append(d.style)
        if d.status != "archived":
            cfg = d.style_config or {}
            pk = str(cfg.get("palette_key") or "").strip()
            if pk:
                used_palettes.add(pk)
            sn = str(cfg.get("style_name") or "").strip()
            if sn:
                used_names.add(sn)
            _add_hue(cfg)

    for cs in db_styles:
        if cs.name:
            used_names.add(cs.name)
        cfg = cs.config or {}
        pk = str(cfg.get("palette_key") or "").strip()
        if pk:
            used_palettes.add(pk)
        _add_hue(cfg)

    return used_layouts, used_palettes, used_names, used_hues


def _default_needs_art(card_type: str, rarity: str) -> bool:
    r = (rarity or "R").upper()
    ct = (card_type or KIND_MEMBER).lower()
    if r in ("SSR", "UR"):
        return True
    if ct in (KIND_RELIC, KIND_MOMENT, KIND_SPECIAL):
        return True
    return False


def _format_member_hints(member: Member, stats: dict[str, int | None]) -> str:
    parts = [f"近阶段发言 {member.messages} 条"]
    if member.is_bot:
        parts.append("身份为群内 BOT")
    if member.night_share is not None and member.night_share >= 0.25:
        parts.append("经常深夜出没")
    elif member.night_share is not None and member.night_share <= 0.05:
        parts.append("作息偏白天")
    if (stats.get("话痨") or 0) >= 75:
        parts.append("群内高活跃话痨")
    return "，".join(parts)


def enforce_organic_deck_lifecycle(
    service: Any,
    group_id: str,
    *,
    now: datetime,
    max_organic: int = MAX_ORGANIC_DECKS,
) -> dict[str, list[str]]:
    """Enforce the 15-day active window and max-3 cap for auto-grown (`source='organic'`) decks.

    - Any `open` deck whose `expires_at <= now` is automatically sealed (stays viewable, leaves drawable pool).
    - If more than `max_organic` `source='organic'` decks are `open`, seals the oldest organic deck(s).
    - `core` and master-curated (`source='curated'`) decks NEVER count toward `max_organic`.
    """
    now_utc = parse_utc(now) or datetime.now(timezone.utc)
    now_iso = now_utc.isoformat()
    expired: list[str] = []
    rotated: list[str] = []

    open_decks = service.store.decks(group_id, only_open=True)
    for d in open_decks:
        exp = parse_utc(d.expires_at)
        if exp is not None and now_utc >= exp:
            service.store.set_deck_status(group_id, d.deck_id, DECK_STATUS_SEALED, now=now_iso)
            expired.append(d.slug)
            log.info("auto-sealed expired deck %s (%s) in group %s", d.name, d.slug, group_id)

    open_organic = [
        d for d in service.store.decks(group_id, only_open=True)
        if d.kind == DECK_KIND_THEMED and d.source == "organic"
    ]
    if len(open_organic) > max_organic:
        open_organic.sort(key=lambda d: d.created_at)
        excess = open_organic[: len(open_organic) - max_organic]
        for d in excess:
            service.store.set_deck_status(group_id, d.deck_id, DECK_STATUS_SEALED, now=now_iso)
            rotated.append(d.slug)
            log.info("auto-sealed oldest organic deck %s (%s) due to max-%d cap in group %s", d.name, d.slug, max_organic, group_id)

    return {"expired": expired, "rotated": rotated}


async def sync_core_pool(
    service: Any,
    group_id: str,
    *,
    now: datetime,
    mint_limit: int = 2,
    min_messages: int | None = None,
    min_lines: int | None = None,
    active_days: int | None = None,
    dormant_days: int | None = None,
) -> dict[str, int]:
    """Maintain the group's live `core` deck (strictly R cards only, 1 per familiar group member):
    - Eligible if the member has spoken in this group AND 月白 has familiarity with them:
      (a) recorded in 月白's `memory/people/*.md` impressions, OR
      (b) active in this group (>= min_messages / min_lines in `active_days`), OR
      (c) >= 3 completed real conversations with 月白 in this group (`audit_turns`).
    - Auto-dormant members silent > `dormant_days` (keeps owned copies, hides from draw pool); auto-wakes on return.
    - Never seeds SSR/UR cards into `core`.
    """
    now_iso = now.isoformat()
    core = service.store.ensure_core_deck(group_id, now_iso)
    cfg_filter = core.filter_spec or {}
    a_days = active_days if active_days is not None else int(cfg_filter.get("active_days") or 45)
    d_days = dormant_days if dormant_days is not None else int(cfg_filter.get("dormant_days") or 60)
    m_msgs = min_messages if min_messages is not None else int(cfg_filter.get("min_messages") or 20)
    m_lines = min_lines if min_lines is not None else int(cfg_filter.get("min_lines") or 8)

    people_notes = load_people_notes(getattr(service, "people_dir", None))
    known_bots = load_known_bot_ids(service.config_path)
    interact_counts = user_interaction_counts(service.state_db, group_id, state_dsn=service.state_dsn)

    # 1. Live dormancy toggle based on recent activity (and strictly hide BOT cards from main human core pool)
    recent_ids = recent_active_user_ids(
        service.state_db, group_id, days=d_days, now=now, state_dsn=service.state_dsn
    )
    extended_ids = (
        recent_active_user_ids(
            service.state_db, group_id, days=max(d_days * 2, 120), now=now, state_dsn=service.state_dsn
        )
        if people_notes
        else set()
    )
    slept = 0
    woke = 0
    for card in service.store.cards(group_id, deck_id=core.deck_id):
        if card.kind != KIND_MEMBER or not card.subject_id:
            continue
        if is_bot_member(
            card.subject_id,
            card.subject_name,
            known_bot_ids=known_bots,
            memory_note=people_notes.get(card.subject_id, ""),
        ):
            if not card.dormant:
                service.store.set_dormant(card.card_id, True)
                slept += 1
            continue
        if recent_ids or extended_ids:
            is_active = (card.subject_id in recent_ids) or (
                card.subject_id in people_notes and card.subject_id in extended_ids
            )
            if not is_active and not card.dormant:
                service.store.set_dormant(card.card_id, True)
                slept += 1
            elif is_active and card.dormant:
                service.store.set_dormant(card.card_id, False)
                woke += 1

    # 2. Mint V2 R cards for familiar human group members (strictly R only, 1 per person, NEVER BOTs)
    minted = 0
    if service.amkr.configured:
        recent_everyone = gather_members(
            service.state_db,
            group_id,
            min_messages=m_msgs,
            min_substantive_lines=m_lines,
            active_days=a_days,
            known_bot_ids=known_bots,
            now=now,
            state_dsn=service.state_dsn,
        )
        familiar_map: dict[str, Member] = {
            m.user_id: m
            for m in recent_everyone
            if not is_bot_member(
                m.user_id,
                m.name,
                known_bot_ids=known_bots,
                memory_note=people_notes.get(m.user_id, ""),
            )
        }

        # Also include human members in this group whom 月白 knows via memory/people/*.md or >=3 real interactions
        if people_notes or interact_counts:
            broader = gather_members(
                service.state_db,
                group_id,
                min_messages=3,
                min_substantive_lines=0,
                active_days=max(a_days, 180),
                known_bot_ids=known_bots,
                now=now,
                state_dsn=service.state_dsn,
            )
            for m in broader:
                if m.user_id in familiar_map:
                    continue
                if is_bot_member(
                    m.user_id,
                    m.name,
                    known_bot_ids=known_bots,
                    memory_note=people_notes.get(m.user_id, ""),
                ):
                    continue
                if m.user_id in people_notes or interact_counts.get(m.user_id, 0) >= CORE_MIN_INTERACTIONS:
                    familiar_map[m.user_id] = m

        everyone = list(familiar_map.values())
        existing = service.store.subjects_with_cards(group_id, deck_id=core.deck_id)
        opted_out = service.store.opted_out(group_id)
        candidates = [m for m in everyone if m.user_id not in existing and m.user_id not in opted_out]
        candidates.sort(
            key=lambda m: (
                1 if m.user_id in people_notes else 0,
                interact_counts.get(m.user_id, 0),
                m.substantive_lines,
                m.messages,
            ),
            reverse=True,
        )

        for member in candidates:
            if minted >= mint_limit or not service._take_quota("cards", service.cards_per_day):
                break
            recent_lines(
                service.state_db,
                group_id,
                member,
                active_days=a_days,
                now=now,
                state_dsn=service.state_dsn,
            )
            if len(member.lines) < 3 and (member.user_id in people_notes or interact_counts.get(member.user_id, 0) >= CORE_MIN_INTERACTIONS):
                recent_lines(
                    service.state_db,
                    group_id,
                    member,
                    active_days=max(a_days, 180),
                    now=now,
                    state_dsn=service.state_dsn,
                )
            mem_note = people_notes.get(member.user_id, "")
            if not member.lines and not mem_note:
                continue
            stats = compute_stats(member, everyone, now)
            sys_p, usr_p = build_card_prompt_v2(
                deck_name=core.name,
                deck_theme=core.theme or "记录本群月白熟悉的真人群友真实个性与名言",
                card_type=KIND_MEMBER,
                rarity="R",
                subject_name=member.name,
                related_names=[member.name],
                lines=member.lines,
                hints=_format_member_hints(member, stats),
                memory_note=mem_note,
                needs_art=False,
            )
            raw = await service.amkr.chat(sys_p, usr_p)
            parsed = parse_card_text_v2(raw, source_lines=member.lines)
            if parsed is None:
                continue
            service.store.add_card(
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
                now=now_iso,
                kind=KIND_MEMBER,
                quote=parsed.quote,
                deck_id=core.deck_id,
                card_type=KIND_MEMBER,
                related_ids=[member.user_id],
                related_names=[member.name],
                tags=list(parsed.tags),
            )
            minted += 1
            log.info("minted V2 core R card for %s (%s) in group %s", member.name, member.user_id, group_id)

    return {"minted": minted, "slept": slept, "woke": woke}


_BOT_TIER_ANGLES: dict[str, str] = {
    "R": "日常基础形态：刻画这位 BOT 在群里最常见的说话方式、标志口头禅与日常反应",
    "SR": "进阶高光形态：刻画这位 BOT 和群友或月白互动时的拿手绝活、好玩反差或名场面",
    "SSR": "终极典藏形态：把这位 BOT 的核心设定、群内传奇梗与陪伴羁绊升华为史诗级满幅典藏卡",
}


async def sync_bots_pool(
    service: Any,
    group_id: str,
    *,
    now: datetime,
    mint_limit: int = 3,
) -> dict[str, int]:
    """Maintain the permanent `bots` deck (`常驻 BOT 集`):
    - Collects all BOTs in this group whom 月白 is familiar with (in `memory/people/*.md`, OR active
      >= 25 msgs & >= 10 substantive lines in 60d, OR >= 3 completed real interactions with 月白).
    - Mints exactly ONE R, ONE SR, and ONE SSR card per familiar BOT (queues `deck_art` for SR & SSR).
    """
    now_iso = now.isoformat()
    bots_deck = service.store.ensure_bots_deck(group_id, now_iso)
    if not service.amkr.configured:
        return {"minted": 0, "art_queued": 0, "familiar_bots": 0}

    people_notes = load_people_notes(getattr(service, "people_dir", None))
    known_bots = load_known_bot_ids(service.config_path)
    interact_counts = user_interaction_counts(service.state_db, group_id, state_dsn=service.state_dsn)
    opted_out = service.store.opted_out(group_id)

    # Gather all accounts active in this group over the past 180d (>= 3 msgs) and filter strictly to BOTs
    broader = gather_members(
        service.state_db,
        group_id,
        min_messages=3,
        min_substantive_lines=0,
        active_days=180,
        known_bot_ids=known_bots,
        now=now,
        state_dsn=service.state_dsn,
    )
    recent_60 = {
        m.user_id: m
        for m in gather_members(
            service.state_db,
            group_id,
            min_messages=BOT_FAMILIAR_MIN_MESSAGES,
            min_substantive_lines=BOT_FAMILIAR_MIN_LINES,
            active_days=60,
            known_bot_ids=known_bots,
            now=now,
            state_dsn=service.state_dsn,
        )
    }

    familiar_bots: list[Member] = []
    for m in broader:
        if m.user_id in opted_out:
            continue
        note = people_notes.get(m.user_id, "")
        if not is_bot_member(m.user_id, m.name, known_bot_ids=known_bots, memory_note=note):
            continue
        m.is_bot = True
        is_familiar = bool(note) or (m.user_id in recent_60) or (interact_counts.get(m.user_id, 0) >= CORE_MIN_INTERACTIONS)
        if is_familiar:
            familiar_bots.append(m)

    familiar_bots.sort(
        key=lambda m: (
            1 if m.user_id in people_notes else 0,
            interact_counts.get(m.user_id, 0),
            m.messages,
        ),
        reverse=True,
    )

    existing_cards = service.store.cards(group_id, deck_id=bots_deck.deck_id)
    by_bot: dict[str, list[Card]] = {}
    for c in existing_cards:
        if c.subject_id:
            by_bot.setdefault(c.subject_id, []).append(c)

    minted = 0
    art_queued = 0
    for bot in familiar_bots:
        if minted >= mint_limit:
            break
        have_cards = by_bot.get(bot.user_id, [])
        have_rarities = {c.rarity.upper() for c in have_cards}
        portrait_path = service._find_portrait(bot.name, uid=bot.user_id)
        has_likeness = portrait_path is not None and not service.store.likeness_denied(group_id, bot.user_id)
        # Only unlock SR & SSR illustrated cards when the BOT has a registered portrait (prevents off-subject art)
        target_rarities = ("R", "SR", "SSR") if has_likeness else ("R",)
        missing = [r for r in target_rarities if r not in have_rarities]
        if not missing:
            continue

        recent_lines(
            service.state_db,
            group_id,
            bot,
            active_days=180,
            now=now,
            state_dsn=service.state_dsn,
        )
        mem_note = people_notes.get(bot.user_id, "")
        if not bot.lines and not mem_note:
            continue

        stats = compute_stats(bot, familiar_bots, now)
        have_titles = [c.title for c in have_cards if c.title]

        for rarity in missing:
            if minted >= mint_limit or not service._take_quota("cards", service.cards_per_day):
                break
            needs_art = rarity in ("SR", "SSR")
            bots_art_style = str(deck_style_meta(bots_deck, STYLE_CATALOG)["art_style"])
            bots_canvas = resolve_art_canvas(bots_deck, card_kind=KIND_MEMBER)
            sys_p, usr_p = build_card_prompt_v2(
                deck_name=bots_deck.name,
                deck_theme=bots_deck.theme,
                card_type=KIND_MEMBER,
                rarity=rarity,
                subject_name=bot.name,
                related_names=[bot.name],
                lines=bot.lines,
                angle=_BOT_TIER_ANGLES[rarity],
                hints=_format_member_hints(bot, stats),
                memory_note=mem_note,
                avoid_titles=have_titles,
                needs_art=needs_art,
                likeness=has_likeness,
                ref_mode="portrait" if has_likeness else "symbolic",
                art_style=bots_art_style,
                art_canvas=bots_canvas if needs_art else None,
            )
            raw = await service.amkr.chat(sys_p, usr_p)
            parsed = parse_card_text_v2(raw, source_lines=bot.lines)
            if parsed is None:
                continue
            card = service.store.add_card(
                group_id=group_id,
                subject_id=bot.user_id,
                subject_name=bot.name,
                subject_uid=bot.uid,
                rarity=rarity,
                title=parsed.title,
                skill_name=parsed.skill_name,
                skill_text=parsed.skill_text,
                note=parsed.note,
                stats=stats,
                now=now_iso,
                kind=KIND_MEMBER,
                quote=parsed.quote,
                deck_id=bots_deck.deck_id,
                card_type=KIND_MEMBER,
                related_ids=[bot.user_id],
                related_names=[bot.name],
                tags=list(parsed.tags),
                art_prompt=parsed.scene if needs_art else "",
            )
            have_titles.append(card.title)
            minted += 1
            if needs_art:
                service.store.add_art_job(
                    group_id=group_id, card_id=card.card_id, kind=KIND_DECK_ART, now=now_iso
                )
                art_queued += 1
            log.info("minted BOT %s card for %s (%s) in group %s", rarity, bot.name, bot.user_id, group_id)

    return {"minted": minted, "art_queued": art_queued, "familiar_bots": len(familiar_bots)}


async def sync_liaozhai_pool(
    service: Any,
    group_id: str,
    *,
    now: datetime,
    cooldown_days: int | None = None,
    max_cards: int = 2,
    force: bool = False,
) -> dict[str, Any]:
    """Periodically chronicle self-contained small group incidents into the permanent `聊斋志异` deck.

    - Strictly SR+ (`SR` / `SSR` / `UR`; any `R` is promoted to `SR`).
    - Mints 1–2 event cards per worthy incident, each bound to real group participants and queued for `deck_art`.
    """
    now_iso = now.isoformat()
    lz = service.store.ensure_liaozhai_deck(group_id, now_iso)
    if not service.amkr.configured:
        return {"minted": 0, "art_queued": 0, "reason": "amkr_unconfigured"}

    caps = dict(lz.caps or {})
    cd_days = cooldown_days if cooldown_days is not None else int(caps.get("cooldown_days") or LIAOZHAI_COOLDOWN_DAYS)
    if not force:
        prev = parse_utc(str(caps.get("last_checked_at") or ""))
        if prev is not None and (now.astimezone(timezone.utc) - prev) < timedelta(days=cd_days):
            return {"minted": 0, "art_queued": 0, "reason": "cooldown"}

    opted_out = service.store.opted_out(group_id)
    bursts = gather_small_event_bursts(
        service.state_db,
        group_id,
        now,
        days=max(5, cd_days + 2),
        opted_out=opted_out,
        state_dsn=service.state_dsn,
    )
    seen_bursts = list(caps.get("seen_bursts") or [])
    seen_set = set(seen_bursts)
    fresh = [b for b in bursts if b.get("burst_id") and b["burst_id"] not in seen_set]
    if not fresh:
        return {"minted": 0, "art_queued": 0, "reason": "no_fresh_bursts"}

    # Mark checked before LLM call to prevent beat-loop retry spam
    service.store.update_deck_caps(group_id, lz.deck_id, {"last_checked_at": now_iso})

    existing_titles = [c.title for c in service.store.cards(group_id, deck_id=lz.deck_id) if c.title]
    active_themes = [
        f"《{d.name}》：{d.theme or d.subtitle}"
        for d in service.store.decks(group_id, include_warming=True)
        if d.kind == DECK_KIND_THEMED and d.status in (DECK_STATUS_OPEN, DECK_STATUS_WARMING)
    ]

    sys_p, usr_p = build_liaozhai_event_prompt(
        fresh,
        existing_titles=existing_titles,
        active_deck_themes=active_themes,
    )
    raw = await service.amkr.chat(sys_p, usr_p, timeout=75.0)
    plan = _first_object(raw)
    if not isinstance(plan, dict) or plan.get("worthy") is not True:
        return {"minted": 0, "art_queued": 0, "worthy": False}

    raw_cards = [c for c in (plan.get("cards") or []) if isinstance(c, dict)][: max(1, min(2, max_cards))]
    if not raw_cards:
        return {"minted": 0, "art_queued": 0, "worthy": False}

    try:
        b_idx = int(plan.get("burst_index", 0))
    except (TypeError, ValueError):
        b_idx = 0
    chosen_burst = fresh[b_idx] if 0 <= b_idx < len(fresh) else fresh[0]
    fallback_speakers = chosen_burst.get("speakers") or []

    minted = 0
    art_queued = 0
    for spec in raw_cards:
        if not service._take_quota("cards", service.cards_per_day):
            break
        rarity = str(spec.get("rarity") or "SR").strip().upper()
        if rarity not in ("SR", "SSR", "UR"):
            rarity = "SR"
        card_type = str(spec.get("card_type") or KIND_MOMENT).strip().lower()
        if card_type not in (KIND_MOMENT, KIND_RELIC, KIND_DUO):
            card_type = KIND_MOMENT

        title = clean_display_name(spec.get("title") or "")[:12]
        skill_name = clean_display_name(spec.get("skill_name") or "")[:10]
        skill_text = clean_display_name(spec.get("skill_text") or "")[:46]
        note = clean_display_name(spec.get("note") or "")[:36]
        if not all((title, skill_name, skill_text, note)):
            continue

        rel_ids = [
            canonical_user_id(str(x))
            for x in (spec.get("related_ids") or [])
            if bare_qq_uid(str(x)) and canonical_user_id(str(x)) not in opted_out
        ]
        rel_names = [clean_display_name(str(x)) for x in (spec.get("related_names") or []) if clean_display_name(str(x))]
        if not rel_ids and fallback_speakers:
            for sp_uid, sp_nm in fallback_speakers[:3]:
                cid = canonical_user_id(str(sp_uid))
                if cid and cid not in opted_out:
                    rel_ids.append(cid)
                    if sp_nm:
                        rel_names.append(clean_display_name(str(sp_nm)))
        if not rel_ids:
            continue

        subj_name = clean_display_name(spec.get("subject_name") or "")[:12] or title
        quote = clean_display_name(spec.get("quote") or "")[:60]
        tags = [clean_display_name(str(t)).lstrip("#")[:6] for t in (spec.get("tags") or []) if clean_display_name(str(t))][:3]
        scene = clean_display_name(spec.get("scene") or "")[:140]
        supply = 3 if rarity == "UR" else 0

        card = service.store.add_card(
            group_id=group_id,
            subject_id=rel_ids[0],
            subject_name=subj_name,
            subject_uid=bare_qq_uid(rel_ids[0]),
            rarity=rarity,
            title=title,
            skill_name=skill_name,
            skill_text=skill_text,
            note=note,
            stats={},
            now=now_iso,
            kind=KIND_MOMENT if card_type == KIND_MOMENT else card_type,
            quote=quote,
            supply=supply,
            deck_id=lz.deck_id,
            card_type=card_type,
            related_ids=rel_ids,
            related_names=rel_names or [subj_name],
            tags=tags,
            art_prompt=scene,
        )
        service.store.add_art_job(
            group_id=group_id, card_id=card.card_id, kind=KIND_DECK_ART, now=now_iso
        )
        minted += 1
        art_queued += 1
        log.info("minted liaozhai %s event card %s (%s) in group %s", rarity, card.label, card.title, group_id)

    if minted > 0 and chosen_burst.get("burst_id"):
        seen_bursts.append(chosen_burst["burst_id"])
        service.store.update_deck_caps(group_id, lz.deck_id, {"seen_bursts": seen_bursts[-40:]})

    return {
        "minted": minted,
        "art_queued": art_queued,
        "event_summary": clean_display_name(plan.get("event_summary") or ""),
    }


async def plan_deck_via_llm(
    service: Any,
    group_id: str,
    *,
    now: datetime,
    user_brief: str = "",
    preferred_style: str = "",
    target_cards: int = 10,
    days: int = 21,
) -> dict[str, Any] | None:
    """Use AMKR (with SOUL.md) to evaluate group digest and produce a structured themed deck plan."""
    if not service.amkr.configured:
        return None
    opted = service.store.opted_out(group_id)
    digest = gather_topic_digest(
        service.state_db,
        group_id,
        now,
        days=days,
        opted_out=opted,
        portraits_dir=service.portraits_dir,
        config_path=service.config_path,
        state_dsn=service.state_dsn,
    )
    if not user_brief and digest.get("active_count", 0) < 4:
        return {"worthy": False, "reason": "近期活跃群友不足 4 人，暂不孵化新卡组"}

    all_existing = service.store.decks(group_id, include_warming=True)
    existing_names = [d.name for d in all_existing]
    db_styles = service.store.list_card_styles(group_id, include_archived=False)
    used_styles_desc = [
        f"《{d.name}》({d.style}/{deck_style_meta(d, STYLE_CATALOG)['name']})"
        for d in all_existing
        if d.status in (DECK_STATUS_OPEN, DECK_STATUS_WARMING)
    ]
    for cs in db_styles:
        entry = f"{cs.name}({cs.layout}/{cs.style_id})"
        if cs.name and not any(cs.name in u for u in used_styles_desc):
            used_styles_desc.append(entry)
    brief = user_brief.strip()
    if preferred_style and preferred_style not in ("auto", "bespoke", "custom"):
        st_key = _normalize_style(preferred_style)
        if st_key:
            brief = f"{brief}（指定基础骨架：{st_key}）".strip()
    sys_p, usr_p = build_deck_plan_prompt(
        format_topic_digest(digest),
        existing_decks=existing_names,
        style_catalog=STYLE_CATALOG,
        used_styles=used_styles_desc,
        user_brief=brief,
        target_cards=max(6, min(14, int(target_cards or 10))),
    )
    raw = await service.amkr.chat(sys_p, usr_p, timeout=90.0)
    plan = _first_object(raw)
    if not isinstance(plan, dict):
        return None
    if preferred_style and preferred_style not in ("auto", "bespoke", "custom") and plan.get("worthy"):
        plan["style"] = _normalize_style(preferred_style, default="starlight")
    return plan


async def create_and_warm_deck(
    service: Any,
    group_id: str,
    *,
    now: datetime,
    name: str,
    theme: str,
    subtitle: str = "",
    slug: str = "",
    style: str = "auto",
    style_id: str = "",
    style_name: str = "",
    style_spec: dict[str, Any] | None = None,
    art_style: str = "",
    source: str = "curated",
    specs: list[dict[str, Any]] | None = None,
    make_default: bool = True,
    target_cards: int = 10,
    days: int = 21,
    custom_css: str = "",
    html_template: str = "",
    auto_open_immediately: bool = False,
    ttl_days: int | None = None,
    draw_weight: float | None = None,
    rarity_rates: dict[str, Any] | None = None,
) -> tuple[Deck | None, str]:
    """Create a new themed deck in `warming` status, mint its cards, and queue rarity-scaled art jobs.

    Every `source='organic'` deck automatically receives its own unique bespoke visual style
    (unused layout skeleton + bespoke style name, color palette, frame finish, texture, emblem & art style).
    """
    now_iso = now.isoformat()
    req_style = _normalize_style(style, default="")
    merged_spec: dict[str, Any] = dict(style_spec or {}) if isinstance(style_spec, dict) else {}
    resolved_style_name = str(style_name or merged_spec.get("style_name") or "").strip()
    resolved_art_style = art_style.strip()

    plan_specs = list(specs or [])
    if not plan_specs:
        plan = await plan_deck_via_llm(
            service,
            group_id,
            now=now,
            user_brief=f"卡组名：{name}；主题：{theme}" + (f"；副标题：{subtitle}" if subtitle else ""),
            preferred_style=req_style,
            target_cards=target_cards,
            days=days,
        )
        if not plan or not plan.get("cards"):
            return None, "未能从近期群聊中整理出足够的主题卡选题，稍后再试试吧。"
        if not name:
            name = str(plan.get("name") or "限定主题卡组").strip()
        if not subtitle:
            subtitle = str(plan.get("subtitle") or "").strip()
        if not theme:
            theme = str(plan.get("theme") or "").strip()
        if not slug:
            slug = str(plan.get("slug") or "").strip()
        if not req_style and plan.get("style"):
            req_style = _normalize_style(str(plan.get("style")), default="")
        if not resolved_style_name and plan.get("style_name"):
            resolved_style_name = str(plan.get("style_name") or "").strip()
        if isinstance(plan.get("style_spec"), dict):
            merged_spec = {**plan["style_spec"], **merged_spec}
        if not resolved_art_style and plan.get("art_style"):
            resolved_art_style = str(plan.get("art_style")).strip()
        plan_specs = [c for c in (plan.get("cards") or []) if isinstance(c, dict)]

    # Ensure unique slug within this group
    base_slug = _slugify(slug or name, fallback_prefix="set")
    final_slug = base_slug
    idx = 2
    while service.store.deck_by_slug(group_id, final_slug) is not None:
        final_slug = f"{base_slug}-{idx}"
        idx += 1

    used_layouts, used_palettes, used_style_names, used_hues = _collect_used_deck_styles(service, group_id)
    req_sid = str(style_id or "").strip()
    existing_cs = service.store.card_style(req_sid) if req_sid else None
    if existing_cs is not None and not merged_spec and not custom_css and not html_template and not resolved_art_style:
        norm_style = existing_cs.layout or "starlight"
        style_cfg = dict(existing_cs.config or {})
        style_cfg["style_id"] = existing_cs.style_id
        if existing_cs.name:
            style_cfg.setdefault("style_name", existing_cs.name)
        if existing_cs.custom_css:
            style_cfg["custom_css"] = existing_cs.custom_css
        if existing_cs.html_template:
            style_cfg["html_template"] = existing_cs.html_template
        resolved_sid = existing_cs.style_id
    else:
        force_bespoke = source == "organic" or (not req_style) or (req_style not in STYLE_CATALOG)
        norm_style, style_cfg = resolve_deck_style_config(
            style_catalog=STYLE_CATALOG,
            requested_style="custom" if html_template else req_style,
            style_name=resolved_style_name,
            style_spec=merged_spec,
            art_style=resolved_art_style,
            custom_css=custom_css,
            html_template=html_template,
            deck_name=name,
            deck_theme=theme,
            deck_slug=final_slug,
            force_bespoke=force_bespoke,
            used_layouts=used_layouts,
            used_palettes=used_palettes,
            used_style_names=used_style_names,
            used_hues=used_hues,
        )
        resolved_sid = req_sid or f"{group_id}:{final_slug}"
        style_cfg["style_id"] = resolved_sid
        saved_cs = service.store.upsert_card_style(
            style_id=resolved_sid,
            group_id=group_id,
            name=str(style_cfg.get("style_name") or name)[:24],
            layout=norm_style,
            config=style_cfg,
            custom_css=str(style_cfg.get("custom_css") or custom_css or ""),
            html_template=str(style_cfg.get("html_template") or html_template or ""),
            source=source,
            now=now_iso,
        )
        resolved_sid = saved_cs.style_id

    style_meta = {
        "name": str(style_cfg.get("style_name") or STYLE_CATALOG.get(norm_style, STYLE_CATALOG["starlight"])["name"]),
        "art_style": str(style_cfg.get("art_style") or ""),
    }

    effective_ttl = ttl_days if ttl_days is not None else (ORGANIC_DECK_TTL_DAYS if source == "organic" else 0)
    default_w = 30.0 if source == "curated" else 25.0
    eff_weight = float(draw_weight) if (draw_weight is not None and float(draw_weight) > 0) else default_w
    deck_caps: dict[str, Any] = {
        "target_cards": len(plan_specs),
        "make_default": bool(make_default),
        "ttl_days": int(effective_ttl or 0),
        "draw_weight": eff_weight,
    }
    if isinstance(rarity_rates, dict) and rarity_rates:
        from .rules import normalize_rarity_rates
        norm_rr = normalize_rarity_rates(rarity_rates)
        if norm_rr is not None:
            deck_caps["rarity_rates"] = {k: round(v * 100.0, 2) for k, v in norm_rr.items()}

    deck = service.store.create_deck(
        group_id=group_id,
        slug=final_slug,
        name=name[:18],
        subtitle=subtitle[:36],
        theme=theme[:120],
        kind=DECK_KIND_THEMED,
        source=source,
        style=norm_style,
        style_id=resolved_sid,
        style_config=style_cfg,
        caps=deck_caps,
        status=DECK_STATUS_WARMING,
        is_default=False,
        announced=False,
        now=now_iso,
    )

    opted = service.store.opted_out(group_id)
    known_bots = load_known_bot_ids(service.config_path)
    everyone = gather_members(
        service.state_db,
        group_id,
        min_messages=1,
        active_days=max(days, 30),
        known_bot_ids=known_bots,
        now=now,
        state_dsn=service.state_dsn,
    )
    by_uid = {m.user_id: m for m in everyone}
    by_name = {m.name.lower(): m for m in everyone}

    minted_cards: list[Card] = []
    art_queued = 0
    max_art = int(getattr(service, "deck_warmup_art_limit", 8))

    for spec in plan_specs[:14]:
        card_type = str(spec.get("card_type") or KIND_MEMBER).strip().lower()
        if card_type not in (KIND_MEMBER, KIND_DUO, KIND_RELIC, KIND_MOMENT, KIND_SPECIAL):
            card_type = KIND_MEMBER
        rarity = str(spec.get("rarity") or "R").strip().upper()
        if rarity not in ("R", "SR", "SSR", "UR"):
            rarity = "R"

        raw_rel_ids = spec.get("related_ids") or []
        raw_rel_names = spec.get("related_names") or []
        if isinstance(raw_rel_ids, str):
            raw_rel_ids = [raw_rel_ids]
        if isinstance(raw_rel_names, str):
            raw_rel_names = [raw_rel_names]

        rel_ids: list[str] = []
        rel_names: list[str] = []
        for rid in raw_rel_ids:
            cid = canonical_user_id(str(rid))
            if cid and bare_qq_uid(cid) and cid not in opted and cid not in rel_ids:
                rel_ids.append(cid)
                m = by_uid.get(cid)
                if m:
                    rel_names.append(m.name)
        for rn in raw_rel_names:
            cn = clean_display_name(str(rn))
            if cn and cn not in rel_names:
                rel_names.append(cn)
                if not rel_ids:
                    m = by_name.get(cn.lower())
                    if m and m.user_id not in opted:
                        rel_ids.append(m.user_id)

        if any(rid in opted for rid in rel_ids):
            continue

        primary_id = rel_ids[0] if rel_ids else ""
        primary_name = (
            by_uid[primary_id].name
            if primary_id in by_uid
            else (rel_names[0] if rel_names else service.persona_name)
        )
        primary_uid = bare_qq_uid(primary_id)

        # Collect real chat lines from all related members for grounded quote selection
        sample_lines: list[str] = []
        for rid in rel_ids[:3]:
            m = by_uid.get(rid)
            if m is None:
                m = Member(user_id=rid, name=primary_name, uid=bare_qq_uid(rid))
            if not m.lines:
                recent_lines(service.state_db, group_id, m, active_days=max(days, 30), now=now, state_dsn=service.state_dsn)
            for ln in m.lines[-12:]:
                sample_lines.append(f"{m.name}：{ln}" if len(rel_ids) > 1 else ln)
        sample_lines = sample_lines[-24:]

        needs_art = bool(spec.get("needs_art")) if "needs_art" in spec else _default_needs_art(card_type, rarity)
        if art_queued >= max_art:
            needs_art = False

        # Direct pre-written fields (if 月白 already wrote them cleanly) OR LLM generation via writer V2
        pre_title = str(spec.get("title") or "").strip()
        pre_skill_name = str(spec.get("skill_name") or "").strip()
        pre_skill_text = str(spec.get("skill_text") or "").strip()
        pre_note = str(spec.get("note") or "").strip()
        pre_quote = str(spec.get("quote") or "").strip()
        pre_tags = [str(t).strip() for t in (spec.get("tags") or []) if str(t).strip()][:3]
        pre_scene = str(spec.get("scene") or "").strip()

        if pre_title and pre_skill_name and pre_skill_text and pre_note and (not needs_art or pre_scene):
            title, skill_name, skill_text, note = pre_title[:12], pre_skill_name[:10], pre_skill_text[:40], pre_note[:40]
            quote, tags, scene = pre_quote[:60], pre_tags, pre_scene[:200]
        else:
            if not service.amkr.configured:
                continue
            has_likeness = False
            ref_mode = "symbolic"
            if card_type != KIND_RELIC and primary_id and not service.store.likeness_denied(group_id, primary_id):
                if service._find_portrait(primary_name, uid=primary_id) is not None:
                    has_likeness = True
                    ref_mode = "portrait"
                elif bare_qq_uid(primary_id):
                    ref_mode = "avatar"
            deck_canvas = resolve_art_canvas(deck, card_kind=card_type)
            sys_p, usr_p = build_card_prompt_v2(
                deck_name=deck.name,
                deck_theme=deck.theme or deck.name,
                card_type=card_type,
                rarity=rarity,
                subject_name=primary_name,
                related_names=rel_names or [primary_name],
                lines=sample_lines,
                angle=str(spec.get("angle") or ""),
                needs_art=needs_art,
                likeness=has_likeness,
                ref_mode=ref_mode,
                art_style=style_meta["art_style"],
                art_canvas=deck_canvas if needs_art else None,
            )
            parsed = parse_card_text_v2(await service.amkr.chat(sys_p, usr_p), source_lines=sample_lines)
            if parsed is None:
                continue
            title, skill_name, skill_text, note = parsed.title, parsed.skill_name, parsed.skill_text, parsed.note
            quote = parsed.quote or pre_quote[:60]
            tags = list(parsed.tags) or pre_tags
            scene = parsed.scene or pre_scene[:200]

        db_kind = KIND_MOMENT if card_type == KIND_MOMENT else (
            KIND_RELIC if card_type == KIND_RELIC else (
                KIND_DUO if card_type == KIND_DUO else (
                    KIND_SPECIAL if card_type == KIND_SPECIAL else KIND_MEMBER
                )
            )
        )
        supply = int(spec.get("supply") or (service.moment_supply if rarity == "UR" else 0))

        card = service.store.add_card(
            group_id=group_id,
            subject_id=primary_id if card_type != KIND_MOMENT else "",
            subject_name=primary_name if card_type != KIND_MOMENT else title,
            subject_uid=primary_uid if card_type != KIND_MOMENT else "",
            rarity=rarity,
            title=title,
            skill_name=skill_name,
            skill_text=skill_text,
            note=note,
            stats={},
            now=now_iso,
            kind=db_kind,
            quote=quote,
            cast_ids=rel_ids if card_type == KIND_MOMENT else [],
            cast_names=rel_names if card_type == KIND_MOMENT else [],
            supply=supply,
            deck_id=deck.deck_id,
            card_type=card_type,
            related_ids=rel_ids,
            related_names=rel_names or [primary_name],
            tags=tags,
            art_prompt=scene if needs_art else "",
        )
        minted_cards.append(card)
        if needs_art and service.art_per_day > 0 and not auto_open_immediately:
            service.store.add_art_job(
                group_id=group_id,
                kind=KIND_DECK_ART,
                card_id=card.card_id,
                now=now_iso,
            )
            art_queued += 1

    if not minted_cards:
        service.store.set_deck_status(group_id, deck.deck_id, DECK_STATUS_SEALED, now=now_iso)
        return None, "卡组未能成功铸出任何有效卡片（请检查模型配置或素材）。"

    if art_queued == 0 or auto_open_immediately:
        exp_iso = (
            (now + timedelta(days=int(effective_ttl))).isoformat()
            if effective_ttl and int(effective_ttl) > 0
            else ""
        )
        deck = service.store.set_deck_status(
            group_id,
            deck.deck_id,
            DECK_STATUS_OPEN,
            now=now_iso,
            make_default=make_default,
            expires_at=exp_iso,
        ) or deck
        service.store.mark_deck_announced(group_id, deck.deck_id)
        enforce_organic_deck_lifecycle(service, group_id, now=now)
        ttl_hint = f"，限时开放 {effective_ttl} 天" if effective_ttl else ""
        return deck, f"卡组《{deck.name}》已直接开池{ttl_hint}！共 {len(minted_cards)} 张卡（风格：{style_meta['name']}）。"

    return (
        deck,
        f"卡组《{deck.name}》已进入预热画板：共铸好 {len(minted_cards)} 张卡，其中 {art_queued} 张高稀有/梗物卡正在后台绘制「{style_meta['name']}」主题插画，全部画完后会自动开池并通知群里！",
    )


async def resolve_card_art_refs(
    service: Any,
    group_id: str,
    card: Card,
    *,
    allow_avatar_fallback: bool = True,
    extra_ref_names: list[str] | None = None,
    scene_hint: str = "",
) -> dict[str, Any]:
    """Resolve subject-only art reference images & unified deck art style for ANY illustrated card.

    Rules enforced universally:
    1. Unified per-deck `art_style` (falls back to base card's deck for awakened cards).
    2. Only characters directly related to this card appear (never uninvited persona/strangers).
    3. Per related character: prefer registered portrait first; if absent, fall back to QQ avatar.
       Respects `opted_out` and `likeness_denied` privacy flags strictly.
    4. Pure `relic` cards default to still-life props (`refs=[]`), UNLESS `extra_ref_names` is passed
       or `scene_hint` explicitly names one of `related_names` (so character-featuring relics like
       `No.116` still receive their true character portrait instead of hallucinating!).
    """
    deck = service.store.deck(group_id, card.deck_id) if card.deck_id else None
    if deck is None and card.base_card:
        base = service.store.card(group_id, card.base_card)
        if base and base.deck_id:
            deck = service.store.deck(group_id, base.deck_id)
    style_meta = deck_style_meta(deck, STYLE_CATALOG)
    art_style = str(style_meta["art_style"])

    raw_is_relic = card.effective_type == KIND_RELIC
    refs: list[Path] = []
    portrait_names: list[str] = []
    avatar_names: list[str] = []
    has_self_ref = False

    opted_out = service.store.opted_out(group_id)
    participants: list[tuple[str, str]] = []
    seen_ids: set[str] = set()
    scene_low = (scene_hint or card.art_prompt or "").lower()

    rel_ids = list(card.related_ids or ())
    rel_names = list(card.related_names or ())
    if not raw_is_relic:
        if not rel_ids and card.subject_id:
            rel_ids = [card.subject_id]
            rel_names = [card.subject_name] if card.subject_name else []
        elif not rel_ids and card.cast_ids:
            rel_ids = list(card.cast_ids)

    for idx, raw_id in enumerate(rel_ids):
        cid = canonical_user_id(raw_id)
        if not cid or cid in seen_ids:
            continue
        seen_ids.add(cid)
        cname = (
            clean_display_name(rel_names[idx])
            if idx < len(rel_names) and clean_display_name(rel_names[idx])
            else (clean_display_name(card.subject_name) if idx == 0 else cid)
        )
        if raw_is_relic:
            # On relic cards, only pull a related character ref if the scene explicitly mentions them
            core_tok = _DEV_PAREN_RE.sub("", cname)
            core_tok = re.sub(r"^(?:BOT|BUG)\s*", "", core_tok, flags=re.I).strip().lower()
            if not core_tok or len(core_tok) < 2 or core_tok not in scene_low:
                continue
        participants.append((cid, cname))
        if len(participants) >= 2:
            break

    for cid, cname in participants:
        if cid in opted_out or service.store.likeness_denied(group_id, cid):
            continue
        if cid.lower() in {"bot_yuebai", "self"} or cname.strip().lower() == (service.persona_name or "").strip().lower():
            continue
        portrait_p = service._find_portrait(cname, uid=cid)
        if portrait_p is not None and portrait_p.is_file():
            if portrait_p not in refs:
                refs.append(portrait_p)
                portrait_names.append(cname)
            continue
        if allow_avatar_fallback and hasattr(service, "_find_avatar_path"):
            av_p = await service._find_avatar_path(cid)
            if av_p is not None and av_p.is_file() and av_p not in refs:
                refs.append(av_p)
                avatar_names.append(cname)

    # Optional explicit character ref names (used by `art_redraw` on legacy cards missing related_ids)
    for raw_name in (extra_ref_names or []):
        cname = clean_display_name(str(raw_name or "").strip())
        if not cname or len(refs) >= 3:
            continue
        portrait_p = service._find_portrait(cname)
        if portrait_p is not None and portrait_p.is_file() and portrait_p not in refs:
            refs.append(portrait_p)
            portrait_names.append(cname)

    # Attach persona portrait ONLY when persona (月白) herself is genuinely a subject of this card
    if not raw_is_relic and card_features_persona(card, service.persona_name):
        self_portrait = service.amkr.find_portrait(service.persona_name)
        if self_portrait and self_portrait.is_file() and self_portrait not in refs:
            refs.append(self_portrait)
            has_self_ref = True

    art_canvas = resolve_art_canvas(deck, card)
    return {
        "deck": deck,
        "art_style": art_style,
        "art_canvas": art_canvas,
        "is_relic": raw_is_relic,
        "use_relic_prompt": raw_is_relic and not refs,
        "refs": refs,
        "portrait_names": portrait_names,
        "avatar_names": avatar_names,
        "has_self_ref": has_self_ref,
    }


def _supports_kwarg(fn: Any, kw: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    return kw in sig.parameters or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )


async def generate_checked_image(
    service: Any,
    *,
    prompt: str,
    scene: str,
    reference_paths: list[Path] | None = None,
    card_label: str = "",
    card_title: str = "",
    is_relic: bool = False,
    art_canvas: dict[str, Any] | None = None,
    extra_fix_hint: str = "",
    max_attempts: int | None = None,
) -> tuple[bytes | None, dict[str, Any]]:
    """Generate a card illustration with slot-matched aspect size, automatic vision QC, and feedback-guided redraw.

    - Passes `size` matching `art_canvas` (`1536x1024` landscape / `1024x1024` square / `1024x1536` portrait)
      so generated art fits the card layout's actual display box without heavy cropping.
    - Fail-open if vision QC is disabled, unconfigured, or transiently unavailable.
    - Rejects severe anatomical/artifact/aspect defects and retries with targeted corrective instructions.
    """
    qc_enabled = bool(getattr(service, "art_qc_enabled", ART_QC_ENABLED))
    attempts_cap = max(1, int(max_attempts or getattr(service, "art_qc_max_attempts", ART_QC_MAX_ATTEMPTS)))
    review_fn = getattr(service.amkr, "review_image", None)
    can_qc = qc_enabled and callable(review_fn)

    cur_prompt = prompt
    if extra_fix_hint.strip():
        cur_prompt = (
            f"{prompt}\n【重绘专项修正】{extra_fix_hint.strip()}。"
            "确保所有人物与动物解剖结构正常完整，绝不出现多头畸变、多余或悬空断肢、乱码文字。"
        )

    best_bytes: bytes | None = None
    best_score = -1
    best_qc: dict[str, Any] = {}
    history: list[dict[str, Any]] = []

    gen_fn = service.amkr.generate_image
    canvas_size = str((art_canvas or {}).get("size") or "").strip()
    gen_accepts_size = bool(canvas_size) and _supports_kwarg(gen_fn, "size")
    review_accepts_canvas = bool(art_canvas) and can_qc and _supports_kwarg(review_fn, "art_canvas")

    for attempt in range(1, attempts_cap + 1):
        gen_kwargs: dict[str, Any] = {"reference_paths": reference_paths}
        if gen_accepts_size:
            gen_kwargs["size"] = canvas_size
        img_bytes = await gen_fn(cur_prompt, **gen_kwargs)
        if not img_bytes:
            history.append({"attempt": attempt, "error": "generate_failed"})
            continue

        if not can_qc:
            return img_bytes, {"enabled": False, "attempts": attempt, "passed": True}

        rev_kwargs: dict[str, Any] = {
            "expected_scene": scene,
            "card_title": card_title,
            "is_relic": is_relic,
        }
        if review_accepts_canvas:
            rev_kwargs["art_canvas"] = art_canvas
        qc = await review_fn(img_bytes, **rev_kwargs)
        if not isinstance(qc, dict):
            return img_bytes, {
                "enabled": True,
                "skipped": True,
                "attempts": attempt,
                "passed": True,
                "history": history,
            }

        score = int(qc.get("score") or 0)
        issues = list(qc.get("issues") or [])
        fix_hint = str(qc.get("fix_hint") or "").strip()
        passed = bool(qc.get("ok")) and score >= ART_QC_MIN_PASS_SCORE
        history.append({"attempt": attempt, "ok": bool(qc.get("ok")), "score": score, "issues": issues})

        if score > best_score:
            best_score = score
            best_bytes = img_bytes
            best_qc = qc

        if passed:
            if attempt > 1:
                log.info(
                    "art QC passed on redraw attempt %d/%d for %s (%s) score=%d",
                    attempt,
                    attempts_cap,
                    card_label or "card",
                    card_title,
                    score,
                )
            return img_bytes, {
                "enabled": True,
                "passed": True,
                "attempts": attempt,
                "score": score,
                "issues": issues,
                "history": history,
            }

        log.warning(
            "art QC rejected attempt %d/%d for %s (%s) score=%d issues=%s",
            attempt,
            attempts_cap,
            card_label or "card",
            card_title,
            score,
            issues,
        )
        if attempt < attempts_cap:
            issue_txt = "；".join(issues[:3]) if issues else "画面存在明显结构或构图畸变"
            fix_txt = fix_hint or "请重新干净构图，确保所有人物与动物仅有一个正常头部和自然连接的四肢"
            cur_prompt = (
                f"{prompt}\n"
                f"【画面质检重绘修正（必须严格避免）】上一稿存在明显缺陷：{issue_txt}。"
                f"请重新构图绘制：{fix_txt}。"
                "严禁出现多头/双头畸变、凭空悬空的不连身手臂或多余肢体、扭曲五官及意外文字。"
            )

    if best_bytes is not None and best_score >= ART_QC_MIN_FALLBACK_SCORE:
        log.warning(
            "art QC keeping best fallback candidate for %s (%s) after %d attempts (best_score=%d)",
            card_label or "card",
            card_title,
            attempts_cap,
            best_score,
        )
        return best_bytes, {
            "enabled": True,
            "passed": False,
            "fallback_best": True,
            "attempts": attempts_cap,
            "score": best_score,
            "issues": list(best_qc.get("issues") or []),
            "history": history,
        }

    log.warning(
        "art QC aborted %s (%s): all %d attempts had severe defects (best_score=%d)",
        card_label or "card",
        card_title,
        attempts_cap,
        best_score,
    )
    return None, {
        "enabled": True,
        "passed": False,
        "attempts": attempts_cap,
        "score": best_score,
        "issues": list(best_qc.get("issues") or []),
        "history": history,
    }


async def paint_deck_art(
    service: Any,
    job: dict[str, Any],
    *,
    force_redraw: bool = False,
    scene_override: str = "",
    fix_hint: str = "",
    extra_ref_names: list[str] | None = None,
) -> bool:
    """Paint one themed-deck / bots / liaozhai illustration (`kind='deck_art'`) with unified style, subject refs & vision QC."""
    group_id = str(job["group_id"])
    card = service.store.card(group_id, str(job["card_id"]))
    if card is None or ((card.art or "").strip() and not force_redraw):
        return True

    scene = (scene_override or card.art_prompt or "").strip()
    plan = await resolve_card_art_refs(
        service,
        group_id,
        card,
        allow_avatar_fallback=True,
        extra_ref_names=extra_ref_names,
        scene_hint=scene,
    )
    deck = plan["deck"]
    art_style = plan["art_style"]

    if not scene:
        scene = f"以《{deck.name if deck else '群友图鉴'}》为主题，围绕「{card.title}」与「{card.skill_name}」创作一幅极具故事感的收藏卡主图。"

    use_relic_prompt = bool(plan.get("use_relic_prompt", plan["is_relic"]))
    art_canvas = plan.get("art_canvas") or resolve_art_canvas(deck, card)
    prompt = build_image_prompt_v2(
        scene,
        art_style=art_style,
        persona_name=service.persona_name,
        has_self_ref=plan["has_self_ref"],
        likeness_names=plan["portrait_names"],
        avatar_names=plan["avatar_names"],
        is_relic=use_relic_prompt,
        art_canvas=art_canvas,
    )
    art_bytes, qc_meta = await generate_checked_image(
        service,
        prompt=prompt,
        scene=scene,
        reference_paths=plan["refs"],
        card_label=card.label,
        card_title=card.title,
        is_relic=use_relic_prompt,
        art_canvas=art_canvas,
        extra_fix_hint=fix_hint,
    )
    if not art_bytes:
        return False

    art_name = f"deck_{card.card_id[:8]}_{int(time.time())}.png"
    (service.data_dir / "art" / art_name).write_bytes(art_bytes)
    art_meta = {
        "kind": KIND_DECK_ART,
        "deck_id": deck.deck_id if deck else "",
        "deck_style_id": deck.style_id if deck else "",
        "art_style": art_style,
        "art_aspect": art_canvas.get("aspect", ""),
        "art_size": art_canvas.get("size", ""),
        "portrait_names": list(plan["portrait_names"]),
        "avatar_names": list(plan["avatar_names"]),
        "has_self_ref": bool(plan["has_self_ref"]),
        "is_relic": bool(plan["is_relic"]),
        "scene": scene[:300],
        "prompt_final": prompt[:600],
        "qc": qc_meta,
        "painted_at": datetime.now(timezone.utc).isoformat(),
    }
    service.store.set_art(
        card.card_id,
        art_name,
        likeness=bool(plan["portrait_names"] or plan["avatar_names"]),
        art_meta=art_meta,
    )
    log.info(
        "painted deck_art for %s (%s) in group %s (qc_score=%s attempts=%s)",
        card.label,
        card.title,
        group_id,
        qc_meta.get("score", "n/a"),
        qc_meta.get("attempts", 1),
    )
    return True


async def check_warming_decks(service: Any, group_id: str, *, now: datetime | None = None) -> list[Deck]:
    """Promote any `warming` deck whose pending art jobs are all finished -> `open`, and announce it."""
    opened: list[Deck] = []
    now_dt = now or datetime.now(timezone.utc)
    now_iso = now_dt.isoformat()
    for deck in service.store.decks(group_id, include_warming=True):
        if deck.status != DECK_STATUS_WARMING:
            continue
        if service.store.pending_deck_art_count(group_id, deck.deck_id) > 0:
            continue
        cards = service.store.cards(group_id, deck_id=deck.deck_id)
        if not cards:
            continue
        make_def = bool((deck.caps or {}).get("make_default", True))
        ttl_days = int((deck.caps or {}).get("ttl_days") or 0)
        if ttl_days <= 0 and deck.source == "organic":
            ttl_days = ORGANIC_DECK_TTL_DAYS
        exp_iso = (now_dt + timedelta(days=ttl_days)).isoformat() if ttl_days > 0 else ""
        updated = service.store.set_deck_status(
            group_id,
            deck.deck_id,
            DECK_STATUS_OPEN,
            now=now_iso,
            make_default=make_def,
            expires_at=exp_iso,
        )
        if updated is None:
            continue
        opened.append(updated)
        if not updated.announced:
            service.store.mark_deck_announced(group_id, updated.deck_id)
            # Render the highest-rarity card in this deck as launch showcase
            rarity_rank = {"UR": 3, "SSR": 2, "SR": 1, "R": 0}
            showcase = max(cards, key=lambda c: (rarity_rank.get(c.rarity, 0), bool(c.art)))
            rel = await service._render_card_to_home(showcase, None, prefix="deck_open")
            st_meta = deck_style_meta(updated, STYLE_CATALOG)
            ttl_line = f" | 限时开放 {ttl_days} 天" if ttl_days > 0 else ""
            await service._notify_webhook(
                group_id=group_id,
                content=(
                    f"新主题卡组《{updated.name}》全部画完、正式开池啦！\n"
                    f"主题：{updated.theme or updated.subtitle}\n"
                    f"设计风格：{st_meta['name']} | 共收录 {len(cards)} 张群友主题卡{ttl_line}\n"
                    f"示例卡：{showcase.label} {showcase.rarity} 「{showcase.title}」\n"
                    f"示例图路径：{rel}\n"
                    f"请用 send_message(channel=\"qq:group:{group_id}\", images=[\"{rel}\"]) "
                    f"兴冲冲地发群公告，告诉大家发 /抽卡 就有机会抽到新卡，发 /卡组 看最新概率图或 /图鉴 {updated.slug} 预览整套卡组！"
                ),
            )
    if opened:
        enforce_organic_deck_lifecycle(service, group_id, now=now_dt)
    return opened


async def organic_deck_beat(
    service: Any,
    group_id: str,
    *,
    now: datetime,
    cooldown_days: int = 14,
    autonomous: bool = False,
) -> bool:
    """Periodically inspect group chatter + jargons so daily themed decks emerge organically.

    Enforces 15-day active lifetime and max 3 concurrent `source='organic'` decks (master-curated decks exempt).
    """
    enforce_organic_deck_lifecycle(service, group_id, now=now)

    settings = service.store.group_settings(group_id)
    if settings.last_organic_at:
        try:
            prev = datetime.fromisoformat(settings.last_organic_at.replace("Z", "+00:00"))
            if prev.tzinfo is None:
                prev = prev.replace(tzinfo=timezone.utc)
            if (now - prev) < timedelta(days=cooldown_days):
                return False
        except ValueError:
            pass

    all_decks = service.store.decks(group_id, include_warming=True)
    # Wait if another deck is currently warming up art jobs
    if any(d.status == DECK_STATUS_WARMING for d in all_decks):
        return False

    opted = service.store.opted_out(group_id)
    digest = gather_topic_digest(
        service.state_db,
        group_id,
        now,
        days=21,
        opted_out=opted,
        portraits_dir=service.portraits_dir,
        config_path=service.config_path,
        state_dsn=service.state_dsn,
    )
    if digest.get("active_count", 0) < 4 or not (digest.get("bursts") or digest.get("jargons")):
        return False

    service.store.set_last_organic_at(group_id, now.isoformat())

    if service.webhook_url and not autonomous:
        db_styles = service.store.list_card_styles(group_id, include_archived=False)
        existing_str = "、".join(
            f"《{d.name}》({d.style}/{deck_style_meta(d, STYLE_CATALOG)['name']})" for d in all_decks
        ) or "暂无"
        db_styles_str = " / ".join(f"{cs.name}({cs.layout})" for cs in db_styles) or "暂无"
        styles_str = " / ".join(f"{k}({v['name']})" for k, v in STYLE_CATALOG.items()) + " / custom(自定义HTML模板)"
        await service._notify_webhook(
            group_id=group_id,
            content=(
                f"【图鉴自然生长灵感巡检 · 群 {group_id}】\n"
                "距离上次本群日常主题卡组已经过去一阵子啦，下面整理了近三周群里的活跃群友、黑话和热闹片段。\n"
                f"已有卡组：{existing_str}\n"
                f"数据库已存在样式（新卡组严禁雷同，必须从群里长出全新风格）：{db_styles_str}\n"
                f"可用底座结构：{styles_str}（系统不预设非静态套版，可传 style_name + style_spec + 可选 custom_css/html_template，持久化写入数据库 card_styles）\n\n"
                f"{format_topic_digest(digest)}\n\n"
                "请你以群友图鉴主编的身份判断：最近群里是不是自然长出了一个鲜明、有梗、至少涉及 4 位以上群友的共同记忆？\n"
                "- 如果值得做：调用 gacha(action=\"deck_create\", name=..., subtitle=..., theme=..., style=..., style_name=..., style_spec={bg_primary, bg_secondary, accent, accent_secondary, frame_material, texture, emblem}, art_style=..., custom_css=..., html_template=..., cards=[...]) "
                "亲自策划一套 8–12 张的精品主题卡组（原创配色、边框材质、纹理、印记与统一画风，所有样式参数会自动入库），不用立刻在群里剧透，等后台画完会自动叫你宣布开池！\n"
                "- 如果最近只是零散闲聊或与已有卡组雷同：直接结束本轮，什么也别发（宁缺毋滥）。"
            ),
        )
        return True

    # Standalone autonomous fallback via AMKR
    plan = await plan_deck_via_llm(service, group_id, now=now, target_cards=10, days=21)
    if not plan or plan.get("worthy") is not True:
        return False
    deck, msg = await create_and_warm_deck(
        service,
        group_id,
        now=now,
        name=str(plan.get("name") or "群聊新梗集"),
        subtitle=str(plan.get("subtitle") or ""),
        theme=str(plan.get("theme") or ""),
        slug=str(plan.get("slug") or ""),
        style=str(plan.get("style") or "auto"),
        style_name=str(plan.get("style_name") or ""),
        style_spec=plan.get("style_spec") if isinstance(plan.get("style_spec"), dict) else None,
        art_style=str(plan.get("art_style") or ""),
        custom_css=str(plan.get("custom_css") or ""),
        html_template=str(plan.get("html_template") or ""),
        source="organic",
        specs=plan.get("cards") or [],
        make_default=True,
    )
    if deck:
        log.info("autonomous organic deck created in group %s: %s", group_id, msg)
        return True
    return False
