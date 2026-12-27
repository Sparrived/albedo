"""Per-deck emergent visual style engine, WCAG contrast guard, and DB-driven CSS overrides.

Zero pre-canned theme presets: active code ships ONLY physical material/texture primitives and
algorithmic color synthesis. When a new deck emerges from group chat (or is curated live), its
original design tokens (`bg_primary`, `bg_secondary`, `accent`, `frame_material`, `texture`,
`emblem`, `art_style`, optional `custom_css` & `html_template`) are validated, contrast-guarded,
and persisted directly into SQLite `card_styles`.
"""

from __future__ import annotations

import colorsys
import hashlib
import re
from typing import Any

from ..store import Deck

_HEX_RE = re.compile(r"^#?([0-9a-fA-F]{6})$")

# Procedural zero-network inline SVG surface textures (pure material primitives)
TEXTURE_URIS: dict[str, tuple[str, str]] = {
    "grain": (
        "data:image/svg+xml,"
        "%3Csvg xmlns='http://www.w3.org/2000/svg' width='140' height='140'%3E"
        "%3Cfilter id='g'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='0.82' numOctaves='3' stitchTiles='stitch'/%3E"
        "%3CfeColorMatrix type='saturate' values='0'/%3E%3C/filter%3E"
        "%3Crect width='100%25' height='100%25' filter='url(%23g)' opacity='0.52'/%3E%3C/svg%3E",
        "140px 140px",
    ),
    "linen": (
        "data:image/svg+xml,"
        "%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='12'%3E"
        "%3Cpath d='M0 6h12M6 0v12' stroke='%23ffffff' stroke-opacity='0.075' stroke-width='1'/%3E%3C/svg%3E",
        "12px 12px",
    ),
    "brushed": (
        "data:image/svg+xml,"
        "%3Csvg xmlns='http://www.w3.org/2000/svg' width='180' height='180'%3E"
        "%3Cfilter id='b'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='0.015 0.85' numOctaves='2' stitchTiles='stitch'/%3E"
        "%3CfeColorMatrix type='saturate' values='0'/%3E%3C/filter%3E"
        "%3Crect width='100%25' height='100%25' filter='url(%23b)' opacity='0.55'/%3E%3C/svg%3E",
        "180px 180px",
    ),
    "dots": (
        "data:image/svg+xml,"
        "%3Csvg xmlns='http://www.w3.org/2000/svg' width='16' height='16'%3E"
        "%3Ccircle cx='3' cy='3' r='1.1' fill='%23ffffff' fill-opacity='0.09'/%3E%3C/svg%3E",
        "16px 16px",
    ),
    "grid": (
        "data:image/svg+xml,"
        "%3Csvg xmlns='http://www.w3.org/2000/svg' width='22' height='22'%3E"
        "%3Cpath d='M22 0H0v22' fill='none' stroke='%23ffffff' stroke-opacity='0.065' stroke-width='1'/%3E%3C/svg%3E",
        "22px 22px",
    ),
    "diagonal": (
        "data:image/svg+xml,"
        "%3Csvg xmlns='http://www.w3.org/2000/svg' width='14' height='14'%3E"
        "%3Cpath d='M-2 14L14 -2M2 16L16 2' stroke='%23ffffff' stroke-opacity='0.065' stroke-width='1'/%3E%3C/svg%3E",
        "14px 14px",
    ),
    "waves": (
        "data:image/svg+xml,"
        "%3Csvg xmlns='http://www.w3.org/2000/svg' width='28' height='16'%3E"
        "%3Cpath d='M0 16a14 14 0 0 1 28 0M-14 16a14 14 0 0 1 28 0M14 16a14 14 0 0 1 28 0' fill='none' stroke='%23ffffff' stroke-opacity='0.075' stroke-width='1'/%3E%3C/svg%3E",
        "28px 16px",
    ),
    "diamond": (
        "data:image/svg+xml,"
        "%3Csvg xmlns='http://www.w3.org/2000/svg' width='20' height='20'%3E"
        "%3Cpath d='M10 1L19 10L10 19L1 10Z' fill='none' stroke='%23ffffff' stroke-opacity='0.065' stroke-width='1'/%3E%3C/svg%3E",
        "20px 20px",
    ),
}

