"""Six completely distinct physical collectible card HTML/CSS archetypes for Albedo Gacha V2.

Every card across all 6 themes, all rarities (R/SR/SSR/UR), and all card types renders to the exact
same uniform physical card dimensions (540x810 canvas / 512x782 die-cut card slab -> 1080x1620 @ 2x),
with tactile surface materiality (paper/linen/brushed-metal SVG grain, beveled 3D card thickness edge,
rarity-tiered foil sheen, recessed art windows, embossed nameplates, and miniature collector serial rims).
"""

from __future__ import annotations

import base64
import html
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..store import (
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
    Card,
    Deck,
    Owned,
)
from ..rules import PoolOdds
from .bespoke import (
    build_bespoke_card_css,
    build_bespoke_collection_theme,
    build_card_override_css,
    deck_style_meta,
)
from .treemap import build_pool_treemap_html

ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"

_INVISIBLE_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")

# Inline tactile SVG procedural textures (zero external fetches, sub-millisecond Chromium raster)
_GRAIN_SVG_URI = (
    "data:image/svg+xml,"
    "%3Csvg xmlns='http://www.w3.org/2000/svg' width='140' height='140'%3E"
    "%3Cfilter id='g'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='0.82' numOctaves='3' stitchTiles='stitch'/%3E"
    "%3CfeColorMatrix type='saturate' values='0'/%3E%3C/filter%3E"
    "%3Crect width='100%25' height='100%25' filter='url(%23g)' opacity='0.52'/%3E%3C/svg%3E"
)
_BRUSHED_SVG_URI = (
    "data:image/svg+xml,"
    "%3Csvg xmlns='http://www.w3.org/2000/svg' width='180' height='180'%3E"
    "%3Cfilter id='b'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='0.015 0.85' numOctaves='2' stitchTiles='stitch'/%3E"
    "%3CfeColorMatrix type='saturate' values='0'/%3E%3C/filter%3E"
    "%3Crect width='100%25' height='100%25' filter='url(%23b)' opacity='0.58'/%3E%3C/svg%3E"
)
_LINEN_SVG_URI = (
    "data:image/svg+xml,"
    "%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='12'%3E"
    "%3Cpath d='M0 6h12M6 0v12' stroke='%23ffffff' stroke-opacity='0.07' stroke-width='1'/%3E%3C/svg%3E"
)

# Active built-in style catalog: ONLY the 3 permanent built-in deck styles.
# All other presets are archived in `archived_themes.py`; new group decks grow original styles in SQLite `card_styles`.
STYLE_CATALOG: dict[str, dict[str, str]] = {
    "starlight": {
        "name": "月夜星轨",
        "desc": "常驻群友集内置风格：深空靛蓝磨砂卡纸、拉丝香槟金边与星盘浮雕",
        "art_style": "精致日系插画，深邃夜色与鎏金月光的柔和冷暖光晕，精致细节，横幅收藏卡主图",
        "swatch": "linear-gradient(135deg, #10193a, #243b7a, #f2c86b)",
        "accent": "#f2c86b",
    },
    "cyber_terminal": {
        "name": "赛博机魂录",
        "desc": "常驻 BOT 集内置风格：拉丝钛合金金属卡框、芯片触点、切角HUD视窗与代码铭文",
        "art_style": "精致赛博机能日系插画，霓虹青紫与电光星辉、干净利落的科技幻想光影，横幅收藏卡主图",
        "swatch": "linear-gradient(135deg, #070f1f, #112442, #38bdf8)",
        "accent": "#38bdf8",
    },
    "museum_relic": {
        "name": "青灯志异录",
        "desc": "聊斋志异内置风格：青墨丝绒卡底、拉丝古铜雕花画框与四铆钉金属铭牌",
        "art_style": "新中式奇谭志异厚涂插画，青灯墨韵、幽微金光与电影感叙事氛围，横幅复古画卷收藏卡主图",
        "swatch": "linear-gradient(135deg, #091b1d, #153638, #f0c66c)",
        "accent": "#f0c66c",
    },
}

_TYPE_LABELS = {
    KIND_MEMBER: "群友",
    KIND_MOOD: "心情",
    KIND_DUO: "搭档",
    KIND_MOMENT: "名场面",
    KIND_RELIC: "梗物",
    KIND_SPECIAL: "特典",
    KIND_AWAKENED: "觉醒",
    KIND_PERSONAL_SP: "专属",
}

_RARITY_LABELS = {
    "R": "R",
    "SR": "★ SR",
    "SSR": "✦ SSR",
    "UR": "❖ UR",
    "SP": "✦ SP",
    "SSP": "❖ SSP",
}

_STATUS_LABELS = {
    DECK_STATUS_OPEN: ("开放中", "open"),
    DECK_STATUS_SEALED: ("已封箱", "sealed"),
    DECK_STATUS_ARCHIVED: ("典藏仅查", "archived"),
    DECK_STATUS_WARMING: ("预热中", "warming"),
}


def _clean(text: Any) -> str:
    return _INVISIBLE_RE.sub("", str(text or "")).strip()


def _esc(text: Any) -> str:
    return html.escape(_clean(text), quote=True)


