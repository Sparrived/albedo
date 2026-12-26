"""Archived non-permanent card style presets & pre-canned theme palettes.

Per V2 production policy, active code ships ONLY the 3 permanent built-in card styles
(`starlight` / `cyber_terminal` / `museum_relic` seeded into SQLite `card_styles`).
All non-permanent presets live here strictly as an archive and are NOT pre-seeded into
`card_styles` or advertised as fixed templates — new group decks grow their own original
styles dynamically and persist them in SQLite `card_styles`.
"""

from __future__ import annotations

from typing import Any

ARCHIVED_STYLE_CATALOG: dict[str, dict[str, str]] = {
    "polaroid_zine": {
        "name": "拍立得手账（归档）",
        "desc": "压纹棉纸牛皮卡框、凸版压线、内嵌胶片相框与油墨邮戳",
        "art_style": "温暖日系水彩手绘插画，柔和自然日光、细腻纸张肌理与轻快生活感，明亮治愈色调",
        "swatch": "linear-gradient(135deg, #f5ead6, #e8c99b, #d96b43)",
        "swatch_fg": "#3b2414",
        "accent": "#d96b43",
    },
    "festive_seal": {
        "name": "贺岁国风御守（归档）",
        "desc": "朱红漆器宣纸纹、锤纹24K金箔回纹边框与朱红篆印",
        "art_style": "华丽新国风厚涂插画，朱红金箔、烟火灯笼与绯红祥云氛围，璀璨喜庆，精细光影",
        "swatch": "linear-gradient(135deg, #5c0c14, #9c1a24, #f5c96a)",
        "accent": "#f5c96a",
    },
    "magazine_full": {
        "name": "杂志全幅封面（归档）",
        "desc": "全幅SAR镭射金属卡框、满幅海报级压底、编辑部报头与浮雕烟熏玻璃铭牌",
        "art_style": "潮流时尚杂志封面插画，戏剧化构图与电影级光影景深，精致高质感视觉冲击",
        "swatch": "linear-gradient(135deg, #15141a, #3b264e, #ff7eb6)",
        "accent": "#ff7eb6",
    },
}

# Historical pre-canned themed palettes kept purely as archive reference (never auto-loaded)
ARCHIVED_BESPOKE_PALETTES: tuple[dict[str, Any], ...] = (
    {"key": "caramel_cafe", "style_name": "焦糖拿铁手账", "bg_primary": "#fbf4e6", "bg_secondary": "#ebd8b9", "accent": "#b85427"},
    {"key": "glacial_aurora", "style_name": "冰川极光镀银", "bg_primary": "#081c2c", "bg_secondary": "#123852", "accent": "#7ce8ff"},
    {"key": "hazard_ops", "style_name": "琥珀机房警报", "bg_primary": "#100f14", "bg_secondary": "#221b18", "accent": "#f59e0b"},
    {"key": "matcha_botanical", "style_name": "抹茶和纸春信", "bg_primary": "#f3f7ec", "bg_secondary": "#dce7cf", "accent": "#2d6e4e"},
    {"key": "sakura_film", "style_name": "樱雾胶片诗集", "bg_primary": "#261124", "bg_secondary": "#471e3f", "accent": "#ff9ec4"},
    {"key": "arcade_synth", "style_name": "霓虹街机脉冲", "bg_primary": "#120926", "bg_secondary": "#26124d", "accent": "#e879f9"},
    {"key": "velvet_cinema", "style_name": "勃艮第胶片夜话", "bg_primary": "#240a16", "bg_secondary": "#421327", "accent": "#f3c677"},
    {"key": "deep_abyss", "style_name": "深海琉璃星图", "bg_primary": "#06192b", "bg_secondary": "#0d3554", "accent": "#38bdf8"},
    {"key": "crimson_imperial", "style_name": "朱砂鎏金雅集", "bg_primary": "#6e0f1a", "bg_secondary": "#38060d", "accent": "#f7cf70"},
    {"key": "jade_archive", "style_name": "青瓷博物展匣", "bg_primary": "#0b2620", "bg_secondary": "#154238", "accent": "#e0be72"},
    {"key": "sunset_vinyl", "style_name": "落日黑胶唱片", "bg_primary": "#26121b", "bg_secondary": "#4f2128", "accent": "#fb923c"},
    {"key": "amethyst_tarot", "style_name": "紫晶占星秘典", "bg_primary": "#160d2e", "bg_secondary": "#2c1957", "accent": "#d8b4fe"},
    {"key": "ember_forge", "style_name": "炽铜熔炉工坊", "bg_primary": "#29110a", "bg_secondary": "#522112", "accent": "#fb923c"},
    {"key": "porcelain_ink", "style_name": "青花宣纸墨韵", "bg_primary": "#0c1d36", "bg_secondary": "#173761", "accent": "#93c5fd"},
    {"key": "mint_terminal", "style_name": "薄荷矩阵芯片", "bg_primary": "#071a1a", "bg_secondary": "#0f3330", "accent": "#34d399"},
    {"key": "amber_library", "style_name": "旧书馆铜版笺", "bg_primary": "#faf5e9", "bg_secondary": "#eadec4", "accent": "#8c4a27"},
)