# Physical cardstock / metallic slab frame finishes (pure craft primitives)
FRAME_MATERIALS: dict[str, dict[str, str]] = {
    "champagne_gold": {
        "slab": "linear-gradient(145deg, #4b3a1c 0%, #c8a454 22%, #fff2c4 42%, #8e6c28 65%, #e7c97c 86%, #453314 100%)",
        "edge": "#2a1f0c",
    },
    "rose_gold": {
        "slab": "linear-gradient(145deg, #5c2e2c 0%, #cf877e 24%, #ffe0d8 44%, #8d4b46 68%, #e2a49b 88%, #47211f 100%)",
        "edge": "#331716",
    },
    "frost_silver": {
        "slab": "linear-gradient(145deg, #35475c 0%, #98b4d0 24%, #eef7ff 45%, #557291 68%, #bdd6ee 88%, #263547 100%)",
        "edge": "#182534",
    },
    "brushed_titanium": {
        "slab": "linear-gradient(148deg, #4b5a72 0%, #1c2434 24%, #6a7d99 44%, #1a2333 66%, #455670 88%, #161d2b 100%)",
        "edge": "#131924",
    },
    "oxidized_bronze": {
        "slab": "linear-gradient(146deg, #5e441d 0%, #b98f4a 24%, #efd498 44%, #755524 68%, #c9a15a 88%, #422e12 100%)",
        "edge": "#2c1e0c",
    },
    "kraft_leather": {
        "slab": "linear-gradient(150deg, #cb986a 0%, #9f673f 34%, #ddb084 56%, #8e5833 84%, #b57e52 100%)",
        "edge": "#654026",
    },
    "vermilion_lacquer": {
        "slab": "linear-gradient(142deg, #6b1616 0%, #c9382b 24%, #f5c96a 46%, #8f1d1d 68%, #df7a47 88%, #4a0e0e 100%)",
        "edge": "#380b0b",
    },
    "amethyst_chrome": {
        "slab": "linear-gradient(145deg, #3b265e 0%, #9d76d8 24%, #f0e2ff 45%, #5a3c91 68%, #b894eb 88%, #281842 100%)",
        "edge": "#1e1233",
    },
    "jade_brass": {
        "slab": "linear-gradient(145deg, #1d4a3c 0%, #5ca388 24%, #dff7eb 44%, #2d6b57 68%, #9dcab3 88%, #14362b 100%)",
        "edge": "#0f2920",
    },
    "obsidian_neon": {
        "slab": "linear-gradient(145deg, #1a1b26 0%, #484c66 24%, #9aa2c4 44%, #222436 68%, #525775 88%, #10111a 100%)",
        "edge": "#0b0c14",
    },
    "porcelain_ivory": {
        "slab": "linear-gradient(148deg, #c2b29a 0%, #e9decb 28%, #fffdf8 48%, #bda98c 72%, #dfd1ba 90%, #8f7c62 100%)",
        "edge": "#6e5d47",
    },
    "copper_ember": {
        "slab": "linear-gradient(145deg, #5c2912 0%, #cf6d34 24%, #ffd8a8 45%, #8a3f1a 68%, #e08d4d 88%, #421c0b 100%)",
        "edge": "#301408",
    },
}

# Active built-in physical layout skeletons (ONLY the 3 permanent decks + custom DB html_template)
ACTIVE_LAYOUTS: tuple[str, ...] = ("starlight", "cyber_terminal", "museum_relic")
ARCHIVED_LAYOUTS: tuple[str, ...] = ("polaroid_zine", "festive_seal", "magazine_full")
_ALL_KNOWN_LAYOUTS: tuple[str, ...] = ACTIVE_LAYOUTS + ARCHIVED_LAYOUTS + ("custom",)

# Single source of truth mapping each card layout's REAL illustration display slot to its
# target generation aspect ratio, native AMKR/OpenAI image size, framing prompt, and Vision QC bounds.
_ART_CANVAS_SPECS: dict[str, dict[str, Any]] = {
    "landscape_3_2": {
        "aspect": "landscape_3_2",
        "label": "横幅 3:2（适配 4:3/3:2 横向画框）",
        "size": "1536x1024",
        "target_ratio": 1.50,
        "min_ratio": 1.10,
        "max_ratio": 1.90,
        "prompt_framing": (
            "严格横幅 3:2（宽大于高）满出血构图（画面直抵四角边缘），"
            "核心人物与关键道具沿水平中段舒展排布，严禁画成细长竖图导致上下被裁切"
        ),
        "scene_hint": "横幅 3:2/4:3 宽画框构图（人物与场景左右横向展开，切勿上下堆叠以免进框被裁）",
    },
    "landscape_16_9": {
        "aspect": "landscape_16_9",
        "label": "宽横幅（适配经典名场面宽画框）",
        "size": "1536x1024",
        "target_ratio": 1.50,
        "min_ratio": 1.15,
        "max_ratio": 2.05,
        "prompt_framing": (
            "严格宽横幅（宽大于高）满出血构图（画面直抵四角边缘），"
            "所有角色与关键道具横向平铺在画面中段水平视野内，切勿纵向堆叠以免上下裁切"
        ),
        "scene_hint": "宽横幅剧照构图（所有角色与道具横向展开在同一水平中景内，避免上下堆叠）",
    },
    "square_1_1": {
        "aspect": "square_1_1",
        "label": "方框 1:1（适配方形画窗）",
        "size": "1024x1024",
        "target_ratio": 1.00,
        "min_ratio": 0.82,
        "max_ratio": 1.24,
        "prompt_framing": (
            "严格 1:1 方形满出血构图（画面直抵四角边缘），"
            "主体居中舒展完整入画，四周留白均衡，不要拉成长竖条或过扁长条"
        ),
        "scene_hint": "1:1 方形画窗构图（主体居中紧凑、四周均衡，完整落入方框）",
    },
    "portrait_2_3": {
        "aspect": "portrait_2_3",
        "label": "竖幅 2:3（适配满版画报整卡）",
        "size": "1024x1536",
        "target_ratio": 0.667,
        "min_ratio": 0.50,
        "max_ratio": 0.85,
        "prompt_framing": (
            "严格竖幅 2:3 满出血构图（画面直抵四角边缘），"
            "视觉主体与人脸位于中上部，底部略留柔和氛围景深供卡面文字浮层阅读"
        ),
        "scene_hint": "竖幅 2:3 满版封面构图（人物与主视觉放中上部，下方留出适当景深）",
    },
}

_LAYOUT_DEFAULT_ASPECT: dict[str, str] = {
    "starlight": "landscape_3_2",       # .hero-wrap ~456x355 (1.28)
    "cyber_terminal": "landscape_3_2",  # .hud-frame ~456x345 (1.32)
    "museum_relic": "landscape_3_2",    # .gallery-inner ~438x335 (1.31)
    "polaroid_zine": "landscape_3_2",   # .photo-box ~430x310 (1.39)
    "festive_seal": "square_1_1",       # .art-window ~395x365 (1.08)
    "magazine_full": "portrait_2_3",    # .bg-art 492x762 (0.65)
    "legacy_classic": "landscape_3_2",  # SSR 516x364 (1.42); UR moment -> landscape_16_9 (516x288, 1.79)
    "custom": "landscape_3_2",
}

