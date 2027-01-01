"""Public V2 rendering facade: routes legacy S0 cards to original Pillow renderer,
and V2 deck cards / collections / deck browser to the 2x Retina Playwright HTML/CSS engine
(with automatic Pillow fallback when Chromium is unavailable)."""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any

from ..rules import PoolOdds
from ..store import Card, Deck, Owned
from ..visual import render_card, render_collection, render_help
from .bespoke import (
    ACTIVE_LAYOUTS,
    FRAME_MATERIALS,
    TEXTURE_URIS,
    deck_style_meta,
    extract_hue,
    resolve_art_canvas,
    resolve_deck_style_config,
)
from .browser import get_renderer, shutdown_renderer
from .themes import (
    STYLE_CATALOG,
    build_card_html,
    build_collection_html,
    build_decks_html,
    build_help_html,
    build_pool_html,
)
from .treemap import squarify

__all__ = [
    "STYLE_CATALOG",
    "ACTIVE_LAYOUTS",
    "FRAME_MATERIALS",
    "TEXTURE_URIS",
    "deck_style_meta",
    "extract_hue",
    "resolve_art_canvas",
    "resolve_deck_style_config",
    "build_pool_html",
    "squarify",
    "render_card_v2",
    "render_collection_v2",
    "render_decks_v2",
    "render_pool_v2",
    "render_help_v2",
    "render_help",
    "get_renderer",
    "shutdown_renderer",
]


