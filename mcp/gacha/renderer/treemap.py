"""Nested-squares ("方格套方格") Squarified Treemap probability poster for `/卡组` (unified open pool).

Each open deck occupies an outer tile sized proportionally to its draw probability `P(deck)` and styled
with that deck's own theme colors (background gradient, accent border, surface texture, and light/dark ink).
Inside each deck tile, nested sub-squares display the conditional in-deck rarity probabilities (`R/SR/SSR/UR`),
joint overall draw probabilities, and available card counts — using perceptual scaling for small-tile legibility
while always displaying exact true probabilities.
"""

from __future__ import annotations

import html
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from ..rules import RARITIES, PoolOdds, R, SR, SSR, UR
from ..store import DECK_STATUS_OPEN, Deck
from .bespoke import (
    TEXTURE_URIS,
    _ensure_accent_contrast,
    _ensure_surface_luminance,
    _hex_rgba,
    _mix_hex,
    _rel_luminance,
    deck_style_meta,
)

# Per-archetype fallback surface colors when a deck uses a built-in style without explicit bg_primary
_ARCHETYPE_SURFACES: dict[str, dict[str, Any]] = {
    "starlight": {
        "bg1": "#0b1128",
        "bg2": "#192858",
        "accent": "#f2c86b",
        "accent2": "#93c5fd",
        "is_light": False,
        "texture": "linen",
    },
    "cyber_terminal": {
        "bg1": "#070f1f",
        "bg2": "#102847",
        "accent": "#22d3ee",
        "accent2": "#c084fc",
        "is_light": False,
        "texture": "grid",
    },
    "polaroid_zine": {
        "bg1": "#fbf5e8",
        "bg2": "#ecdcc0",
        "accent": "#c85b32",
        "accent2": "#3f7d69",
        "is_light": True,
        "texture": "dots",
    },
    "festive_seal": {
        "bg1": "#680e18",
        "bg2": "#3a060d",
        "accent": "#f5cf73",
        "accent2": "#ff9e78",
        "is_light": False,
        "texture": "waves",
    },
    "magazine_full": {
        "bg1": "#171226",
        "bg2": "#341e47",
        "accent": "#ff7eb6",
        "accent2": "#93c5fd",
        "is_light": False,
        "texture": "diagonal",
    },
    "museum_relic": {
        "bg1": "#0a221d",
        "bg2": "#164037",
        "accent": "#d9b56c",
        "accent2": "#6ee7b7",
        "is_light": False,
        "texture": "linen",
    },
}

_RARITY_STYLE_DARK: dict[str, dict[str, str]] = {
    R: {
        "code": "R",
        "color": "#9ec8f2",
        "border": "rgba(158,200,242,0.52)",
        "bg": "linear-gradient(155deg, rgba(158,200,242,0.16), rgba(9,15,34,0.68))",
    },
    SR: {
        "code": "★ SR",
        "color": "#c9a8ff",
        "border": "rgba(197,163,255,0.58)",
        "bg": "linear-gradient(145deg, rgba(197,163,255,0.22), rgba(14,15,40,0.68))",
    },
    SSR: {
        "code": "✦ SSR",
        "color": "#f6d379",
        "border": "rgba(245,207,115,0.68)",
        "bg": "linear-gradient(140deg, rgba(245,207,115,0.26), rgba(32,20,8,0.68))",
    },
    UR: {
        "code": "❖ UR",
        "color": "#ff9ec7",
        "border": "rgba(255,155,194,0.75)",
        "bg": "linear-gradient(135deg, rgba(255,155,194,0.28), rgba(167,139,250,0.20) 50%, rgba(103,232,249,0.22))",
    },
}

_RARITY_STYLE_LIGHT: dict[str, dict[str, str]] = {
    R: {
        "code": "R",
        "color": "#1d4f8a",
        "border": "rgba(29,79,138,0.42)",
        "bg": "linear-gradient(155deg, rgba(29,79,138,0.11), rgba(255,255,255,0.76))",
    },
    SR: {
        "code": "★ SR",
        "color": "#6b2db8",
        "border": "rgba(107,45,184,0.44)",
        "bg": "linear-gradient(145deg, rgba(107,45,184,0.13), rgba(255,255,255,0.78))",
    },
    SSR: {
        "code": "✦ SSR",
        "color": "#9c5708",
        "border": "rgba(180,104,14,0.52)",
        "bg": "linear-gradient(140deg, rgba(217,140,30,0.20), rgba(255,252,240,0.84))",
    },
    UR: {
        "code": "❖ UR",
        "color": "#b0185a",
        "border": "rgba(190,24,93,0.55)",
        "bg": "linear-gradient(135deg, rgba(236,72,153,0.18), rgba(139,92,246,0.12) 55%, rgba(255,255,255,0.84))",
    },
}