_ASPECT_ALIASES: dict[str, str] = {
    "landscape": "landscape_3_2",
    "landscape_4_3": "landscape_3_2",
    "landscape_3_2": "landscape_3_2",
    "4:3": "landscape_3_2",
    "3:2": "landscape_3_2",
    "wide": "landscape_16_9",
    "landscape_16_9": "landscape_16_9",
    "16:9": "landscape_16_9",
    "square": "square_1_1",
    "square_1_1": "square_1_1",
    "1:1": "square_1_1",
    "portrait": "portrait_2_3",
    "portrait_2_3": "portrait_2_3",
    "2:3": "portrait_2_3",
    "3:4": "portrait_2_3",
    "vertical": "portrait_2_3",
}

_SIZE_RE = re.compile(r"^(\d{3,4})\s*[xX×]\s*(\d{3,4})$")


def resolve_art_canvas(
    deck: Deck | None = None,
    card: Any | None = None,
    *,
    layout: str = "",
    style_config: dict[str, Any] | None = None,
    card_kind: str = "",
) -> dict[str, Any]:
    """Return exact target illustration canvas spec (`aspect`, `size`, `min_ratio`, `max_ratio`, framing prompts)
    matched to the card's actual rendered illustration display box.

    Precedence: card.style_override (art_aspect/art_size) -> deck.style_config (art_aspect/art_size)
    -> layout default (with legacy_classic moment -> landscape_16_9).
    """
    lay = (layout or (deck.style if deck is not None else "") or "starlight").strip().lower()
    cfg = style_config if style_config is not None else ((deck.style_config or {}) if deck is not None else {})
    override = (getattr(card, "style_override", None) or {}) if card is not None else {}
    kind = (card_kind or (getattr(card, "effective_type", "") if card is not None else "") or (getattr(card, "kind", "") if card is not None else "")).strip().lower()

    raw_aspect = str(override.get("art_aspect") or cfg.get("art_aspect") or "").strip().lower()
    raw_size = str(override.get("art_size") or cfg.get("art_size") or "").strip()

    aspect_key = _ASPECT_ALIASES.get(raw_aspect, "")
    if not aspect_key and raw_size:
        m = _SIZE_RE.match(raw_size)
        if m:
            sw, sh = int(m.group(1)), int(m.group(2))
            if sw > 0 and sh > 0:
                r = sw / sh
                if r >= 1.60:
                    aspect_key = "landscape_16_9"
                elif r >= 1.15:
                    aspect_key = "landscape_3_2"
                elif r <= 0.85:
                    aspect_key = "portrait_2_3"
                else:
                    aspect_key = "square_1_1"

    if not aspect_key:
        if lay == "legacy_classic" and kind == "moment":
            aspect_key = "landscape_16_9"
        else:
            aspect_key = _LAYOUT_DEFAULT_ASPECT.get(lay, "landscape_3_2")

    spec = dict(_ART_CANVAS_SPECS[aspect_key])
    if raw_size:
        m = _SIZE_RE.match(raw_size)
        if m:
            sw, sh = int(m.group(1)), int(m.group(2))
            if sw >= 256 and sh >= 256:
                r = sw / sh
                spec["size"] = f"{sw}x{sh}"
                spec["target_ratio"] = round(r, 3)
                spec["min_ratio"] = round(max(0.45, r * 0.78), 3)
                spec["max_ratio"] = round(min(2.20, r * 1.28), 3)
    return spec
_EMBLEMS: tuple[str, ...] = ("✦", "◈", "❖", "✿", "☽", "❅", "⌘", "★", "♫", "◇")


# ---------------------------------------------------------------------------
# Color math & WCAG contrast safety helpers
# ---------------------------------------------------------------------------

def normalize_hex(color: Any) -> str:
    m = _HEX_RE.match(str(color or "").strip())
    if not m:
        return ""
    return f"#{m.group(1).lower()}"


def _hex_to_rgb(h: str) -> tuple[int, int, int]:
    c = normalize_hex(h) or "#10193a"
    return int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16)


def _rgb_to_hex(r: float, g: float, b: float) -> str:
    return f"#{max(0, min(255, int(round(r)))):02x}{max(0, min(255, int(round(g)))):02x}{max(0, min(255, int(round(b)))):02x}"


def _hls_to_hex(h: float, l: float, s: float) -> str:
    r, g, b = colorsys.hls_to_rgb(h % 1.0, max(0.0, min(1.0, l)), max(0.0, min(1.0, s)))
    return _rgb_to_hex(r * 255.0, g * 255.0, b * 255.0)


def extract_hue(color: str) -> float | None:
    c = normalize_hex(color)
    if not c:
        return None
    r, g, b = _hex_to_rgb(c)
    h, _, _ = colorsys.rgb_to_hls(r / 255.0, g / 255.0, b / 255.0)
    return h


def _rel_luminance(h: str) -> float:
    r, g, b = _hex_to_rgb(h)

    def lin(ch: int) -> float:
        x = ch / 255.0
        return x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4

    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def _contrast_ratio(h1: str, h2: str) -> float:
    l1, l2 = _rel_luminance(h1), _rel_luminance(h2)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def _mix_hex(h1: str, h2: str, t: float) -> str:
    t = max(0.0, min(1.0, t))
    r1, g1, b1 = _hex_to_rgb(h1)
    r2, g2, b2 = _hex_to_rgb(h2)
    return _rgb_to_hex(r1 + (r2 - r1) * t, g1 + (g2 - g1) * t, b1 + (b2 - b1) * t)