async def render_card_v2(
    card: Card,
    *,
    deck: Deck | None = None,
    deck_total: int = 0,
    persona_name: str = "月白",
    stars: int = 1,
    extra_notes: list[str] | None = None,
    art: bytes | None = None,
    portrait: bytes | None = None,
    avatar: bytes | None = None,
    avatar_b: bytes | None = None,
    fans: str = "",
    cache_dir: Path | None = None,
) -> bytes:
    """Render a card PNG.

    - Cards in archived legacy S0 (`deck.style == 'legacy_classic'`) keep the exact original V1 Pillow card face.
    - All V2 deck cards render via the deck's HTML/CSS design archetype (falling back to Pillow if headless browser unavailable).
    """
    if deck is not None and deck.style == "legacy_classic":
        return await asyncio.to_thread(
            render_card,
            card,
            avatar=avatar,
            persona_name=persona_name,
            stars=stars,
            extra_notes=extra_notes,
            art=art,
            fans=fans,
        )

    html_doc = build_card_html(
        card,
        deck=deck,
        deck_total=deck_total,
        persona_name=persona_name,
        stars=stars,
        extra_notes=extra_notes,
        art=art,
        portrait=portrait,
        avatar=avatar,
        avatar_b=avatar_b,
        fans=fans,
    )
    style_hash = hashlib.sha1(
        json.dumps(
            {
                "sid": deck.style_id if deck else "",
                "st": deck.style if deck else "",
                "cfg": deck.style_config if deck else {},
                "ovr": getattr(card, "style_override", None) or {},
            },
            ensure_ascii=False,
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()[:12]
    png = await get_renderer().render_html(
        html_doc,
        width=540,
        min_height=810,
        scale=2,
        omit_background=True,
        cache_dir=cache_dir,
        cache_tag=f"card_v2_db4:{card.card_id}:{stars}:{style_hash}",
    )
    if png:
        return png

    return await asyncio.to_thread(
        render_card,
        card,
        avatar=avatar,
        persona_name=persona_name,
        stars=stars,
        extra_notes=extra_notes,
        art=art or portrait,
        fans=fans,
    )


async def render_collection_v2(
    *,
    owner_name: str,
    owned: list[Owned],
    pool: list[Card],
    persona_name: str,
    deck: Deck | None = None,
    badges: list[str] | None = None,
    page: int = 1,
    total_pages: int = 1,
    total_got: int | None = None,
    total_in_deck: int | None = None,
    title_override: str = "",
    subtitle_override: str = "",
    deck_names_by_id: dict[str, str] | None = None,
    upgradable_ids: set[str] | None = None,
    awakenable_ids: set[str] | None = None,
    footer_hint: str = "",
    card_thumbs: dict[str, dict[str, bytes]] | None = None,
    binder_tabs: list[tuple[str, bool]] | None = None,
    cache_dir: Path | None = None,
) -> bytes:
    html_doc = build_collection_html(
        owner_name=owner_name,
        owned=owned,
        pool=pool,
        persona_name=persona_name,
        deck=deck,
        badges=badges,
        page=page,
        total_pages=total_pages,
        total_got=total_got,
        total_in_deck=total_in_deck,
        title_override=title_override,
        subtitle_override=subtitle_override,
        deck_names_by_id=deck_names_by_id,
        upgradable_ids=upgradable_ids,
        awakenable_ids=awakenable_ids,
        footer_hint=footer_hint,
        card_thumbs=card_thumbs,
        binder_tabs=binder_tabs,
    )
    have_sig = [
        (it.card.card_id, it.copies, it.stars, len(it.notes or ()), it.card.art)
        for it in owned
        if any(c.card_id == it.card.card_id for c in pool)
    ]
    thumbs_sig = [
        (
            k,
            sorted(
                (tk, hashlib.sha1(tb).hexdigest()[:8] if isinstance(tb, (bytes, bytearray)) else "")
                for tk, tb in v.items()
            ),
        )
        for k, v in sorted((card_thumbs or {}).items())
    ]
    col_hash = hashlib.sha1(
        json.dumps(
            {
                "deck": deck.deck_id if deck else "all",
                "style": deck.style if deck else "",
                "cfg": deck.style_config if deck else {},
                "page": page,
                "pages": total_pages,
                "got": total_got,
                "tot": total_in_deck,
                "title": title_override,
                "sub": subtitle_override,
                "pool": [c.card_id for c in pool],
                "have": have_sig,
                "thumbs": thumbs_sig,
                "up": sorted(upgradable_ids or ()),
                "aw": sorted(awakenable_ids or ()),
                "tabs": binder_tabs or [],
            },
            ensure_ascii=False,
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()[:14]
    png = await get_renderer().render_html(
        html_doc,
        width=1520,
        min_height=880,
        scale=2,
        omit_background=False,
        image_format="jpeg",
        jpeg_quality=91,
        cache_dir=cache_dir,
        cache_tag=f"col_binder_v6:{col_hash}",
    )
    if png:
        return png

    fallback_owner = f"{owner_name} ({page}/{total_pages})" if total_pages > 1 else owner_name
    return await asyncio.to_thread(
        render_collection,
        owner_name=fallback_owner,
        owned=owned,
        pool=pool,
        persona_name=persona_name,
        badges=badges,
    )


async def render_decks_v2(
    *,
    owner_name: str,
    deck_rows: list[dict[str, Any]],
    active_deck_id: str = "",
    persona_name: str,
    scope: str = "open",
    hidden_closed_count: int = 0,
    page: int = 1,
    total_pages: int = 1,
    now: Any = None,
    cache_dir: Path | None = None,
) -> bytes | None:
    html_doc = build_decks_html(
        owner_name=owner_name,
        deck_rows=deck_rows,
        active_deck_id=active_deck_id,
        persona_name=persona_name,
        scope=scope,
        hidden_closed_count=hidden_closed_count,
        page=page,
        total_pages=total_pages,
        now=now,
    )
    prob_sig = ",".join(f"{r['deck'].deck_id}:{r.get('prob') or 0:.3f}" for r in deck_rows)
    return await get_renderer().render_html(
        html_doc,
        width=780,
        min_height=420,
        scale=2,
        omit_background=False,
        image_format="jpeg",
        jpeg_quality=91,
        cache_dir=cache_dir,
        cache_tag=f"decks_v2:{scope}:{page}:{len(deck_rows)}:{hidden_closed_count}:{prob_sig}",
    )


async def render_pool_v2(
    *,
    owner_name: str,
    pool_odds: PoolOdds,
    owned_counts_by_deck: dict[str, tuple[int, int]],
    persona_name: str,
    pity_at: int = 40,
    hidden_closed_count: int = 0,
    now: Any = None,
    cache_dir: Path | None = None,
) -> bytes | None:
    """Render `/卡组` unified open-pool nested-square ('方格套方格') probability poster at 2x Retina."""
    html_doc = build_pool_html(
        owner_name=owner_name,
        pool_odds=pool_odds,
        owned_counts_by_deck=owned_counts_by_deck,
        persona_name=persona_name,
        pity_at=pity_at,
        hidden_closed_count=hidden_closed_count,
        now=now,
    )
    sig = "|".join(
        f"{e.deck.deck_id}:{e.deck_prob:.4f}:{e.total_cards}:{owned_counts_by_deck.get(e.deck.deck_id, (0, 0))}:{e.custom_rarity_rates}"
        for e in pool_odds.entries
    )
    return await get_renderer().render_html(
        html_doc,
        width=920,
        min_height=520,
        scale=2,
        omit_background=False,
        image_format="jpeg",
        jpeg_quality=91,
        cache_dir=cache_dir,
        cache_tag=f"pool_treemap_v2:{owner_name[:10]}:{hidden_closed_count}:{sig}",
    )


async def render_help_v2(
    sections: list[tuple[str, list[tuple[str, str]]]],
    *,
    persona_name: str = "月白",
    facts: list[str] | None = None,
    regen_hours: int = 6,
    regen_max: int = 3,
    daily_chat_max: int = 5,
    bot_interact_max: int = 5,
    pity_at: int = 40,
    organic_ttl_days: int = 15,
    max_organic_decks: int = 3,
    active_decks: list[Any] | None = None,
    now: Any = None,
    cache_dir: Path | None = None,
) -> bytes:
    """Render the V2 2x Retina collector-handbook help poster, with Pillow fallback when Chromium unavailable."""
    html_doc = build_help_html(
        persona_name=persona_name,
        regen_hours=regen_hours,
        regen_max=regen_max,
        daily_chat_max=daily_chat_max,
        bot_interact_max=bot_interact_max,
        pity_at=pity_at,
        organic_ttl_days=organic_ttl_days,
        max_organic_decks=max_organic_decks,
        active_decks=active_decks,
        now=now,
    )
    pool_sig = ",".join(
        f"{d.deck_id}:{d.style}:{(d.style_config or {}).get('style_name','')}:{d.days_left(now) if now else ''}"
        if isinstance(d, Deck)
        else str(d.get("name") or "")
        for d in (active_decks or [])
    )
    png = await get_renderer().render_html(
        html_doc,
        width=880,
        min_height=960,
        scale=2,
        omit_background=True,
        cache_dir=cache_dir,
        cache_tag=f"help_v2:{persona_name}:{regen_hours}:{regen_max}:{daily_chat_max}:{bot_interact_max}:{pity_at}:{organic_ttl_days}:{max_organic_decks}:{pool_sig}",
    )
    if png:
        return png
    return await asyncio.to_thread(
        render_help,
        sections,
        persona_name=persona_name,
        facts=list(facts or []),
    )