@dataclass(frozen=True, slots=True)
class Rect:
    x: float
    y: float
    w: float
    h: float


def _esc(text: Any) -> str:
    return html.escape(str(text or "").strip(), quote=True)


def _fmt_pct(prob: float) -> str:
    p = max(0.0, float(prob)) * 100.0
    if p >= 99.95:
        return "100%"
    if p >= 10.0:
        return f"{p:.1f}%"
    if p >= 1.0:
        return f"{p:.1f}%"
    return f"{p:.2f}%"


def _worst_aspect(row_areas: list[float], side: float) -> float:
    if not row_areas or side <= 0:
        return float("inf")
    s = sum(row_areas)
    if s <= 0:
        return float("inf")
    hi = max(row_areas)
    lo = min(row_areas)
    s2 = s * s
    side2 = side * side
    return max((side2 * hi) / s2, s2 / (side2 * lo))


def squarify(weights: list[float], x: float, y: float, w: float, h: float) -> list[Rect]:
    """Bruls-Huizing-van Wijk squarified treemap layout preserving input item indices."""
    n = len(weights)
    if n == 0 or w <= 0 or h <= 0:
        return []
    indexed = sorted(
        [(idx, max(1e-6, float(val))) for idx, val in enumerate(weights)],
        key=lambda t: t[1],
        reverse=True,
    )
    total_w = sum(val for _, val in indexed)
    total_area = w * h
    scaled = [(idx, (val / total_w) * total_area) for idx, val in indexed]

    rects: dict[int, Rect] = {}
    rx, ry, rw, rh = float(x), float(y), float(w), float(h)
    remaining = list(scaled)

    while remaining:
        if len(remaining) == 1:
            idx, _ = remaining.pop(0)
            rects[idx] = Rect(rx, ry, rw, rh)
            break

        short_side = min(rw, rh)
        row: list[tuple[int, float]] = [remaining.pop(0)]
        row_areas = [row[0][1]]

        while remaining:
            nxt = remaining[0]
            cand_areas = row_areas + [nxt[1]]
            if _worst_aspect(cand_areas, short_side) <= _worst_aspect(row_areas, short_side):
                row.append(remaining.pop(0))
                row_areas = cand_areas
            else:
                break

        row_sum = sum(row_areas)
        horizontal = rw >= rh
        if horizontal:
            strip_w = row_sum / rh if rh > 0 else 0.0
            cy = ry
            for idx, area in row:
                ch = area / strip_w if strip_w > 0 else 0.0
                rects[idx] = Rect(rx, cy, strip_w, ch)
                cy += ch
            rx += strip_w
            rw = max(0.0, rw - strip_w)
        else:
            strip_h = row_sum / rw if rw > 0 else 0.0
            cx = rx
            for idx, area in row:
                cw = area / strip_h if strip_h > 0 else 0.0
                rects[idx] = Rect(cx, ry, cw, strip_h)
                cx += cw
            ry += strip_h
            rh = max(0.0, rh - strip_h)

    return [rects[i] for i in range(n)]


def _deck_surface(deck: Deck, style_catalog: dict[str, dict[str, str]]) -> dict[str, Any]:
    meta = deck_style_meta(deck, style_catalog)
    cfg = deck.style_config or {}
    base = _ARCHETYPE_SURFACES.get(deck.style, _ARCHETYPE_SURFACES["starlight"])
    raw_bg1 = str(cfg.get("bg_primary") or "").strip()
    if "is_light" in cfg:
        is_light = bool(cfg.get("is_light"))
    elif raw_bg1:
        is_light = _rel_luminance(raw_bg1) >= 0.45
    else:
        is_light = bool(base["is_light"])
    bg1 = _ensure_surface_luminance(raw_bg1 or base["bg1"], is_light=is_light)
    bg2 = _ensure_surface_luminance(str(cfg.get("bg_secondary") or base["bg2"]), is_light=is_light)
    raw_acc = str(cfg.get("accent") or meta.get("accent") or base["accent"])
    accent = _ensure_accent_contrast(raw_acc, bg1, is_light=is_light)
    accent2 = str(cfg.get("accent_secondary") or base["accent2"])
    tex_key = str(cfg.get("texture") or base["texture"])
    tex_uri, tex_size = TEXTURE_URIS.get(tex_key, TEXTURE_URIS["linen"])
    return {
        "style_name": meta["name"],
        "bg1": bg1,
        "bg2": bg2,
        "accent": accent,
        "accent2": accent2,
        "is_light": is_light,
        "emblem": str(meta.get("emblem") or ""),
        "tex_uri": tex_uri,
        "tex_size": tex_size,
    }