def _hex_rgba(h: str, alpha: float) -> str:
    r, g, b = _hex_to_rgb(h)
    return f"rgba({r},{g},{b},{max(0.0, min(1.0, alpha)):.3f})"


def _ensure_surface_luminance(color: str, *, is_light: bool) -> str:
    """Keep dark grounds rich/deep (<=0.14 lum) and light paper grounds clean/bright (>=0.72 lum)."""
    c = normalize_hex(color)
    if not c:
        return "#fbf4e6" if is_light else "#111a36"
    lum = _rel_luminance(c)
    if is_light:
        if lum < 0.72:
            for step in (0.35, 0.55, 0.72, 0.84):
                cand = _mix_hex(c, "#fbf6ea", step)
                if _rel_luminance(cand) >= 0.72:
                    return cand
            return "#f8f2e4"
        return c
    if lum > 0.14:
        for step in (0.35, 0.55, 0.72, 0.84):
            cand = _mix_hex(c, "#090d1a", step)
            if _rel_luminance(cand) <= 0.14:
                return cand
        return "#0e1529"
    return c


def _ensure_accent_contrast(accent: str, bg: str, *, is_light: bool) -> str:
    c = normalize_hex(accent) or ("#b45309" if is_light else "#f2c86b")
    target_ratio = 4.2
    if _contrast_ratio(c, bg) >= target_ratio:
        return c
    pole = "#2a1609" if is_light else "#fff4d6"
    for step in (0.2, 0.38, 0.56, 0.72, 0.85):
        cand = _mix_hex(c, pole, step)
        if _contrast_ratio(cand, bg) >= target_ratio:
            return cand
    return "#9a3412" if is_light else "#f5cf73"


# ---------------------------------------------------------------------------
# Algorithmic emergent style synthesis (zero hardcoded theme presets)
# ---------------------------------------------------------------------------

def _pick_distinct_hue(seed_text: str, used_hues: list[float]) -> float:
    """Choose a hue separated as cleanly as possible from all hues already used in DB `card_styles`."""
    digest = int(hashlib.sha256(seed_text.encode("utf-8")).hexdigest()[:8], 16)
    base_hue = (digest % 360) / 360.0
    if not used_hues:
        return base_hue
    best_h = base_hue
    best_min_dist = -1.0
    # Sample golden-angle offsets around the color wheel and maximize min angular separation
    for step in range(18):
        cand = (base_hue + step * 0.61803398875) % 1.0
        min_dist = min(min(abs(cand - u), 1.0 - abs(cand - u)) for u in used_hues)
        if min_dist > best_min_dist:
            best_min_dist = min_dist
            best_h = cand
    return best_h


def _pick_layout(
    *,
    preferred: str,
    used_layouts: list[str],
    has_html_template: bool,
) -> str:
    if has_html_template:
        return "custom"
    if preferred in _ALL_KNOWN_LAYOUTS:
        return preferred
    # Rotate evenly across the 3 active permanent physical engines, preferring least-used layout
    counts = {lay: used_layouts.count(lay) for lay in ACTIVE_LAYOUTS}
    return min(ACTIVE_LAYOUTS, key=lambda lay: counts[lay])


def _dedupe_style_name(base_name: str, deck_name: str, used_style_names: set[str]) -> str:
    clean = str(base_name or "").strip()[:12]
    if clean and clean not in used_style_names:
        return clean
    prefix = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "", deck_name)[:4]
    cand = f"{prefix}·专属" if prefix else "主题·专属"
    if cand not in used_style_names:
        return cand[:12]
    for i in range(2, 30):
        c2 = f"{cand[:9]}{i}"
        if c2 not in used_style_names:
            return c2
    return cand[:12]