def _roman(n: int) -> str:
    if n <= 0:
        return "I"
    vals = [(100, "C"), (90, "XC"), (50, "L"), (40, "XL"), (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")]
    out: list[str] = []
    rem = min(n, 399)
    for v, sym in vals:
        while rem >= v:
            out.append(sym)
            rem -= v
    return "".join(out)


def _data_uri(img_bytes: bytes | None) -> str:
    if not img_bytes:
        return ""
    mime = "image/png"
    if img_bytes[:3] == b"\xff\xd8\xff":
        mime = "image/jpeg"
    elif img_bytes[:4] == b"RIFF" and img_bytes[8:12] == b"WEBP":
        mime = "image/webp"
    return f"data:{mime};base64,{base64.b64encode(img_bytes).decode('ascii')}"


def _font_faces_css() -> str:
    rules: list[str] = []
    wenkai_paths = (
        ASSETS_DIR / "LXGWWenKai-Medium.ttf",
        Path("/app/sirius_pulse/tools/builtin/_internal/assets/LXGWWenKai-Medium.ttf"),
    )
    if any(p.is_file() for p in wenkai_paths):
        rules.append(
            "@font-face { font-family: 'GachaWenKai'; "
            "src: local('LXGW WenKai Medium'), local('LXGW WenKai'), local('LXGWWenKai-Medium'), "
            "url('http://gacha.local/assets/LXGWWenKai-Medium.ttf') format('truetype'); "
            "font-weight: 400 700; font-display: block; }"
        )
    cute_paths = (
        ASSETS_DIR / "ZCOOLKuaiLe-Regular.ttf",
        Path("/app/sirius_pulse/tools/builtin/_internal/assets/ZCOOLKuaiLe-Regular.ttf"),
    )
    if any(p.is_file() for p in cute_paths):
        rules.append(
            "@font-face { font-family: 'GachaCute'; "
            "src: local('ZCOOL KuaiLe Regular'), local('ZCOOL KuaiLe'), local('ZCOOLKuaiLe-Regular'), "
            "url('http://gacha.local/assets/ZCOOLKuaiLe-Regular.ttf') format('truetype'); "
            "font-weight: 400; font-display: block; }"
        )
    return "\n".join(rules)


def _safe_custom_css(deck: Deck | None) -> str:
    if deck is None:
        return ""
    raw = str((deck.style_config or {}).get("custom_css") or "")
    if not raw:
        return ""
    raw = re.sub(r"</\s*style", "", raw, flags=re.I)
    raw = re.sub(r"<\s*script", "", raw, flags=re.I)
    return raw[:10000]


def _rarity_css_vars(rarity: str) -> tuple[str, str, str]:
    r = (rarity or "R").upper()
    if r == "SSP":
        return (
            "#ffe4a3",
            "#8ceeff",
            "linear-gradient(135deg, #8ceeff 0%, #ffe4a3 26%, #ff9fc8 52%, #b59cff 78%, #8ceeff 100%)",
        )
    if r == "SP":
        return (
            "#b9ecff",
            "#f6dfb0",
            "linear-gradient(135deg, #6b8bb8 0%, #d8f0ff 28%, #fff6e0 52%, #d8b56c 76%, #6482ad 100%)",
        )
    if r == "UR":
        return (
            "#ff9bc2",
            "#ffe082",
            "linear-gradient(135deg, #ff7eb6 0%, #ffe082 28%, #80f4ff 56%, #c68cff 82%, #ff9bc2 100%)",
        )
    if r == "SSR":
        return (
            "#f5cf73",
            "#ffad66",
            "linear-gradient(135deg, #8c611e 0%, #e8be63 26%, #fff4c9 48%, #c9922f 72%, #f8dc8d 100%)",
        )
    if r == "SR":
        return (
            "#c5a3ff",
            "#7be8f7",
            "linear-gradient(135deg, #6b589c 0%, #c8b6f7 32%, #f3f0ff 52%, #7cc4db 78%, #5b6d96 100%)",
        )
    return (
        "#9ec8f2",
        "#c2d4ea",
        "linear-gradient(135deg, #6e7f98 0%, #c3d0e0 34%, #eef4fa 52%, #8fa2bc 78%, #5e6d84 100%)",
    )


def _card_seq_text(card: Card, deck: Deck | None, deck_total: int) -> str:
    if card.kind == KIND_PERSONAL_SP:
        return "2027专属"
    if deck is not None and card.deck_seq > 0:
        if deck_total > 0:
            return f"{card.deck_seq:02d}/{deck_total:02d}"
        return f"#{card.deck_seq:02d}"
    return card.label


def _relation_line(card: Card) -> str:
    et = card.effective_type
    names = [_clean(n) for n in (card.related_names or card.cast_names) if _clean(n)]
    if et == KIND_MOMENT and names:
        return "出演：" + "、".join(names[:4])
    if et in (KIND_RELIC, KIND_SPECIAL) and names:
        return "关联：" + "、".join(names[:3])
    if et == KIND_DUO and names:
        return "搭档：" + " × ".join(names[:2])
    return ""


def _hero_html(
    *,
    card: Card,
    art_uri: str,
    portrait_uri: str,
    avatar_uri: str,
    avatar_b_uri: str,
    style: str,
) -> tuple[str, bool, str]:
    """Return (inner_html, is_full_art, hero_kind)."""
    main_uri = art_uri or portrait_uri
    if main_uri:
        cls = "hero-img hero-art" if art_uri else "hero-img hero-portrait"
        return f'<img class="{cls}" src="{main_uri}" alt="" />', True, ("art" if art_uri else "portrait")

    if card.effective_type == KIND_DUO and avatar_uri and avatar_b_uri:
        return (
            '<div class="duo-stage">'
            '<div class="duo-ring duo-ring-l"><img class="duo-av" src="' + avatar_uri + '" alt="" /></div>'
            '<span class="duo-link">✦</span>'
            '<div class="duo-ring duo-ring-r"><img class="duo-av" src="' + avatar_b_uri + '" alt="" /></div>'
            "</div>",
            False,
            "duo",
        )

    if avatar_uri:
        return (
            '<div class="av-stage">'
            '<div class="av-medallion">'
            f'<img class="hero-avatar" src="{avatar_uri}" alt="" />'
            "</div></div>",
            False,
            "avatar",
        )

    initial = _esc((_clean(card.name) or "★")[:2])
    return f'<div class="av-stage"><div class="hero-initial">{initial}</div></div>', False, "initial"


def _star_tier(stars: int) -> int:
    """Normalize star level into visual craft tier: 1 (base), 2 (gilded foil), 3 (prismatic max)."""
    if stars >= 3:
        return 3
    if stars == 2:
        return 2
    return 1


def _stars_html(stars: int) -> str:
    cnt = max(1, min(stars, 5))
    if cnt >= 3:
        return '<span class="stars stars-3">✦ ★★★ MAX</span>'
    if cnt == 2:
        return '<span class="stars stars-2">✦ ★★</span>'
    return '<span class="stars stars-1">★</span>'


def _star_fx_html(stars: int) -> str:
    """Physical foil/filigree/prismatic overlay layer for 2★ and 3★ upgraded cards."""
    tier = _star_tier(stars)
    if tier <= 1:
        return ""
    if tier == 2:
        return (
            '<div class="star-fx star-fx-2">'
            '<svg viewBox="0 0 512 782" width="512" height="782" xmlns="http://www.w3.org/2000/svg">'
            '<defs>'
            '  <linearGradient id="s2g" x1="0" y1="0" x2="1" y2="1">'
            '    <stop offset="0%" stop-color="#fff6d4" stop-opacity="0.96"/>'
            '    <stop offset="48%" stop-color="#e9bd62" stop-opacity="0.72"/>'
            '    <stop offset="100%" stop-color="#fff1c0" stop-opacity="0.94"/>'
            '  </linearGradient>'
            '</defs>'
            '<rect x="5.5" y="5.5" width="501" height="771" rx="17" fill="none" stroke="url(#s2g)" stroke-width="1.8"/>'
            '<rect x="9.2" y="9.2" width="493.6" height="763.6" rx="13.5" fill="none" stroke="#ffebb2" stroke-opacity="0.45" stroke-width="0.8"/>'
            '<g fill="none" stroke="url(#s2g)" stroke-width="2" stroke-linecap="round">'
            '  <path d="M5.5 34 L5.5 21 Q5.5 5.5 21 5.5 L34 5.5"/>'
            '  <path d="M506.5 34 L506.5 21 Q506.5 5.5 491 5.5 L478 5.5"/>'
            '  <path d="M5.5 748 L5.5 761 Q5.5 776.5 21 776.5 L34 776.5"/>'
            '  <path d="M506.5 748 L506.5 761 Q506.5 776.5 491 776.5 L478 776.5"/>'
            '</g>'
            '<g fill="#ffefc0" opacity="0.96">'
            '  <path d="M10.5 5.8 L11.7 9.3 L15.2 10.5 L11.7 11.7 L10.5 15.2 L9.3 11.7 L5.8 10.5 L9.3 9.3 Z"/>'
            '  <path d="M501.5 5.8 L502.7 9.3 L506.2 10.5 L502.7 11.7 L501.5 15.2 L500.3 11.7 L496.8 10.5 L500.3 9.3 Z"/>'
            '  <path d="M10.5 766.8 L11.7 770.3 L15.2 771.5 L11.7 772.7 L10.5 776.2 L9.3 772.7 L5.8 771.5 L9.3 770.3 Z"/>'
            '  <path d="M501.5 766.8 L502.7 770.3 L506.2 771.5 L502.7 772.7 L501.5 776.2 L500.3 772.7 L496.8 771.5 L500.3 770.3 Z"/>'
            '</g>'
            '<g fill="#fff5d2" opacity="0.86">'
            '  <polygon points="256,2.5 259,5.5 256,8.5 253,5.5"/>'
            '  <polygon points="256,773.5 259,776.5 256,779.5 253,776.5"/>'
            '  <polygon points="5.5,388 8.5,391 5.5,394 2.5,391"/>'
            '  <polygon points="506.5,388 509.5,391 506.5,394 503.5,391"/>'
            '</g>'
            '</svg>'
            '</div>'
        )
    # tier >= 3: Starlight Rare prismatic bezel filigree + double celestial rim + edge glints (strictly on 10px bezel)
    return (
        '<div class="star-fx star-fx-3">'
        '<svg viewBox="0 0 512 782" width="512" height="782" xmlns="http://www.w3.org/2000/svg">'
        '<defs>'
        '  <linearGradient id="s3gold" x1="0" y1="0" x2="1" y2="1">'
        '    <stop offset="0%" stop-color="#fff8d6" stop-opacity="0.98"/>'
        '    <stop offset="28%" stop-color="#f7c868" stop-opacity="0.94"/>'
        '    <stop offset="56%" stop-color="#9cf0ff" stop-opacity="0.92"/>'
        '    <stop offset="80%" stop-color="#ffb4e0" stop-opacity="0.90"/>'
        '    <stop offset="100%" stop-color="#fff1b8" stop-opacity="0.98"/>'
        '  </linearGradient>'
        '  <linearGradient id="s3in" x1="1" y1="0" x2="0" y2="1">'
        '    <stop offset="0%" stop-color="#aeefff" stop-opacity="0.72"/>'
        '    <stop offset="50%" stop-color="#ffe5a0" stop-opacity="0.64"/>'
        '    <stop offset="100%" stop-color="#ffc2e4" stop-opacity="0.72"/>'
        '  </linearGradient>'
        '</defs>'
        '<rect x="4.5" y="4.5" width="503" height="773" rx="18" fill="none" stroke="url(#s3gold)" stroke-width="2.2"/>'
        '<rect x="8.8" y="8.8" width="494.4" height="764.4" rx="14.2" fill="none" stroke="url(#s3in)" stroke-width="1.05"/>'
        '<g fill="none" stroke="url(#s3gold)" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round">'
        '  <path d="M5.2 42 L5.2 20 Q5.2 5.2 20 5.2 L44 5.2"/>'
        '  <path d="M506.8 42 L506.8 20 Q506.8 5.2 492 5.2 L468 5.2"/>'
        '  <path d="M5.2 740 L5.2 762 Q5.2 776.8 20 776.8 L44 776.8"/>'
        '  <path d="M506.8 740 L506.8 762 Q506.8 776.8 492 776.8 L468 776.8"/>'
        '</g>'
        '<g fill="#fff8d6">'
        '  <path d="M10.5 5.0 L11.9 9.1 L16.0 10.5 L11.9 11.9 L10.5 16.0 L9.1 11.9 L5.0 10.5 L9.1 9.1 Z"/>'
        '  <path d="M501.5 5.0 L502.9 9.1 L507.0 10.5 L502.9 11.9 L501.5 16.0 L500.1 11.9 L496.0 10.5 L500.1 9.1 Z"/>'
        '  <path d="M10.5 766.0 L11.9 770.1 L16.0 771.5 L11.9 772.9 L10.5 777.0 L9.1 772.9 L5.0 771.5 L9.1 770.1 Z"/>'
        '  <path d="M501.5 766.0 L502.9 770.1 L507.0 771.5 L502.9 772.9 L501.5 777.0 L500.1 772.9 L496.0 771.5 L500.1 770.1 Z"/>'
        '</g>'
        '<g fill="#e8f9ff" opacity="0.94">'
        '  <path d="M256 0.6 L257.5 4.2 L261.2 5.6 L257.5 7.0 L256 10.6 L254.5 7.0 L250.8 5.6 L254.5 4.2 Z"/>'
        '  <path d="M256 771.4 L257.5 775.0 L261.2 776.4 L257.5 777.8 L256 781.4 L254.5 777.8 L250.8 776.4 L254.5 775.0 Z"/>'
        '  <path d="M5.6 225 L6.9 228.5 L10.4 229.8 L6.9 231.1 L5.6 234.6 L4.3 231.1 L0.8 229.8 L4.3 228.5 Z"/>'
        '  <path d="M506.4 225 L507.7 228.5 L511.2 229.8 L507.7 231.1 L506.4 234.6 L505.1 231.1 L501.6 229.8 L505.1 228.5 Z"/>'
        '  <path d="M5.6 547 L6.9 550.5 L10.4 551.8 L6.9 553.1 L5.6 556.6 L4.3 553.1 L0.8 551.8 L4.3 550.5 Z"/>'
        '  <path d="M506.4 547 L507.7 550.5 L511.2 551.8 L507.7 553.1 L506.4 556.6 L505.1 553.1 L501.6 551.8 L505.1 550.5 Z"/>'
        '</g>'
        '<g fill="#ffe6a3" opacity="0.88">'
        '  <circle cx="96" cy="5.5" r="1.8"/><circle cx="416" cy="5.5" r="1.8"/>'
        '  <circle cx="96" cy="776.5" r="1.8"/><circle cx="416" cy="776.5" r="1.8"/>'
        '  <circle cx="5.5" cy="391" r="2.2"/><circle cx="506.5" cy="391" r="2.2"/>'
        '  <circle cx="5.5" cy="128" r="1.5"/><circle cx="506.5" cy="128" r="1.5"/>'
        '  <circle cx="5.5" cy="654" r="1.5"/><circle cx="506.5" cy="654" r="1.5"/>'
        '</g>'
        '</svg>'
        '</div>'
    )


def _tags_html(card: Card, style: str) -> str:
    tags = [_clean(t) for t in (card.tags or []) if _clean(t)][:3]
    rel = _relation_line(card)
    parts: list[str] = []
    if tags:
        if style == "cyber_terminal":
            chips = "".join(f'<span class="tag">[{_esc(t)}]</span>' for t in tags)
        elif style == "festive_seal":
            chips = "".join(f'<span class="tag">【{_esc(t)}】</span>' for t in tags)
        else:
            chips = "".join(f'<span class="tag">#{_esc(t)}</span>' for t in tags)
        parts.append(f'<div class="tags-row">{chips}</div>')
    if rel:
        parts.append(f'<div class="rel-line">{_esc(rel)}</div>')
    return "".join(parts)


def _whispers_html(persona_name: str, note: str, extra_notes: list[str] | None) -> str:
    parts: list[str] = []
    clean_note = _clean(note)
    if clean_note:
        parts.append(f'<div class="note-main">—— {_esc(persona_name)}：{_esc(clean_note)}</div>')
    valid_whispers = [_clean(w) for w in (extra_notes or []) if _clean(w)]
    for w in valid_whispers[-1:]:
        parts.append(f'<div class="note-whisper">✦ 批注：{_esc(w)}</div>')
    return "".join(parts)


def _serial_rim_html(ctx: dict[str, Any], *, light: bool = False) -> str:
    deck_slug = (ctx["deck"].slug.upper() if ctx["deck"] and ctx["deck"].slug else "CORE")
    lim_part = f" · {_esc(ctx['limited_text'])}" if ctx["limited_text"] else ""
    cls = "serial-rim serial-light" if light else "serial-rim"
    return (
        f'<div class="{cls}">'
        f'<span class="sr-code">ALBEDO · {_esc(deck_slug)} · {_esc(ctx["seq_text"])} · {_esc(ctx["rarity"])}{lim_part}</span>'
        '<span class="sr-right">'
        f'<span class="sr-brand">{_esc(ctx["persona_name"])}图鉴</span>'
        '<span class="holo-seal" aria-hidden="true">✦</span>'
        "</span>"
        "</div>"
    )


_CYBER_HUD_SVG = (
    '<svg class="hud-reticle-svg" viewBox="0 0 460 320" fill="none" xmlns="http://www.w3.org/2000/svg">'
    '<line x1="16" y1="160" x2="444" y2="160" stroke="#22d3ee" stroke-opacity="0.22" stroke-width="1" stroke-dasharray="4 6"/>'
    '<line x1="230" y1="22" x2="230" y2="298" stroke="#22d3ee" stroke-opacity="0.18" stroke-width="1" stroke-dasharray="3 5"/>'
    '<circle cx="230" cy="160" r="126" stroke="#22d3ee" stroke-opacity="0.16" stroke-width="1"/>'
    '<path d="M24 54 H58 M24 54 V84 M436 54 H402 M436 54 V84 M24 266 H58 M24 266 V236 M436 266 H402 M436 266 V236" '
    'stroke="#22d3ee" stroke-opacity="0.34" stroke-width="1.3"/>'
    '<path d="M36 286 L90 286 L104 274 L148 274 L162 286 L298 286 L312 274 L356 274 L370 286 L424 286" '
    'stroke="#f472b6" stroke-opacity="0.28" stroke-width="1"/>'
    '<path d="M36 34 L120 34 L132 44 L328 44 L340 34 L424 34" '
    'stroke="#22d3ee" stroke-opacity="0.24" stroke-width="1"/>'
    "</svg>"
)


_ASTROLABE_SVG = (
    '<svg class="astrolabe-svg" viewBox="0 0 320 320" fill="none" xmlns="http://www.w3.org/2000/svg">'
    '<circle cx="160" cy="160" r="142" stroke="#f2c86b" stroke-opacity="0.22" stroke-width="1" stroke-dasharray="4 6"/>'
    '<circle cx="160" cy="160" r="122" stroke="#f2c86b" stroke-opacity="0.34" stroke-width="1.2"/>'
    '<circle cx="160" cy="160" r="106" stroke="#93c5fd" stroke-opacity="0.24" stroke-width="0.9"/>'
    '<path d="M160 8V312M8 160H312M52 52L268 268M268 52L52 268" stroke="#f2c86b" stroke-opacity="0.14" stroke-width="0.8"/>'
    '<polygon points="160,26 174,146 294,160 174,174 160,294 146,174 26,160 146,146" '
    'stroke="#f2c86b" stroke-opacity="0.22" fill="none" stroke-width="0.9"/>'
    "</svg>"
)

_EMV_CHIP_SVG = (
    '<svg class="emv-chip" viewBox="0 0 34 26" xmlns="http://www.w3.org/2000/svg">'
    '<defs><linearGradient id="cg" x1="0" y1="0" x2="1" y2="1">'
    '<stop offset="0%" stop-color="#f7df99"/><stop offset="48%" stop-color="#b98a32"/><stop offset="100%" stop-color="#fce9ae"/>'
    '</linearGradient></defs>'
    '<rect x="1" y="1" width="32" height="24" rx="4" fill="url(#cg)" stroke="#5c4314" stroke-width="1"/>'
    '<path d="M1 9H12M22 9H33M1 17H12M22 17H33M12 1V25M22 1V25M12 13H22" stroke="#5c4314" stroke-width="0.9" fill="none"/>'
    "</svg>"
)

_KEYFRET_CORNER_SVG = (
    '<svg class="kf-svg" viewBox="0 0 28 28" fill="none" xmlns="http://www.w3.org/2000/svg">'
    '<path d="M2 26V2H26M7 26V7H26M7 17H17V7M12 12H13" stroke="#f5cf73" stroke-width="1.5" stroke-opacity="0.72"/>'
    "</svg>"
)

_BARCODE_SVG = (
    '<svg class="mag-barcode" viewBox="0 0 82 18" xmlns="http://www.w3.org/2000/svg">'
    '<g fill="currentColor">'
    '<rect x="0" y="0" width="2" height="18"/><rect x="4" y="0" width="1" height="18"/>'
    '<rect x="7" y="0" width="3" height="18"/><rect x="12" y="0" width="1.5" height="18"/>'
    '<rect x="16" y="0" width="2.5" height="18"/><rect x="21" y="0" width="1" height="18"/>'
    '<rect x="24" y="0" width="3" height="18"/><rect x="29" y="0" width="1" height="18"/>'
    '<rect x="33" y="0" width="2" height="18"/><rect x="37" y="0" width="3" height="18"/>'
    '<rect x="42" y="0" width="1" height="18"/><rect x="45" y="0" width="2" height="18"/>'
    '<rect x="49" y="0" width="1.5" height="18"/><rect x="53" y="0" width="3" height="18"/>'
    '<rect x="58" y="0" width="1" height="18"/><rect x="61" y="0" width="2" height="18"/>'
    '<rect x="66" y="0" width="3" height="18"/><rect x="71" y="0" width="1" height="18"/>'
    '<rect x="74" y="0" width="2.5" height="18"/><rect x="79" y="0" width="2" height="18"/>'
    "</g></svg>"
)


# ---------------------------------------------------------------------------
# Uniform Physical Collector Card Foundation (540x810 canvas / 512x782 slab)
# ---------------------------------------------------------------------------

_PHYSICAL_BASE_CSS = f"""
* {{ box-sizing: border-box; margin: 0; padding: 0; }}
html, body {{
  width: 540px;
  height: 810px;
  background: transparent;
  -webkit-font-smoothing: antialiased;
  font-family: 'GachaWenKai', 'WenQuanYi Zen Hei', 'Noto Color Emoji', sans-serif;
}}
#card-root {{
  width: 540px;
  height: 810px;
  padding: 14px;
  background: transparent;
  display: flex;
  align-items: center;
  justify-content: center;
}}
.card-slab {{
  width: 512px;
  height: 782px;
  border-radius: 22px;
  padding: 10px;
  position: relative;
  overflow: hidden;
  display: flex;
  flex-direction: column;
  box-shadow:
    0 3px 0 var(--card-edge, #1a1820),
    0 12px 24px rgba(0, 0, 0, 0.50),
    0 3px 7px rgba(0, 0, 0, 0.36);
}}
.card-inner {{
  width: 100%;
  height: 100%;
  border-radius: 13px;
  position: relative;
  overflow: hidden;
  display: flex;
  flex-direction: column;
}}

/* Physical surface overlays: cardstock grain + rarity specular foil + die-cut chamfer */
.tex-grain {{
  position: absolute;
  inset: 0;
  pointer-events: none;
  z-index: 20;
  background-image: url("{_GRAIN_SVG_URI}");
  background-size: 140px 140px;
  opacity: 0.22;
  mix-blend-mode: overlay;
}}
.tex-foil {{
  position: absolute;
  inset: 0;
  pointer-events: none;
  z-index: 21;
  background: linear-gradient(
    126deg,
    rgba(255,255,255,0.16) 0%,
    rgba(255,255,255,0.04) 16%,
    transparent 34%,
    transparent 100%
  );
}}
.rarity-SR .tex-foil {{
  background:
    linear-gradient(
      124deg,
      rgba(255,255,255,0.20) 0%,
      rgba(210,200,255,0.05) 18%,
      transparent 33%,
      rgba(198,175,255,0.12) 47%,
      rgba(255,255,255,0.16) 51%,
      rgba(125,235,255,0.08) 55%,
      transparent 68%
    );
}}
.rarity-SSR .tex-foil {{
  background:
    linear-gradient(
      122deg,
      rgba(255,245,204,0.24) 0%,
      rgba(255,215,120,0.06) 16%,
      transparent 30%,
      rgba(255,214,112,0.15) 45%,
      rgba(255,250,224,0.22) 50%,
      rgba(255,190,85,0.12) 55%,
      transparent 67%,
      rgba(255,232,165,0.10) 86%,
      transparent 100%
    );
}}
.rarity-SP .tex-foil {{
  background:
    linear-gradient(
      122deg,
      rgba(220,244,255,0.24) 0%,
      rgba(185,236,255,0.06) 17%,
      transparent 31%,
      rgba(246,223,176,0.16) 46%,
      rgba(255,255,255,0.22) 51%,
      rgba(170,232,255,0.14) 56%,
      transparent 70%,
      rgba(246,223,176,0.10) 88%,
      transparent 100%
    );
}}
.rarity-UR .tex-foil, .rarity-SSP .tex-foil {{
  background:
    repeating-linear-gradient(
      132deg,
      rgba(255,255,255,0.0) 0px,
      rgba(255,255,255,0.045) 1px,
      rgba(255,255,255,0.0) 3px
    ),
    linear-gradient(
      120deg,
      rgba(255,255,255,0.24) 0%,
      transparent 20%,
      rgba(255,126,182,0.16) 36%,
      rgba(255,224,130,0.22) 45%,
      rgba(128,244,255,0.20) 53%,
      rgba(198,140,255,0.16) 61%,
      transparent 74%,
      rgba(255,230,170,0.14) 90%,
      transparent 100%
    );
  mix-blend-mode: screen;
}}
.edge-chamfer {{
  position: absolute;
  inset: 0;
  border-radius: 22px;
  pointer-events: none;
  z-index: 25;
  box-shadow:
    inset 0 1.5px 0 rgba(255, 255, 255, 0.56),
    inset 1.5px 0 0 rgba(255, 255, 255, 0.30),
    inset 0 -2px 0 rgba(0, 0, 0, 0.58),
    inset -1.5px 0 0 rgba(0, 0, 0, 0.38);
}}

/* Shared media framing */
.hero-img {{
  width: 100%;
  height: 100%;
  object-fit: cover;
  object-position: center 14%;
  display: block;
}}
.hero-art {{ object-fit: cover; object-position: center 14%; }}
.hero-portrait {{
  object-fit: contain;
  object-position: center center;
  background: #faf7f2;
  padding: 5px;
}}
.av-stage {{
  width: 100%;
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  position: relative;
}}
.av-medallion {{
  position: relative;
  z-index: 2;
  width: 196px;
  height: 196px;
  border-radius: 50%;
  padding: 5px;
  background: var(--rar-grad);
  box-shadow: 0 12px 28px rgba(0,0,0,0.52), 0 0 28px rgba(255,220,140,0.22);
}}
.hero-avatar {{
  width: 100%;
  height: 100%;
  border-radius: 50%;
  object-fit: cover;
  object-position: center 15%;
  background: #141c30;
  display: block;
}}
.duo-stage {{
  width: 100%;
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 16px;
  position: relative;
  z-index: 2;
}}
.duo-ring {{
  width: 150px;
  height: 150px;
  border-radius: 50%;
  padding: 4px;
  background: var(--rar-grad);
  box-shadow: 0 10px 24px rgba(0,0,0,0.55);
}}
.duo-av {{
  width: 100%;
  height: 100%;
  border-radius: 50%;
  object-fit: cover;
  object-position: center 14%;
  background: #141c30;
  display: block;
}}
.duo-link {{
  font-size: 26px;
  color: var(--rar-a);
  text-shadow: 0 0 14px var(--rar-a);
}}
.hero-initial {{
  width: 176px;
  height: 176px;
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 62px;
  font-weight: 700;
  background: rgba(255,255,255,0.08);
  border: 2px solid var(--rar-a);
}}
.dot {{ font-family: 'GachaWenKai', 'WenQuanYi Zen Hei', sans-serif; }}
.stars {{
  color: #ffd166;
  letter-spacing: 2px;
  font-size: 14px;
  text-shadow: 0 1px 4px rgba(0,0,0,0.55);
  display: inline-flex;
  align-items: center;
  vertical-align: middle;
  white-space: nowrap;
  flex-shrink: 0;
  line-height: 1.2;
}}
.stars.stars-2 {{
  margin-left: 4px;
  padding: 1.5px 7.5px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 900;
  letter-spacing: 1px;
  color: #241604;
  text-shadow: none;
  background: linear-gradient(135deg, #fff5cc 0%, #f3c464 56%, #ffe699 100%);
  border: 1px solid rgba(255, 245, 200, 0.88);
  box-shadow: 0 1px 6px rgba(244, 198, 96, 0.52), inset 0 1px 0 rgba(255,255,255,0.75);
}}
.stars.stars-3 {{
  margin-left: 4px;
  padding: 1.5px 8.5px;
  border-radius: 999px;
  font-size: 10.5px;
  font-weight: 900;
  letter-spacing: 0.8px;
  color: #191005;
  text-shadow: none;
  background: linear-gradient(125deg, #fff9dd 0%, #ffd872 34%, #a6f0ff 68%, #ffc0e4 100%);
  border: 1px solid rgba(255, 250, 224, 0.96);
  box-shadow: 0 0 10px rgba(255, 212, 122, 0.68), 0 0 16px rgba(130, 228, 255, 0.38), inset 0 1px 0 rgba(255,255,255,0.85);
}}

/* ── 2★ Gilded Foil & 3★ Prismatic Starlight Collector Effects ── */
.card-slab.star-2 {{
  box-shadow:
    0 0 0 2px rgba(255, 226, 146, 0.82),
    0 0 20px rgba(244, 198, 96, 0.38),
    0 3px 0 var(--card-edge, #1a1820),
    0 12px 24px rgba(0, 0, 0, 0.54);
}}
.card-slab.star-2 .card-inner {{
  box-shadow: inset 0 0 0 1px rgba(255, 228, 150, 0.44);
}}
.card-slab.star-2 .tex-foil,
.card-slab.star-3 .tex-foil {{
  opacity: 0.28;
}}
.card-slab.star-2 .edge-chamfer {{
  box-shadow:
    inset 0 2px 0 rgba(255, 242, 194, 0.78),
    inset 1.5px 0 0 rgba(255, 226, 148, 0.50),
    inset 0 -2px 0 rgba(120, 82, 18, 0.58),
    inset -1.5px 0 0 rgba(120, 82, 18, 0.40);
}}
.card-slab.star-2 .hero-wrap,
.card-slab.star-2 .hud-frame,
.card-slab.star-2 .gallery-box,
.card-slab.star-2 .ny-stage,
.card-slab.star-2 .photo-box,
.card-slab.star-2 .art-window {{
  box-shadow: 0 0 0 1.8px rgba(255, 224, 144, 0.68), 0 0 18px rgba(248, 204, 110, 0.32);
}}

.card-slab.star-3 {{
  box-shadow:
    0 0 0 2.2px rgba(255, 236, 172, 0.94),
    0 0 24px rgba(255, 200, 116, 0.48),
    0 0 38px rgba(126, 226, 255, 0.34),
    0 3px 0 var(--card-edge, #1a1820),
    0 12px 26px rgba(0, 0, 0, 0.58);
}}
.card-slab.star-3 .card-inner {{
  box-shadow: inset 0 0 0 1.2px rgba(255, 238, 180, 0.54);
}}
.card-slab.star-3 .edge-chamfer {{
  box-shadow:
    inset 0 2px 0 rgba(255, 248, 214, 0.88),
    inset 2px 0 0 rgba(162, 238, 255, 0.62),
    inset 0 -2px 0 rgba(255, 170, 218, 0.54),
    inset -2px 0 0 rgba(245, 202, 112, 0.58);
}}
.card-slab.star-3 .hero-wrap,
.card-slab.star-3 .hud-frame,
.card-slab.star-3 .gallery-box,
.card-slab.star-3 .ny-stage,
.card-slab.star-3 .photo-box,
.card-slab.star-3 .art-window {{
  box-shadow:
    0 0 0 2px rgba(255, 232, 162, 0.86),
    0 0 20px rgba(255, 206, 118, 0.40),
    0 0 34px rgba(128, 232, 255, 0.28);
}}
.card-slab.star-3 .holo-seal {{
  background: linear-gradient(135deg, #fff8dc 0%, #ffd670 38%, #9ef0ff 72%, #ffbce2 100%);
  box-shadow: 0 0 8px rgba(255, 218, 128, 0.72), inset 0 1px 1px rgba(255,255,255,0.85);
}}

.star-fx {{
  position: absolute;
  inset: 0;
  pointer-events: none;
  z-index: 22;
  border-radius: 22px;
  overflow: hidden;
}}
.star-fx svg {{
  position: relative;
  z-index: 2;
  display: block;
  width: 100%;
  height: 100%;
}}
.star-fx-2::before {{
  content: "";
  position: absolute;
  inset: 0;
  z-index: 1;
  background: linear-gradient(
    128deg,
    rgba(255, 242, 198, 0.24) 0%,
    transparent 11%,
    transparent 42%,
    rgba(255, 224, 138, 0.14) 46.5%,
    rgba(255, 252, 232, 0.24) 49%,
    rgba(244, 196, 98, 0.12) 51.5%,
    transparent 56%,
    transparent 88%,
    rgba(255, 234, 170, 0.20) 96%,
    transparent 100%
  );
  mix-blend-mode: overlay;
  -webkit-mask-image: radial-gradient(ellipse 68% 60% at 50% 45%, rgba(0,0,0,0.16) 0%, rgba(0,0,0,0.52) 68%, rgba(0,0,0,1) 100%);
  mask-image: radial-gradient(ellipse 68% 60% at 50% 45%, rgba(0,0,0,0.16) 0%, rgba(0,0,0,0.52) 68%, rgba(0,0,0,1) 100%);
}}
.star-fx-3::before {{
  content: "";
  position: absolute;
  inset: 0;
  z-index: 1;
  background:
    repeating-linear-gradient(
      134deg,
      rgba(255, 255, 255, 0.0) 0px,
      rgba(255, 246, 215, 0.055) 1px,
      rgba(155, 240, 255, 0.04) 2px,
      rgba(255, 255, 255, 0.0) 5px
    ),
    linear-gradient(
      124deg,
      rgba(255, 248, 220, 0.26) 0%,
      transparent 10%,
      transparent 29%,
      rgba(255, 138, 198, 0.16) 33%,
      rgba(255, 228, 136, 0.22) 37%,
      rgba(122, 240, 255, 0.20) 41%,
      transparent 45%,
      transparent 66%,
      rgba(198, 152, 255, 0.15) 70%,
      rgba(126, 240, 255, 0.18) 73%,
      rgba(255, 226, 134, 0.18) 76%,
      transparent 81%,
      rgba(255, 234, 166, 0.22) 93%,
      transparent 100%
    );
  mix-blend-mode: screen;
  -webkit-mask-image: radial-gradient(ellipse 68% 60% at 50% 45%, rgba(0,0,0,0.12) 0%, rgba(0,0,0,0.44) 66%, rgba(0,0,0,1) 100%);
  mask-image: radial-gradient(ellipse 68% 60% at 50% 45%, rgba(0,0,0,0.12) 0%, rgba(0,0,0,0.44) 66%, rgba(0,0,0,1) 100%);
}}
.clamp-2 {{
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  overflow: hidden;
}}
.clamp-3 {{
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 3;
  overflow: hidden;
}}

/* Authentic miniature collector print serial rim + holographic seal */
.serial-rim {{
  flex: 0 0 auto;
  height: 22px;
  padding: 0 18px;
  margin-top: auto;
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-family: 'Liberation Mono', 'GachaWenKai', monospace;
  font-size: 9.5px;
  letter-spacing: 0.7px;
  color: rgba(226, 234, 250, 0.62);
  border-top: 1px solid rgba(255, 255, 255, 0.12);
  position: relative;
  z-index: 4;
}}
.serial-light {{
  color: rgba(84, 62, 42, 0.72);
  border-top: 1px solid rgba(139, 106, 70, 0.28);
}}
.sr-right {{
  display: flex;
  align-items: center;
  gap: 6px;
}}
.holo-seal {{
  width: 15px;
  height: 15px;
  border-radius: 50%;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 9px;
  color: #1c1608;
  background: var(--rar-grad);
  box-shadow: inset 0 1px 1px rgba(255,255,255,0.75), 0 1px 3px rgba(0,0,0,0.45);
}}
"""


# ---------------------------------------------------------------------------
# Theme 1: starlight (月夜星轨 — 蓝黑磨砂烫金星盘实体卡)
# ---------------------------------------------------------------------------

def _render_starlight(ctx: dict[str, Any]) -> str:
    rar_a, rar_b, rar_grad = ctx["rar_colors"]
    bezel = (
        "linear-gradient(145deg, #4b3a1c 0%, #c8a454 22%, #fff2c4 42%, #8e6c28 65%, #e7c97c 86%, #453314 100%)"
        if ctx["rarity"] in ("SSR", "UR")
        else (
            "linear-gradient(145deg, #3c3658 0%, #9b8ec9 24%, #ece6ff 45%, #5b6d96 68%, #b3c2e6 88%, #2c314a 100%)"
            if ctx["rarity"] == "SR"
            else "linear-gradient(145deg, #3a4663 0%, #8fa3c4 26%, #dde8f7 46%, #596c8c 70%, #9eb2d1 88%, #2b354d 100%)"
        )
    )
    astrolabe = _ASTROLABE_SVG if ctx["hero_kind"] in ("avatar", "initial") else ""
    css = f"""
    {_font_faces_css()}
    {_PHYSICAL_BASE_CSS}
    :root {{ --rar-a: {rar_a}; --rar-b: {rar_b}; --rar-grad: {rar_grad}; --card-edge: #1e2438; }}
    .card-slab {{
      background: {bezel};
    }}
    .card-inner {{
      background:
        url("{_LINEN_SVG_URI}"),
        radial-gradient(circle at 22% 16%, rgba(124,152,255,0.22), transparent 46%),
        radial-gradient(circle at 80% 74%, rgba(242,200,107,0.14), transparent 48%),
        linear-gradient(168deg, #0b1128 0%, #141e44 52%, #0a1026 100%);
      color: #eef3ff;
      border: 1px solid rgba(255, 240, 195, 0.34);
      box-shadow: inset 0 0 0 1px rgba(0,0,0,0.65);
    }}
    .tex-grain {{ opacity: 0.32; }}
    .star-field {{
      position: absolute; inset: 0; pointer-events: none; z-index: 1; opacity: 0.65;
      background-image:
        radial-gradient(1.6px 1.6px at 12% 18%, #ffe9a8, transparent),
        radial-gradient(1.2px 1.2px at 88% 12%, #c4d7ff, transparent),
        radial-gradient(1.8px 1.8px at 90% 44%, #ffe9a8, transparent),
        radial-gradient(1.3px 1.3px at 10% 62%, #93c5fd, transparent),
        radial-gradient(1.5px 1.5px at 78% 86%, #ffe9a8, transparent),
        radial-gradient(1.2px 1.2px at 24% 89%, #c4d7ff, transparent);
    }}
    .body-pad {{
      flex: 1 1 auto; min-height: 0;
      display: flex; flex-direction: column;
      padding: 14px 16px 10px; position: relative; z-index: 2;
    }}
    .top-bar {{
      flex: 0 0 auto; display: flex; align-items: center; justify-content: space-between;
      margin-bottom: 10px;
    }}
    .meta-left {{ display: flex; flex-direction: column; gap: 2px; }}
    .no-line {{ font-size: 13.5px; font-weight: 700; color: #e2ebff; letter-spacing: 0.8px; display:flex; align-items:center; gap:7px; }}
    .deck-sub {{ font-size: 11.5px; color: #9db0d9; }}
    .rarity-badge {{
      padding: 4px 13px; border-radius: 999px; font-size: 14.5px; font-weight: 800;
      background: var(--rar-grad); color: #121626; letter-spacing: 0.9px;
      border: 1px solid rgba(255,255,255,0.55);
      box-shadow: 0 3px 10px rgba(0,0,0,0.45), inset 0 1px 0 rgba(255,255,255,0.6);
    }}
    .hero-wrap {{
      flex: 1 1 auto; min-height: 245px; position: relative; width: 100%;
      border-radius: 14px; overflow: hidden; margin-bottom: 11px;
      display: flex; align-items: center; justify-content: center;
      background:
        radial-gradient(circle at 50% 48%, rgba(130,162,255,0.22), rgba(7,11,26,0.88) 76%);
      border: 2px solid rgba(242,200,107,0.42);
      box-shadow: inset 0 4px 14px rgba(0,0,0,0.68), 0 4px 14px rgba(0,0,0,0.4);
    }}
    .astrolabe-svg {{
      position: absolute; width: 344px; height: 344px; z-index: 1; pointer-events: none;
    }}
    .av-medallion {{
      width: 234px; height: 234px; padding: 6px;
      box-shadow: 0 14px 32px rgba(0,0,0,0.58), 0 0 36px rgba(242,200,107,0.28);
    }}
    .nameplate {{
      flex: 0 0 auto; text-align: center; margin-bottom: 8px;
      padding: 6px 12px; border-radius: 10px;
      background: linear-gradient(180deg, rgba(255,255,255,0.08), rgba(10,16,38,0.55));
      border: 1px solid rgba(242,200,107,0.34);
      box-shadow: inset 0 1px 0 rgba(255,255,255,0.18), 0 3px 8px rgba(0,0,0,0.3);
    }}
    .char-name {{ font-size: 25px; font-weight: 800; color: #f8fbff; letter-spacing: 0.6px; line-height: 1.2; }}
    .char-title {{
      margin-top: 2px; font-size: 18px; font-family: 'GachaCute', 'GachaWenKai', sans-serif;
      background: var(--rar-grad); -webkit-background-clip: text; -webkit-text-fill-color: transparent;
    }}
    .quote-box {{
      flex: 0 0 auto; margin-bottom: 8px; padding: 7px 12px; border-radius: 10px;
      background: rgba(255,255,255,0.055); border: 1px solid rgba(255,255,255,0.11);
      font-size: 14px; line-height: 1.45; color: #dbe6ff; text-align: center;
    }}
    .tags-row {{ flex: 0 0 auto; display: flex; flex-wrap: wrap; justify-content: center; gap: 6px; margin-bottom: 6px; }}
    .tag {{
      padding: 2px 10px; border-radius: 999px; font-size: 12px;
      background: rgba(242,200,107,0.12); border: 1px solid rgba(242,200,107,0.36); color: #f7dc94;
    }}
    .rel-line {{ flex: 0 0 auto; font-size: 12px; color: #a7b8df; text-align: center; margin-bottom: 6px; }}
    .skill-panel {{
      flex: 0 0 auto; margin-top: 2px; padding: 10px 14px 10px 16px;
      border-radius: 12px; background: rgba(9,15,34,0.78);
      border: 1px solid rgba(255,255,255,0.13);
      border-left: 3.5px solid var(--rar-a);
      box-shadow: inset 0 2px 8px rgba(0,0,0,0.45);
    }}
    .skill-head {{ font-size: 16.5px; font-family: 'GachaCute', 'GachaWenKai', sans-serif; color: #ffd982; margin-bottom: 4px; }}
    .skill-body {{ font-size: 14px; line-height: 1.48; color: #e2ebff; }}
    .footer-notes {{
      flex: 0 0 auto; margin-top: 9px; padding-top: 7px;
      border-top: 1px solid rgba(242,200,107,0.22);
      display: flex; flex-direction: column; gap: 3px;
    }}
    .note-main {{ font-size: 13px; line-height: 1.4; color: #b7c8ec; }}
    .note-whisper {{ font-size: 13px; line-height: 1.4; color: #ffd982; }}
    {ctx['custom_css']}
    """
    quote_html = f'<div class="quote-box clamp-2">“{_esc(ctx["quote"])}”</div>' if ctx["quote"] else ""
    sub_title_html = f'<div class="char-title">「{_esc(ctx["subtitle_title"])}」</div>' if ctx["subtitle_title"] else ""
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>{css}</style></head>
    <body><div id="card-root">
      <div class="card-slab rarity-{ctx['rarity']} star-{_star_tier(ctx['stars'])}">
        <div class="card-inner">
          <div class="star-field"></div>
          <div class="body-pad">
            <div class="top-bar">
              <div class="meta-left">
                <div class="no-line">{_esc(ctx['card_label'])} {_stars_html(ctx['stars'])}</div>
                <div class="deck-sub">{_esc(ctx['deck_badge'])} · {_esc(ctx['type_label'])}</div>
              </div>
              <div class="rarity-badge">{_esc(ctx['rarity_label'])}</div>
            </div>
            <div class="hero-wrap">{astrolabe}{ctx['hero_html']}</div>
            <div class="nameplate">
              <div class="char-name">{_esc(ctx['display_name'])}</div>
              {sub_title_html}
            </div>
            {quote_html}
            {_tags_html(ctx['card'], 'starlight')}
            <div class="skill-panel">
              <div class="skill-head">✦ 技能<span class="dot"> · </span>{_esc(ctx['skill_name'])}</div>
              <div class="skill-body clamp-3">{_esc(ctx['skill_text'])}</div>
            </div>
            <div class="footer-notes">
              {_whispers_html(ctx['persona_name'], ctx['note'], ctx['extra_notes'])}
            </div>
          </div>
          {_serial_rim_html(ctx)}
        </div>
        <div class="tex-grain"></div>
        <div class="tex-foil"></div>
        {_star_fx_html(ctx['stars'])}
        <div class="edge-chamfer"></div>
      </div>
    </div></body></html>"""


# ---------------------------------------------------------------------------
# Theme 2: cyber_terminal (赛博终端 — 拉丝钛合金全息芯片实体卡)
# ---------------------------------------------------------------------------

def _render_cyber_terminal(ctx: dict[str, Any]) -> str:
    rar_a, rar_b, rar_grad = ctx["rar_colors"]
    accent = (ctx["style_config"].get("accent") or "#22d3ee") if ctx["rarity"] == "R" else rar_a
    css = f"""
    {_font_faces_css()}
    {_PHYSICAL_BASE_CSS}
    :root {{ --rar-a: {accent}; --rar-b: {rar_b}; --rar-grad: {rar_grad}; --card-edge: #151c28; }}
    .card-slab {{
      background:
        url("{_BRUSHED_SVG_URI}"),
        linear-gradient(148deg, #4b5a72 0%, #1c2434 24%, #6a7d99 44%, #1a2333 66%, #455670 88%, #161d2b 100%);
      background-blend-mode: overlay, normal;
    }}
    .screw {{
      position: absolute; width: 6px; height: 6px; border-radius: 50%; z-index: 26;
      background: radial-gradient(circle at 35% 35%, #d6e2f0, #39465a 70%);
      box-shadow: inset 0 1px 1px rgba(0,0,0,0.8), 0 0.5px 0 rgba(255,255,255,0.5);
    }}
    .s-tl {{ top: 5px; left: 5px; }}
    .s-tr {{ top: 5px; right: 5px; }}
    .s-bl {{ bottom: 5px; left: 5px; }}
    .s-br {{ bottom: 5px; right: 5px; }}
    .card-inner {{
      background:
        repeating-linear-gradient(0deg, rgba(34,211,238,0.03) 0px, rgba(34,211,238,0.03) 1px, transparent 1px, transparent 4px),
        linear-gradient(90deg, rgba(34,211,238,0.035) 1px, transparent 1px),
        linear-gradient(0deg, rgba(34,211,238,0.035) 1px, transparent 1px),
        linear-gradient(160deg, #070b15 0%, #0d172b 54%, #130b22 100%);
      background-size: auto, 24px 24px, 24px 24px, auto;
      color: #e6f6ff;
      border: 1.5px solid rgba(103, 232, 249, 0.42);
      box-shadow: inset 0 0 18px rgba(0,0,0,0.75);
    }}
    .tex-grain {{
      background-image: url("{_BRUSHED_SVG_URI}");
      background-size: 180px 180px;
      opacity: 0.16;
    }}
    .body-pad {{
      flex: 1 1 auto; min-height: 0;
      display: flex; flex-direction: column;
      padding: 13px 15px 9px; position: relative; z-index: 2;
    }}
    .hud-header {{
      flex: 0 0 auto; display: flex; justify-content: space-between; align-items: center;
      border-bottom: 1px solid rgba(34,211,238,0.32); padding-bottom: 8px; margin-bottom: 10px;
      font-family: 'Liberation Mono', 'WenQuanYi Zen Hei Mono', monospace;
    }}
    .hud-left {{ display: flex; align-items: center; gap: 9px; }}
    .emv-chip {{ width: 30px; height: 22px; flex: 0 0 auto; filter: drop-shadow(0 2px 4px rgba(0,0,0,0.6)); }}
    .hud-path {{ font-size: 12px; color: #67e8f9; letter-spacing: 0.5px; }}
    .hud-sub {{ font-size: 11px; color: #94a3b8; margin-top: 2px; display:flex; align-items:center; gap:6px; }}
    .hud-rarity {{
      padding: 4px 12px; font-size: 14px; font-weight: 800; letter-spacing: 1.2px;
      background: var(--rar-grad); color: #050811;
      clip-path: polygon(8px 0, 100% 0, calc(100% - 8px) 100%, 0 100%);
      box-shadow: 0 3px 10px rgba(0,0,0,0.5);
    }}
    .hud-frame {{
      flex: 1 1 auto; min-height: 240px; position: relative; width: 100%; margin-bottom: 10px;
      background: radial-gradient(circle at 50% 50%, rgba(34,211,238,0.14), rgba(4,8,18,0.92) 74%);
      border: 1.5px solid rgba(34,211,238,0.52);
      border-radius: 10px;
      overflow: hidden; display: flex; align-items: center; justify-content: center;
      box-shadow: inset 0 4px 16px rgba(0,0,0,0.82), 0 0 22px rgba(34,211,238,0.12);
    }}
    .hud-corner {{
      position: absolute; font-family: 'Liberation Mono', monospace; font-size: 10px;
      color: #22d3ee; background: rgba(5,10,20,0.82); padding: 2px 7px; z-index: 4;
    }}
    .hud-tl {{ top: 8px; left: 8px; border-left: 2px solid #22d3ee; }}
    .hud-br {{ bottom: 8px; right: 8px; border-right: 2px solid #f472b6; color: #f472b6; }}
    .hud-reticle-svg {{
      position: absolute; inset: 0; width: 100%; height: 100%; z-index: 1; pointer-events: none;
    }}
    .duo-stage {{ gap: 22px; }}
    .duo-ring {{ width: 168px; height: 168px; padding: 4.5px; box-shadow: 0 0 26px rgba(34,211,238,0.36); }}
    .av-medallion {{ width: 224px; height: 224px; }}
    .id-plate {{
      flex: 0 0 auto; margin-bottom: 7px; padding: 6px 12px;
      background: linear-gradient(90deg, rgba(34,211,238,0.12), rgba(15,23,42,0.82));
      border-left: 3px solid var(--rar-a); border-right: 1px solid rgba(148,163,184,0.22);
      border-top: 1px solid rgba(148,163,184,0.18); border-bottom: 1px solid rgba(148,163,184,0.18);
    }}
    .char-name {{ font-size: 24px; font-weight: 800; color: #f8fafc; line-height: 1.2; }}
    .char-title {{ font-size: 15.5px; color: var(--rar-a); font-weight: 700; margin-top: 2px; }}
    .term-quote {{
      flex: 0 0 auto; font-family: 'Liberation Mono', 'GachaWenKai', monospace;
      padding: 6px 11px; background: rgba(34,211,238,0.07);
      border-left: 2.5px solid #f472b6; font-size: 13.5px; line-height: 1.45; color: #e2e8f0;
      margin-bottom: 7px;
    }}
    .tags-row {{ flex: 0 0 auto; display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 5px; }}
    .tag {{
      font-family: 'Liberation Mono', 'GachaWenKai', monospace;
      font-size: 11.5px; padding: 2px 7px; color: #67e8f9;
      background: rgba(15,23,42,0.9); border: 1px solid rgba(34,211,238,0.38);
    }}
    .rel-line {{ flex: 0 0 auto; font-size: 11.5px; color: #94a3b8; margin-bottom: 5px; font-family: 'Liberation Mono', 'GachaWenKai', monospace; }}
    .code-skill {{
      flex: 0 0 auto; background: rgba(3,7,18,0.86); border: 1px solid rgba(148,163,184,0.28);
      border-top: 2px solid var(--rar-a); padding: 9px 13px; margin-top: 2px;
      box-shadow: inset 0 2px 8px rgba(0,0,0,0.55);
    }}
    .code-head {{
      font-family: 'Liberation Mono', 'GachaWenKai', monospace;
      font-size: 14.5px; font-weight: 700; color: #f472b6; margin-bottom: 4px;
    }}
    .code-body {{ font-size: 13.5px; line-height: 1.46; color: #cbd5e1; }}
    .console-foot {{
      flex: 0 0 auto; margin-top: 8px; padding-top: 7px; border-top: 1px dashed rgba(34,211,238,0.28);
      font-family: 'Liberation Mono', 'GachaWenKai', monospace;
      display: flex; flex-direction: column; gap: 3px;
    }}
    .note-main {{ font-size: 12.5px; color: #94a3b8; }}
    .note-whisper {{ font-size: 12.5px; color: #fde047; }}
    {ctx['custom_css']}
    """
    quote_html = f'<div class="term-quote clamp-2">&gt; “{_esc(ctx["quote"])}”</div>' if ctx["quote"] else ""
    sub_title_html = f'<div class="char-title">// {_esc(ctx["subtitle_title"])}</div>' if ctx["subtitle_title"] else ""
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>{css}</style></head>
    <body><div id="card-root">
      <div class="card-slab rarity-{ctx['rarity']} star-{_star_tier(ctx['stars'])}">
        <div class="screw s-tl"></div><div class="screw s-tr"></div>
        <div class="screw s-bl"></div><div class="screw s-br"></div>
        <div class="card-inner">
          <div class="body-pad">
            <div class="hud-header">
              <div class="hud-left">
                {_EMV_CHIP_SVG}
                <div>
                  <div class="hud-path">SYS:// {_esc(ctx['deck_badge'])}</div>
                  <div class="hud-sub">{_esc(ctx['card_label'])} · {_esc(ctx['type_label'])} {_stars_html(ctx['stars'])}</div>
                </div>
              </div>
              <div class="hud-rarity">{_esc(ctx['rarity_label'])}</div>
            </div>
            <div class="hud-frame">
              {_CYBER_HUD_SVG if not ctx["is_art"] else ""}
              <div class="hud-corner hud-tl">REC ● LIVE</div>
              <div class="hud-corner hud-br">{_esc(ctx['seq_text'])}</div>
              {ctx['hero_html']}
            </div>
            <div class="id-plate">
              <div class="char-name">{_esc(ctx['display_name'])}</div>
              {sub_title_html}
            </div>
            {quote_html}
            {_tags_html(ctx['card'], 'cyber_terminal')}
            <div class="code-skill">
              <div class="code-head">fn {_esc(ctx['skill_name'])}()</div>
              <div class="code-body clamp-3">{_esc(ctx['skill_text'])}</div>
            </div>
            <div class="console-foot">
              {_whispers_html(ctx['persona_name'], ctx['note'], ctx['extra_notes'])}
            </div>
          </div>
          {_serial_rim_html(ctx)}
        </div>
        <div class="tex-grain"></div>
        <div class="tex-foil"></div>
        {_star_fx_html(ctx['stars'])}
        <div class="edge-chamfer"></div>
      </div>
    </div></body></html>"""


# ---------------------------------------------------------------------------
# Theme 3: polaroid_zine (拍立得手账 — 压纹棉纸浮雕胶片实体卡)
# ---------------------------------------------------------------------------

def _render_polaroid_zine(ctx: dict[str, Any]) -> str:
    rar_a, rar_b, rar_grad = ctx["rar_colors"]
    stamp_color = "#b83227" if ctx["rarity"] in ("UR", "SSR") else ("#6d3cc8" if ctx["rarity"] == "SR" else "#2a5d96")
    css = f"""
    {_font_faces_css()}
    {_PHYSICAL_BASE_CSS}
    :root {{ --rar-a: {stamp_color}; --rar-b: {rar_b}; --rar-grad: {rar_grad}; --card-edge: #6d472c; }}
    .card-slab {{
      background:
        url("{_GRAIN_SVG_URI}"),
        linear-gradient(150deg, #cb986a 0%, #9f673f 34%, #ddb084 56%, #8e5833 84%, #b57e52 100%);
      background-blend-mode: soft-light, normal;
    }}
    .card-inner {{
      background:
        radial-gradient(rgba(120,96,68,0.14) 1px, transparent 1px),
        linear-gradient(168deg, #fcf7ec 0%, #f3e7cf 100%);
      background-size: 16px 16px, auto;
      color: #2f261e;
      border: 1.5px solid #8c6340;
      box-shadow: inset 0 0 0 3px #faf3e4, inset 0 0 0 4px rgba(140,99,64,0.38);
    }}
    .tex-grain {{ opacity: 0.28; mix-blend-mode: multiply; }}
    .body-pad {{
      flex: 1 1 auto; min-height: 0;
      display: flex; flex-direction: column;
      padding: 13px 15px 9px; position: relative; z-index: 2;
    }}
    .zine-top {{
      flex: 0 0 auto; display: flex; justify-content: space-between; align-items: center;
      margin-bottom: 9px;
    }}
    .zine-label {{
      display: inline-block; padding: 3px 11px; background: #fffbf0;
      border: 1.2px solid #bfa480; border-radius: 5px;
      font-size: 12.5px; font-weight: 700; color: #5c4530;
      box-shadow: 1.5px 2px 0 rgba(139,109,75,0.22);
    }}
    .zine-no {{ margin-top: 3px; font-size: 11.5px; color: #876c52; display:flex; align-items:center; gap:5px; }}
    .stamp {{
      padding: 4px 11px; border: 2px dashed {stamp_color}; border-radius: 8px;
      color: {stamp_color}; font-size: 15px; font-weight: 800; letter-spacing: 0.8px;
      transform: rotate(6deg); background: rgba(255,255,255,0.55);
    }}
    .polaroid {{
      flex: 1 1 auto; min-height: 250px;
      position: relative; background: #ffffff; padding: 10px 10px 10px;
      border-radius: 5px; transform: rotate(-0.8deg); margin: 3px 4px 12px;
      display: flex; flex-direction: column;
      border: 1px solid rgba(160,130,96,0.35);
      box-shadow: 0 8px 18px rgba(74,52,29,0.20), 0 1px 4px rgba(74,52,29,0.12);
    }}
    .tape {{
      position: absolute; top: -11px; width: 76px; height: 19px; z-index: 4;
      background: rgba(244,185,118,0.65); border-left: 1px dashed rgba(255,255,255,0.7);
      border-right: 1px dashed rgba(255,255,255,0.7);
    }}
    .tape-l {{ left: 16px; transform: rotate(-14deg); }}
    .tape-r {{ right: 16px; transform: rotate(12deg); background: rgba(167,210,192,0.65); }}
    .photo-box {{
      flex: 1 1 auto; min-height: 195px; width: 100%; overflow: hidden; border-radius: 2px;
      background: #ffffff; display: flex; align-items: center; justify-content: center;
      box-shadow: inset 0 1px 4px rgba(0,0,0,0.14);
    }}
    .hero-portrait {{ background: #ffffff; padding: 2px; }}
    .polaroid-cap {{
      flex: 0 0 auto; margin-top: 8px; display: flex; align-items: baseline; justify-content: space-between;
      padding: 0 4px; gap: 8px;
    }}
    .char-name {{ font-size: 22px; font-weight: 800; color: #2a2018; }}
    .char-title {{ font-size: 16.5px; font-family: 'GachaCute', 'GachaWenKai', sans-serif; color: {stamp_color}; }}
    .quote-hl {{
      flex: 0 0 auto; margin: 0 2px 7px; padding: 2px 4px;
      font-size: 14px; line-height: 1.55; color: #3b2e22; font-weight: 600;
    }}
    .hl-mark {{
      background: linear-gradient(transparent 54%, rgba(253,224,71,0.62) 54%);
      padding: 0 4px; box-decoration-break: clone; -webkit-box-decoration-break: clone;
    }}
    .tags-row {{ flex: 0 0 auto; display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 6px; }}
    .tag {{
      padding: 2px 10px; border-radius: 999px; font-size: 12px;
      background: #fffdf8; border: 1.2px solid #d5bd99; color: #6e5237;
    }}
    .rel-line {{ flex: 0 0 auto; font-size: 12px; color: #7c6248; margin-bottom: 5px; }}
    .memo-skill {{
      flex: 0 0 auto; background: #fffdf8; border: 1.2px solid #d8c7ac; border-radius: 10px;
      padding: 9px 14px;
      background-image: repeating-linear-gradient(transparent, transparent 23px, rgba(191,167,132,0.26) 24px);
      box-shadow: inset 0 1px 3px rgba(120,90,50,0.08);
    }}
    .memo-head {{ font-size: 16px; font-family: 'GachaCute', 'GachaWenKai', sans-serif; color: #b45309; margin-bottom: 3px; }}
    .memo-body {{ font-size: 14px; line-height: 1.5; color: #3d3126; }}
    .zine-foot {{
      flex: 0 0 auto; margin-top: 8px; padding-top: 6px; border-top: 1.2px dashed #cbb595;
      display: flex; flex-direction: column; gap: 3px;
    }}
    .note-main {{ font-size: 13px; color: #5b4837; }}
    .note-whisper {{ font-size: 13px; color: #b45309; font-weight: 700; }}
    .stars.stars-1 {{ color: #d97706; text-shadow: none; }}
    {ctx['custom_css']}
    """
    quote_html = f'<div class="quote-hl clamp-2"><span class="hl-mark">“{_esc(ctx["quote"])}”</span></div>' if ctx["quote"] else ""
    sub_title_html = f'<div class="char-title">「{_esc(ctx["subtitle_title"])}」</div>' if ctx["subtitle_title"] else ""
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>{css}</style></head>
    <body><div id="card-root">
      <div class="card-slab rarity-{ctx['rarity']} star-{_star_tier(ctx['stars'])}">
        <div class="card-inner">
          <div class="body-pad">
            <div class="zine-top">
              <div>
                <div class="zine-label">{_esc(ctx.get('emblem') or '✎')} {_esc(ctx['deck_badge'])}</div>
                <div class="zine-no">{_esc(ctx['card_label'])} · {_esc(ctx['type_label'])} {_stars_html(ctx['stars'])}</div>
              </div>
              <div class="stamp">{_esc(ctx['rarity_label'])}</div>
            </div>
            <div class="polaroid">
              <div class="tape tape-l"></div>
              <div class="tape tape-r"></div>
              <div class="photo-box">{ctx['hero_html']}</div>
              <div class="polaroid-cap">
                <div class="char-name">{_esc(ctx['display_name'])}</div>
                {sub_title_html}
              </div>
            </div>
            {quote_html}
            {_tags_html(ctx['card'], 'polaroid_zine')}
            <div class="memo-skill">
              <div class="memo-head">✿ {_esc(ctx['skill_name'])}</div>
              <div class="memo-body clamp-3">{_esc(ctx['skill_text'])}</div>
            </div>
            <div class="zine-foot">
              {_whispers_html(ctx['persona_name'], ctx['note'], ctx['extra_notes'])}
            </div>
          </div>
          {_serial_rim_html(ctx, light=True)}
        </div>
        <div class="tex-grain"></div>
        <div class="tex-foil"></div>
        {_star_fx_html(ctx['stars'])}
        <div class="edge-chamfer"></div>
      </div>
    </div></body></html>"""


# ---------------------------------------------------------------------------
# Theme 4: festive_seal (贺岁国风御守 — 朱红漆器24K金箔雕版实体卡)
# ---------------------------------------------------------------------------

def _render_festive_seal(ctx: dict[str, Any]) -> str:
    rar_a, rar_b, rar_grad = ctx["rar_colors"]
    v_calligraphy = ctx["subtitle_title"] or ctx["deck_badge"]
    css = f"""
    {_font_faces_css()}
    {_PHYSICAL_BASE_CSS}
    :root {{ --rar-a: #f5cf73; --rar-b: #ff9a76; --rar-grad: {rar_grad}; --card-edge: #42120a; }}
    .card-slab {{
      background:
        url("{_GRAIN_SVG_URI}"),
        linear-gradient(142deg, #6b4714 0%, #dfb252 24%, #fff1be 44%, #a67622 68%, #f0ca72 88%, #59390e 100%);
      background-blend-mode: overlay, normal;
    }}
    .card-inner {{
      background:
        radial-gradient(circle at 20% 14%, rgba(255,214,120,0.20), transparent 42%),
        radial-gradient(circle at 82% 84%, rgba(255,150,80,0.16), transparent 46%),
        linear-gradient(166deg, #74101b 0%, #4d0911 54%, #2c0409 100%);
      color: #fdf4e3;
      border: 1.5px solid rgba(255, 232, 165, 0.55);
      box-shadow: inset 0 0 0 3px rgba(72, 9, 16, 0.9), inset 0 0 0 4px rgba(245, 207, 115, 0.36);
    }}
    .kf {{ position: absolute; width: 16px; height: 16px; z-index: 3; pointer-events: none; }}
    .kf-tl {{ top: 5px; left: 5px; }}
    .kf-tr {{ top: 5px; right: 5px; transform: scaleX(-1); }}
    .kf-bl {{ bottom: 26px; left: 5px; transform: scaleY(-1); }}
    .kf-br {{ bottom: 26px; right: 5px; transform: scale(-1); }}
    .kf-svg {{ width: 100%; height: 100%; }}
    .body-pad {{
      flex: 1 1 auto; min-height: 0;
      display: flex; flex-direction: column;
      padding: 15px 18px 10px; position: relative; z-index: 2;
    }}
    .fest-top {{
      flex: 0 0 auto; display: flex; justify-content: space-between; align-items: center;
      margin-bottom: 10px; padding: 0 8px;
    }}
    .fest-deck {{ font-size: 14.5px; font-weight: 800; color: #f6d37b; letter-spacing: 1.6px; }}
    .fest-sub {{ font-size: 11.5px; color: #e8c3a0; margin-top: 2px; display:flex; align-items:center; gap:6px; }}
    .fest-badge {{
      padding: 4px 13px; border-radius: 5px; font-size: 14.5px; font-weight: 800;
      background: linear-gradient(135deg, #fff0ba, #d69835 55%, #fbe08e); color: #4b0910;
      border: 1px solid #fff6d4; box-shadow: 0 3px 10px rgba(0,0,0,0.45);
    }}
    .stage {{
      flex: 1 1 auto; min-height: 245px; display: flex; gap: 10px; align-items: stretch; margin-bottom: 11px;
    }}
    .art-window {{
      flex: 1; height: 100%; border-radius: 11px; overflow: hidden;
      border: 2px solid #f5cf73;
      background: radial-gradient(circle, rgba(245,207,115,0.14), rgba(30,4,8,0.8));
      display: flex; align-items: center; justify-content: center;
      box-shadow: inset 0 4px 14px rgba(0,0,0,0.68), 0 6px 18px rgba(0,0,0,0.45);
    }}
    .v-seal-col {{
      width: 44px; flex: 0 0 44px; display: flex; flex-direction: column; align-items: center;
      justify-content: space-between; padding: 4px 0;
    }}
    .v-title {{
      writing-mode: vertical-rl; text-orientation: upright;
      font-size: 17px; font-weight: 700; letter-spacing: 2.5px; color: #ffe8a8;
      max-height: 220px; overflow: hidden;
      text-shadow: 0 2px 8px rgba(0,0,0,0.6);
    }}
    .red-chop {{
      writing-mode: vertical-rl; padding: 5px 4px;
      background: #b91c1c; border: 1.8px solid #f5cf73; border-radius: 4px;
      color: #fff6db; font-size: 11.5px; font-weight: 800; letter-spacing: 2px;
      box-shadow: 0 3px 10px rgba(0,0,0,0.42), inset 0 1px 0 rgba(255,255,255,0.25);
    }}
    .scroll-card {{
      flex: 0 0 auto;
      background:
        url("{_GRAIN_SVG_URI}"),
        linear-gradient(180deg, #fdf6e7 0%, #f4e2c2 100%);
      background-blend-mode: multiply, normal;
      color: #361712; border-radius: 11px; padding: 10px 14px;
      border: 1.8px solid #d4a147;
      box-shadow: 0 6px 16px rgba(0,0,0,0.40), inset 0 1px 0 rgba(255,255,255,0.7);
    }}
    .char-name {{ font-size: 23px; font-weight: 800; color: #5c0c14; text-align: center; line-height: 1.2; }}
    .scroll-quote {{
      margin-top: 6px; padding: 5px 10px; border-left: 3px solid #b91c1c;
      background: rgba(185,28,28,0.06); font-size: 13.5px; line-height: 1.44; color: #4a211b;
    }}
    .tags-row {{ display: flex; flex-wrap: wrap; justify-content: center; gap: 4px; margin-top: 6px; }}
    .tag {{ font-size: 12px; font-weight: 700; color: #991b1b; }}
    .rel-line {{ margin-top: 4px; font-size: 12px; color: #7c4a32; text-align: center; }}
    .scroll-skill {{ margin-top: 7px; padding-top: 6px; border-top: 1px dashed rgba(153,27,27,0.32); }}
    .skill-head {{ font-size: 15.5px; font-weight: 800; color: #991b1b; margin-bottom: 2px; }}
    .skill-body {{ font-size: 13.5px; line-height: 1.46; color: #3b231e; }}
    .fest-foot {{
      flex: 0 0 auto; margin-top: 8px; padding: 0 12px;
      display: flex; flex-direction: column; gap: 3px;
    }}
    .note-main {{ font-size: 12.5px; color: #f1d8b5; }}
    .note-whisper {{ font-size: 12.5px; color: #ffe7a3; font-weight: 700; }}
    {ctx['custom_css']}
    """
    quote_html = f'<div class="scroll-quote clamp-2">“{_esc(ctx["quote"])}”</div>' if ctx["quote"] else ""
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>{css}</style></head>
    <body><div id="card-root">
      <div class="card-slab rarity-{ctx['rarity']} star-{_star_tier(ctx['stars'])}">
        <div class="card-inner">
          <div class="kf kf-tl">{_KEYFRET_CORNER_SVG}</div>
          <div class="kf kf-tr">{_KEYFRET_CORNER_SVG}</div>
          <div class="kf kf-bl">{_KEYFRET_CORNER_SVG}</div>
          <div class="kf kf-br">{_KEYFRET_CORNER_SVG}</div>
          <div class="body-pad">
            <div class="fest-top">
              <div>
                <div class="fest-deck">{_esc(ctx.get('emblem') or '❖')} {_esc(ctx['deck_badge'])}</div>
                <div class="fest-sub">{_esc(ctx['card_label'])} · {_esc(ctx['seq_text'])} {_stars_html(ctx['stars'])}</div>
              </div>
              <div class="fest-badge">{_esc(ctx['rarity_label'])}</div>
            </div>
            <div class="stage">
              <div class="art-window">{ctx['hero_html']}</div>
              <div class="v-seal-col">
                <div class="v-title">{_esc(v_calligraphy)}</div>
                <div class="red-chop">{_esc(ctx['type_label'])}印</div>
              </div>
            </div>
            <div class="scroll-card">
              <div class="char-name">{_esc(ctx['display_name'])}</div>
              {quote_html}
              {_tags_html(ctx['card'], 'festive_seal')}
              <div class="scroll-skill">
                <div class="skill-head">【{_esc(ctx['skill_name'])}】</div>
                <div class="skill-body clamp-3">{_esc(ctx['skill_text'])}</div>
              </div>
            </div>
            <div class="fest-foot">
              {_whispers_html(ctx['persona_name'], ctx['note'], ctx['extra_notes'])}
            </div>
          </div>
          {_serial_rim_html(ctx)}
        </div>
        <div class="tex-grain"></div>
        <div class="tex-foil"></div>
        {_star_fx_html(ctx['stars'])}
        <div class="edge-chamfer"></div>
      </div>
    </div></body></html>"""


# ---------------------------------------------------------------------------
# Theme 5: magazine_full (杂志全幅封面 — 满幅SAR镭射全息精装实体卡)
# ---------------------------------------------------------------------------

def _render_magazine_full(ctx: dict[str, Any]) -> str:
    rar_a, rar_b, rar_grad = ctx["rar_colors"]
    bezel = (
        "linear-gradient(135deg, #2a213b 0%, #ff8fc2 22%, #ffe399 42%, #8af3ff 62%, #c792ff 82%, #201a2e 100%)"
        if ctx["rarity"] == "UR"
        else (
            "linear-gradient(135deg, #5e4316 0%, #e6bc5c 28%, #fff3c7 48%, #a67824 72%, #f1cf7a 100%)"
            if ctx["rarity"] == "SSR"
            else "linear-gradient(135deg, #2f3347 0%, #9fa9c7 30%, #eef2ff 50%, #5b6380 78%, #26293a 100%)"
        )
    )
    css = f"""
    {_font_faces_css()}
    {_PHYSICAL_BASE_CSS}
    :root {{ --rar-a: {rar_a}; --rar-b: {rar_b}; --rar-grad: {rar_grad}; --card-edge: #1b1626; }}
    .card-slab {{
      background: {bezel};
    }}
    .card-inner {{
      background: #0c0b12;
      color: #ffffff;
      border: 1px solid rgba(255,255,255,0.45);
    }}
    .bg-art {{
      position: absolute; inset: 0; z-index: 1;
      background: radial-gradient(circle at 50% 30%, #2b1e3f, #0c0b12 75%);
      display: flex; align-items: center; justify-content: center;
    }}
    .bg-art .hero-img {{ object-fit: cover; object-position: center 12%; }}
    .cover-scrim {{
      position: absolute; inset: 0; z-index: 2; pointer-events: none;
      background: linear-gradient(
        180deg,
        rgba(9,8,15,0.88) 0%,
        rgba(9,8,15,0.52) 15%,
        rgba(9,8,15,0.06) 33%,
        rgba(9,8,15,0.14) 52%,
        rgba(9,8,15,0.88) 68%,
        rgba(9,8,15,0.97) 100%
      );
    }}
    .masthead {{
      position: relative; z-index: 4;
      padding: 14px 16px 0;
      display: flex; justify-content: space-between; align-items: flex-start;
    }}
    .mag-brand {{
      font-family: 'Liberation Mono', monospace;
      font-size: 10.5px; font-weight: 800; letter-spacing: 2.2px; color: rgba(255,255,255,0.92);
      text-transform: uppercase; text-shadow: 0 2px 8px rgba(0,0,0,0.95);
    }}
    .mag-deck {{ font-size: 20px; font-weight: 800; margin-top: 2px; text-shadow: 0 3px 14px rgba(0,0,0,0.9); }}
    .mag-badge {{
      padding: 4px 13px; border-radius: 5px; font-size: 14.5px; font-weight: 900;
      background: var(--rar-grad); color: #0d0c12; letter-spacing: 0.9px;
      border: 1px solid rgba(255,255,255,0.65);
      box-shadow: 0 4px 14px rgba(0,0,0,0.55);
    }}
    .side-meta {{
      position: absolute; left: 476px; top: 82px; z-index: 4;
      transform-origin: 0 0; transform: rotate(90deg); white-space: nowrap;
      font-family: 'Liberation Mono', 'GachaWenKai', monospace;
      font-size: 10px; letter-spacing: 1.8px; color: rgba(255,255,255,0.94);
      padding: 2.5px 8px; border-radius: 4px; background: rgba(10, 9, 16, 0.78);
      border: 1px solid rgba(255,255,255,0.18);
      text-shadow: 0 1px 4px rgba(0,0,0,0.98), 0 0 8px rgba(0,0,0,0.9);
    }}
    .spacer {{ flex: 1 1 auto; min-height: 220px; }}
    .glass-lore {{
      position: relative; z-index: 4; flex: 0 0 auto;
      margin: 0 12px 8px; padding: 11px 14px 10px;
      border-radius: 12px;
      background: rgba(14, 12, 22, 0.82);
      backdrop-filter: blur(10px);
      -webkit-backdrop-filter: blur(10px);
      border: 1px solid rgba(255, 255, 255, 0.22);
      border-top: 1.5px solid var(--rar-a);
      box-shadow: 0 8px 24px rgba(0,0,0,0.55), inset 0 1px 0 rgba(255,255,255,0.18);
    }}
    .head-row {{ display: flex; align-items: baseline; justify-content: space-between; gap: 8px; }}
    .char-name {{ font-size: 27px; font-weight: 900; line-height: 1.15; text-shadow: 0 3px 12px rgba(0,0,0,0.8); }}
    .char-title {{
      margin-top: 2px; font-size: 17.5px; font-family: 'GachaCute', 'GachaWenKai', sans-serif;
      color: var(--rar-a); text-shadow: 0 2px 10px rgba(0,0,0,0.8);
    }}
    .pull-quote {{
      margin-top: 7px; padding: 5px 10px; border-left: 2.5px solid var(--rar-a);
      background: rgba(255,255,255,0.06); font-size: 13.5px; line-height: 1.44; color: #f1f5f9;
    }}
    .tags-row {{ display: flex; flex-wrap: wrap; gap: 6px; margin-top: 7px; }}
    .tag {{
      padding: 2px 9px; border-radius: 4px; font-size: 11.5px; font-weight: 700;
      background: rgba(255,255,255,0.10); color: var(--rar-a); border: 1px solid rgba(255,255,255,0.14);
    }}
    .rel-line {{ font-size: 11.5px; color: #cbd5e1; margin-top: 5px; }}
    .ed-skill {{
      margin-top: 7px; padding-top: 7px; border-top: 1px solid rgba(255,255,255,0.14);
    }}
    .skill-head {{ font-size: 15px; font-weight: 800; color: #ffffff; margin-bottom: 2px; }}
    .skill-body {{ font-size: 13.5px; line-height: 1.45; color: #d4d8e4; }}
    .ed-foot {{
      margin-top: 7px; padding-top: 6px; border-top: 1px solid rgba(255,255,255,0.12);
      display: flex; align-items: flex-end; justify-content: space-between; gap: 8px;
    }}
    .ed-notes {{ display: flex; flex-direction: column; gap: 2px; flex: 1; min-width: 0; }}
    .note-main {{ font-size: 12px; color: #a7b0c2; }}
    .note-whisper {{ font-size: 12px; color: var(--rar-a); font-weight: 700; }}
    .mag-barcode {{ width: 64px; height: 15px; color: rgba(255,255,255,0.58); flex: 0 0 auto; }}
    {ctx['custom_css']}
    """
    quote_html = f'<div class="pull-quote clamp-2">“{_esc(ctx["quote"])}”</div>' if ctx["quote"] else ""
    lim_html = f' · {_esc(ctx["limited_text"])}' if ctx["limited_text"] else ""
    sub_title_html = (
        f'<div class="char-title">「{_esc(ctx["subtitle_title"]).replace("·", "<span class=dot>·</span>")}」</div>'
        if ctx["subtitle_title"]
        else ""
    )
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>{css}</style></head>
    <body><div id="card-root">
      <div class="card-slab rarity-{ctx['rarity']} star-{_star_tier(ctx['stars'])}">
        <div class="card-inner">
          <div class="bg-art">{ctx['hero_html']}</div>
          <div class="cover-scrim"></div>
          <div class="masthead">
            <div>
              <div class="mag-brand">ALBEDO SPECIAL ISSUE // {_esc(ctx['seq_text'])}</div>
              <div class="mag-deck">{_esc(ctx['deck_badge'])}</div>
            </div>
            <div class="mag-badge">{_esc(ctx['rarity_label'])}</div>
          </div>
          <div class="side-meta">{_esc(ctx['card_label'])} · {_esc(ctx['type_label'])}{lim_html}</div>
          <div class="spacer"></div>
          <div class="glass-lore">
            <div class="head-row">
              <div class="char-name">{_esc(ctx['display_name'])}</div>
              {_stars_html(ctx['stars'])}
            </div>
            {sub_title_html}
            {quote_html}
            {_tags_html(ctx['card'], 'magazine_full')}
            <div class="ed-skill">
              <div class="skill-head">◆ {_esc(ctx['skill_name'])}</div>
              <div class="skill-body clamp-3">{_esc(ctx['skill_text'])}</div>
            </div>
            <div class="ed-foot">
              <div class="ed-notes">{_whispers_html(ctx['persona_name'], ctx['note'], ctx['extra_notes'])}</div>
              {_BARCODE_SVG}
            </div>
          </div>
          {_serial_rim_html(ctx)}
        </div>
        <div class="tex-grain"></div>
        <div class="tex-foil"></div>
        {_star_fx_html(ctx['stars'])}
        <div class="edge-chamfer"></div>
      </div>
    </div></body></html>"""


# ---------------------------------------------------------------------------
# Theme 6: museum_relic (博物典藏铭牌 — 深绿丝绒包边拉丝古铜实体卡)
# ---------------------------------------------------------------------------

def _render_museum_relic(ctx: dict[str, Any]) -> str:
    rar_a, rar_b, rar_grad = ctx["rar_colors"]
    velvet = "#2d111a" if ctx["rarity"] == "UR" else "#0c2721"
    velvet_deep = "#16060b" if ctx["rarity"] == "UR" else "#051410"
    roman_seq = _roman(ctx["card"].deck_seq or ctx["card"].no)
    css = f"""
    {_font_faces_css()}
    {_PHYSICAL_BASE_CSS}
    :root {{ --rar-a: #d9b56c; --rar-b: #f5df9f; --rar-grad: {rar_grad}; --card-edge: #382811; }}
    .card-slab {{
      background:
        url("{_BRUSHED_SVG_URI}"),
        linear-gradient(146deg, #694e22 0%, #cfa85b 24%, #f4dd9d 44%, #826128 68%, #d7b267 88%, #4d3716 100%);
      background-blend-mode: overlay, normal;
    }}
    .card-inner {{
      background:
        url("{_LINEN_SVG_URI}"),
        radial-gradient(circle at 50% 24%, rgba(217,181,108,0.18), transparent 52%),
        linear-gradient(170deg, {velvet} 0%, {velvet_deep} 100%);
      color: #f3ead8;
      border: 1.5px solid rgba(244, 221, 157, 0.5);
      box-shadow: inset 0 0 0 3px rgba(8, 20, 16, 0.92), inset 0 0 0 4px rgba(217,181,108,0.34);
    }}
    .body-pad {{
      flex: 1 1 auto; min-height: 0;
      display: flex; flex-direction: column;
      padding: 13px 16px 9px; position: relative; z-index: 2;
    }}
    .exhibit-top {{
      flex: 0 0 auto; display: flex; justify-content: space-between; align-items: center;
      margin-bottom: 10px;
    }}
    .exhibit-no {{
      font-family: 'Liberation Serif', 'GachaWenKai', serif;
      font-size: 13.5px; letter-spacing: 1.8px; color: #e2c07a; display:flex; align-items:center; gap:6px;
    }}
    .exhibit-deck {{ font-size: 11.5px; color: #a7baa8; margin-top: 2px; }}
    .medallion {{
      padding: 4px 12px; border-radius: 999px; font-size: 14px; font-weight: 800;
      border: 1.2px solid #f7e4ad; background: linear-gradient(135deg, #f3d78d, #a6782c);
      color: #1c1305; box-shadow: 0 3px 10px rgba(0,0,0,0.45);
    }}
    .gallery-box {{
      flex: 1 1 auto; min-height: 240px; width: 100%;
      padding: 8px; border-radius: 6px;
      background:
        url("{_BRUSHED_SVG_URI}"),
        linear-gradient(135deg, #d7b266 0%, #6e4f1c 38%, #f0d38c 68%, #7a5820 100%);
      background-blend-mode: overlay, normal;
      box-shadow: 0 10px 24px rgba(0,0,0,0.58), inset 0 1px 0 rgba(255,248,220,0.65);
      margin-bottom: 11px; display: flex;
    }}
    .gallery-inner {{
      width: 100%; height: 100%; overflow: hidden; background: #0a1412; border-radius: 2px;
      display: flex; align-items: center; justify-content: center;
      box-shadow: inset 0 4px 14px rgba(0,0,0,0.75);
    }}
    .brass-plaque {{
      flex: 0 0 auto; position: relative; text-align: center; padding: 8px 18px;
      margin: 0 10px 9px;
      background:
        url("{_BRUSHED_SVG_URI}"),
        linear-gradient(180deg, #4b3617 0%, #2a1d0b 52%, #1d1407 100%);
      background-blend-mode: overlay, normal;
      border: 1.5px solid #d9b56c; border-radius: 5px;
      box-shadow: 0 5px 14px rgba(0,0,0,0.48), inset 0 1px 0 rgba(255,240,196,0.35);
    }}
    .rivet {{
      position: absolute; width: 5px; height: 5px; border-radius: 50%;
      background: radial-gradient(circle at 30% 30%, #fff2c4, #8c6626 75%);
      box-shadow: 0 1px 2px rgba(0,0,0,0.8);
    }}
    .r-tl {{ top: 5px; left: 6px; }}
    .r-tr {{ top: 5px; right: 6px; }}
    .r-bl {{ bottom: 5px; left: 6px; }}
    .r-br {{ bottom: 5px; right: 6px; }}
    .char-name {{ font-size: 22px; font-weight: 800; color: #faecc6; letter-spacing: 0.8px; line-height: 1.2; }}
    .char-title {{ margin-top: 2px; font-size: 14.5px; color: #dfc07f; }}
    .archival-quote {{
      flex: 0 0 auto; margin: 0 4px 7px; padding: 6px 12px;
      border-top: 1px solid rgba(217,181,108,0.28); border-bottom: 1px solid rgba(217,181,108,0.28);
      font-size: 13.5px; line-height: 1.44; color: #ede2cc; text-align: center; font-style: italic;
    }}
    .tags-row {{ flex: 0 0 auto; display: flex; flex-wrap: wrap; justify-content: center; gap: 6px; margin-bottom: 5px; }}
    .tag {{
      padding: 1.5px 9px; font-size: 11.5px; color: #e8cfa0;
      border: 1px solid rgba(217,181,108,0.42); background: rgba(217,181,108,0.08);
    }}
    .rel-line {{ flex: 0 0 auto; font-size: 12px; color: #c7b897; text-align: center; margin-bottom: 6px; }}
    .catalog-card {{
      flex: 0 0 auto; padding: 9px 14px;
      background: rgba(0,0,0,0.32); border: 1px solid rgba(217,181,108,0.32);
      border-radius: 6px; box-shadow: inset 0 2px 8px rgba(0,0,0,0.45);
    }}
    .skill-head {{ font-size: 15px; font-weight: 700; color: #f5df9f; margin-bottom: 3px; }}
    .skill-body {{ font-size: 13.5px; line-height: 1.46; color: #e5dcc9; }}
    .museum-foot {{
      flex: 0 0 auto; margin-top: 8px; padding-top: 6px;
      border-top: 1px solid rgba(217,181,108,0.24);
      display: flex; flex-direction: column; gap: 3px;
    }}
    .note-main {{ font-size: 12.5px; color: #b7c2b7; }}
    .note-whisper {{ font-size: 12.5px; color: #f5df9f; }}
    {ctx['custom_css']}
    """
    quote_html = f'<div class="archival-quote clamp-2">“{_esc(ctx["quote"])}”</div>' if ctx["quote"] else ""
    sub_title_html = f'<div class="char-title">「{_esc(ctx["subtitle_title"])}」</div>' if ctx["subtitle_title"] else ""
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>{css}</style></head>
    <body><div id="card-root">
      <div class="card-slab rarity-{ctx['rarity']} star-{_star_tier(ctx['stars'])}">
        <div class="card-inner">
          <div class="body-pad">
            <div class="exhibit-top">
              <div>
                <div class="exhibit-no">EXHIBIT {roman_seq} · {_esc(ctx['card_label'])} {_stars_html(ctx['stars'])}</div>
                <div class="exhibit-deck">{_esc(ctx['deck_badge'])} · {_esc(ctx['type_label'])}</div>
              </div>
              <div class="medallion">{_esc(ctx['rarity_label'])}</div>
            </div>
            <div class="gallery-box"><div class="gallery-inner">{ctx['hero_html']}</div></div>
            <div class="brass-plaque">
              <div class="rivet r-tl"></div><div class="rivet r-tr"></div>
              <div class="rivet r-bl"></div><div class="rivet r-br"></div>
              <div class="char-name">{_esc(ctx['display_name'])}</div>
              {sub_title_html}
            </div>
            {quote_html}
            {_tags_html(ctx['card'], 'museum_relic')}
            <div class="catalog-card">
              <div class="skill-head">❖ 展品档案 · {_esc(ctx['skill_name'])}</div>
              <div class="skill-body clamp-3">{_esc(ctx['skill_text'])}</div>
            </div>
            <div class="museum-foot">
              {_whispers_html(ctx['persona_name'], ctx['note'], ctx['extra_notes'])}
            </div>
          </div>
          {_serial_rim_html(ctx)}
        </div>
        <div class="tex-grain"></div>
        <div class="tex-foil"></div>
        {_star_fx_html(ctx['stars'])}
        <div class="edge-chamfer"></div>
      </div>
    </div></body></html>"""


_ACTIVE_THEME_RENDERERS = {
    "starlight": _render_starlight,
    "cyber_terminal": _render_cyber_terminal,
    "museum_relic": _render_museum_relic,
}

# Archived layout engines kept purely for rendering historical/archived decks without breaking old records
_ARCHIVED_THEME_RENDERERS = {
    "polaroid_zine": _render_polaroid_zine,
    "festive_seal": _render_festive_seal,
    "magazine_full": _render_magazine_full,
}

_THEME_RENDERERS = {**_ACTIVE_THEME_RENDERERS, **_ARCHIVED_THEME_RENDERERS}


def _sanitize_html_template(raw: str) -> str:
    """Strip unsafe script/embed/event-handler tags from DB-stored custom card HTML templates."""
    cleaned = re.sub(r"<\s*(?:script|iframe|object|embed|meta|link)\b[^>]*>.*?<\s*/\s*(?:script|iframe|object|embed)\s*>", "", raw, flags=re.I | re.S)
    cleaned = re.sub(r"<\s*(?:script|iframe|object|embed|meta|link)\b[^>]*/?>", "", cleaned, flags=re.I)
    cleaned = re.sub(r"\son[a-z]+\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s>]+)", "", cleaned, flags=re.I)
    return cleaned[:24000]


def _render_custom_template(ctx: dict[str, Any], raw_template: str) -> str:
    """Render a DB-stored custom HTML template safely inside the uniform 540x810 physical collectible card slab."""
    rar_a, rar_b, rar_grad = ctx["rar_colors"]
    tpl = _sanitize_html_template(raw_template)
    is_light = bool(ctx["style_config"].get("is_light"))
    quote_txt = f"“{_esc(ctx['quote'])}”" if ctx["quote"] else ""
    quote_html = f'<div class="ny-quote clamp-2">{quote_txt}</div>' if ctx["quote"] else ""
    subtitle_html = f'<div class="ny-sub">{_esc(ctx["subtitle_title"])}</div>' if ctx["subtitle_title"] else ""
    card = ctx["card"]
    if card.kind == KIND_PERSONAL_SP:
        chapter_badge = "2027·01·01 满星典藏" if ctx["rarity"] == "SSP" else "2027·01·01 元旦专属"
    elif card.deck_seq > 0:
        first_tag = _clean(card.tags[0]) if card.tags else ""
        chapter_badge = f"CH.{card.deck_seq:02d} · {first_tag}" if first_tag else f"CH.{card.deck_seq:02d}"
    else:
        chapter_badge = ctx["type_label"]
    tokens = {
        "{{card_label}}": _esc(ctx["card_label"]),
        "{{seq_text}}": _esc(ctx["seq_text"]),
        "{{deck_badge}}": _esc(ctx["deck_badge"]),
        "{{type_label}}": _esc(ctx["type_label"]),
        "{{rarity}}": _esc(ctx["rarity"]),
        "{{rarity_label}}": _esc(ctx["rarity_label"]),
        "{{stars_html}}": _stars_html(ctx["stars"]),
        "{{display_name}}": _esc(ctx["display_name"]),
        "{{subtitle_title}}": _esc(ctx["subtitle_title"]),
        "{{subtitle_html}}": subtitle_html,
        "{{chapter_badge}}": _esc(chapter_badge),
        "{{hero_html}}": ctx["hero_html"],
        "{{quote}}": quote_txt,
        "{{quote_html}}": quote_html,
        "{{tags_html}}": _tags_html(ctx["card"], "starlight"),
        "{{skill_name}}": _esc(ctx["skill_name"]),
        "{{skill_text}}": _esc(ctx["skill_text"]),
        "{{note}}": _esc(ctx["note"]),
        "{{whispers_html}}": _whispers_html(ctx["persona_name"], ctx["note"], ctx["extra_notes"]),
        "{{serial_rim_html}}": _serial_rim_html(ctx, light=is_light),
        "{{persona_name}}": _esc(ctx["persona_name"]),
        "{{limited_text}}": _esc(ctx["limited_text"]),
    }
    body_html = tpl
    for k, v in tokens.items():
        body_html = body_html.replace(k, v)

    css = f"""
    {_font_faces_css()}
    {_PHYSICAL_BASE_CSS}
    :root {{ --rar-a: {rar_a}; --rar-b: {rar_b}; --rar-grad: {rar_grad}; --card-edge: #1e2438; }}
    .card-inner {{ color: {'#2f261e' if is_light else '#eef3ff'}; }}
    .custom-body {{ flex: 1 1 auto; min-height: 0; display: flex; flex-direction: column; position: relative; z-index: 2; }}
    {ctx['custom_css']}
    """
    rim = "" if "{{serial_rim_html}}" in tpl else _serial_rim_html(ctx, light=is_light)
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>{css}</style></head>
    <body><div id="card-root">
      <div class="card-slab rarity-{ctx['rarity']} star-{_star_tier(ctx['stars'])}">
        <div class="card-inner">
          <div class="custom-body">{body_html}</div>
          {rim}
        </div>
        <div class="tex-grain"></div>
        <div class="tex-foil"></div>
        {_star_fx_html(ctx['stars'])}
        <div class="edge-chamfer"></div>
      </div>
    </div></body></html>"""


def build_card_html(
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
    fans: str = "",  # Kept in signature for compatibility; intentionally not rendered on card face.
) -> str:
    del fans
    deck_cfg = dict((deck.style_config if deck else {}) or {})
    card_ovr = dict(getattr(card, "style_override", None) or {})
    style_cfg = {**deck_cfg, **{k: v for k, v in card_ovr.items() if k not in ("custom_css", "object_position")}}

    style = (deck.style if deck else "starlight") or "starlight"
    custom_tpl = str(card_ovr.get("html_template") or style_cfg.get("html_template") or "").strip()
    if style != "custom" and style not in _THEME_RENDERERS:
        style = "starlight"
    hero_html, is_art, hero_kind = _hero_html(
        card=card,
        art_uri=_data_uri(art),
        portrait_uri=_data_uri(portrait),
        avatar_uri=_data_uri(avatar),
        avatar_b_uri=_data_uri(avatar_b),
        style=style if style != "custom" else "starlight",
    )
    limited_text = ""
    if card.kind == KIND_PERSONAL_SP:
        limited_text = "满星SSP专属典藏" if (card.rarity or "").upper() == "SSP" else "元旦专属 · 满3★进阶SSP"
    elif card.supply > 0 and card.kind != KIND_AWAKENED:
        limited_text = f"限量 {card.issued}/{card.supply}"
    elif card.kind == KIND_AWAKENED:
        limited_text = "满星觉醒专属"

    emblem = _clean(style_cfg.get("emblem") or "")
    raw_deck_badge = _clean(card_ovr.get("badge") or "") or (deck.name if deck else "常驻群友集")
    if emblem and style not in ("polaroid_zine", "festive_seal"):
        deck_badge = f"{emblem} {raw_deck_badge}"
    else:
        deck_badge = raw_deck_badge
    if card.effective_type == KIND_MOMENT:
        display_name = card.title or card.name
        subtitle_title = ""
    elif card.effective_type in (KIND_RELIC, KIND_SPECIAL):
        display_name = card.subject_name or card.title or card.name
        subtitle_title = card.title if (card.title and card.title != display_name) else ""
    else:
        display_name = card.name
        subtitle_title = card.title if (card.title and card.title != display_name) else ""
    bespoke_css = build_bespoke_card_css(style, style_cfg, card.rarity)
    extra_css = _safe_custom_css(deck)
    override_css = build_card_override_css(card_ovr)
    combined_css = "\n".join(part for part in (bespoke_css, extra_css, override_css) if part)
    ctx = {
        "card": card,
        "deck": deck,
        "style_config": style_cfg,
        "emblem": emblem,
        "custom_css": combined_css,
        "rarity": (card.rarity or "R").upper(),
        "rarity_label": _RARITY_LABELS.get((card.rarity or "R").upper(), card.rarity or "R"),
        "rar_colors": _rarity_css_vars(card.rarity),
        "card_label": card.label,
        "seq_text": _card_seq_text(card, deck, deck_total),
        "deck_badge": deck_badge,
        "type_label": _TYPE_LABELS.get(card.effective_type, "群友"),
        "limited_text": limited_text,
        "display_name": display_name,
        "subtitle_title": subtitle_title,
        "title": card.title,
        "quote": _clean(card.quote),
        "skill_name": card.skill_name,
        "skill_text": card.skill_text,
        "note": card.note,
        "extra_notes": list(extra_notes or []),
        "persona_name": persona_name,
        "stars": stars,
        "hero_html": hero_html,
        "is_art": is_art,
        "hero_kind": hero_kind,
    }
    if custom_tpl:
        return _render_custom_template(ctx, custom_tpl)
    return _THEME_RENDERERS.get(style, _render_starlight)(ctx)


# ---------------------------------------------------------------------------
# Deck-Themed Collection Grid HTML (/图鉴)
# ---------------------------------------------------------------------------

_COLLECTION_THEMES: dict[str, dict[str, str]] = {
    "starlight": {
        "bg": "linear-gradient(165deg, #0b1026 0%, #151e45 55%, #0d142e 100%)",
        "fg": "#eef3ff", "muted": "#9cb0db", "accent": "#f2c86b",
        "tile_bg": "rgba(14,22,48,0.82)", "tile_locked": "rgba(10,14,32,0.55)",
        "border": "rgba(242,200,107,0.35)",
    },
    "cyber_terminal": {
        "bg": "linear-gradient(155deg, #060912 0%, #0b1528 55%, #120922 100%)",
        "fg": "#e6f6ff", "muted": "#8ea4c4", "accent": "#22d3ee",
        "tile_bg": "rgba(6,13,28,0.88)", "tile_locked": "rgba(4,8,18,0.6)",
        "border": "rgba(34,211,238,0.4)",
    },
    "polaroid_zine": {
        "bg": "linear-gradient(165deg, #fbf6ea 0%, #f1e5cc 100%)",
        "fg": "#2d241c", "muted": "#7d644b", "accent": "#c0392b",
        "tile_bg": "#ffffff", "tile_locked": "rgba(255,255,255,0.52)",
        "border": "rgba(180,145,105,0.45)",
    },
    "festive_seal": {
        "bg": "linear-gradient(165deg, #680d17 0%, #3d070e 60%, #260408 100%)",
        "fg": "#fdf4e3", "muted": "#e5be96", "accent": "#f5c96a",
        "tile_bg": "rgba(48,7,13,0.82)", "tile_locked": "rgba(30,4,8,0.55)",
        "border": "rgba(245,201,106,0.5)",
    },
    "magazine_full": {
        "bg": "linear-gradient(160deg, #100f16 0%, #1c1528 60%, #0b0a0f 100%)",
        "fg": "#ffffff", "muted": "#a1a1aa", "accent": "#ff7eb6",
        "tile_bg": "rgba(24,20,34,0.88)", "tile_locked": "rgba(14,12,20,0.6)",
        "border": "rgba(255,126,182,0.38)",
    },
    "museum_relic": {
        "bg": "linear-gradient(165deg, #0d2620 0%, #071612 100%)",
        "fg": "#f5ecd9", "muted": "#a6b9ad", "accent": "#d4af6a",
        "tile_bg": "rgba(10,30,24,0.85)", "tile_locked": "rgba(6,18,15,0.55)",
        "border": "rgba(212,175,106,0.46)",
    },
}


_BINDER_PROFILES: dict[str, dict[str, str]] = {
    "starlight": {
        "cover_bg": "linear-gradient(145deg, #1b2442 0%, #0d142a 55%, #162040 100%)",
        "cover_border": "#c9a55c",
        "page_bg": "linear-gradient(180deg, #111b36 0%, #0b1328 100%)",
        "page_fg": "#f1f5ff",
        "page_muted": "#9bb0da",
        "accent": "#f2c86b",
        "accent_soft": "rgba(242,200,107,0.16)",
        "line": "rgba(242,200,107,0.34)",
        "pocket_bg": "rgba(6,10,24,0.68)",
        "pocket_blank": "rgba(10,16,34,0.42)",
        "ribbon": "linear-gradient(180deg, #e7bf68 0%, #b58328 100%)",
        "ring_grad": "linear-gradient(180deg, #fff1c2 0%, #d4a64a 45%, #7e5a16 82%, #bfa052 100%)",
        "paper_edge": "#263459",
        "is_light_page": "0",
    },
    "cyber_terminal": {
        "cover_bg": "linear-gradient(145deg, #182738 0%, #09131f 55%, #102033 100%)",
        "cover_border": "#60a5fa",
        "page_bg": "linear-gradient(180deg, #0c1829 0%, #07101c 100%)",
        "page_fg": "#e2f5ff",
        "page_muted": "#7ba3c7",
        "accent": "#38bdf8",
        "accent_soft": "rgba(56,189,248,0.14)",
        "line": "rgba(56,189,248,0.34)",
        "pocket_bg": "rgba(4,10,20,0.72)",
        "pocket_blank": "rgba(8,16,30,0.44)",
        "ribbon": "linear-gradient(180deg, #38bdf8 0%, #6366f1 100%)",
        "ring_grad": "linear-gradient(180deg, #f1f5f9 0%, #94a3b8 46%, #334155 82%, #cbd5e1 100%)",
        "paper_edge": "#1d3550",
        "is_light_page": "0",
    },
    "museum_relic": {
        "cover_bg": "linear-gradient(145deg, #163732 0%, #0a1f1c 55%, #132e2a 100%)",
        "cover_border": "#c9a356",
        "page_bg": "linear-gradient(180deg, #f5eee0 0%, #ebe0ca 100%)",
        "page_fg": "#212a24",
        "page_muted": "#676b5e",
        "accent": "#9c7227",
        "accent_soft": "rgba(156,114,39,0.13)",
        "line": "rgba(130,98,42,0.32)",
        "pocket_bg": "rgba(30,42,36,0.10)",
        "pocket_blank": "rgba(30,42,36,0.055)",
        "ribbon": "linear-gradient(180deg, #c94c38 0%, #8b281c 100%)",
        "ring_grad": "linear-gradient(180deg, #f5df9e 0%, #b5893e 46%, #5c4014 82%, #c9a356 100%)",
        "paper_edge": "#d8cab0",
        "is_light_page": "1",
    },
    "legacy_classic": {
        "cover_bg": "linear-gradient(145deg, #4a201b 0%, #260f0d 55%, #3b1714 100%)",
        "cover_border": "#d4ad62",
        "page_bg": "linear-gradient(180deg, #f6eedc 0%, #e9dcc2 100%)",
        "page_fg": "#2b1d14",
        "page_muted": "#77614c",
        "accent": "#9a5d1f",
        "accent_soft": "rgba(154,93,31,0.13)",
        "line": "rgba(148,103,45,0.34)",
        "pocket_bg": "rgba(58,34,20,0.095)",
        "pocket_blank": "rgba(58,34,20,0.05)",
        "ribbon": "linear-gradient(180deg, #c83e32 0%, #7d1b15 100%)",
        "ring_grad": "linear-gradient(180deg, #fae5ab 0%, #c89844 46%, #6b4914 82%, #d8ae5e 100%)",
        "paper_edge": "#d8c7a6",
        "is_light_page": "1",
    },
}


_CANONICAL_BINDER_STYLE_IDS = frozenset({
    "core_starlight",
    "bots_cyber",
    "liaozhai_relic",
})


def _resolve_binder_profile(deck: Deck | None) -> dict[str, str]:
    style = (deck.style if deck else "starlight") or "starlight"
    style_id = ((deck.style_id if deck else "") or "").strip().lower()
    base = dict(_BINDER_PROFILES.get(style, _BINDER_PROFILES["starlight"]))
    cfg = (deck.style_config or {}) if deck is not None else {}
    # Preserve hand-crafted canonical hardcover+page spreads (e.g. emerald hardcover + antique parchment
    # for liaozhai_relic) while allowing truly custom/organic bespoke decks to theme their own binder.
    is_custom_bespoke = bool(cfg.get("bespoke")) and style_id not in _CANONICAL_BINDER_STYLE_IDS
    if is_custom_bespoke and style not in ("legacy_classic",):
        bg1 = str(cfg.get("bg_primary") or "").strip()
        bg2 = str(cfg.get("bg_secondary") or "").strip()
        acc = str(cfg.get("accent") or "").strip()
        acc2 = str(cfg.get("accent_secondary") or acc).strip()
        is_light = bool(cfg.get("is_light"))
        if bg1 and bg2 and acc:
            base["accent"] = acc
            base["cover_border"] = acc
            base["ribbon"] = f"linear-gradient(180deg, {acc} 0%, {acc2} 100%)"
            if is_light:
                base["cover_bg"] = f"linear-gradient(145deg, {bg2} 0%, #3d2c1e 100%)"
                base["page_bg"] = f"linear-gradient(180deg, {bg1} 0%, {bg2} 100%)"
                base["page_fg"] = "#241d16"
                base["page_muted"] = "#6a5c4c"
                base["line"] = f"{acc}55"
                base["accent_soft"] = f"{acc}1f"
                base["pocket_bg"] = "rgba(40,30,20,0.09)"
                base["pocket_blank"] = "rgba(40,30,20,0.045)"
                base["paper_edge"] = "#d6c8b2"
                base["is_light_page"] = "1"
            else:
                base["cover_bg"] = f"linear-gradient(145deg, {bg2} 0%, {bg1} 65%, {bg2} 100%)"
                base["page_bg"] = f"linear-gradient(180deg, {bg2} 0%, {bg1} 100%)"
                base["page_fg"] = "#f4f6ff"
                base["page_muted"] = "#a3b5d6"
                base["line"] = f"{acc}55"
                base["accent_soft"] = f"{acc}24"
                base["pocket_bg"] = "rgba(4,8,18,0.68)"
                base["pocket_blank"] = "rgba(6,10,22,0.42)"
                base["paper_edge"] = bg2
                base["is_light_page"] = "0"
    elif deck is not None and style_id not in _CANONICAL_BINDER_STYLE_IDS and (deck.style_config or {}).get("accent"):
        acc = str(deck.style_config["accent"]).strip()
        if acc.startswith("#"):
            base["accent"] = acc
            base["cover_border"] = acc
    return base


_LIGHT_PAGE_RARITY_INK: dict[str, str] = {
    "R": "#2b5c94",
    "SR": "#6834b8",
    "SSR": "#9c6208",
    "UR": "#b01e62",
    "SP": "#1f6f9f",
    "SSP": "#a33c7c",
}


def _binder_mini_card_html(
    card: Card,
    *,
    item: Owned | None,
    thumb: dict[str, bytes] | None,
    deck_map: dict[str, str],
    up_set: set[str],
    aw_set: set[str],
    deck_emblem: str,
    accent: str,
    is_light_page: bool,
) -> str:
    rar = (card.rarity or "R").upper()
    rar_a, rar_b, _ = _rarity_css_vars(rar)
    tlabel = _TYPE_LABELS.get(card.effective_type, "群友")
    right_tag = (deck_map.get(card.deck_id, "")[:5] if deck_map else "") or tlabel
    seq = f"#{card.deck_seq:02d}" if card.deck_seq > 0 else card.label

    if item is None:
        hint_bits = [rar]
        if card.supply > 0:
            hint_bits.append("已绝版" if card.sold_out else f"限{card.issued}/{card.supply}")
        else:
            hint_bits.append(right_tag)
        hint = " · ".join(hint_bits)
        emb = _esc(deck_emblem or "✦")
        rar_ink = _LIGHT_PAGE_RARITY_INK.get(rar, rar_a) if is_light_page else rar_a
        return (
            f'<div class="pocket pocket-locked" style="--m-rar:{rar_ink}">'
            '  <div class="sleeve-lip"></div>'
            '  <div class="locked-well">'
            f'    <div class="lk-top"><span class="lk-seq">{_esc(seq)}</span><span class="lk-rar">{_esc(rar)}</span></div>'
            f'    <div class="lk-seal"><span class="lk-emb">{emb}</span></div>'
            f'    <div class="lk-bot"><div class="lk-lbl">待收录</div><div class="lk-hint">{_esc(hint)}</div></div>'
            '  </div>'
            '  <div class="sleeve-sheen sleeve-sheen-empty"></div>'
            '</div>'
        )

    stars_s = "★" * max(1, min(item.stars, 5))
    if card.card_id in aw_set:
        act_html = '<span class="mc-pill mc-aw">可觉醒</span>'
    elif card.card_id in up_set:
        act_html = '<span class="mc-pill mc-up">可升星</span>'
    elif item.copies > 1:
        act_html = f'<span class="mc-pill mc-cp">×{item.copies}</span>'
    else:
        act_html = f'<span class="mc-pill mc-tag">{_esc(right_tag[:4])}</span>'

    if card.effective_type in (KIND_MOMENT, KIND_RELIC, KIND_SPECIAL):
        primary_name = card.title or card.subject_name or card.name
        sub_line = ("、".join(card.related_names[:2]) if card.related_names else tlabel)
    else:
        primary_name = card.name
        sub_line = card.title

    t_dict = thumb or {}
    card_png_b = t_dict.get("card_png")
    rar_cls = f"rar-{rar.lower()}"
    st_tier = _star_tier(item.stars)

    if card_png_b:
        card_uri = _data_uri(card_png_b)
        if card.card_id in aw_set:
            fc_badge = '<div class="fc-status fc-aw">✦ 可觉醒</div>'
        elif card.card_id in up_set:
            cp_part = f" · ×{item.copies}" if item.copies > 1 else ""
            fc_badge = f'<div class="fc-status fc-up">▲ 可升星{cp_part}</div>'
        elif item.copies > 1:
            fc_badge = f'<div class="fc-status fc-cp">×{item.copies}</div>'
        else:
            fc_badge = ""
        return (
            f'<div class="pocket pocket-owned pocket-fullcard {rar_cls} star-{st_tier}" style="--m-rar:{rar_a};--m-rar2:{rar_b}">'
            '  <div class="sleeve-lip"></div>'
            '  <div class="fc-wrap">'
            f'    <img class="fc-img" src="{card_uri}" alt="" />'
            '    <div class="sleeve-sheen fc-sheen"></div>'
            '  </div>'
            f'  {fc_badge}'
            '</div>'
        )

    art_b = t_dict.get("art")
    av_a = t_dict.get("avatar")
    av_b = t_dict.get("avatar_b")
    obj_pos = str((card.style_override or {}).get("object_position") or "center 22%").strip()
    if ";" in obj_pos or "{" in obj_pos or "}" in obj_pos:
        obj_pos = "center 22%"

    if art_b:
        art_uri = _data_uri(art_b)
        hero_inner = (
            f'<img class="mc-art" src="{art_uri}" style="object-position:{_esc(obj_pos)}" alt="" />'
            '<div class="mc-art-vignette"></div>'
        )
    elif card.effective_type == KIND_DUO and av_a and av_b:
        ua = _data_uri(av_a)
        ub = _data_uri(av_b)
        hero_inner = (
            '<div class="mc-av-stage mc-duo-stage">'
            f'  <div class="mc-duo-ring"><img src="{ua}" alt="" /></div>'
            '  <span class="mc-duo-x">✦</span>'
            f'  <div class="mc-duo-ring"><img src="{ub}" alt="" /></div>'
            '</div>'
        )
    elif av_a:
        ua = _data_uri(av_a)
        hero_inner = (
            '<div class="mc-av-stage">'
            f'  <div class="mc-av-ring"><img src="{ua}" alt="" /></div>'
            '</div>'
        )
    else:
        init_txt = _esc((_clean(primary_name) or "★")[:2])
        hero_inner = f'<div class="mc-av-stage"><div class="mc-init">{init_txt}</div></div>'

    return (
        f'<div class="pocket pocket-owned {rar_cls} star-{st_tier}" style="--m-rar:{rar_a};--m-rar2:{rar_b}">'
        '  <div class="sleeve-lip"></div>'
        '  <div class="mini-card">'
        '    <div class="mc-hero">'
        f'      {hero_inner}'
        f'      <div class="mc-top"><span class="mc-no">{_esc(card.label)}</span><span class="mc-rar">{_esc(rar)}</span></div>'
        '    </div>'
        '    <div class="mc-plate">'
        f'      <div class="mc-name">{_esc(_clean(primary_name))}</div>'
        f'      <div class="mc-sub">{_esc(_clean(sub_line))}</div>'
        f'      <div class="mc-foot"><span class="mc-stars">{stars_s}</span>{act_html}</div>'
        '    </div>'
        '    <div class="sleeve-sheen"></div>'
        '  </div>'
        '</div>'
    )


def build_collection_html(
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
) -> str:
    """Render `/图鉴` as a tactile, physical open-book collector's card binder (12 pockets per spread: 6 left + 6 right)."""
    prof = _resolve_binder_profile(deck)
    is_light_page = prof["is_light_page"] == "1"
    have = {item.card.card_id: item for item in owned}
    got = total_got if total_got is not None else sum(1 for c in pool if c.card_id in have)
    total = total_in_deck if total_in_deck is not None else len(pool)
    pct = int(round(100 * got / max(1, total))) if total > 0 else 0

    status_pill = ""
    if deck is not None and not title_override:
        st_lbl, st_cls = _STATUS_LABELS.get(deck.status, ("开放中", "open"))
        status_pill = f'<span class="st-seal st-{st_cls}">{_esc(st_lbl)}</span>'

    deck_title = _esc(title_override) if title_override else (_esc(deck.name) if deck else "全群图鉴")
    subtitle = (
        _esc(subtitle_override)
        if subtitle_override
        else (_esc(deck.subtitle) if (deck and deck.subtitle) else f"{_esc(persona_name)}手绘群友典藏卡册")
    )
    deck_emblem = str((deck.style_config or {}).get("emblem") or "✦") if deck else "✦"
    style_label = deck_style_meta(deck, STYLE_CATALOG)["name"] if deck else "典藏合册"

    badge_html = ""
    if badges:
        items = "".join(f'<span class="ex-badge">★ {_esc(b)}</span>' for b in badges[:3])
        badge_html = f'<div class="ex-badges">{items}</div>'

    up_set = upgradable_ids or set()
    aw_set = awakenable_ids or set()
    deck_map = deck_names_by_id or {}
    thumbs_map = card_thumbs or {}

    left_cards = pool[:6]
    right_cards = pool[6:12]

    def _fill_page_pockets(page_cards: list[Card]) -> str:
        slots: list[str] = []
        for card in page_cards:
            slots.append(
                _binder_mini_card_html(
                    card,
                    item=have.get(card.card_id),
                    thumb=thumbs_map.get(card.card_id),
                    deck_map=deck_map,
                    up_set=up_set,
                    aw_set=aw_set,
                    deck_emblem=deck_emblem,
                    accent=prof["accent"],
                    is_light_page=is_light_page,
                )
            )
        while len(slots) < 6:
            slots.append(
                '<div class="pocket pocket-blank">'
                '  <div class="sleeve-lip"></div>'
                f'  <div class="blank-well"><span class="blank-mark">{_esc(deck_emblem or "✦")}</span></div>'
                '  <div class="sleeve-sheen sleeve-sheen-empty"></div>'
                '</div>'
            )
        return "".join(slots)

    left_grid_html = _fill_page_pockets(left_cards)
    right_grid_html = _fill_page_pockets(right_cards)

    # Right-edge die-cut physical index tabs (keep short ASCII labels upright)
    tabs_data = list(binder_tabs or [])
    if not tabs_data:
        cur_slug = (deck.slug if deck else "").lower()
        tabs_data = [
            ("常驻", cur_slug == "core"),
            ("BOT", cur_slug == "bots"),
            ("志异", cur_slug == "liaozhai"),
            ("S0", cur_slug == "s0"),
        ]
        if deck is not None and cur_slug not in ("core", "bots", "liaozhai", "s0", ""):
            nm = (deck.name or "").strip()
            yr_m = re.match(r"^\d{4}\s*(.+)$", nm)
            if yr_m and yr_m.group(1).strip():
                tab_lbl = yr_m.group(1).strip()[:2]
            else:
                tab_lbl = nm[:4] if re.match(r"^\d{4}\b", nm) else nm[:3]
            tabs_data.insert(0, (tab_lbl or nm[:3], True))
            tabs_data = tabs_data[:5]
    tab_els: list[str] = []
    for lbl, is_act in tabs_data[:5]:
        short_lbl = lbl[:4]
        is_ascii = bool(short_lbl) and all(ord(ch) < 128 for ch in short_lbl)
        cls = "edge-tab" + (" active" if is_act else "") + (" edge-tab-ascii" if is_ascii else "")
        tab_els.append(f'<div class="{cls}"><span>{_esc(short_lbl)}</span></div>')
    tabs_html = "".join(tab_els)

    folio_l = f"P.{page * 2 - 1:02d}"
    folio_r = f"P.{page * 2:02d}"
    spread_label = f"第 {page}/{total_pages} 册页" if total_pages > 1 else "典藏单册"
    foot_text = footer_hint or "发 /卡 <编号> 翻看单卡 · /图鉴 缺 看空槽 · /图鉴 可升星 看可养成"

    grain_uri = _GRAIN_SVG_URI
    linen_uri = _LINEN_SVG_URI
    page_tex = _LINEN_SVG_URI if is_light_page else _BRUSHED_SVG_URI
    plate_bg = "rgba(255,250,240,0.94)" if is_light_page else "rgba(8,14,28,0.92)"
    plate_fg = "#201a13" if is_light_page else "#f4f7ff"
    plate_sub = "#7a613c" if is_light_page else prof["accent"]
    sleeve_border = "rgba(120,96,58,0.28)" if is_light_page else "rgba(255,255,255,0.13)"
    spine_shadow_l = "inset -22px 0 26px -14px rgba(0,0,0,0.28)" if is_light_page else "inset -24px 0 28px -12px rgba(0,0,0,0.62)"
    spine_shadow_r = "inset 22px 0 26px -14px rgba(0,0,0,0.28)" if is_light_page else "inset 24px 0 28px -12px rgba(0,0,0,0.62)"
    tab_bg = "#dfd2b8" if is_light_page else "#1a2540"
    tab_fg = "#5c4a32" if is_light_page else "#8ca3cb"
    tab_act_bg = prof["accent"]
    tab_act_fg = "#1b1307" if not is_light_page else "#fffaf0"
    stack_edge_bg = (
        f"repeating-linear-gradient(90deg, rgba(110,82,42,0.22) 0 1px, transparent 1px 3px), "
        f"repeating-linear-gradient(180deg, rgba(110,82,42,0.18) 0 1px, transparent 1px 3px), {prof['paper_edge']}"
        if is_light_page
        else f"repeating-linear-gradient(90deg, rgba(242,200,107,0.22) 0 1px, transparent 1px 3px), "
        f"repeating-linear-gradient(180deg, rgba(242,200,107,0.16) 0 1px, transparent 1px 3px), {prof['paper_edge']}"
    )

    css = f"""
    {_font_faces_css()}
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    html, body {{
      width: 1520px; background: {'#1b1410' if is_light_page else '#0b1020'};
      font-family: 'GachaWenKai', 'WenQuanYi Zen Hei', 'Noto Color Emoji', sans-serif;
    }}
    #card-root {{
      width: 1520px; padding: 20px 48px 42px 24px; position: relative;
      background: {'radial-gradient(ellipse at 50% 42%, #291e16 0%, #1a130e 72%, #130d09 100%)' if is_light_page else 'radial-gradient(ellipse at 50% 42%, #141c34 0%, #0b1020 72%, #080c18 100%)'};
    }}
    /* Physical Hardcover Leather Binder Shell */
    .binder-cover {{
      position: relative;
      background: {prof['cover_bg']};
      border-radius: 20px;
      padding: 13px 15px 15px;
      border: 2px solid {prof['cover_border']};
      box-shadow:
        0 14px 28px rgba(0,0,0,0.48),
        inset 0 1px 0 rgba(255,255,255,0.24),
        inset 0 -3px 10px rgba(0,0,0,0.45);
    }}
    .binder-cover::before {{
      content: ""; position: absolute; inset: 0; border-radius: 18px; pointer-events: none;
      background-image: url('{grain_uri}'), url('{linen_uri}');
      opacity: 0.45;
    }}
    .binder-stitch {{
      position: absolute; inset: 6px; border-radius: 14px; pointer-events: none;
      border: 1px dashed {prof['line']}; opacity: 0.72;
    }}
    /* 4 Metallic Brass Corner Protectors */
    .b-corner {{
      position: absolute; width: 36px; height: 36px; z-index: 6; pointer-events: none;
      background: {prof['ring_grad']};
      box-shadow: 0 2px 6px rgba(0,0,0,0.45);
    }}
    .b-corner::after {{
      content: ""; position: absolute; width: 6px; height: 6px; border-radius: 50%;
      background: radial-gradient(circle at 35% 35%, #fff9e6, #8f6b29);
      box-shadow: 0 1px 2px rgba(0,0,0,0.75), inset 0 0.5px 0.5px rgba(255,255,255,0.8);
    }}
    .bc-tl {{ top: -2px; left: -2px; border-radius: 20px 0 0 0; clip-path: polygon(0 0, 100% 0, 0 100%); }}
    .bc-tl::after {{ top: 9px; left: 9px; }}
    .bc-tr {{ top: -2px; right: -2px; border-radius: 0 20px 0 0; clip-path: polygon(0 0, 100% 0, 100% 100%); }}
    .bc-tr::after {{ top: 9px; right: 9px; }}
    .bc-bl {{ bottom: -2px; left: -2px; border-radius: 0 0 0 20px; clip-path: polygon(0 0, 0 100%, 100% 100%); }}
    .bc-bl::after {{ bottom: 9px; left: 9px; }}
    .bc-br {{ bottom: -2px; right: -2px; border-radius: 0 0 20px 0; clip-path: polygon(100% 0, 100% 100%, 0 100%); }}
    .bc-br::after {{ bottom: 9px; right: 9px; }}

    /* Silk Bookmark Headband (top spine) + Trailing Swallowtail Ribbon (bottom spine, zero text overlap) */
    .bookmark-headband {{
      position: absolute; top: -2px; left: 50%; transform: translateX(-50%);
      width: 28px; height: 11px; z-index: 12; border-radius: 3px 3px 0 0;
      background: {prof['ribbon']};
      border: 1px solid rgba(255,255,255,0.28); border-bottom: none;
      box-shadow: 0 2px 5px rgba(0,0,0,0.45);
    }}
    .bookmark-ribbon {{
      position: absolute; bottom: -26px; left: 50%; transform: translateX(-50%);
      width: 26px; height: 34px; z-index: 3;
      background: {prof['ribbon']};
      clip-path: polygon(0 0, 100% 0, 100% 100%, 50% 76%, 0 100%);
      box-shadow: 0 6px 12px rgba(0,0,0,0.52);
    }}
    .bookmark-ribbon::before {{
      content: ""; position: absolute; inset: 0 4px 6px;
      border-left: 1px solid rgba(255,255,255,0.38);
      border-right: 1px solid rgba(255,255,255,0.38);
    }}

    /* Die-cut physical index tabs protruding from the right edge */
    .edge-tabs {{
      position: absolute; top: 68px; left: calc(100% - 2px); z-index: 4;
      display: flex; flex-direction: column; align-items: flex-start; gap: 10px;
    }}
    .edge-tab {{
      width: 28px; min-height: 62px; padding: 8px 3px;
      background: {tab_bg}; color: {tab_fg};
      border: 1px solid {prof['line']}; border-left: none;
      border-radius: 0 9px 9px 0;
      display: flex; align-items: center; justify-content: center;
      font-size: 12px; font-weight: 800; writing-mode: vertical-rl; letter-spacing: 2px;
      box-shadow: 3px 3px 8px rgba(0,0,0,0.35), inset 3px 0 5px rgba(0,0,0,0.22);
    }}
    .edge-tab-ascii {{
      writing-mode: horizontal-tb; letter-spacing: 0.2px; font-size: 9.5px;
      min-height: 44px; padding: 6px 2px;
    }}
    .edge-tab.active {{
      width: 34px; background: {tab_act_bg}; color: {tab_act_fg};
      border-color: rgba(255,255,255,0.45);
      box-shadow: 4px 4px 12px rgba(0,0,0,0.42), inset 0 1px 0 rgba(255,255,255,0.45);
    }}

    /* Stacked Paper Page-Edge Block (layered multi-leaf striations) */
    .paper-stack {{
      position: relative; z-index: 5;
      border-radius: 11px;
      padding: 0 8px 7px;
      background: {stack_edge_bg};
      border: 1px solid {prof['line']};
      box-shadow:
        0 2px 0 rgba(0,0,0,0.28),
        0 5px 14px rgba(0,0,0,0.42);
    }}
    .spread {{
      display: flex; align-items: stretch; position: relative;
      border-radius: 9px; overflow: hidden;
      border: 1px solid {prof['line']};
      box-shadow: 0 2px 8px rgba(0,0,0,0.32);
    }}
    .book-page {{
      flex: 1 1 0; min-width: 0; overflow: hidden; position: relative;
      background: {prof['page_bg']};
      color: {prof['page_fg']};
      display: flex; flex-direction: column;
      min-height: 816px;
    }}
    .book-page::before {{
      content: ""; position: absolute; inset: 0; pointer-events: none;
      background-image: url('{page_tex}'); opacity: {'0.38' if is_light_page else '0.24'};
    }}
    .page-left {{
      padding: 18px 26px 14px 20px;
      box-shadow: {spine_shadow_l};
    }}
    .page-right {{
      padding: 18px 20px 14px 26px;
      box-shadow: {spine_shadow_r};
    }}

    /* Central Spine Gutter & 4 Brushed-Metal Binder Rings (2+2 Cluster) */
    .spine-gutter {{
      width: 36px; flex-shrink: 0; position: relative; z-index: 8;
      background: linear-gradient(90deg, rgba(0,0,0,0.52) 0%, #090d18 35%, #161d2e 50%, #090d18 65%, rgba(0,0,0,0.52) 100%);
      border-left: 1px solid rgba(255,255,255,0.08);
      border-right: 1px solid rgba(255,255,255,0.08);
    }}
    .spine-gutter::after {{
      content: ""; position: absolute; top: 10px; bottom: 10px; left: 50%; width: 2px;
      transform: translateX(-50%);
      background: repeating-linear-gradient(180deg, {prof['line']} 0 8px, transparent 8px 16px);
      opacity: 0.45;
    }}
    .ring-group {{
      position: absolute; left: -13px; right: -13px; height: 14px;
      display: flex; align-items: center; justify-content: space-between;
      z-index: 10; pointer-events: none;
    }}
    .ring-hole {{
      width: 11px; height: 11px; border-radius: 50%;
      background: radial-gradient(circle at 50% 45%, #020308 55%, #192030 100%);
      border: 1.5px solid {prof['line']};
      box-shadow: inset 0 2px 4px rgba(0,0,0,0.95), 0 1px 1px rgba(255,255,255,0.22);
    }}
    .ring-bar {{
      position: absolute; left: 5px; right: 5px; top: 2px; height: 10px;
      border-radius: 999px;
      background:
        linear-gradient(90deg, rgba(0,0,0,0.72) 0%, rgba(0,0,0,0.12) 18%, transparent 32%, transparent 68%, rgba(0,0,0,0.12) 82%, rgba(0,0,0,0.72) 100%),
        {prof['ring_grad']};
      box-shadow:
        0 6px 8px rgba(0,0,0,0.72),
        inset 0 1.5px 1px rgba(255,255,255,0.62),
        inset 0 -1.5px 2px rgba(0,0,0,0.45);
    }}
    .rg-1 {{ top: 24%; }}
    .rg-2 {{ top: 40%; }}
    .rg-3 {{ top: 64%; }}
    .rg-4 {{ top: 80%; }}

    /* Page Headers (Left Ex-Libris Bookplate + Right Collector Gauge) */
    .page-hd {{
      position: relative; z-index: 2; min-width: 0;
      min-height: 76px; padding-bottom: 11px; margin-bottom: 13px;
      border-bottom: 1.5px solid {prof['line']};
      display: flex; flex-direction: column; justify-content: space-between;
    }}
    .hd-top-row {{
      display: flex; align-items: center; justify-content: space-between; gap: 8px; min-width: 0;
    }}
    .ex-libris {{
      font-size: 10.5px; font-weight: 800; letter-spacing: 1.6px; text-transform: uppercase;
      color: {prof['accent']};
      padding: 2px 8px; border-radius: 4px;
      border: 1px solid {prof['line']}; background: {prof['accent_soft']};
      white-space: nowrap;
    }}
    .hd-title-row {{
      display: flex; align-items: center; gap: 8px; margin-top: 5px; min-width: 0;
    }}
    .hd-owner {{
      font-size: 13.5px; font-weight: 700; color: {prof['page_muted']}; white-space: nowrap;
      overflow: hidden; text-overflow: ellipsis;
    }}
    .hd-deck {{
      font-size: {'19px' if len(deck_title) > 15 else '23px'}; font-weight: 900; letter-spacing: 0.4px; color: {prof['page_fg']};
      min-width: 0; overflow: hidden; white-space: nowrap; text-overflow: ellipsis;
    }}
    .st-seal {{
      font-size: 11px; font-weight: 800; padding: 2px 8px; border-radius: 999px; white-space: nowrap; flex-shrink: 0;
      border: 1px solid {prof['accent']}; color: {prof['accent']}; background: {prof['accent_soft']};
    }}
    .hd-sub {{
      font-size: 12.5px; color: {prof['page_muted']}; margin-top: 3px; min-width: 0;
      overflow: hidden; white-space: nowrap; text-overflow: ellipsis;
    }}

    /* Right Page Progress Gauge & Badges */
    .prog-head {{
      display: flex; align-items: baseline; justify-content: space-between; gap: 10px; min-width: 0;
    }}
    .prog-stat {{
      font-size: 18px; font-weight: 900; color: {prof['accent']}; letter-spacing: 0.3px; white-space: nowrap;
    }}
    .prog-stat small {{ font-size: 13px; font-weight: 700; color: {prof['page_muted']}; margin-left: 4px; }}
    .spread-tag {{
      font-size: 12px; font-weight: 800; color: {prof['page_fg']};
      padding: 2px 10px; border-radius: 999px;
      border: 1px solid {prof['line']}; background: {prof['accent_soft']}; white-space: nowrap; flex-shrink: 0;
    }}
    .gauge-track {{
      height: 9px; border-radius: 999px; margin: 7px 0 6px;
      background: {'rgba(60,46,28,0.16)' if is_light_page else 'rgba(255,255,255,0.12)'};
      border: 1px solid {prof['line']}; overflow: hidden;
    }}
    .gauge-fill {{
      height: 100%; width: {pct}%;
      background: linear-gradient(90deg, {prof['accent']} 0%, #ffe29a 100%);
      border-radius: 999px;
    }}
    .hd-meta-row {{
      display: flex; align-items: center; justify-content: space-between; gap: 8px; min-height: 20px; min-width: 0;
    }}
    .ex-badges {{ display: flex; flex-wrap: nowrap; gap: 5px; overflow: hidden; min-width: 0; }}
    .ex-badge {{
      font-size: 10.5px; font-weight: 800; padding: 1px 7px; border-radius: 999px; white-space: nowrap;
      border: 1px solid {prof['line']}; color: {prof['accent']}; background: {prof['accent_soft']};
    }}
    .style-chip {{
      font-size: 11px; color: {prof['page_muted']}; white-space: nowrap; margin-left: auto; flex-shrink: 0;
    }}

    /* 3x2 Card Sleeve Pockets Per Page (pixel-identical physical 2:3 full cards!) */
    .pocket-grid {{
      position: relative; z-index: 2; min-width: 0;
      display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 14px 12px;
      flex: 1;
    }}
    .pocket {{
      position: relative; min-width: 0;
      height: 318px;
      border-radius: 13px;
      padding: 5px;
      overflow: hidden;
      background: {prof['pocket_bg']};
      border: 1px solid {sleeve_border};
      box-shadow:
        inset 0 2px 7px rgba(0,0,0,{'0.14' if is_light_page else '0.52'}),
        0 1px 0 rgba(255,255,255,{'0.45' if is_light_page else '0.07'});
    }}
    .sleeve-lip {{
      position: absolute; top: 0; left: 10px; right: 10px; height: 2px; z-index: 5;
      background: linear-gradient(90deg, transparent, rgba(255,255,255,{'0.55' if is_light_page else '0.26'}), transparent);
      border-radius: 999px; pointer-events: none;
    }}

    /* Full physical card face displayed directly inside its translucent collector sleeve */
    .fc-wrap {{
      position: relative; width: 100%; height: 100%;
      border-radius: 9px; overflow: hidden;
      display: flex; align-items: center; justify-content: center;
      background: rgba(6, 10, 22, 0.28);
    }}
    .fc-img {{
      width: 100%; height: 100%;
      object-fit: contain;
      display: block;
      border-radius: 8px;
      filter: drop-shadow(0 3px 8px rgba(0, 0, 0, 0.45));
    }}
    .fc-sheen {{
      opacity: 0.36;
      background: linear-gradient(128deg, rgba(255,255,255,0.16) 0%, rgba(255,255,255,0.03) 26%, transparent 30%, transparent 88%, rgba(255,255,255,0.08) 100%) !important;
    }}
    .fc-status {{
      position: absolute; bottom: 2px; left: 50%; transform: translateX(-50%);
      z-index: 6; pointer-events: none;
      padding: 1px 7px; border-radius: 999px;
      font-size: 9.5px; font-weight: 900; line-height: 1.25;
      letter-spacing: 0.35px; white-space: nowrap;
      box-shadow: 0 2px 8px rgba(0, 0, 0, 0.70);
    }}
    .fc-cp {{
      background: rgba(10, 15, 30, 0.88);
      color: #ffe59e;
      border: 1px solid rgba(244, 200, 104, 0.72);
    }}
    .fc-up {{
      background: linear-gradient(135deg, #ffe79a 0%, #f59e0b 100%);
      color: #1f1303;
      border: 1px solid rgba(255, 248, 214, 0.88);
    }}
    .fc-aw {{
      background: linear-gradient(125deg, #ff9cd2 0%, #ffe08a 52%, #9ef0ff 100%);
      color: #1b0f1c;
      border: 1px solid rgba(255, 250, 232, 0.92);
    }}

    /* Blank unused binder pocket (keeps book pages balanced when < 12 cards) */
    .pocket-blank {{
      background: {prof['pocket_blank']};
      border-style: dashed; opacity: 0.62;
    }}
    .blank-well {{
      width: 100%; height: 100%; border-radius: 8px;
      display: flex; align-items: center; justify-content: center;
      border: 1px dashed {sleeve_border};
    }}
    .blank-mark {{
      font-size: 26px; color: {prof['page_muted']}; opacity: 0.25;
    }}

    /* Unowned numbered collector slot (recessed debossed card-back well) */
    .locked-well {{
      width: 100%; height: 100%; border-radius: 8px; padding: 11px 11px;
      border: 1px dashed {prof['line']};
      background: {'rgba(255,252,245,0.34)' if is_light_page else 'rgba(12,18,34,0.45)'};
      display: flex; flex-direction: column; justify-content: space-between; align-items: center;
    }}
    .lk-top {{
      width: 100%; display: flex; justify-content: space-between; align-items: center;
      font-size: 12px; font-weight: 800;
    }}
    .lk-seq {{ color: {prof['page_muted']}; font-family: monospace; }}
    .lk-rar {{
      font-size: 10.5px; padding: 1.5px 7px; border-radius: 999px;
      color: var(--m-rar); border: 1px solid var(--m-rar); opacity: 0.78;
    }}
    .lk-seal {{
      width: 90px; height: 126px; border-radius: 11px;
      border: 1.5px dashed {prof['line']};
      display: flex; align-items: center; justify-content: center;
      background: {prof['accent_soft']}; opacity: 0.65;
    }}
    .lk-emb {{ font-size: 34px; color: {prof['accent']}; opacity: 0.72; }}
    .lk-bot {{ text-align: center; width: 100%; }}
    .lk-lbl {{ font-size: 13px; font-weight: 800; color: {prof['page_muted']}; letter-spacing: 1px; }}
    .lk-hint {{ font-size: 11px; color: {prof['accent']}; margin-top: 2px; opacity: 0.85; }}

    /* Owned Miniature Physical Card inside Glossy Sleeve */
    .mini-card {{
      position: relative; width: 100%; height: 100%; min-width: 0;
      border-radius: 9px; overflow: hidden;
      display: flex; flex-direction: column;
      border: 2px solid var(--m-rar);
      background: {plate_bg};
      box-shadow:
        0 5px 12px rgba(0,0,0,0.36),
        inset 0 0 0 1px rgba(255,255,255,0.22);
    }}
    .pocket-owned.rar-ssr .mini-card {{
      border-color: #f2c86b;
      box-shadow: 0 5px 14px rgba(242,200,107,0.34), 0 0 0 1px rgba(255,235,168,0.45);
    }}
    .pocket-owned.rar-ur .mini-card {{
      border-color: #ff9de2;
      box-shadow: 0 5px 16px rgba(255,157,226,0.42), 0 0 0 1px rgba(126,232,250,0.55);
    }}
    .pocket.pocket-owned.star-2 {{
      border-color: rgba(244, 198, 96, 0.56);
      box-shadow:
        0 0 11px rgba(244, 198, 96, 0.28),
        inset 0 2px 7px rgba(0,0,0,{'0.14' if is_light_page else '0.52'});
    }}
    .pocket.pocket-owned.star-3 {{
      border-color: rgba(255, 230, 156, 0.72);
      box-shadow:
        0 0 12px rgba(255, 210, 118, 0.36),
        0 0 18px rgba(132, 232, 255, 0.26),
        inset 0 2px 7px rgba(0,0,0,{'0.14' if is_light_page else '0.52'});
    }}
    .pocket-owned.star-2 .mini-card {{
      border-color: #eab955 !important;
      box-shadow: 0 3px 9px rgba(244,198,96,0.34), inset 0 0 0 1px rgba(255,238,180,0.58);
    }}
    .pocket-owned.star-2 .mc-stars {{
      color: #ffd875;
      text-shadow: 0 0 6px rgba(244, 198, 96, 0.55);
    }}
    .pocket-owned.star-3 .mini-card {{
      border: 2px solid transparent !important;
      background-image:
        linear-gradient({plate_bg}, {plate_bg}),
        linear-gradient(135deg, #ffe58f 0%, #98f0ff 38%, #ffb4e2 72%, #ffe58f 100%);
      background-origin: border-box;
      background-clip: padding-box, border-box;
      box-shadow: 0 4px 12px rgba(255,204,112,0.42), inset 0 0 0 1px rgba(255,244,200,0.68);
    }}
    .pocket-owned.star-2 .sleeve-sheen {{
      background: linear-gradient(128deg, rgba(255,236,178,0.20) 0%, transparent 24%, transparent 48%, rgba(255,224,136,0.16) 53%, transparent 60%, rgba(255,238,184,0.12) 100%);
    }}
    .pocket-owned.star-3 .sleeve-sheen {{
      background: linear-gradient(124deg, rgba(255,246,214,0.22) 0%, transparent 20%, transparent 38%, rgba(255,148,202,0.14) 44%, rgba(255,228,136,0.18) 50%, rgba(128,240,255,0.18) 56%, transparent 66%, rgba(255,238,184,0.14) 100%);
    }}
    .pocket-owned.star-3 .mc-stars {{
      color: #fff0ad;
      text-shadow: 0 0 8px rgba(255, 212, 112, 0.85), 0 0 12px rgba(132, 232, 255, 0.55);
    }}
    .mc-hero {{
      position: relative; width: 100%; height: 212px; flex-shrink: 0; overflow: hidden;
      background: linear-gradient(155deg, rgba(16,24,48,0.92), rgba(28,40,74,0.85));
    }}
    .mc-art {{
      width: 100%; height: 100%; object-fit: cover; display: block;
    }}
    .mc-art-vignette {{
      position: absolute; inset: 0; pointer-events: none;
      background: linear-gradient(180deg, rgba(0,0,0,0.36) 0%, transparent 28%, transparent 74%, rgba(0,0,0,0.42) 100%);
    }}
    .mc-av-stage {{
      width: 100%; height: 100%;
      display: flex; align-items: center; justify-content: center;
      background:
        radial-gradient(circle at 50% 52%, {prof['accent_soft']} 0%, transparent 66%),
        {prof['cover_bg']};
    }}
    .mc-av-ring {{
      width: 82px; height: 82px; border-radius: 50%; padding: 3px;
      background: linear-gradient(145deg, var(--m-rar), var(--m-rar2));
      box-shadow: 0 6px 16px rgba(0,0,0,0.48), 0 0 16px {prof['accent_soft']};
      margin-top: 12px;
    }}
    .mc-av-ring img {{
      width: 100%; height: 100%; border-radius: 50%; object-fit: cover; display: block;
      background: #0d1424;
    }}
    .mc-duo-stage {{ gap: 4px; padding-top: 10px; }}
    .mc-duo-ring {{
      width: 56px; height: 56px; border-radius: 50%; padding: 2.5px;
      background: linear-gradient(145deg, var(--m-rar), var(--m-rar2));
      box-shadow: 0 4px 10px rgba(0,0,0,0.45);
    }}
    .mc-duo-ring img {{ width: 100%; height: 100%; border-radius: 50%; object-fit: cover; display: block; }}
    .mc-duo-x {{ font-size: 14px; font-weight: 900; color: {prof['accent']}; }}
    .mc-init {{
      width: 68px; height: 68px; border-radius: 50%; margin-top: 10px;
      display: flex; align-items: center; justify-content: center;
      font-size: 26px; font-weight: 900; color: var(--m-rar);
      border: 2px solid var(--m-rar); background: rgba(255,255,255,0.06);
    }}
    .mc-top {{
      position: absolute; top: 5px; left: 5px; right: 5px; z-index: 3;
      display: flex; justify-content: space-between; align-items: center;
    }}
    .mc-no {{
      font-size: 10px; font-weight: 800; font-family: monospace;
      padding: 1.5px 5.5px; border-radius: 5px;
      background: rgba(8,12,24,0.76); color: #eef3ff;
      border: 1px solid rgba(255,255,255,0.18);
    }}
    .mc-rar {{
      font-size: 10px; font-weight: 900; letter-spacing: 0.4px;
      padding: 1.5px 6px; border-radius: 999px;
      background: linear-gradient(135deg, var(--m-rar), var(--m-rar2));
      color: #15100a; box-shadow: 0 2px 6px rgba(0,0,0,0.42);
    }}
    .mc-plate {{
      flex: 1; min-width: 0; padding: 6px 8px 6px;
      background: {plate_bg}; color: {plate_fg};
      border-top: 1px solid {prof['line']};
      display: flex; flex-direction: column; justify-content: space-between;
    }}
    .mc-name {{
      font-size: 13.5px; font-weight: 900; line-height: 1.2; min-width: 0;
      overflow: hidden; white-space: nowrap; text-overflow: ellipsis;
    }}
    .mc-sub {{
      font-size: 10.5px; color: {plate_sub}; line-height: 1.2; margin-top: 1px; min-width: 0;
      overflow: hidden; white-space: nowrap; text-overflow: ellipsis;
    }}
    .mc-foot {{
      display: flex; justify-content: space-between; align-items: center; margin-top: 4px; min-width: 0;
    }}
    .mc-stars {{ font-size: 11.5px; color: #f59e0b; letter-spacing: 0.8px; white-space: nowrap; }}
    .mc-pill {{
      font-size: 10px; font-weight: 800; padding: 1px 6px; border-radius: 999px; white-space: nowrap; flex-shrink: 0;
    }}
    .mc-cp {{ background: {prof['accent_soft']}; color: {plate_fg}; border: 1px solid {prof['line']}; }}
    .mc-tag {{ background: rgba(128,128,128,0.15); color: {prof['page_muted']}; }}
    .mc-up {{ background: #f59e0b; color: #1c1305; }}
    .mc-aw {{ background: linear-gradient(120deg, #ff7eb6, #ffd166); color: #1a0f18; }}

    /* Realistic translucent plastic sleeve diagonal sheen */
    .sleeve-sheen {{
      position: absolute; inset: 0; pointer-events: none; z-index: 4;
      background: linear-gradient(128deg, rgba(255,255,255,0.16) 0%, rgba(255,255,255,0.03) 34%, transparent 36%, transparent 86%, rgba(255,255,255,0.08) 100%);
    }}
    .sleeve-sheen-empty {{
      opacity: 0.55;
      border-radius: 11px;
    }}

    /* Page Footers (Book Folios) */
    .page-ft {{
      position: relative; z-index: 2; min-width: 0;
      margin-top: 12px; padding-top: 8px;
      border-top: 1px solid {prof['line']};
      display: flex; justify-content: space-between; align-items: center; gap: 10px;
      font-size: 11.5px; color: {prof['page_muted']};
    }}
    .folio {{
      font-family: monospace; font-weight: 800; font-size: 12px; flex-shrink: 0;
      color: {prof['accent']}; letter-spacing: 1px; white-space: nowrap;
    }}
    .ft-hint {{
      min-width: 0; overflow: hidden; white-space: nowrap; text-overflow: ellipsis;
    }}
    """

    return f"""<!doctype html><html><head><meta charset="utf-8"><style>{css}</style></head>
    <body><div id="card-root">
      <div class="binder-cover">
        <div class="binder-stitch"></div>
        <div class="b-corner bc-tl"></div>
        <div class="b-corner bc-tr"></div>
        <div class="b-corner bc-bl"></div>
        <div class="b-corner bc-br"></div>
        <div class="bookmark-headband"></div>
        <div class="bookmark-ribbon"></div>
        <div class="edge-tabs">{tabs_html}</div>

        <div class="paper-stack">
          <div class="spread">
            <div class="book-page page-left">
              <div class="page-hd">
                <div class="hd-top-row">
                  <span class="ex-libris">EX LIBRIS · 藏书图鉴册</span>
                  <span class="hd-owner">{_esc(owner_name[:12])} 的珍藏</span>
                </div>
                <div class="hd-title-row">
                  <span class="hd-deck">{deck_title}</span>
                  {status_pill}
                </div>
                <div class="hd-sub">{subtitle}</div>
              </div>
              <div class="pocket-grid">{left_grid_html}</div>
              <div class="page-ft">
                <span class="folio">{folio_l}</span>
                <span class="ft-hint">{_esc(foot_text)}</span>
              </div>
            </div>

            <div class="spine-gutter">
              <div class="ring-group rg-1"><span class="ring-hole"></span><span class="ring-bar"></span><span class="ring-hole"></span></div>
              <div class="ring-group rg-2"><span class="ring-hole"></span><span class="ring-bar"></span><span class="ring-hole"></span></div>
              <div class="ring-group rg-3"><span class="ring-hole"></span><span class="ring-bar"></span><span class="ring-hole"></span></div>
              <div class="ring-group rg-4"><span class="ring-hole"></span><span class="ring-bar"></span><span class="ring-hole"></span></div>
            </div>

            <div class="book-page page-right">
              <div class="page-hd">
                <div class="prog-head">
                  <span class="prog-stat">已收录 {got}/{total}<small>({pct}%)</small></span>
                  <span class="spread-tag">{spread_label} · {folio_l}–{folio_r}</span>
                </div>
                <div class="gauge-track"><div class="gauge-fill"></div></div>
                <div class="hd-meta-row">
                  {badge_html}
                  <span class="style-chip">装帧 · {_esc(style_label)}</span>
                </div>
              </div>
              <div class="pocket-grid">{right_grid_html}</div>
              <div class="page-ft">
                <span class="ft-hint">/卡组 查看全部卡组与切换 · ✦ {_esc(persona_name)}典藏</span>
                <span class="folio">{folio_r}</span>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div></body></html>"""


# ---------------------------------------------------------------------------
# Visual Deck Selector Card (/卡组)
# ---------------------------------------------------------------------------

def build_decks_html(
    *,
    owner_name: str,
    deck_rows: list[dict[str, Any]],
    active_deck_id: str = "",
    persona_name: str,
    scope: str = "open",
    hidden_closed_count: int = 0,
    page: int = 1,
    total_pages: int = 1,
    now: datetime | None = None,
) -> str:
    now_dt = now or datetime.now(timezone.utc)
    items_html: list[str] = []
    for pos, row in enumerate(deck_rows, 1):
        idx = int(row.get("index") or pos)
        d: Deck = row["deck"]
        got: int = row["got"]
        total: int = row["total"]
        pct = int(round(100 * got / max(1, total))) if total > 0 else 0
        meta = deck_style_meta(d, STYLE_CATALOG)
        swatch = meta["swatch"]
        swatch_fg = meta["swatch_fg"]
        swatch_shadow = "none" if swatch_fg != "#ffffff" else "0 2px 6px rgba(0,0,0,0.55)"
        style_name = meta["name"]

        # Lifecycle & origin pill
        if d.status == DECK_STATUS_OPEN:
            rem_days = d.days_left(now_dt)
            if d.kind == "core":
                if d.slug == "bots":
                    st_lbl, st_cls = "常驻 · BOT", "bot"
                elif d.slug == "liaozhai":
                    st_lbl, st_cls = "常驻 · 志异", "liaozhai"
                else:
                    st_lbl, st_cls = "常驻 · 真人 R", "core"
            elif rem_days is not None:
                st_lbl, st_cls = f"限时 · 剩 {rem_days} 天", "timed"
            elif d.source == "curated":
                st_lbl, st_cls = "限定主题", "curated"
            else:
                st_lbl, st_cls = "开放中", "open"
        elif d.status == DECK_STATUS_SEALED:
            st_lbl, st_cls = "已封箱 · 仅可查", "sealed"
        elif d.status == DECK_STATUS_ARCHIVED:
            st_lbl, st_cls = "绝版典藏 · 仅可查", "archived"
        else:
            st_lbl, st_cls = "预热中", "warming"

        prob = row.get("prob")
        prob_badge = ""
        if d.status == DECK_STATUS_OPEN and prob is not None and float(prob) > 0:
            pv = float(prob) * 100.0
            ptxt = f"{int(round(pv))}%" if abs(pv - round(pv)) < 0.05 else f"{pv:.1f}%"
            prob_badge = f'<span class="prob-pill">抽中 {ptxt}</span>'
        cls = f"deck-card open-card st-{st_cls}" if d.status == DECK_STATUS_OPEN else f"deck-card st-{st_cls}"
        desc = d.subtitle or d.theme or "群友主题图鉴卡组"
        items_html.append(
            f'<div class="{cls}">'
            f'<div class="swatch" style="background:{swatch};color:{swatch_fg};text-shadow:{swatch_shadow}">'
            f'<div class="sw-idx">#{idx}</div>'
            f'<div class="sw-style">{_esc(style_name)}</div>'
            "</div>"
            '<div class="dk-main">'
            f'<div class="dk-top"><span class="dk-name">{_esc(d.name)}</span>'
            f'<span class="dk-pills">{prob_badge}<span class="st-pill st-{st_cls}">{_esc(st_lbl)}</span></span></div>'
            f'<div class="dk-desc">{_esc(desc[:48])}</div>'
            f'<div class="dk-prog"><div class="bar"><div class="fill" style="width:{pct}%"></div></div>'
            f'<span class="cnt">{got}/{total}</span></div>'
            "</div>"
            "</div>"
        )

    title_suffix = "全部卡组总览" if scope == "all" else "当前开放卡组"
    page_tag = f"（{page}/{total_pages}）" if total_pages > 1 else ""
    extra_foot = ""
    if scope != "all" and hidden_closed_count > 0:
        extra_foot = f'<div class="foot-sub">另有 {hidden_closed_count} 个已封箱/绝版典藏卡组 · 发 <b>/卡组 全部</b> 查看</div>'
    elif total_pages > 1:
        extra_foot = f'<div class="foot-sub">当前第 {page}/{total_pages} 页 · 发 <b>/卡组 全部 {min(page + 1, total_pages)}</b> 翻页</div>'

    css = f"""
    {_font_faces_css()}
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    html, body {{
      width: 780px; background: #0b1020;
      font-family: 'GachaWenKai', 'WenQuanYi Zen Hei', 'Noto Color Emoji', sans-serif;
    }}
    #card-root {{
      width: 780px; padding: 26px 30px;
      background: linear-gradient(165deg, #0b1024 0%, #161f42 60%, #0e142c 100%);
      color: #eef3ff; border-radius: 22px; border: 2px solid rgba(242,200,107,0.45);
    }}
    .hd {{ display: flex; justify-content: space-between; align-items: baseline; margin-bottom: 16px; }}
    .hd-t {{ font-size: 28px; font-weight: 800; color: #f8fafc; }}
    .hd-mark {{ color: #f2c86b; margin-right: 6px; }}
    .hd-s {{ font-size: 14px; color: #9db0d9; }}
    .list {{ display: flex; flex-direction: column; gap: 13px; }}
    .deck-card {{
      display: flex; gap: 16px; padding: 13px 14px; border-radius: 16px;
      background: rgba(16,24,52,0.78); border: 1.5px solid rgba(255,255,255,0.14);
    }}
    .deck-card.open-card {{
      border-color: rgba(242,200,107,0.52); background: rgba(22,32,68,0.86);
    }}
    .deck-card.st-archived, .deck-card.st-sealed {{ opacity: 0.78; }}
    .swatch {{
      width: 112px; min-width: 112px; border-radius: 12px; padding: 10px;
      display: flex; flex-direction: column; justify-content: space-between;
      border: 1px solid rgba(255,255,255,0.28);
    }}
    .sw-idx {{ font-size: 20px; font-weight: 900; }}
    .sw-style {{ font-size: 12px; font-weight: 700; opacity: 0.94; }}
    .dk-main {{ flex: 1; display: flex; flex-direction: column; justify-content: space-between; gap: 6px; }}
    .dk-top {{ display: flex; justify-content: space-between; align-items: center; gap: 8px; }}
    .dk-name {{ font-size: 20px; font-weight: 800; }}
    .dk-pills {{ display: flex; gap: 6px; align-items: center; }}
    .prob-pill {{
      font-size: 12px; font-weight: 800; padding: 2px 9px; border-radius: 999px;
      background: linear-gradient(135deg, #f5cf73, #d8a238); color: #141930;
      font-variant-numeric: tabular-nums;
    }}
    .st-pill {{
      font-size: 12px; font-weight: 700; padding: 2px 9px; border-radius: 999px;
      border: 1px solid rgba(255,255,255,0.28); color: #cbd5e1;
    }}
    .st-pill.st-core {{ border-color: #7dd3fc; color: #bae6fd; }}
    .st-pill.st-bot {{ border-color: #a78bfa; color: #ddd6fe; background: rgba(167,139,250,0.12); }}
    .st-pill.st-liaozhai {{ border-color: #34d399; color: #a7f3d0; background: rgba(52,211,153,0.11); }}
    .st-pill.st-timed {{ border-color: #fbbf24; color: #fde68a; background: rgba(251,191,36,0.10); }}
    .st-pill.st-curated {{ border-color: #f472b6; color: #fbcfe8; background: rgba(244,114,182,0.10); }}
    .st-pill.st-open {{ border-color: #34d399; color: #6ee7b7; }}
    .st-pill.st-sealed {{ border-color: #fbbf24; color: #d6c28b; }}
    .st-pill.st-archived {{ border-color: #94a3b8; color: #94a3b8; }}
    .dk-desc {{ font-size: 14px; color: #b5c6e8; line-height: 1.4; }}
    .dk-prog {{ display: flex; align-items: center; gap: 10px; }}
    .bar {{ flex: 1; height: 8px; border-radius: 999px; background: rgba(255,255,255,0.12); overflow: hidden; }}
    .fill {{ height: 100%; background: linear-gradient(90deg, #7dd3fc, #f2c86b); border-radius: 999px; }}
    .deck-card.st-sealed .fill, .deck-card.st-archived .fill {{ background: linear-gradient(90deg, #64748b, #94a3b8); }}
    .cnt {{ font-size: 14px; font-weight: 700; color: #f2c86b; min-width: 52px; text-align: right; }}
    .foot {{ margin-top: 15px; text-align: center; font-size: 13.5px; color: #9db0d9; }}
    .foot-sub {{ margin-top: 6px; text-align: center; font-size: 13px; color: #f2c86b; }}
    """
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>{css}</style></head>
    <body><div id="card-root">
      <div class="hd">
        <div class="hd-t"><span class="hd-mark">✦</span>{_esc(owner_name[:10])} · {title_suffix}{page_tag}</div>
        <div class="hd-s">—— {_esc(persona_name)}的图鉴</div>
      </div>
      <div class="list">{"".join(items_html)}</div>
      <div class="foot">发 <b>/抽卡</b> 从全部开放卡池统一抽取 · 发 <b>/卡组</b> 看方格概率图 · 发 <b>/图鉴 &lt;卡组名&gt;</b> 看卡牌</div>
      {extra_foot}
    </div></body></html>"""


def build_pool_html(
    *,
    owner_name: str,
    pool_odds: PoolOdds,
    owned_counts_by_deck: dict[str, tuple[int, int]],
    persona_name: str,
    pity_at: int = 40,
    hidden_closed_count: int = 0,
    now: datetime | None = None,
) -> str:
    """Build `/卡组` unified open-pool nested-square ('方格套方格') probability poster HTML."""
    return build_pool_treemap_html(
        owner_name=owner_name,
        pool_odds=pool_odds,
        owned_counts_by_deck=owned_counts_by_deck,
        persona_name=persona_name,
        style_catalog=STYLE_CATALOG,
        font_faces_css=_font_faces_css(),
        grain_uri=_GRAIN_SVG_URI,
        linen_uri=_LINEN_SVG_URI,
        pity_at=pity_at,
        hidden_closed_count=hidden_closed_count,
        now=now,
    )


# ---------------------------------------------------------------------------
# V2 Collector Handbook Help Poster (/抽卡 帮助)
# ---------------------------------------------------------------------------

def build_help_html(
    *,
    persona_name: str = "月白",
    regen_hours: int = 6,
    regen_max: int = 3,
    daily_chat_max: int = 5,
    bot_interact_max: int = 5,
    pity_at: int = 40,
    organic_ttl_days: int = 15,
    max_organic_decks: int = 3,
    active_decks: list[Any] | None = None,
    now: datetime | None = None,
) -> str:
    """Build a crisp 2x Retina V2 collector-handbook help poster covering charges, live pool, 3-layer queries, and rarities."""
    p = _esc(persona_name or "月白")
    now_dt = now or datetime.now(timezone.utc)

    # Current open/drawable pool chips (show up to 4 cleanly; cap to 3 + overflow pill when >4 to prevent truncation)
    pool_chips: list[str] = []
    raw_decks = list(active_decks or [])
    visible_limit = 3 if len(raw_decks) > 4 else 4
    visible_decks = raw_decks[:visible_limit]
    extra_deck_count = max(0, len(raw_decks) - len(visible_decks))
    for item in visible_decks:
        if isinstance(item, Deck):
            meta = deck_style_meta(item, STYLE_CATALOG)
            d_name = item.name
            d_acc = str(meta.get("accent") or "#f2c86b")
            rem_days = item.days_left(now_dt)
            if item.kind == "core":
                if item.slug == "bots":
                    tag_txt, tag_cls = "BOT", "pt-bot"
                elif item.slug == "liaozhai":
                    tag_txt, tag_cls = "SR+", "pt-lz"
                else:
                    tag_txt, tag_cls = "R池", "pt-core"
            elif rem_days is not None:
                tag_txt, tag_cls = f"剩{rem_days}天", "pt-org"
            elif item.source == "curated":
                tag_txt, tag_cls = "限定", "pt-cur"
            else:
                tag_txt, tag_cls = "开放", "pt-open"
        else:
            d_name = str(item.get("name") or "主题卡组")
            d_acc = str(item.get("accent") or "#f2c86b")
            tag_txt = str(item.get("tag") or "开放")
            tag_cls = str(item.get("tag_cls") or "pt-open")
        pool_chips.append(
            f'<span class="pool-chip">'
            f'<span class="pool-dot" style="background:{d_acc};box-shadow:0 0 7px {d_acc}"></span>'
            f'<span class="pool-name">{_esc(d_name)}</span>'
            f'<span class="ptag {tag_cls}">{_esc(tag_txt)}</span>'
            f"</span>"
        )
    if not pool_chips:
        for nm, acc, tg, tc in (
            ("常驻群友集", "#f2c86b", "R池", "pt-core"),
            ("常驻 BOT 集", "#38bdf8", "BOT", "pt-bot"),
            ("聊斋志异", "#34d399", "SR+", "pt-lz"),
        ):
            pool_chips.append(
                f'<span class="pool-chip">'
                f'<span class="pool-dot" style="background:{acc};box-shadow:0 0 7px {acc}"></span>'
                f'<span class="pool-name">{nm}</span>'
                f'<span class="ptag {tc}">{tg}</span>'
                f"</span>"
            )
    elif len(pool_chips) == 1:
        pool_chips.append(
            '<span class="pool-more">更多常驻与主题池 · 发 <span class="icmd">/卡组</span> 查看</span>'
        )
    elif extra_deck_count > 0:
        pool_chips.append(
            f'<span class="pool-more">+{extra_deck_count} 套 · <span class="icmd">/卡组</span></span>'
        )
    pool_html = "".join(pool_chips)

    icon_clock = (
        '<svg class="c-ico" viewBox="0 0 24 24" fill="none">'
        '<circle cx="12" cy="12" r="9" stroke="#7dd3fc" stroke-width="2"/>'
        '<path d="M12 7v5l3.5 2" stroke="#7dd3fc" stroke-width="2" stroke-linecap="round"/>'
        "</svg>"
    )
    icon_chat = (
        '<svg class="c-ico" viewBox="0 0 24 24" fill="none">'
        '<path d="M4 6.5A2.5 2.5 0 0 1 6.5 4h11A2.5 2.5 0 0 1 20 6.5v7A2.5 2.5 0 0 1 17.5 16H9l-4.5 3.5V16A2.5 2.5 0 0 1 4 13.5v-7Z" '
        'stroke="#f5cf73" stroke-width="2" stroke-linejoin="round"/>'
        '<path d="M8 9.5h8M8 12.5h5" stroke="#f5cf73" stroke-width="1.8" stroke-linecap="round"/>'
        "</svg>"
    )
    icon_spark = (
        '<svg class="c-ico" viewBox="0 0 24 24" fill="none">'
        '<path d="M12 3l2.2 6.2L20.5 11.5l-6.3 2.3L12 20l-2.2-6.2L3.5 11.5l6.3-2.3L12 3Z" '
        'stroke="#f472b6" stroke-width="1.9" stroke-linejoin="round"/>'
        "</svg>"
    )

    css = f"""
    {_font_faces_css()}
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    html, body {{
      width: 880px; background: transparent;
      -webkit-font-smoothing: antialiased;
      font-family: 'GachaWenKai', 'WenQuanYi Zen Hei', 'Noto Color Emoji', sans-serif;
    }}
    #card-root {{
      width: 880px; padding: 18px 24px 32px; background: transparent;
    }}
    .poster-slab {{
      width: 832px; border-radius: 24px; padding: 10px; position: relative; overflow: hidden;
      background: linear-gradient(145deg, #5d451c 0%, #d8b25c 24%, #fff1c2 44%, #8d6824 68%, #ebd089 88%, #473312 100%);
      box-shadow: 0 4px 0 #1c1824, 0 10px 20px rgba(0,0,0,0.48);
    }}
    .poster-inner {{
      width: 100%; border-radius: 15px; position: relative; overflow: hidden;
      padding: 24px 26px 22px;
      background:
        url("{_LINEN_SVG_URI}"),
        radial-gradient(circle at 14% 8%, rgba(124,152,255,0.22), transparent 36%),
        radial-gradient(circle at 86% 18%, rgba(242,200,107,0.16), transparent 38%),
        radial-gradient(circle at 50% 92%, rgba(244,114,182,0.12), transparent 44%),
        linear-gradient(168deg, #0b1128 0%, #141e44 52%, #0a1026 100%);
      color: #eef3ff;
      border: 1px solid rgba(255, 240, 195, 0.38);
      box-shadow: inset 0 0 0 1px rgba(0,0,0,0.65);
    }}
    .tex-grain {{
      position: absolute; inset: 0; pointer-events: none; z-index: 10;
      background-image: url("{_GRAIN_SVG_URI}"); background-size: 140px 140px;
      opacity: 0.22; mix-blend-mode: overlay;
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

    /* Unified inline command pill */
    .icmd {{
      display: inline-block; padding: 0 6px; border-radius: 5px;
      background: rgba(147,226,255,0.13); border: 1px solid rgba(147,226,255,0.28);
      color: #a8ebff; font-weight: 800; font-size: 0.96em; line-height: 1.35;
      vertical-align: baseline;
    }}

    /* Header */
    .hdr {{
      display: flex; justify-content: space-between; align-items: center;
      padding-bottom: 14px; margin-bottom: 16px;
      border-bottom: 1px solid rgba(242,200,107,0.28);
    }}
    .hdr-title {{
      font-family: 'GachaCute', 'GachaWenKai', sans-serif;
      font-size: 35px; line-height: 1.15; letter-spacing: 0.8px;
      background: linear-gradient(125deg, #fff5d4 0%, #f5cf73 55%, #ffad78 100%);
      -webkit-background-clip: text; -webkit-text-fill-color: transparent;
    }}
    .hdr-dot {{ display: inline-block; margin: 0 -4px; }}
    .hdr-sub {{ font-size: 13.5px; color: #b1c2e6; margin-top: 5px; }}
    .hdr-pills {{ display: flex; gap: 8px; align-items: center; flex: 0 0 auto; }}
    .pill-gold {{
      padding: 5px 13px; border-radius: 999px; font-size: 13px; line-height: 1.2; font-weight: 800;
      background: linear-gradient(135deg, #fff0ba, #d89b38); color: #1f1404;
      border: 1px solid rgba(255,244,204,0.7);
      box-shadow: 0 3px 10px rgba(0,0,0,0.35);
    }}
    .pill-soft {{
      padding: 5px 12px; border-radius: 999px; font-size: 13px; line-height: 1.2; font-weight: 700;
      border: 1px solid rgba(147,197,253,0.48); color: #d6e7ff; background: rgba(147,197,253,0.12);
    }}

    /* Section labels */
    .sec-hd {{
      display: flex; justify-content: space-between; align-items: baseline;
      margin-bottom: 10px;
    }}
    .sec-t {{
      font-size: 17.5px; font-weight: 800; color: #f6d57e; letter-spacing: 0.5px;
      display: flex; align-items: center; gap: 6px;
    }}
    .sec-note {{ font-size: 12.5px; color: #a7bae2; }}
    .block {{ margin-bottom: 16px; }}

    /* Row 1: 3 silent charge buckets */
    .charge-grid {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 11px; }}
    .charge-card {{
      padding: 12px 13px; border-radius: 14px;
      background: rgba(11, 18, 42, 0.84);
      border: 1.5px solid rgba(255,255,255,0.14);
      box-shadow: inset 0 1px 0 rgba(255,255,255,0.08), 0 6px 14px rgba(0,0,0,0.28);
    }}
    .cc-regen {{ border-top: 3px solid #7dd3fc; }}
    .cc-chat {{ border-top: 3px solid #f5cf73; }}
    .cc-bot {{ border-top: 3px solid #f472b6; }}
    .cc-top {{ display: flex; align-items: center; justify-content: space-between; margin-bottom: 6px; }}
    .cc-left {{ display: flex; align-items: center; gap: 7px; }}
    .c-ico {{ width: 20px; height: 20px; flex: 0 0 auto; }}
    .cc-name {{ font-size: 15.5px; font-weight: 800; color: #f8fbff; }}
    .cc-cap {{
      font-size: 12px; font-weight: 800; padding: 2px 8px; border-radius: 999px;
      background: rgba(255,255,255,0.11); color: #ffe7a3;
    }}
    .cc-rule {{ font-size: 14px; font-weight: 800; color: #e4eeff; margin-bottom: 4px; }}
    .cc-desc {{ font-size: 12.5px; color: #adc0e6; line-height: 1.45; }}
    .silent-bar {{
      margin-top: 10px; padding: 7px 14px; border-radius: 10px;
      background: rgba(242,200,107,0.09); border: 1px solid rgba(242,200,107,0.28);
      font-size: 13px; color: #f5df9f; text-align: center;
    }}
    .silent-bar b {{ color: #fff6d6; }}

    /* Row 2: 3x2 deck architecture grid + live active pool strip */
    .deck-grid {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 9px; }}
    .dk-box {{
      padding: 10px 12px; border-radius: 12px;
      background: rgba(13, 20, 46, 0.82); border: 1px solid rgba(255,255,255,0.14);
      display: flex; flex-direction: column;
    }}
    .dk-top {{ display: flex; align-items: center; justify-content: space-between; gap: 5px; margin-bottom: 5px; }}
    .dk-tag {{
      display: inline-block; align-self: flex-start; font-size: 10.5px; font-weight: 800;
      padding: 1.5px 6px; border-radius: 999px; white-space: nowrap; flex: 0 0 auto;
    }}
    .dt-core {{ background: rgba(125,211,252,0.16); color: #bae6fd; border: 1px solid rgba(125,211,252,0.45); }}
    .dt-bot {{ background: rgba(167,139,250,0.18); color: #ddd6fe; border: 1px solid rgba(167,139,250,0.48); }}
    .dt-lz {{ background: rgba(52,211,153,0.16); color: #a7f3d0; border: 1px solid rgba(52,211,153,0.45); }}
    .dt-org {{ background: rgba(251,191,36,0.16); color: #fde68a; border: 1px solid rgba(251,191,36,0.45); }}
    .dt-cur {{ background: rgba(244,114,182,0.16); color: #fbcfe8; border: 1px solid rgba(244,114,182,0.45); }}
    .dt-s0 {{ background: rgba(148,163,184,0.16); color: #cbd5e1; border: 1px solid rgba(148,163,184,0.42); }}
    .dk-title {{ font-size: 14px; font-weight: 800; color: #f6f9ff; white-space: nowrap; }}
    .dk-sub {{ font-size: 12px; color: #adc0e6; line-height: 1.42; }}
    .pool-strip {{
      margin-top: 9px; padding: 7px 9px; border-radius: 11px;
      background: rgba(10, 16, 38, 0.72); border: 1px solid rgba(242,200,107,0.22);
      display: flex; align-items: center; gap: 6px;
    }}
    .pool-lbl {{ font-size: 12px; color: #f5cf73; font-weight: 800; white-space: nowrap; margin-right: 1px; }}
    .pool-chip {{
      flex: 1 1 auto; min-width: 0;
      display: inline-flex; align-items: center; justify-content: center; gap: 5px;
      padding: 4px 7px; border-radius: 8px;
      background: rgba(255,255,255,0.065); border: 1px solid rgba(255,255,255,0.16);
      white-space: nowrap; overflow: hidden;
    }}
    .pool-dot {{
      width: 9px; height: 9px; border-radius: 999px; flex: 0 0 auto;
      border: 1px solid rgba(255,255,255,0.65);
    }}
    .pool-name {{
      font-size: 11.5px; font-weight: 700; color: #edf3ff;
      overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
    }}
    .ptag {{
      font-size: 10.5px; font-weight: 800; padding: 1px 4.5px; border-radius: 5px; flex: 0 0 auto;
    }}
    .pt-core {{ background: rgba(125,211,252,0.18); color: #bae6fd; }}
    .pt-bot {{ background: rgba(167,139,250,0.22); color: #ddd6fe; }}
    .pt-lz {{ background: rgba(52,211,153,0.20); color: #a7f3d0; }}
    .pt-org {{ background: rgba(251,191,36,0.18); color: #fde68a; }}
    .pt-cur {{ background: rgba(244,114,182,0.18); color: #fbcfe8; }}
    .pt-open {{ background: rgba(52,211,153,0.18); color: #a7f3d0; }}
    .pool-more {{
      flex: 0 0 auto; font-size: 11.5px; color: #adc0e6; font-weight: 600;
      padding: 4px 9px; border-radius: 8px;
      background: rgba(255,255,255,0.04); border: 1px dashed rgba(255,255,255,0.18);
      white-space: nowrap;
    }}

    /* Row 3: 2-column command manual */
    .cmd-cols {{ display: grid; grid-template-columns: 1fr 1fr; gap: 11px; }}
    .cmd-panel {{
      padding: 13px 14px; border-radius: 14px;
      background: rgba(10, 16, 38, 0.82); border: 1px solid rgba(255,255,255,0.13);
    }}
    .cp-head {{
      font-size: 15px; font-weight: 800; color: #f5cf73;
      padding-bottom: 7px; margin-bottom: 9px;
      border-bottom: 1px dashed rgba(242,200,107,0.28);
    }}
    .cmd-list {{ display: flex; flex-direction: column; gap: 9px; }}
    .cmd-row {{
      display: flex; flex-direction: column; gap: 2px;
      padding-bottom: 8px; border-bottom: 1px solid rgba(255,255,255,0.06);
    }}
    .cmd-row:last-child {{ padding-bottom: 0; border-bottom: none; }}
    .cmd-k {{
      font-family: 'GachaWenKai', 'WenQuanYi Zen Hei', sans-serif;
      font-variant-numeric: tabular-nums;
      font-size: 14px; font-weight: 800; color: #93e2ff; letter-spacing: 0.2px;
    }}
    .cmd-arg {{
      color: #93b5dd; font-weight: 600; font-size: 12.5px;
    }}
    .cmd-sep {{
      color: #6f89b5; font-weight: 700; margin: 0 4px;
    }}
    .cmd-v {{ font-size: 12.5px; color: #d1def7; line-height: 1.42; }}

    /* Row 4: Rarity craft ladder */
    .rar-grid {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; }}
    .rar-chip {{
      padding: 10px 11px; border-radius: 12px; text-align: center;
      border: 1.5px solid var(--rc);
      box-shadow: inset 0 1px 0 rgba(255,255,255,0.16), 0 4px 10px rgba(0,0,0,0.25);
    }}
    .rc-r {{
      --rc: #9ec8f2;
      background: linear-gradient(160deg, rgba(158,200,242,0.13) 0%, rgba(13,20,46,0.88) 100%);
    }}
    .rc-sr {{
      --rc: #c5a3ff;
      background: linear-gradient(145deg, rgba(197,163,255,0.18) 0%, rgba(108,136,238,0.09) 55%, rgba(13,19,46,0.90) 100%);
    }}
    .rc-ssr {{
      --rc: #f5cf73;
      background: linear-gradient(140deg, rgba(245,207,115,0.23) 0%, rgba(216,155,56,0.09) 54%, rgba(18,16,38,0.92) 100%);
    }}
    .rc-ur {{
      --rc: #ff9bc2;
      background: linear-gradient(135deg, rgba(255,155,194,0.23) 0%, rgba(167,139,250,0.16) 46%, rgba(103,232,249,0.17) 82%, rgba(16,18,44,0.92) 100%);
    }}
    .rar-code {{ font-size: 19px; font-weight: 900; color: var(--rc); letter-spacing: 0.6px; }}
    .rar-rate {{
      display: inline-block; margin-left: 5px; font-size: 11px; font-weight: 800;
      padding: 1px 6px; border-radius: 999px; vertical-align: 2px;
      background: rgba(255,255,255,0.10); color: #eef4ff;
      font-variant-numeric: tabular-nums;
    }}
    .rar-name {{ font-size: 13.5px; font-weight: 800; color: #f6f9ff; margin-top: 2px; }}
    .rar-desc {{ font-size: 12px; color: #b4c6eb; margin-top: 3px; }}

    /* Footer */
    .foot {{
      margin-top: 15px; padding-top: 11px; border-top: 1px solid rgba(242,200,107,0.22);
      display: flex; justify-content: space-between; align-items: center;
      font-size: 12.5px; color: #a7bae2;
    }}
    .foot-brand {{ color: #d8c28b; font-weight: 700; letter-spacing: 0.4px; }}
    """

    return f"""<!doctype html><html><head><meta charset="utf-8"><style>{css}</style></head>
    <body><div id="card-root">
      <div class="poster-slab">
        <div class="poster-inner">
          <div class="content">
            <div class="hdr">
              <div>
                <div class="hdr-title">✦ 群友图鉴 V2<span class="hdr-dot">·</span>游玩指南</div>
                <div class="hdr-sub">—— 卡都是{p}画的 · 统一实体收藏卡工艺 · 每张卡都绑定真实群友</div>
              </div>
              <div class="hdr-pills">
                <span class="pill-soft">一卡组一专属画风</span>
                <span class="pill-gold">{pity_at} 抽保底</span>
              </div>
            </div>

            <div class="block">
              <div class="sec-hd">
                <div class="sec-t">❖ 抽卡次数怎么获得？</div>
                <div class="sec-note">抽卡时优先消耗「自然恢复」槽，立刻重启倒计时</div>
              </div>
              <div class="charge-grid">
                <div class="charge-card cc-regen">
                  <div class="cc-top">
                    <span class="cc-left">{icon_clock}<span class="cc-name">自然恢复</span></span>
                    <span class="cc-cap">上限 {regen_max} 次</span>
                  </div>
                  <div class="cc-rule">每 {regen_hours} 小时自动 +1 次</div>
                  <div class="cc-desc">初始满 {regen_max} 次，未满自动计时<br>存满上限后自动暂停</div>
                </div>
                <div class="charge-card cc-chat">
                  <div class="cc-top">
                    <span class="cc-left">{icon_chat}<span class="cc-name">每日首言</span></span>
                    <span class="cc-cap">上限 {daily_chat_max} 次</span>
                  </div>
                  <div class="cc-rule">每天首条群聊发言 +1 次</div>
                  <div class="cc-desc">文字或表情包均可（不含 / 指令）<br>按自然日 0 点刷新</div>
                </div>
                <div class="charge-card cc-bot">
                  <div class="cc-top">
                    <span class="cc-left">{icon_spark}<span class="cc-name">{p}互动</span></span>
                    <span class="cc-cap">上限 {bot_interact_max} 次</span>
                  </div>
                  <div class="cc-rule">每天首次互动{p} +1 次</div>
                  <div class="cc-desc">@她聊天、戳一戳或聊到她回复<br>即静默入账，每日刷新</div>
                </div>
              </div>
              <div class="silent-bar">
                全部次数均为<b>静默入账</b>，绝不刷屏提醒 · 发 <span class="icmd">/次数</span> 或直接问{p}「我还有几次抽卡」即可查明细与倒计时
              </div>
            </div>

            <div class="block">
              <div class="sec-hd">
                <div class="sec-t">❖ 统一开放卡池与卡组机制</div>
                <div class="sec-note">所有开放卡组汇入统一大池，各卡组权重与稀有度出率可定制</div>
              </div>
              <div class="deck-grid">
                <div class="dk-box">
                  <div class="dk-top"><span class="dk-title">常驻群友集</span><span class="dk-tag dt-core">常驻 · 仅 R 卡</span></div>
                  <div class="dk-sub">仅收录{p}熟悉的真人群友<br>每人 1 张基础 R 卡（不含 BOT）</div>
                </div>
                <div class="dk-box">
                  <div class="dk-top"><span class="dk-title">常驻 BOT 集</span><span class="dk-tag dt-bot">常驻 · R/SR/SSR</span></div>
                  <div class="dk-sub">熟悉群内 BOT 先生成 R 卡<br>登记立绘后解锁 SR / SSR 插画</div>
                </div>
                <div class="dk-box">
                  <div class="dk-top"><span class="dk-title">聊斋志异</span><span class="dk-tag dt-lz">常驻 · SR 起步</span></div>
                  <div class="dk-sub">定期收录群内有趣小事件<br>每桩事件生成 1–2 张 SR+ 奇闻卡</div>
                </div>
                <div class="dk-box">
                  <div class="dk-top"><span class="dk-title">自动生长卡组</span><span class="dk-tag dt-org">{organic_ttl_days} 天 · 最多 {max_organic_decks} 套</span></div>
                  <div class="dk-sub">大型热梗自然长出 · 每套独享画风<br>到期自动封箱，永久保留可查</div>
                </div>
                <div class="dk-box">
                  <div class="dk-top"><span class="dk-title">限定主题卡组</span><span class="dk-tag dt-cur">手动 · 不占上限</span></div>
                  <div class="dk-sub">节日、共创或专题独立企划<br>与自动卡组并行，不挤占名额</div>
                </div>
                <div class="dk-box">
                  <div class="dk-top"><span class="dk-title">S0 · 创世典藏</span><span class="dk-tag dt-s0">绝版仅可查</span></div>
                  <div class="dk-sub">保留全部已拥有一期老卡原貌<br>发 <span class="icmd">/图鉴 s0</span> 随时回顾</div>
                </div>
              </div>
              <div class="pool-strip">
                <span class="pool-lbl">当前开放大池：</span>{pool_html}
              </div>
            </div>

            <div class="block">
              <div class="sec-hd">
                <div class="sec-t">❖ 常用指令速查（三层渐进查询）</div>
                <div class="sec-note">不爱记指令？直接用大白话喊{p}抽卡、查次数、找卡就行</div>
              </div>
              <div class="cmd-cols">
                <div class="cmd-panel">
                  <div class="cp-head">① 抽卡、概率与三层查询</div>
                  <div class="cmd-list">
                    <div class="cmd-row">
                      <span class="cmd-k">/抽卡 <span class="cmd-arg">[N | xN | 概率]</span></span>
                      <span class="cmd-v">默认单抽；N 为 1 到 10 的整数；加「概率」看概率图</span>
                    </div>
                    <div class="cmd-row">
                      <span class="cmd-k">/次数</span>
                      <span class="cmd-v">查看三槽余量、今日领取状态与下次恢复倒计时</span>
                    </div>
                    <div class="cmd-row">
                      <span class="cmd-k">/卡组 <span class="cmd-arg">[全部 | 卡组名]</span></span>
                      <span class="cmd-v">看开放卡池方格概率图；加「全部」看封箱与 S0</span>
                    </div>
                    <div class="cmd-row">
                      <span class="cmd-k">/图鉴 <span class="cmd-arg">[卡组 | 缺 | 可升星 | 人名] [页码]</span></span>
                      <span class="cmd-v">双页精装图鉴册（每册页 12 槽）；支持看缺卡、可升星或查某人全卡</span>
                    </div>
                    <div class="cmd-row">
                      <span class="cmd-k">/卡 <span class="cmd-arg">&lt;编号 | 卡组 序号 | 名字&gt;</span></span>
                      <span class="cmd-v">查看实体卡面；重名时自动列紧凑编号目录不刷屏</span>
                    </div>
                  </div>
                </div>
                <div class="cmd-panel">
                  <div class="cp-head">② 互动、养成与隐私</div>
                  <div class="cmd-list">
                    <div class="cmd-row">
                      <span class="cmd-k">/升星 <span class="cmd-arg">&lt;编号&gt;</span></span>
                      <span class="cmd-v">耗重复卡升星（最高 3★），解锁 2★/3★ 卡面特效与悄悄话；满 3★ 再抽转星象碎片（3 碎片自动兑 1 抽）</span>
                    </div>
                    <div class="cmd-row">
                      <span class="cmd-k">/觉醒 <span class="cmd-arg">&lt;编号&gt;</span></span>
                      <span class="cmd-v">满 3★ 卡觉醒为专属定制 SSR 插画超级卡</span>
                    </div>
                    <div class="cmd-row">
                      <span class="cmd-k">/送卡 <span class="cmd-arg">&lt;人&gt; &lt;编号&gt;</span><span class="cmd-sep">·</span>/换卡 <span class="cmd-arg">&lt;人&gt; &lt;我的&gt; &lt;他的&gt;</span></span>
                      <span class="cmd-v">赠送非觉醒卡，或发起换卡（10 分钟内 /同意交换）</span>
                    </div>
                    <div class="cmd-row">
                      <span class="cmd-k">/我的卡 <span class="cmd-arg">[重铸 | 收藏家 | 画我·不画我 | 退出]</span></span>
                      <span class="cmd-v">看自己的卡与收藏家、重铸卡面、设授权或随时退出</span>
                    </div>
                  </div>
                </div>
              </div>
            </div>

            <div>
              <div class="sec-hd">
                <div class="sec-t">❖ 四阶实体卡工艺与默认出率</div>
                <div class="sec-note">先按卡组权重定池，再按组内出率抽取（默认 60 / 30 / 8 / 2）</div>
              </div>
              <div class="rar-grid">
                <div class="rar-chip rc-r">
                  <div class="rar-code">R<span class="rar-rate">60%</span></div>
                  <div class="rar-name">磨砂常驻卡</div>
                  <div class="rar-desc">熟悉群友基础卡 · 头像/立绘</div>
                </div>
                <div class="rar-chip rc-sr">
                  <div class="rar-code">★ SR<span class="rar-rate">30%</span></div>
                  <div class="rar-name">冷烫进阶卡</div>
                  <div class="rar-desc">主题/搭档/梗物 · 精选插画</div>
                </div>
                <div class="rar-chip rc-ssr">
                  <div class="rar-code">✦ SSR<span class="rar-rate">8%</span></div>
                  <div class="rar-name">24K 烫金典藏</div>
                  <div class="rar-desc">必配主题 AI 插画 / 满星觉醒</div>
                </div>
                <div class="rar-chip rc-ur">
                  <div class="rar-code">❖ UR<span class="rar-rate">2%</span></div>
                  <div class="rar-name">全幅全息限量</div>
                  <div class="rar-desc">名场面/特典 · 限量一人一份</div>
                </div>
              </div>
            </div>

            <div class="foot">
              <span>不想被画进图鉴？随时发 <span class="icmd">/我的卡 退出</span> 清理并退出（<span class="icmd">/我的卡 加入</span> 随时回归）</span>
              <span class="foot-brand">ALBEDO GACHA V2 · {p}图鉴</span>
            </div>
          </div>
          <div class="tex-grain"></div>
        </div>
        <div class="edge-chamfer"></div>
      </div>
    </div></body></html>"""