def _lifecycle_pill(deck: Deck, now_dt: datetime) -> tuple[str, str]:
    if deck.status == DECK_STATUS_OPEN:
        rem = deck.days_left(now_dt)
        if deck.kind == "core":
            if deck.slug == "bots":
                return "常驻 BOT", "lt-bot"
            if deck.slug == "liaozhai":
                return "常驻志异", "lt-lz"
            return "常驻 R池", "lt-core"
        if rem is not None:
            return f"剩 {rem} 天", "lt-timed"
        if deck.source == "curated":
            return "限定主题", "lt-cur"
        return "开放中", "lt-open"
    return "开放中", "lt-open"


def build_pool_treemap_html(
    *,
    owner_name: str,
    pool_odds: PoolOdds,
    owned_counts_by_deck: dict[str, tuple[int, int]],
    persona_name: str,
    style_catalog: dict[str, dict[str, str]],
    font_faces_css: str,
    grain_uri: str,
    linen_uri: str,
    pity_at: int = 40,
    hidden_closed_count: int = 0,
    now: datetime | None = None,
) -> str:
    """Render `/卡组` unified open pool as a 2x Retina tactile nested-square ("方格套方格") probability poster."""
    now_dt = now or datetime.now(timezone.utc)
    entries = list(pool_odds.entries)
    n_decks = len(entries)

    canvas_w = 812.0
    if n_decks <= 2:
        canvas_h = 370.0
    elif n_decks <= 4:
        canvas_h = 490.0
    elif n_decks == 5:
        canvas_h = 560.0
    elif n_decks == 6:
        canvas_h = 620.0
    else:
        canvas_h = 680.0

    # Gentle perceptual weighting for outer deck boxes so smaller decks (e.g. 5-10% alongside an 80% hero deck) remain legible
    outer_weights = [max(0.135, e.deck_prob ** 0.76) for e in entries]
    outer_rects = squarify(outer_weights, 0.0, 0.0, canvas_w, canvas_h)
    outer_gap = 8.0
    inner_gap = 5.0

    deck_blocks_html: list[str] = []
    deck_surface_css: list[str] = []
    for d_idx, (entry, orect) in enumerate(zip(entries, outer_rects)):
        d = entry.deck
        surf = _deck_surface(d, style_catalog)
        is_light = surf["is_light"]
        dx = orect.x + outer_gap / 2.0
        dy = orect.y + outer_gap / 2.0
        dw = max(40.0, orect.w - outer_gap)
        dh = max(40.0, orect.h - outer_gap)

        got, vis_total = owned_counts_by_deck.get(d.deck_id, (0, entry.total_cards))
        life_lbl, life_cls = _lifecycle_pill(d, now_dt)
        emblem = surf["emblem"]
        name_txt = f"{emblem} {d.name}" if emblem and emblem not in d.name else d.name

        # Header height adapts slightly to box width
        compact_hdr = dw < 255.0 or dh < 185.0
        hdr_h = 48.0 if compact_hdr else 54.0
        pad_x = 9.0 if compact_hdr else 11.0
        pad_top = 8.0 if compact_hdr else 9.0
        pad_bot = 8.0 if compact_hdr else 10.0

        inner_w = max(20.0, dw - pad_x * 2.0)
        inner_h = max(20.0, dh - hdr_h - pad_top - pad_bot)

        # Nested rarity squares inside this deck box
        present_rars = [r for r in RARITIES if entry.in_deck_rates.get(r, 0.0) > 0 and entry.card_counts.get(r, 0) > 0]
        if len(present_rars) == 1:
            rar_weights = [1.0]
        elif inner_w < 265.0:
            # Narrow secondary deck box: soften contrast slightly so small SSR/UR slices keep legible width
            rar_weights = [max(0.24, entry.in_deck_rates[r] ** 0.50) for r in present_rars]
        else:
            # Perceptual floor so 2% UR nested square stays cleanly readable while preserving R > SR > SSR > UR
            rar_weights = [max(0.115, entry.in_deck_rates[r] ** 0.60) for r in present_rars]
        rar_rects = squarify(rar_weights, 0.0, 0.0, inner_w, inner_h)

        rar_palette = _RARITY_STYLE_LIGHT if is_light else _RARITY_STYLE_DARK
        sub_tiles_html: list[str] = []
        for rar, rrect in zip(present_rars, rar_rects):
            rx = rrect.x + (inner_gap / 2.0 if len(present_rars) > 1 else 0.0)
            ry = rrect.y + (inner_gap / 2.0 if len(present_rars) > 1 else 0.0)
            rw = max(18.0, rrect.w - (inner_gap if len(present_rars) > 1 else 0.0))
            rh = max(18.0, rrect.h - (inner_gap if len(present_rars) > 1 else 0.0))
            rp = rar_palette[rar]
            in_pct = _fmt_pct(entry.in_deck_rates[rar])
            joint_pct = _fmt_pct(entry.joint_rates[rar])
            cnt = entry.card_counts[rar]

            if rw >= 140.0 and rh >= 82.0:
                body = (
                    f'<div class="rt-top"><span class="rt-code" style="color:{rp["color"]}">{rp["code"]}</span>'
                    f'<span class="rt-cnt">{cnt}张</span></div>'
                    f'<div class="rt-pct lg" style="color:{rp["color"]}">{in_pct}</div>'
                    f'<div class="rt-joint">占大池 {joint_pct}</div>'
                )
                sz_cls = "sz-lg"
            elif rw >= 94.0 and rh >= 58.0:
                body = (
                    f'<div class="rt-top"><span class="rt-code" style="color:{rp["color"]}">{rp["code"]}</span>'
                    f'<span class="rt-cnt">{cnt}张</span></div>'
                    f'<div class="rt-pct md" style="color:{rp["color"]}">{in_pct}</div>'
                    f'<div class="rt-joint">总 {joint_pct}</div>'
                )
                sz_cls = "sz-md"
            elif rw >= 52.0 and rh >= 58.0:
                # Tall-narrow tile (e.g. small UR/SSR column): stack cleanly vertically with generous side margins
                body = (
                    f'<div class="rt-code sm" style="color:{rp["color"]}">{rar}</div>'
                    f'<div class="rt-pct sm" style="color:{rp["color"]}">{in_pct}</div>'
                    f'<div class="rt-joint xs">总 {joint_pct}</div>'
                )
                sz_cls = "sz-tall"
            elif rw < 52.0 and rh >= 52.0:
                # Ultra-narrow tall tile inside a squeezed secondary deck: keep code + rate crisp with zero clipping
                body = (
                    f'<div class="rt-code xxs" style="color:{rp["color"]}">{rar}</div>'
                    f'<div class="rt-pct xxs" style="color:{rp["color"]}">{in_pct}</div>'
                )
                sz_cls = "sz-xtall"
            elif rw >= 68.0 and rh >= 40.0:
                body = (
                    f'<div class="rt-inline"><span class="rt-code sm" style="color:{rp["color"]}">{rar}</span>'
                    f'<span class="rt-pct sm" style="color:{rp["color"]}">{in_pct}</span></div>'
                    f'<div class="rt-joint xs">总 {joint_pct}</div>'
                )
                sz_cls = "sz-sm"
            else:
                body = (
                    f'<div class="rt-inline"><span class="rt-code xs" style="color:{rp["color"]}">{rar}</span>'
                    f'<span class="rt-pct xs" style="color:{rp["color"]}">{in_pct}</span></div>'
                )
                sz_cls = "sz-xs"

            sub_tiles_html.append(
                f'<div class="rar-tile {sz_cls}" '
                f'style="left:{rx:.1f}px;top:{ry:.1f}px;width:{rw:.1f}px;height:{rh:.1f}px;'
                f'background:{rp["bg"]};border-color:{rp["border"]};">'
                f"{body}</div>"
            )

        custom_badge = '<span class="cust-dot">定制出率</span>' if entry.custom_rarity_rates else ""
        sp_badge = '<span class="sp-dot">首抽必得 SP</span>' if entry.has_personal_sp else ""
        tile_bg = (
            f'url("{surf["tex_uri"]}"), '
            f'radial-gradient(circle at 86% 14%, {_hex_rgba(surf["accent"], 0.22 if not is_light else 0.14)}, transparent 54%), '
            f'linear-gradient(155deg, {surf["bg1"]} 0%, {surf["bg2"]} 100%)'
        )
        border_col = _hex_rgba(surf["accent"], 0.88 if not is_light else 0.78)
        glow_col = _hex_rgba(surf["accent"], 0.26 if not is_light else 0.16)
        mode_cls = "dk-light" if is_light else "dk-dark"
        compact_cls = "dk-compact" if compact_hdr else ""
        prob_col = surf["accent"] if not is_light else _mix_hex(surf["accent"], "#1d140c", 0.28)
        inner_hi = 0.22 if not is_light else 0.78

        # Emit per-deck theme surface into <style> (avoids inline HTML double-quote collision with SVG data URIs)
        deck_surface_css.append(
            f".deck-box.dk-i-{d_idx} {{"
            f"background:{tile_bg};"
            f"background-size:{surf['tex_size']},auto,auto;"
            f"border-color:{border_col};"
            f"box-shadow:inset 0 1px 0 rgba(255,255,255,{inner_hi}),0 5px 14px rgba(0,0,0,0.34),0 0 0 1px {glow_col};"
            f"padding:{pad_top:.0f}px {pad_x:.0f}px {pad_bot:.0f}px;"
            "}"
        )

        deck_blocks_html.append(
            f'<div class="deck-box dk-i-{d_idx} {mode_cls} {compact_cls}" '
            f'style="left:{dx:.1f}px;top:{dy:.1f}px;width:{dw:.1f}px;height:{dh:.1f}px;">'
            f'<div class="dk-hdr" style="height:{hdr_h:.0f}px;">'
            f'<div class="dk-hdr-row1">'
            f'<span class="dk-nm">{_esc(name_txt)}</span>'
            f'<span class="dk-prob" style="color:{prob_col}">{_fmt_pct(entry.deck_prob)}</span>'
            f"</div>"
            f'<div class="dk-hdr-row2">'
            f'<span class="dk-meta-l"><span class="ltag {life_cls}">{_esc(life_lbl)}</span>{sp_badge}{custom_badge}</span>'
            f'<span class="dk-coll">已收 {got}/{vis_total}</span>'
            f"</div>"
            f"</div>"
            f'<div class="rar-stage" style="width:{inner_w:.1f}px;height:{inner_h:.1f}px;">'
            f'{"".join(sub_tiles_html)}'
            f"</div>"
            f"</div>"
        )

    # Bottom effective rarity breakdown pills across the entire unified pool
    eff_pills: list[str] = []
    for r in RARITIES:
        p_val = pool_odds.effective_rarity_totals.get(r, 0.0)
        rp = _RARITY_STYLE_DARK[r]
        eff_pills.append(
            f'<span class="eff-pill" style="border-color:{rp["border"]}">'
            f'<span class="ep-code" style="color:{rp["color"]}">{rp["code"]}</span>'
            f'<span class="ep-val">{_fmt_pct(p_val)}</span>'
            f"</span>"
        )

    empty_note = ""
    if pool_odds.empty_decks:
        names = "、".join(f"《{d.name}》" for d in pool_odds.empty_decks[:3])
        empty_note = f'<div class="empty-note">注：{names} 暂未铸出可抽卡，待后台铸卡后自动加入概率分配</div>'

    closed_note = (
        f'另有 <b>{hidden_closed_count}</b> 套已封箱 / 绝版典藏卡组 · 发 <span class="icmd">/卡组 全部</span> 翻看'
        if hidden_closed_count > 0
        else "全部开放卡池统一抽取 · 发 <span class=\"icmd\">/图鉴 &lt;卡组名&gt;</span> 查看各卡组明细"
    )

    css = f"""
    {font_faces_css}
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    html, body {{
      width: 920px; background: #0b1020;
      -webkit-font-smoothing: antialiased;
      font-family: 'GachaWenKai', 'WenQuanYi Zen Hei', 'Noto Color Emoji', sans-serif;
    }}
    #card-root {{
      width: 920px; padding: 18px 24px 30px;
      background: radial-gradient(ellipse at 50% 40%, #141c34 0%, #0b1020 74%, #080c18 100%);
    }}
    .poster-slab {{
      width: 872px; border-radius: 24px; padding: 10px; position: relative; overflow: hidden;
      background: linear-gradient(145deg, #5d451c 0%, #d8b25c 24%, #fff1c2 44%, #8d6824 68%, #ebd089 88%, #473312 100%);
      box-shadow: 0 4px 0 #1c1824, 0 10px 20px rgba(0,0,0,0.48);
    }}
    .poster-inner {{
      width: 100%; border-radius: 15px; position: relative; overflow: hidden;
      padding: 20px 20px 18px;
      background:
        url("{linen_uri}"),
        radial-gradient(circle at 14% 8%, rgba(124,152,255,0.20), transparent 36%),
        radial-gradient(circle at 86% 18%, rgba(242,200,107,0.16), transparent 38%),
        linear-gradient(168deg, #0b1128 0%, #131d40 55%, #090f24 100%);
      color: #eef3ff;
      border: 1px solid rgba(255, 240, 195, 0.36);
      box-shadow: inset 0 0 0 1px rgba(0,0,0,0.65);
    }}
    .tex-grain {{
      position: absolute; inset: 0; pointer-events: none; z-index: 10;
      background-image: url("{grain_uri}"); background-size: 140px 140px;
      opacity: 0.20; mix-blend-mode: overlay;
    }}
    .edge-chamfer {{
      position: absolute; inset: 0; border-radius: 24px; pointer-events: none; z-index: 12;
      box-shadow:
        inset 0 1.5px 0 rgba(255,255,255,0.55),
        inset 1.5px 0 0 rgba(255,255,255,0.28),
        inset 0 -2px 0 rgba(0,0,0,0.58),
        inset -1.5px 0 0 rgba(0,0,0,0.36);
    }}
    .content {{ position: relative; z-index: 2; }}
    .icmd {{
      display: inline-block; padding: 0 6px; border-radius: 5px;
      background: rgba(147,226,255,0.13); border: 1px solid rgba(147,226,255,0.28);
      color: #a8ebff; font-weight: 800; font-size: 0.96em;
    }}

    /* Header */
    .hdr {{
      display: flex; justify-content: space-between; align-items: center;
      padding-bottom: 12px; margin-bottom: 12px;
      border-bottom: 1px solid rgba(242,200,107,0.26);
    }}
    .hdr-title {{
      font-family: 'GachaCute', 'GachaWenKai', sans-serif;
      font-size: 30px; line-height: 1.15; letter-spacing: 0.6px;
      background: linear-gradient(125deg, #fff5d4 0%, #f5cf73 55%, #ffad78 100%);
      -webkit-background-clip: text; -webkit-text-fill-color: transparent;
    }}
    .hdr-sub {{ font-size: 13px; color: #b1c2e6; margin-top: 4px; }}
    .hdr-pills {{ display: flex; gap: 7px; align-items: center; flex: 0 0 auto; }}
    .pill-soft {{
      padding: 4.5px 11px; border-radius: 999px; font-size: 12.5px; font-weight: 700;
      border: 1px solid rgba(147,197,253,0.45); color: #d6e7ff; background: rgba(147,197,253,0.12);
    }}
    .pill-gold {{
      padding: 4.5px 12px; border-radius: 999px; font-size: 12.5px; font-weight: 800;
      background: linear-gradient(135deg, #fff0ba, #d89b38); color: #1f1404;
      border: 1px solid rgba(255,244,204,0.7);
    }}

    /* Nested-Square Master Treemap Stage */
    .treemap-stage {{
      position: relative;
      width: {canvas_w:.0f}px;
      height: {canvas_h:.0f}px;
      margin: 0 auto;
      border-radius: 14px;
      background: rgba(5, 9, 22, 0.56);
      border: 1px solid rgba(255,255,255,0.10);
      box-shadow: inset 0 2px 12px rgba(0,0,0,0.55);
    }}
    .deck-box {{
      position: absolute;
      border-radius: 13px;
      border: 2px solid rgba(255,255,255,0.35);
      display: flex;
      flex-direction: column;
      overflow: hidden;
    }}
    .dk-hdr {{
      flex: 0 0 auto;
      display: flex;
      flex-direction: column;
      justify-content: center;
      gap: 3px;
      padding-bottom: 5px;
    }}
    .dk-hdr-row1 {{
      display: flex; align-items: baseline; justify-content: space-between; gap: 6px;
    }}
    .dk-nm {{
      font-size: 16px; font-weight: 800; line-height: 1.15;
      overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
    }}
    .dk-compact .dk-nm {{ font-size: 14px; }}
    .dk-dark .dk-nm {{ color: #f8fbff; text-shadow: 0 1px 4px rgba(0,0,0,0.65); }}
    .dk-light .dk-nm {{ color: #241a11; }}
    .dk-prob {{
      font-size: 19px; font-weight: 900; line-height: 1.05; flex: 0 0 auto;
      font-variant-numeric: tabular-nums;
      text-shadow: 0 1px 6px rgba(0,0,0,0.45);
    }}
    .dk-light .dk-prob {{ text-shadow: none; }}
    .dk-compact .dk-prob {{ font-size: 16px; }}
    .dk-hdr-row2 {{
      display: flex; align-items: center; justify-content: space-between; gap: 6px;
    }}
    .dk-meta-l {{ display: flex; align-items: center; gap: 5px; min-width: 0; overflow: hidden; }}
    .ltag {{
      font-size: 10.5px; font-weight: 800; padding: 1px 6px; border-radius: 999px; white-space: nowrap;
    }}
    .dk-dark .lt-core {{ background: rgba(125,211,252,0.18); color: #bae6fd; border: 1px solid rgba(125,211,252,0.45); }}
    .dk-dark .lt-bot {{ background: rgba(167,139,250,0.22); color: #ddd6fe; border: 1px solid rgba(167,139,250,0.48); }}
    .dk-dark .lt-lz {{ background: rgba(52,211,153,0.18); color: #a7f3d0; border: 1px solid rgba(52,211,153,0.45); }}
    .dk-dark .lt-timed {{ background: rgba(251,191,36,0.20); color: #fde68a; border: 1px solid rgba(251,191,36,0.48); }}
    .dk-dark .lt-cur {{ background: rgba(244,114,182,0.20); color: #fbcfe8; border: 1px solid rgba(244,114,182,0.48); }}
    .dk-dark .lt-open {{ background: rgba(52,211,153,0.18); color: #a7f3d0; border: 1px solid rgba(52,211,153,0.42); }}
    .dk-light .ltag {{
      background: rgba(36,26,17,0.09); color: #3d2c1e; border: 1px solid rgba(36,26,17,0.24);
    }}
    .cust-dot {{
      font-size: 10px; font-weight: 800; padding: 1px 5px; border-radius: 4px;
      background: rgba(251,191,36,0.22); color: #fde68a; white-space: nowrap;
    }}
    .sp-dot {{
      font-size: 10px; font-weight: 800; padding: 1px 6px; border-radius: 999px;
      background: linear-gradient(135deg, rgba(185,236,255,0.26), rgba(246,223,176,0.26));
      color: #fff3d1; border: 1px solid rgba(185,236,255,0.58); white-space: nowrap;
    }}
    .dk-light .cust-dot {{ background: rgba(180,83,9,0.16); color: #9a3412; }}
    .dk-light .sp-dot {{ background: rgba(31,111,159,0.14); color: #164e63; border-color: rgba(31,111,159,0.42); }}
    .dk-coll {{
      font-size: 11px; font-weight: 700; white-space: nowrap; flex: 0 0 auto;
    }}
    .dk-dark .dk-coll {{ color: rgba(226,236,255,0.82); }}
    .dk-light .dk-coll {{ color: #5b4632; }}

    /* Inner Nested Rarity Squares */
    .rar-stage {{
      position: relative;
      flex: 1 1 auto;
    }}
    .rar-tile {{
      position: absolute;
      border-radius: 8px;
      border: 1.5px solid rgba(255,255,255,0.35);
      padding: 6px 8px;
      display: flex;
      flex-direction: column;
      justify-content: center;
      overflow: hidden;
      box-shadow: inset 0 1px 0 rgba(255,255,255,0.14);
    }}
    .rar-tile.sz-lg {{ justify-content: space-between; padding: 8px 10px; }}
    .rar-tile.sz-md {{ justify-content: space-between; padding: 6px 8px; }}
    .rar-tile.sz-tall {{ align-items: center; justify-content: center; padding: 5px 4px; gap: 3px; text-align: center; }}
    .rar-tile.sz-xtall {{ align-items: center; justify-content: center; padding: 4px 2px; gap: 2px; text-align: center; }}
    .rar-tile.sz-sm {{ align-items: center; padding: 3px 5px; gap: 1px; }}
    .rar-tile.sz-xs {{ align-items: center; padding: 2px 4px; }}
    .rt-top {{ display: flex; align-items: center; justify-content: space-between; gap: 4px; }}
    .rt-code {{ font-size: 13px; font-weight: 900; letter-spacing: 0.4px; white-space: nowrap; }}
    .rt-code.sm {{ font-size: 11.5px; }}
    .rt-code.xs {{ font-size: 10.5px; }}
    .rt-code.xxs {{ font-size: 9.5px; letter-spacing: 0; }}
    .rt-cnt {{ font-size: 10.5px; font-weight: 700; opacity: 0.80; white-space: nowrap; }}
    .dk-dark .rt-cnt {{ color: #d5e2ff; }}
    .dk-light .rt-cnt {{ color: #4a3928; }}
    .rt-pct {{ font-weight: 900; font-variant-numeric: tabular-nums; line-height: 1.1; }}
    .rt-pct.lg {{ font-size: 24px; }}
    .rt-pct.md {{ font-size: 18px; }}
    .rt-pct.sm {{ font-size: 13px; }}
    .rt-pct.xs {{ font-size: 11.5px; }}
    .rt-pct.xxs {{ font-size: 10.5px; }}
    .rt-inline {{ display: flex; align-items: baseline; justify-content: center; gap: 4px; white-space: nowrap; }}
    .rt-joint {{ font-size: 11px; font-weight: 700; white-space: nowrap; }}
    .rt-joint.xs {{ font-size: 10px; }}
    .dk-dark .rt-joint {{ color: rgba(215,228,255,0.82); }}
    .dk-light .rt-joint {{ color: #5b4632; }}

    /* Summary bar below treemap */
    .summary-bar {{
      margin-top: 12px; padding: 9px 12px; border-radius: 11px;
      background: rgba(9, 15, 36, 0.78); border: 1px solid rgba(242,200,107,0.24);
      display: flex; align-items: center; justify-content: space-between; gap: 10px;
    }}
    .sum-left {{ display: flex; align-items: center; gap: 7px; flex-wrap: nowrap; }}
    .sum-lbl {{ font-size: 12.5px; font-weight: 800; color: #f5cf73; white-space: nowrap; }}
    .eff-pill {{
      display: inline-flex; align-items: center; gap: 5px;
      padding: 3px 9px; border-radius: 999px;
      background: rgba(255,255,255,0.055); border: 1px solid rgba(255,255,255,0.24);
      white-space: nowrap;
    }}
    .ep-code {{ font-size: 11.5px; font-weight: 900; }}
    .ep-val {{ font-size: 12.5px; font-weight: 800; color: #eef4ff; font-variant-numeric: tabular-nums; }}
    .sum-note {{ font-size: 12px; color: #adc0e6; white-space: nowrap; }}
    .empty-note {{
      margin-top: 7px; text-align: center; font-size: 11.5px; color: #9db0d9;
    }}

    /* Footer */
    .foot {{
      margin-top: 11px; padding-top: 10px; border-top: 1px solid rgba(242,200,107,0.20);
      display: flex; justify-content: space-between; align-items: center;
      font-size: 12px; color: #a7bae2;
    }}
    .foot b {{ color: #f6d57e; }}
    {"".join(deck_surface_css)}
    """

    empty_stage = (
        '<div style="display:flex;align-items:center;justify-content:center;height:100%;'
        'color:#adc0e6;font-size:16px;">当前开放卡池正在铸卡中，稍后再来看看吧～</div>'
        if not deck_blocks_html
        else "".join(deck_blocks_html)
    )

    return f"""<!doctype html><html><head><meta charset="utf-8"><style>{css}</style></head>
    <body><div id="card-root">
      <div class="poster-slab">
        <div class="poster-inner">
          <div class="content">
            <div class="hdr">
              <div>
                <div class="hdr-title">✦ {_esc(owner_name[:10])} · 当前开放卡池与概率</div>
                <div class="hdr-sub">—— 外框=卡组抽中概率（专属主题色） · 内框=组内稀有度概率 · 共 {n_decks} 套 / {pool_odds.total_cards} 张可抽卡</div>
              </div>
              <div class="hdr-pills">
                <span class="pill-soft">默认 60/30/8/2</span>
                <span class="pill-gold">{pity_at} 抽保底</span>
              </div>
            </div>

            <div class="treemap-stage">{empty_stage}</div>

            <div class="summary-bar">
              <div class="sum-left">
                <span class="sum-lbl">全池综合出率：</span>
                {"".join(eff_pills)}
              </div>
              <div class="sum-note">直接发 <span class="icmd">/抽卡</span> 从全部开放卡池抽取</div>
            </div>
            {empty_note}

            <div class="foot">
              <span>{closed_note}</span>
              <span>ALBEDO GACHA V2 · {_esc(persona_name)}图鉴</span>
            </div>
          </div>
          <div class="tex-grain"></div>
        </div>
        <div class="edge-chamfer"></div>
      </div>
    </div></body></html>"""