def resolve_deck_style_config(
    *,
    style_catalog: dict[str, dict[str, str]],
    requested_style: str = "",
    style_name: str = "",
    style_spec: dict[str, Any] | None = None,
    art_style: str = "",
    custom_css: str = "",
    html_template: str = "",
    deck_name: str = "",
    deck_theme: str = "",
    deck_slug: str = "",
    force_bespoke: bool = False,
    used_layouts: list[str] | None = None,
    used_palettes: set[str] | None = None,
    used_style_names: set[str] | None = None,
    used_hues: list[float] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Resolve `(layout_key, style_config)` for a deck to be persisted into SQLite `card_styles`.

    - Zero hardcoded theme presets: respects LLM/user-designed `style_spec` verbatim (with WCAG safety),
      and algorithmically derives distinct HSL colors, frame material, and texture whenever omitted.
    - Supports optional `html_template` stored in DB for fully custom card faces.
    """
    spec = dict(style_spec or {})
    req = (requested_style or "").strip().lower()
    tpl = str(html_template or spec.get("html_template") or "").strip()
    has_custom_spec = bool(
        style_name.strip()
        or tpl
        or custom_css.strip()
        or spec.get("style_name")
        or spec.get("bg_primary")
        or spec.get("accent")
        or spec.get("frame_material")
        or spec.get("texture")
        or spec.get("emblem")
    )
    want_bespoke = bool(force_bespoke or req in ("", "auto", "bespoke", "custom") or has_custom_spec)

    if not want_bespoke and req in style_catalog:
        meta = style_catalog[req]
        cfg: dict[str, Any] = {
            "badge": deck_name[:10],
            "style_name": meta["name"],
            "art_style": (art_style or meta["art_style"]).strip(),
            "accent": meta["accent"],
            "swatch": meta["swatch"],
            "swatch_fg": meta.get("swatch_fg", "#ffffff"),
        }
        if custom_css:
            cfg["custom_css"] = custom_css[:6000]
        return req, cfg

    used_lay = list(used_layouts or [])
    used_pal = set(used_palettes or set())
    used_names = set(used_style_names or set())
    hues = list(used_hues or [])

    preferred_lay = req if req in _ALL_KNOWN_LAYOUTS else str(spec.get("base_layout") or spec.get("layout") or "").strip().lower()
    if preferred_lay not in _ALL_KNOWN_LAYOUTS:
        preferred_lay = ""

    layout = _pick_layout(
        preferred=preferred_lay,
        used_layouts=used_lay,
        has_html_template=bool(tpl),
    )

    # Algorithmic HSL palette generation when caller omits explicit hex colors
    seed_str = f"{deck_slug}:{deck_name}:{deck_theme}"
    digest = int(hashlib.sha256(seed_str.encode("utf-8")).hexdigest()[:8], 16)
    hue = _pick_distinct_hue(seed_str, hues)
    raw_bg1 = normalize_hex(spec.get("bg_primary"))
    raw_bg2 = normalize_hex(spec.get("bg_secondary"))
    raw_acc = normalize_hex(spec.get("accent"))
    raw_acc2 = normalize_hex(spec.get("accent_secondary"))

    if layout == "polaroid_zine":
        is_light = True
    elif raw_bg1 and layout == "custom":
        is_light = _rel_luminance(raw_bg1) >= 0.45
    else:
        is_light = False

    if is_light:
        default_bg1 = _hls_to_hex(hue, 0.95, 0.34)
        default_bg2 = _hls_to_hex((hue + 0.04) % 1.0, 0.87, 0.36)
        default_acc = _hls_to_hex(hue, 0.36, 0.65)
        default_acc2 = _hls_to_hex((hue + 0.38) % 1.0, 0.38, 0.52)
    else:
        default_bg1 = _hls_to_hex(hue, 0.10, 0.48)
        default_bg2 = _hls_to_hex((hue + 0.06) % 1.0, 0.19, 0.50)
        default_acc = _hls_to_hex((hue + 0.10) % 1.0, 0.72, 0.84)
        default_acc2 = _hls_to_hex((hue + 0.52) % 1.0, 0.74, 0.78)

    bg1 = _ensure_surface_luminance(raw_bg1 or default_bg1, is_light=is_light)
    bg2_fallback = default_bg2 if not raw_bg1 else _mix_hex(bg1, "#050812" if not is_light else "#d9c7a8", 0.32)
    bg2 = _ensure_surface_luminance(raw_bg2 or bg2_fallback, is_light=is_light)
    acc = _ensure_accent_contrast(raw_acc or default_acc, bg1, is_light=is_light)
    acc2 = _ensure_accent_contrast(raw_acc2 or default_acc2, bg1, is_light=is_light)

    frame_keys = list(FRAME_MATERIALS.keys())
    frame_key = str(spec.get("frame_material") or "").strip().lower()
    if frame_key not in FRAME_MATERIALS:
        frame_key = frame_keys[digest % len(frame_keys)]
        if is_light and frame_key in ("obsidian_neon", "brushed_titanium"):
            frame_key = "kraft_leather"

    tex_keys = list(TEXTURE_URIS.keys())
    tex_key = str(spec.get("texture") or "").strip().lower()
    if tex_key not in TEXTURE_URIS:
        tex_key = tex_keys[(digest >> 4) % len(tex_keys)]

    emblem = str(spec.get("emblem") or _EMBLEMS[(digest >> 8) % len(_EMBLEMS)]).strip()[:2]
    chosen_name = _dedupe_style_name(
        style_name or str(spec.get("style_name") or ""),
        deck_name,
        used_names,
    )
    palette_key = f"dyn_{deck_slug or 'set'}_{int(hue * 360)}"
    if palette_key in used_pal:
        palette_key = f"{palette_key}_{digest % 997}"

    default_canvas = resolve_art_canvas(layout=layout, style_config=spec)
    orient_tag = (
        "竖幅满版收藏卡主图"
        if default_canvas["aspect"] == "portrait_2_3"
        else ("方形画窗收藏卡主图" if default_canvas["aspect"] == "square_1_1" else "横幅收藏卡主图")
    )
    resolved_art_style = (
        art_style
        or str(spec.get("art_style") or "")
        or f"精致日系插画，契合「{deck_theme or deck_name or '群友主题'}」专属氛围光影与细腻质感，{orient_tag}"
    ).strip()

    swatch = f"linear-gradient(135deg, {bg1}, {bg2}, {acc})"
    swatch_fg = "#2a1a0e" if is_light else "#ffffff"

    cfg = {
        "bespoke": True,
        "palette_key": palette_key,
        "style_name": chosen_name,
        "badge": deck_name[:10],
        "is_light": is_light,
        "bg_primary": bg1,
        "bg_secondary": bg2,
        "accent": acc,
        "accent_secondary": acc2,
        "frame_material": frame_key,
        "texture": tex_key,
        "emblem": emblem,
        "swatch": swatch,
        "swatch_fg": swatch_fg,
        "art_style": resolved_art_style,
        "art_aspect": default_canvas["aspect"],
    }
    if spec.get("art_size"):
        cfg["art_size"] = str(spec["art_size"]).strip()
    if custom_css:
        cfg["custom_css"] = custom_css[:6000]
    if tpl:
        cfg["html_template"] = tpl[:24000]
    return layout, cfg


def deck_style_meta(deck: Deck | None, style_catalog: dict[str, dict[str, str]]) -> dict[str, Any]:
    """Unified visual metadata for any deck (DB-hydrated `style_config` takes precedence over active/archived fallback)."""
    if deck is not None and deck.style == "legacy_classic":
        return {
            "name": "一期经典",
            "swatch": "linear-gradient(135deg, #1b2342, #364572, #94a3b8)",
            "swatch_fg": "#ffffff",
            "accent": "#94a3b8",
            "art_style": style_catalog["starlight"]["art_style"],
            "emblem": "",
            "is_light": False,
            "bespoke": False,
        }
    from .archived_themes import ARCHIVED_STYLE_CATALOG

    style_key = (deck.style if deck else "starlight") or "starlight"
    base = (
        style_catalog.get(style_key)
        or ARCHIVED_STYLE_CATALOG.get(style_key)
        or style_catalog["starlight"]
    )
    cfg = (deck.style_config if deck else {}) or {}
    raw_bg1 = str(cfg.get("bg_primary") or "").strip()
    if "is_light" in cfg:
        is_light = bool(cfg.get("is_light"))
    elif raw_bg1:
        is_light = _rel_luminance(raw_bg1) >= 0.45
    else:
        is_light = bool(style_key == "polaroid_zine")
    raw_accent = str(cfg.get("accent") or base["accent"])
    if raw_bg1:
        bg1 = _ensure_surface_luminance(raw_bg1, is_light=is_light)
        bg2 = _ensure_surface_luminance(str(cfg.get("bg_secondary") or bg1), is_light=is_light)
        accent = _ensure_accent_contrast(raw_accent, bg1, is_light=is_light)
        synth_swatch = f"linear-gradient(135deg, {bg1}, {bg2}, {accent})"
        synth_fg = "#2a1a0e" if is_light else "#ffffff"
    else:
        accent = raw_accent
        synth_swatch = base["swatch"]
        synth_fg = base.get("swatch_fg", "#ffffff")
    return {
        "name": str(cfg.get("style_name") or base["name"]),
        "swatch": str(cfg.get("swatch") or synth_swatch),
        "swatch_fg": str(cfg.get("swatch_fg") or synth_fg),
        "accent": accent,
        "art_style": str(cfg.get("art_style") or base["art_style"]),
        "emblem": str(cfg.get("emblem") or ""),
        "is_light": is_light,
        "bespoke": bool(cfg.get("bespoke")),
    }


# ---------------------------------------------------------------------------
# Layout-aware CSS overrides for DB-stored deck styles & per-card overrides
# ---------------------------------------------------------------------------

def build_card_override_css(style_override: dict[str, Any] | None) -> str:
    """Build safe per-card CSS overrides from `cards.style_override` JSON."""
    if not style_override or not isinstance(style_override, dict):
        return ""
    rules: list[str] = []
    obj_pos = str(style_override.get("object_position") or "").strip()
    if obj_pos and re.match(r"^[a-zA-Z0-9%\s.-]{1,32}$", obj_pos):
        rules.append(f".hero-img {{ object-position: {obj_pos} !important; }}")
    acc = normalize_hex(style_override.get("accent"))
    if acc:
        rules.append(f":root {{ --rar-a: {acc}; --deck-accent: {acc}; }}")
    frame_key = str(style_override.get("frame_material") or "").strip().lower()
    if frame_key in FRAME_MATERIALS:
        fm = FRAME_MATERIALS[frame_key]
        rules.append(
            f".card-slab {{ background: url(\"{TEXTURE_URIS['grain'][0]}\"), {fm['slab']}; background-blend-mode: soft-light, normal; }}"
        )
    raw_css = str(style_override.get("custom_css") or "")
    if raw_css:
        raw_css = re.sub(r"</\s*style", "", raw_css, flags=re.I)
        raw_css = re.sub(r"<\s*script", "", raw_css, flags=re.I)
        rules.append(raw_css[:3000])
    return "\n".join(rules)


def build_bespoke_card_css(layout: str, style_config: dict[str, Any], rarity: str) -> str:
    """Return surgical CSS overrides that apply a deck's DB palette, frame, and texture to its layout."""
    if not style_config or not (style_config.get("bespoke") or style_config.get("bg_primary")):
        return ""

    is_light = bool(style_config.get("is_light", layout == "polaroid_zine"))
    bg1 = _ensure_surface_luminance(style_config.get("bg_primary"), is_light=is_light)
    bg2 = _ensure_surface_luminance(style_config.get("bg_secondary") or bg1, is_light=is_light)
    acc = _ensure_accent_contrast(style_config.get("accent"), bg1, is_light=is_light)
    acc2 = _ensure_accent_contrast(style_config.get("accent_secondary") or acc, bg1, is_light=is_light)
    frame_key = str(style_config.get("frame_material") or "champagne_gold")
    frame = FRAME_MATERIALS.get(frame_key, FRAME_MATERIALS["champagne_gold"])
    tex_key = str(style_config.get("texture") or "linen")
    tex_uri, tex_size = TEXTURE_URIS.get(tex_key, TEXTURE_URIS["linen"])

    r = (rarity or "R").upper()
    slab_bg = frame["slab"]
    if r == "SSP":
        slab_bg = "linear-gradient(135deg, #253659 0%, #8ceeff 22%, #ffe4a3 44%, #ff9fc8 66%, #b59cff 84%, #1e2a45 100%)"
    elif r == "SP":
        slab_bg = "linear-gradient(135deg, #26395c 0%, #b9ecff 26%, #fff5dc 48%, #d8b56c 72%, #3d5680 100%)"
    elif r == "UR" and layout in ("magazine_full", "custom"):
        slab_bg = "linear-gradient(135deg, #2a213b 0%, #ff8fc2 22%, #ffe399 42%, #8af3ff 62%, #c792ff 82%, #201a2e 100%)"

    common = f"""
    :root {{ --deck-accent: {acc}; --deck-accent2: {acc2}; --card-edge: {frame['edge']}; }}
    .card-slab {{
      background: url("{TEXTURE_URIS['grain'][0]}"), {slab_bg};
      background-blend-mode: soft-light, normal;
    }}
    """

    if layout == "polaroid_zine":
        border_col = _mix_hex(acc, "#6e5237", 0.52)
        return common + f"""
        .card-inner {{
          background:
            url("{tex_uri}"),
            radial-gradient(circle at 18% 12%, {_hex_rgba(acc, 0.11)}, transparent 45%),
            radial-gradient(circle at 84% 86%, {_hex_rgba(acc2, 0.10)}, transparent 45%),
            linear-gradient(168deg, {bg1} 0%, {bg2} 100%);
          background-size: {tex_size}, auto, auto, auto;
          border-color: {border_col};
          box-shadow: inset 0 0 0 3px {_mix_hex(bg1, '#ffffff', 0.45)}, inset 0 0 0 4px {_hex_rgba(border_col, 0.36)};
        }}
        .zine-label {{ border-color: {_hex_rgba(border_col, 0.65)}; color: {_mix_hex(acc, '#2f241c', 0.45)}; }}
        .stamp {{ border-color: {acc}; color: {acc}; }}
        .tape-l {{ background: {_hex_rgba(acc, 0.42)}; }}
        .tape-r {{ background: {_hex_rgba(acc2, 0.42)}; }}
        .char-title, .memo-head, .note-whisper {{ color: {acc}; }}
        .hl-mark {{ background: linear-gradient(transparent 56%, {_hex_rgba(acc2, 0.34)} 56%); }}
        .tag {{ border-color: {_hex_rgba(border_col, 0.55)}; color: {_mix_hex(acc, '#3a2b1e', 0.45)}; }}
        .memo-skill {{ border-color: {_hex_rgba(border_col, 0.52)}; }}
        .zine-foot {{ border-top-color: {_hex_rgba(border_col, 0.45)}; }}
        .photo-box {{ border: 1px solid rgba(60,50,35,0.09); }}
        .stars {{ color: {_mix_hex(acc, '#c48b3b', 0.55)}; }}
        """

    if layout == "starlight":
        return common + f"""
        .card-inner {{
          background:
            url("{tex_uri}"),
            radial-gradient(circle at 20% 16%, {_hex_rgba(acc, 0.24)}, transparent 46%),
            radial-gradient(circle at 82% 76%, {_hex_rgba(acc2, 0.18)}, transparent 48%),
            linear-gradient(168deg, {bg1} 0%, {bg2} 54%, {_mix_hex(bg1, '#04060d', 0.32)} 100%);
          background-size: {tex_size}, auto, auto, auto;
          border-color: {_hex_rgba(acc, 0.44)};
        }}
        .hero-wrap {{
          background: radial-gradient(circle at 50% 48%, {_hex_rgba(acc, 0.24)}, {_hex_rgba(bg1, 0.90)} 76%);
          border-color: {_hex_rgba(acc, 0.54)};
        }}
        .nameplate {{ border-color: {_hex_rgba(acc, 0.42)}; }}
        .tag {{ background: {_hex_rgba(acc, 0.15)}; border-color: {_hex_rgba(acc, 0.44)}; color: {_mix_hex(acc, '#ffffff', 0.42)}; }}
        .skill-panel {{ border-left-color: {acc}; background: {_hex_rgba(bg1, 0.80)}; }}
        .skill-head, .note-whisper {{ color: {_mix_hex(acc, '#fff6db', 0.35)}; }}
        .footer-notes {{ border-top-color: {_hex_rgba(acc, 0.28)}; }}
        """

    if layout == "cyber_terminal":
        return common + f"""
        .card-inner {{
          background:
            url("{tex_uri}"),
            radial-gradient(circle at 82% 16%, {_hex_rgba(acc2, 0.18)}, transparent 44%),
            radial-gradient(circle at 18% 82%, {_hex_rgba(acc, 0.16)}, transparent 46%),
            linear-gradient(160deg, {bg1} 0%, {bg2} 56%, {_mix_hex(bg1, '#03050a', 0.35)} 100%);
          background-size: {tex_size}, auto, auto, auto;
          border-color: {_hex_rgba(acc, 0.50)};
        }}
        .hud-header {{ border-bottom-color: {_hex_rgba(acc, 0.38)}; }}
        .hud-path, .hud-tl {{ color: {acc}; border-left-color: {acc}; }}
        .hud-br {{ color: {acc2}; border-right-color: {acc2}; }}
        .hud-frame {{
          background: radial-gradient(circle at 50% 50%, {_hex_rgba(acc, 0.18)}, {_hex_rgba(bg1, 0.94)} 74%);
          border-color: {_hex_rgba(acc, 0.56)};
          box-shadow: inset 0 4px 16px rgba(0,0,0,0.82), 0 0 22px {_hex_rgba(acc, 0.16)};
        }}
        .duo-ring {{
          background: linear-gradient(135deg, {acc}, {acc2});
          box-shadow: 0 0 26px {_hex_rgba(acc, 0.36)};
        }}
        .id-plate {{
          background: linear-gradient(90deg, {_hex_rgba(acc, 0.15)}, {_hex_rgba(bg1, 0.84)});
          border-left-color: {acc};
        }}
        .char-title {{ color: {acc}; }}
        .term-quote {{ background: {_hex_rgba(acc, 0.09)}; border-left-color: {acc2}; }}
        .tag {{ color: {acc}; border-color: {_hex_rgba(acc, 0.44)}; background: {_hex_rgba(bg1, 0.90)}; }}
        .code-skill {{ border-top-color: {acc}; }}
        .code-head {{ color: {acc2}; }}
        .console-foot {{ border-top-color: {_hex_rgba(acc, 0.32)}; }}
        """

    if layout == "festive_seal":
        ink_dark = _mix_hex(bg1, "#120806", 0.55)
        return common + f"""
        .card-inner {{
          background:
            url("{tex_uri}"),
            radial-gradient(circle at 20% 14%, {_hex_rgba(acc, 0.22)}, transparent 44%),
            radial-gradient(circle at 82% 84%, {_hex_rgba(acc2, 0.16)}, transparent 48%),
            linear-gradient(166deg, {bg2} 0%, {bg1} 58%, {_mix_hex(bg1, '#050408', 0.40)} 100%);
          background-size: {tex_size}, auto, auto, auto;
          border-color: {_hex_rgba(acc, 0.56)};
          box-shadow: inset 0 0 0 3px {_hex_rgba(bg1, 0.92)}, inset 0 0 0 4px {_hex_rgba(acc, 0.38)};
        }}
        .fest-deck, .v-title {{ color: {_mix_hex(acc, '#fff6dc', 0.35)}; }}
        .art-window {{ border-color: {acc}; background: radial-gradient(circle, {_hex_rgba(acc, 0.18)}, {_hex_rgba(bg1, 0.86)}); }}
        .red-chop {{ background: {_mix_hex(bg2, acc2, 0.45)}; border-color: {acc}; }}
        .scroll-card {{ border-color: {acc}; }}
        .char-name {{ color: {ink_dark}; }}
        .scroll-quote {{ border-left-color: {_mix_hex(bg2, acc, 0.35)}; }}
        .tag, .skill-head {{ color: {_mix_hex(bg2, '#5c1414', 0.35)}; }}
        """

    if layout == "magazine_full":
        return common + f"""
        .bg-art {{
          background:
            url("{tex_uri}"),
            radial-gradient(circle at 50% 28%, {bg2}, {bg1} 74%);
          background-size: {tex_size}, auto;
        }}
        .side-meta {{
          background: {_hex_rgba(bg1, 0.84)};
          border: 1px solid {_hex_rgba(acc, 0.42)};
        }}
        .glass-lore {{
          background: {_hex_rgba(bg1, 0.84)};
          border-top-color: {acc};
        }}
        .char-title, .tag, .note-whisper {{ color: {acc}; }}
        .pull-quote {{ border-left-color: {acc}; }}
        """

    # museum_relic / custom default ground
    return common + f"""
    .card-inner {{
      background:
        url("{tex_uri}"),
        radial-gradient(circle at 50% 24%, {_hex_rgba(acc, 0.20)}, transparent 52%),
        linear-gradient(170deg, {bg2} 0%, {bg1} 100%);
      background-size: {tex_size}, auto, auto;
      border-color: {_hex_rgba(acc, 0.52)};
      box-shadow: inset 0 0 0 3px {_hex_rgba(bg1, 0.92)}, inset 0 0 0 4px {_hex_rgba(acc, 0.36)};
    }}
    .exhibit-no, .skill-head, .note-whisper {{ color: {_mix_hex(acc, '#fff4d4', 0.30)}; }}
    .brass-plaque {{
      background: linear-gradient(180deg, {_mix_hex(bg2, acc, 0.20)} 0%, {bg1} 100%);
      border-color: {acc};
    }}
    .char-title, .tag {{ color: {_mix_hex(acc, '#ffffff', 0.25)}; border-color: {_hex_rgba(acc, 0.42)}; }}
    .archival-quote, .catalog-card, .museum-foot {{ border-color: {_hex_rgba(acc, 0.32)}; }}
    """


def build_bespoke_collection_theme(layout: str, style_config: dict[str, Any]) -> dict[str, str] | None:
    """Return a collection sheet color dictionary tailored to a deck's DB style, or None for default."""
    if not style_config or not (style_config.get("bespoke") or style_config.get("bg_primary")):
        return None
    is_light = bool(style_config.get("is_light", layout == "polaroid_zine"))
    bg1 = _ensure_surface_luminance(style_config.get("bg_primary"), is_light=is_light)
    bg2 = _ensure_surface_luminance(style_config.get("bg_secondary") or bg1, is_light=is_light)
    acc = _ensure_accent_contrast(style_config.get("accent"), bg1, is_light=is_light)
    if is_light:
        return {
            "bg": f"linear-gradient(165deg, {bg1} 0%, {bg2} 100%)",
            "fg": "#2c2219",
            "muted": "#725b44",
            "accent": acc,
            "tile_bg": "#fffdf9",
            "tile_locked": "rgba(255,255,255,0.56)",
            "border": _hex_rgba(acc, 0.42),
        }
    return {
        "bg": f"linear-gradient(165deg, {bg1} 0%, {bg2} 58%, {_mix_hex(bg1, '#04060d', 0.32)} 100%)",
        "fg": "#f3f6ff",
        "muted": "#b2c0de",
        "accent": acc,
        "tile_bg": _hex_rgba(_mix_hex(bg2, "#070b16", 0.45), 0.86),
        "tile_locked": _hex_rgba(bg1, 0.58),
        "border": _hex_rgba(acc, 0.42),
    }
