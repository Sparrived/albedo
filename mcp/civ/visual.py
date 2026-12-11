"""High-craft Pillow visual renderer for Albedo Civ (白银纪元).

Composites handcrafted illustrated art assets from `mcp/civ/assets/` (era panoramic banners,
hex terrain artwork, 2.5D miniature building emblems, resource micro-icons, and council crest)
with crisp typography, ornate corner filigree, and subtle lighting.
"""

from __future__ import annotations

import io
import math
import os
import re
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

from .content import (
    BUILDING_BY_ID,
    ERAS,
    ROLES,
    TECHS,
    TERRAINS,
    WONDERS,
    BuildingSpec,
    TechSpec,
)
from .engine import format_cost
from .hexmap import ALL_COORDS, hex_corners, hex_to_pixel
from .models import RESOURCE_KEYS, ActionOutcome, ChronicleEntry, CivState, Player, Proposal, Tile

_INVISIBLE_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff\u00ad]")
ASSETS_DIR = Path(__file__).resolve().parent / "assets"


def _clean(text: object) -> str:
    return _INVISIBLE_RE.sub("", str(text or ""))


# Era visual palettes
ERA_THEMES: dict[int, dict[str, tuple[int, ...]]] = {
    1: {
        "bg_top": (18, 22, 38),
        "bg_bot": (38, 28, 36),
        "accent": (244, 184, 96),
        "accent_soft": (255, 228, 168),
        "panel": (20, 24, 38, 222),
        "card": (28, 32, 48, 232),
        "border": (152, 122, 86),
    },
    2: {
        "bg_top": (12, 22, 44),
        "bg_bot": (22, 42, 68),
        "accent": (118, 214, 228),
        "accent_soft": (244, 216, 140),
        "panel": (15, 27, 50, 222),
        "card": (22, 38, 66, 232),
        "border": (96, 152, 186),
    },
    3: {
        "bg_top": (16, 18, 28),
        "bg_bot": (34, 30, 44),
        "accent": (238, 182, 86),
        "accent_soft": (196, 222, 250),
        "panel": (22, 24, 36, 224),
        "card": (30, 32, 48, 236),
        "border": (158, 126, 78),
    },
}

TEXT_MAIN = (242, 245, 254)
TEXT_SUB = (188, 198, 224)
TEXT_MUTED = (134, 148, 178)
GOOD_GREEN = (122, 228, 162)
WARN_AMBER = (248, 198, 100)
BAD_RED = (244, 114, 124)
SILVER = (218, 230, 252)

TERRAIN_RIMS: dict[str, tuple[int, int, int]] = {
    "plains": (146, 198, 126),
    "forest": (92, 164, 120),
    "river": (112, 186, 234),
    "mountain": (168, 166, 192),
    "ruins": (192, 148, 232),
    "spring": (144, 238, 244),
}

FOG_RIM = (92, 108, 148)

CATEGORY_BADGE_COLORS: dict[str, tuple[int, int, int]] = {
    "capital": (248, 202, 92),
    "housing": (238, 172, 114),
    "food": (126, 216, 130),
    "industry": (222, 138, 96),
    "science": (112, 196, 252),
    "culture": (214, 148, 248),
    "commerce": (248, 214, 102),
    "infra": (160, 202, 236),
}


@lru_cache(maxsize=64)
def _load_asset(filename: str) -> Image.Image | None:
    p = ASSETS_DIR / filename
    if not p.is_file():
        return None
    try:
        return Image.open(p).convert("RGBA")
    except Exception:
        return None


@lru_cache(maxsize=64)
def _scaled_asset(filename: str, width: int, height: int, *, cover: bool = False) -> Image.Image | None:
    src = _load_asset(filename)
    if src is None:
        return None
    if cover:
        return ImageOps.fit(src, (width, height), method=Image.Resampling.LANCZOS)
    return src.resize((width, height), Image.Resampling.LANCZOS)


@lru_cache(maxsize=48)
def _hex_tile_sprite(terrain_key: str, radius_px: int, rim_rgb: tuple[int, int, int], is_capital: bool = False) -> Image.Image:
    """Pre-render an anti-aliased 2x-supersampled hex tile with illustrated terrain artwork & double rim."""
    pad = 8
    size = int(math.ceil((radius_px + pad) * 2))
    scale = 2
    hi = size * scale
    cx = cy = hi / 2.0
    r_hi = radius_px * scale

    sprite = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
    pts = hex_corners(cx, cy, r_hi)
    inner_pts = hex_corners(cx, cy, r_hi * 0.91)

    # Mask for terrain image
    mask = Image.new("L", (hi, hi), 0)
    md = ImageDraw.Draw(mask)
    md.polygon(pts, fill=255)

    art = _scaled_asset(f"terrain_{terrain_key}.png", hi, hi, cover=True)
    if art is not None:
        sprite.paste(art, (0, 0), mask)
    else:
        fb = ImageDraw.Draw(sprite)
        fb.polygon(pts, fill=(44, 54, 78, 240))

    # Subtle radial vignette inside hex so badges/labels pop cleanly
    shade = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shade)
    sd.polygon(pts, fill=(10, 14, 24, 34))
    # Top-left rim sheen & outer ornate bevel
    sd.polygon(pts, outline=(*rim_rgb, 245), width=6 if is_capital else 4)
    sd.polygon(inner_pts, outline=(255, 255, 255, 78 if is_capital else 46), width=2)
    sprite = Image.alpha_composite(sprite, shade)
    # Clip cleanly to hex boundary
    clipped = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
    clipped.paste(sprite, (0, 0), mask)
    return clipped.resize((size, size), Image.Resampling.LANCZOS)


@lru_cache(maxsize=48)
def _font(size: int, bold: bool = False, display: bool = False) -> ImageFont.FreeTypeFont:
    here = Path(__file__).resolve().parent
    gacha_assets = here.parent / "gacha" / "assets"
    home_fonts = Path.home() / ".fonts"
    windows = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"

    candidates: list[Path] = []
    if display:
        candidates.extend([
            here / "assets" / "ZCOOLKuaiLe-Regular.ttf",
            gacha_assets / "ZCOOLKuaiLe-Regular.ttf",
            Path("/app/gacha_pkg/assets/ZCOOLKuaiLe-Regular.ttf"),
        ])
    candidates.extend([
        here / "assets" / "LXGWWenKai-Medium.ttf",
        gacha_assets / "LXGWWenKai-Medium.ttf",
        Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc" if bold else "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
        Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
        Path("/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc"),
        Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"),
        Path("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc"),
        home_fonts / "wqy-microhei.ttc",
        windows / ("msyhbd.ttc" if bold else "msyh.ttc"),
        Path("/System/Library/Fonts/PingFang.ttc"),
        gacha_assets / "ZCOOLKuaiLe-Regular.ttf",
        Path("/app/gacha_pkg/assets/ZCOOLKuaiLe-Regular.ttf"),
    ])
    for p in candidates:
        if p.is_file():
            try:
                return ImageFont.truetype(str(p), size)
            except OSError:
                continue
    return ImageFont.load_default()


def _bg_canvas(width: int, height: int, era: int) -> Image.Image:
    theme = ERA_THEMES.get(era, ERA_THEMES[1])
    top = theme["bg_top"]
    bot = theme["bg_bot"]
    img = Image.new("RGBA", (width, height))
    draw = ImageDraw.Draw(img)
    for y in range(height):
        t = y / max(1, height - 1)
        r = int(top[0] + (bot[0] - top[0]) * t)
        g = int(top[1] + (bot[1] - top[1]) * t)
        b = int(top[2] + (bot[2] - top[2]) * t)
        draw.line([(0, y), (width, y)], fill=(r, g, b, 255))

    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    # Subtle astrolabe celestial rings watermark in background
    ring_col = (*theme["accent_soft"], 16)
    od.ellipse((width - 360, -140, width + 180, 400), outline=ring_col, width=2)
    od.ellipse((width - 290, -70, width + 110, 330), outline=ring_col, width=1)
    od.ellipse((-180, height - 340, 260, height + 100), outline=ring_col, width=2)

    # Ambient stars
    for i in range(52):
        sx = (i * 197 + era * 71) % width
        sy = (i * 113 + era * 43) % height
        rad = 1 if i % 4 else 2
        alpha = 32 + (i * 19) % 62
        od.ellipse((sx - rad, sy - rad, sx + rad, sy + rad), fill=(234, 242, 255, alpha))

    # Ornate double outer border + corner star-diamonds
    border = theme["border"]
    accent = theme["accent"]
    od.rounded_rectangle((12, 12, width - 13, height - 13), radius=18, outline=(*border, 175), width=2)
    od.rounded_rectangle((19, 19, width - 20, height - 20), radius=13, outline=(255, 255, 255, 34), width=1)
    for cx, cy in ((26, 26), (width - 27, 26), (26, height - 27), (width - 27, height - 27)):
        pts = [(cx, cy - 5), (cx + 5, cy), (cx, cy + 5), (cx - 5, cy)]
        od.polygon(pts, fill=(*accent, 210))
    return Image.alpha_composite(img, overlay)


_NO_LINE_START = set("。，！？、；：）】》」”’.,!?;:)")


def _wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    max_w: int,
    max_lines: int = 4,
    *,
    ellipsis: bool = False,
) -> list[str]:
    clean = _clean(text).replace("\r\n", "\n")
    lines: list[str] = []
    truncated = False
    for para in clean.split("\n"):
        if not para:
            continue
        cur = ""
        for idx, ch in enumerate(para):
            cand = cur + ch
            if draw.textlength(cand, font=font) <= max_w or not cur:
                cur = cand
            elif ch in _NO_LINE_START and draw.textlength(cand, font=font) <= max_w + font.size * 0.9:
                # Keep trailing CJK punctuation attached instead of starting a new line alone
                cur = cand
            else:
                lines.append(cur)
                cur = ch
                if len(lines) >= max_lines:
                    truncated = True
                    break
        if cur and len(lines) < max_lines:
            lines.append(cur)
        elif cur:
            truncated = True
        if len(lines) >= max_lines:
            break
    if not lines:
        return [""]
    out = lines[:max_lines]
    if ellipsis and truncated and out:
        last = out[-1]
        while len(last) > 1 and draw.textlength(last + "…", font=font) > max_w:
            last = last[:-1]
        out[-1] = last.rstrip("，。、；： ") + "…"
    return out


def _draw_panel(
    img: Image.Image,
    box: tuple[int, int, int, int],
    *,
    fill: tuple[int, int, int, int],
    outline: tuple[int, int, int, int] = (255, 255, 255, 38),
    radius: int = 14,
    width: int = 1,
    top_accent: tuple[int, int, int] | None = None,
) -> None:
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    d.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=width)
    if top_accent is not None:
        x1, y1, x2, _ = box
        d.line([(x1 + radius, y1 + 1), (x2 - radius, y1 + 1)], fill=(*top_accent, 200), width=2)
    img.alpha_composite(layer)


def _draw_pill(
    img: Image.Image,
    x: int,
    y: int,
    text: str,
    *,
    bg: tuple[int, int, int, int],
    fg: tuple[int, int, int] = TEXT_MAIN,
    font: ImageFont.FreeTypeFont,
    pad_x: int = 12,
    pad_y: int = 5,
) -> int:
    tmp = ImageDraw.Draw(img)
    txt = _clean(text)
    tw = int(math.ceil(tmp.textlength(txt, font=font)))
    th = int(getattr(font, "size", 16) * 1.25)
    box = (x, y, x + tw + pad_x * 2, y + th + pad_y * 2)
    _draw_panel(img, box, fill=bg, outline=(255, 255, 255, 62), radius=(box[3] - box[1]) // 2)
    draw = ImageDraw.Draw(img)
    draw.text((x + pad_x, y + pad_y - 1), txt, font=font, fill=fg)
    return box[2]


def _draw_progress_bar(
    img: Image.Image,
    box: tuple[int, int, int, int],
    ratio: float,
    *,
    fill_color: tuple[int, int, int],
    bg_color: tuple[int, int, int, int] = (12, 16, 28, 210),
) -> None:
    x1, y1, x2, y2 = box
    r = max(4, (y2 - y1) // 2)
    _draw_panel(img, box, fill=bg_color, outline=(255, 255, 255, 40), radius=r)
    clamped = max(0.0, min(1.0, ratio))
    if clamped > 0.01:
        fw = max(r * 2, int((x2 - x1) * clamped))
        fw = min(x2 - x1, fw)
        _draw_panel(img, (x1, y1, x1 + fw, y2), fill=(*fill_color, 238), outline=(255, 255, 255, 85), radius=r)


def _to_png_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _draw_header(
    img: Image.Image,
    civ: CivState,
    player: Player | None,
    ap_cap: int,
    subtitle_right: str = "",
) -> int:
    """Draw panoramic illustrated Era Banner header with dark readability scrim."""
    w, _ = img.size
    theme = ERA_THEMES.get(civ.era, ERA_THEMES[1])
    era_spec = ERAS[civ.era]
    box = (30, 28, w - 30, 152)
    bw, bh = box[2] - box[0], box[3] - box[1]

    banner = _scaled_asset(f"banner_era{civ.era}.png", bw, bh, cover=True)
    if banner is not None:
        mask = Image.new("L", (bw, bh), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, bw - 1, bh - 1), radius=16, fill=255)
        # Left & bottom atmospheric scrim so text is crisp while keeping artwork vibrant on the right
        scrim = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
        sd = ImageDraw.Draw(scrim)
        for x in range(bw):
            # Darker on left (alpha ~185), gradually opening up to showcase illustration on right (alpha ~75)
            t = x / max(1, bw - 1)
            alpha = int(192 * (1.0 - 0.62 * t))
            if t > 0.68:
                alpha = max(alpha, int(115 * ((t - 0.68) / 0.32)))
            sd.line([(x, 0), (x, bh)], fill=(12, 16, 28, alpha))
        comp = Image.alpha_composite(banner, scrim)
        img.paste(comp, (box[0], box[1]), mask)
        # Crisp golden double frame on top
        _draw_panel(img, box, fill=(0, 0, 0, 0), outline=(*theme["accent"], 195), radius=16, width=2)
    else:
        _draw_panel(img, box, fill=theme["panel"], outline=(*theme["border"], 190), radius=16, width=2)

    draw = ImageDraw.Draw(img)
    f_title = _font(34, bold=True)
    f_sub = _font(17)
    f_pill = _font(15, bold=True)

    title = _clean(civ.name)
    # Soft drop shadow for title over banner art
    draw.text((54, 46), title, font=f_title, fill=(8, 10, 18))
    draw.text((52, 44), title, font=f_title, fill=TEXT_MAIN)

    tw = int(draw.textlength(title, font=f_title))
    _draw_pill(
        img,
        52 + tw + 14,
        50,
        f"第{era_spec.roman}纪元 · {era_spec.name}",
        bg=(16, 20, 34, 185),
        fg=theme["accent_soft"],
        font=f_pill,
    )
    draw = ImageDraw.Draw(img)
    sub = f"纪元第 {civ.day} 天  |  {era_spec.subtitle}"
    draw.text((53, 99), sub, font=f_sub, fill=(8, 10, 18))
    draw.text((52, 98), sub, font=f_sub, fill=SILVER)

    if player is not None:
        role_name = ROLES.get(player.role, ROLES["architect"]).name
        right_top = f"{_clean(player.user_name)} · {role_name}"
        ap_txt = subtitle_right or f"行动力 AP {player.ap}/{ap_cap}  ·  功勋 {player.contribution}"
        rw = max(int(draw.textlength(right_top, font=f_pill)), int(draw.textlength(ap_txt, font=_font(15))))
        pill_x1 = w - 50 - rw - 28
        _draw_panel(
            img,
            (pill_x1, 44, w - 46, 126),
            fill=(14, 18, 32, 195),
            outline=(*theme["accent"], 150),
            radius=12,
            width=1,
        )
        draw = ImageDraw.Draw(img)
        rtw = int(draw.textlength(right_top, font=f_pill))
        draw.text((w - 60 - rtw, 54), right_top, font=f_pill, fill=TEXT_MAIN)
        aw = int(draw.textlength(ap_txt, font=_font(15, bold=True)))
        draw.text((w - 60 - aw, 88), ap_txt, font=_font(15, bold=True), fill=theme["accent_soft"])

    return 166


def _draw_hex_map(
    img: Image.Image,
    civ: CivState,
    tiles: dict[str, Tile],
    box: tuple[int, int, int, int],
    stationed: dict[str, Any] | None = None,
) -> None:
    x1, y1, x2, y2 = box
    theme = ERA_THEMES.get(civ.era, ERA_THEMES[1])
    _draw_panel(img, box, fill=theme["panel"], outline=(*theme["border"], 175), radius=16, width=2)

    cx = (x1 + x2) / 2.0
    cy = (y1 + y2) / 2.0 - 20
    radius = min((x2 - x1 - 48) / 12.6, (y2 - y1 - 74) / 11.4)
    r_int = int(round(radius * 0.96))

    # Subtle radial aura behind the 37-hex grand board
    board_layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    bd = ImageDraw.Draw(board_layer)
    bd.ellipse((cx - radius * 6.2, cy - radius * 5.4, cx + radius * 6.2, cy + radius * 5.4), fill=(*theme["accent"], 14))
    img.alpha_composite(board_layer)

    # First pass: paste illustrated hex sprites
    for coord in ALL_COORDS:
        t = tiles.get(coord)
        if not t:
            continue
        px, py = hex_to_pixel(t.q, t.r, radius * 1.03, cx, cy)
        is_cap = t.building_id == "capital"
        tkey = t.terrain if t.explored else "fog"
        rim = theme["accent"] if is_cap else (TERRAIN_RIMS.get(t.terrain, (150, 170, 190)) if t.explored else FOG_RIM)
        sprite = _hex_tile_sprite(tkey, r_int, rim, is_capital=is_cap)
        sw, sh = sprite.size
        img.alpha_composite(sprite, (int(round(px - sw / 2)), int(round(py - sh / 2))))

    # Second pass: 2.5D building emblems + crisp labels
    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    f_coord = _font(11, bold=True)
    f_bname = _font(12, bold=True)
    f_fog = _font(12, bold=True)
    f_empty = _font(12, bold=True)

    icon_sz = max(38, int(radius * 0.84))

    for coord in ALL_COORDS:
        t = tiles.get(coord)
        if not t:
            continue
        px, py = hex_to_pixel(t.q, t.r, radius * 1.03, cx, cy)

        if not t.explored:
            cw = draw.textlength(coord, font=f_fog)
            draw.rounded_rectangle((px - cw / 2 - 5, py - 10, px + cw / 2 + 5, py + 8), radius=7, fill=(14, 18, 32, 182))
            draw.text((px - cw / 2, py - 9), coord, font=f_fog, fill=(176, 194, 228))
            continue

        # Top coordinate pill
        cw = draw.textlength(coord, font=f_coord)
        draw.rounded_rectangle(
            (px - cw / 2 - 5, py - radius * 0.74, px + cw / 2 + 5, py - radius * 0.74 + 14),
            radius=6,
            fill=(12, 16, 28, 182),
        )
        draw.text((px - cw / 2, py - radius * 0.74 + 1), coord, font=f_coord, fill=(240, 246, 255))

        if t.building_id and t.building_id in BUILDING_BY_ID:
            spec = BUILDING_BY_ID[t.building_id]
            is_cap = t.building_id == "capital"
            ic = _scaled_asset(f"icon_{spec.category}.png", icon_sz, icon_sz)
            if ic is not None:
                sh_r = icon_sz // 2 + 2
                draw.ellipse((px - sh_r, py - sh_r + 1, px + sh_r, py + sh_r + 3), fill=(6, 10, 20, 150))
                overlay.alpha_composite(ic, (int(round(px - icon_sz / 2)), int(round(py - icon_sz / 2 - 2))))
            label = ERAS[civ.era].capital_name if is_cap else spec.name
            if len(label) > 4:
                label = label[:4]
            lw = draw.textlength(label, font=f_bname)
            ly = py + icon_sz / 2 - 4
            draw.rounded_rectangle(
                (px - lw / 2 - 6, ly, px + lw / 2 + 6, ly + 16),
                radius=7,
                fill=(12, 16, 28, 224),
                outline=(*CATEGORY_BADGE_COLORS.get(spec.category, theme["accent"]), 205),
                width=1,
            )
            draw.text((px - lw / 2, ly + 1), label, font=f_bname, fill=TEXT_MAIN)
            if stationed and coord in stationed:
                gx, gy = px + radius * 0.42, py - radius * 0.34
                r_out, r_in = 9.0, 3.2
                pts = [
                    (gx, gy - r_out),
                    (gx + r_in, gy - r_in),
                    (gx + r_out, gy),
                    (gx + r_in, gy + r_in),
                    (gx, gy + r_out),
                    (gx - r_in, gy + r_in),
                    (gx - r_out, gy),
                    (gx - r_in, gy - r_in),
                ]
                draw.polygon(pts, fill=(255, 228, 118, 250), outline=(66, 38, 8, 235))
        else:
            ter = TERRAINS.get(t.terrain)
            tname = ter.name[-2:] if ter else t.terrain
            tw = draw.textlength(tname, font=f_empty)
            draw.rounded_rectangle(
                (px - tw / 2 - 7, py + 4, px + tw / 2 + 7, py + 22),
                radius=8,
                fill=(12, 16, 28, 178),
                outline=(255, 255, 255, 55),
            )
            draw.text((px - tw / 2, py + 5), tname, font=f_empty, fill=TEXT_MAIN)

    # Bottom terrain legend strip centered inside map box
    ly = y2 - 36
    f_leg = _font(14, bold=True)
    ring_note = "内环A / 中环B / 边疆D(+35%)"
    items_w = sum(34 + int(draw.textlength(TERRAINS[k].name, font=f_leg)) + 16 for k in ("plains", "forest", "river", "mountain", "ruins", "spring"))
    lx = x1 + 26
    for tkey in ("plains", "forest", "river", "mountain", "ruins", "spring"):
        mini = _hex_tile_sprite(tkey, 11, TERRAIN_RIMS[tkey])
        overlay.alpha_composite(mini, (lx - 4, ly - 5))
        tlabel = TERRAINS[tkey].name
        draw.text((lx + 26, ly + 2), tlabel, font=f_leg, fill=TEXT_SUB)
        lx += 34 + int(draw.textlength(tlabel, font=f_leg)) + 14
    rw = int(draw.textlength(ring_note, font=_font(13)))
    if lx + rw < x2 - 20:
        draw.text((x2 - 24 - rw, ly + 3), ring_note, font=_font(13), fill=TEXT_MUTED)

    img.alpha_composite(overlay)


def render_overview(outcome: ActionOutcome) -> bytes:
    d = outcome.data
    civ: CivState = d["civ"]
    tiles: dict[str, Tile] = d["tiles"]
    player: Player | None = d.get("player")
    prop: Proposal | None = d.get("open_proposal")
    ap_cap: int = int(d.get("ap_cap", 6))
    eco = d.get("eco")
    stationed = d.get("stationed") or {}
    coach: dict[str, str] = d.get("coach") or {}
    total_tiles: int = int(d.get("total_tiles", len(ALL_COORDS)))
    eco_buffs = getattr(eco, "buffs", []) if eco is not None else []
    theme = ERA_THEMES.get(civ.era, ERA_THEMES[1])
    era_spec = ERAS[civ.era]

    has_banner = bool(outcome.ok and outcome.tone in ("success", "epic") and outcome.summary)
    banner_h = 80 if has_banner else 0
    coach_h = 56 if coach.get("tip") else 0
    eco_h = 44 if eco_buffs else 0
    width = 1200
    map_h = 690
    height = 540 + map_h + banner_h + coach_h + eco_h
    img = _bg_canvas(width, height, civ.era)

    y = _draw_header(img, civ, player, ap_cap)

    if has_banner:
        bar_col = theme["accent"] if outcome.tone == "epic" else GOOD_GREEN
        _draw_panel(img, (30, y, width - 30, y + 68), fill=(*bar_col, 30), outline=(*bar_col, 185), radius=12, width=2)
        draw = ImageDraw.Draw(img)
        draw.text((48, y + 9), _clean(outcome.title), font=_font(18, bold=True), fill=bar_col)
        detail_txt = outcome.summary
        if outcome.details:
            detail_txt += "  ·  " + outcome.details[0]
        wrapped = _wrap_text(draw, detail_txt, _font(15), width - 104, max_lines=1, ellipsis=True)
        draw.text((48, y + 36), wrapped[0], font=_font(15), fill=TEXT_MAIN)
        y += 80

    # Beginner-friendly smart next-step coach bar
    if coach.get("tip"):
        _draw_panel(
            img,
            (30, y, width - 30, y + 46),
            fill=(26, 48, 62, 224),
            outline=(118, 224, 172, 185),
            radius=12,
            width=2,
        )
        cat_sm = _scaled_asset("icon_culture.png", 32, 32)
        if cat_sm is not None:
            img.alpha_composite(cat_sm, (42, y + 7))
        draw = ImageDraw.Draw(img)
        draw.text((84, y + 13), "月白指路：", font=_font(16, bold=True), fill=GOOD_GREEN)
        tip_line = _wrap_text(draw, coach["tip"], _font(16, bold=True), width - 210, max_lines=1, ellipsis=True)[0]
        draw.text((168, y + 13), tip_line, font=_font(16, bold=True), fill=TEXT_MAIN)
        y += 56

    # 37-hex grand territory map
    _draw_hex_map(img, civ, tiles, (30, y, width - 30, y + map_h), stationed=stationed)
    y += map_h + 14

    if eco_buffs:
        accent_map = {
            "gold": (248, 206, 98),
            "blue": (118, 202, 252),
            "purple": (214, 152, 248),
        }
        ex = 32
        draw = ImageDraw.Draw(img)
        draw.text((ex, y + 7), "生态增益：", font=_font(14, bold=True), fill=TEXT_SUB)
        ex += 78
        for bf in eco_buffs[:3]:
            col = accent_map.get(getattr(bf, "accent", "gold"), theme["accent"])
            ex = _draw_pill(img, ex, y + 2, f"★ {bf.name}", bg=(*col, 48), fg=col, font=_font(14, bold=True), pad_x=11, pad_y=4) + 10
        y += 44
    else:
        y += 2

    # 5 Resource cards row with illustrated resource micro-emblems
    card_gap = 12
    card_w = (width - 60 - card_gap * 4) // 5
    res_names = {
        "food": ("粮食", (120, 214, 134)),
        "materials": ("建材", (226, 152, 98)),
        "science": ("科研", (112, 192, 250)),
        "culture": ("文化", (212, 148, 246)),
        "wealth": (era_spec.wealth_label, (248, 212, 102)),
    }
    for idx, k in enumerate(RESOURCE_KEYS):
        rx = 30 + idx * (card_w + card_gap)
        label, col = res_names[k]
        _draw_panel(
            img,
            (rx, y, rx + card_w, y + 100),
            fill=theme["card"],
            outline=(*theme["border"], 145),
            radius=12,
            top_accent=col,
        )
        ricon = _scaled_asset(f"res_{k}.png", 34, 34)
        if ricon is not None:
            img.alpha_composite(ricon, (rx + 12, y + 12))
        draw = ImageDraw.Draw(img)
        val = int(civ.resources[k])
        cap = era_spec.storage_cap[k]
        rate = civ.rates[k]
        draw.text((rx + 52, y + 16), label, font=_font(16, bold=True), fill=col)
        draw.text((rx + 14, y + 48), f"{val}", font=_font(24, bold=True), fill=TEXT_MAIN)
        vw = int(draw.textlength(f"{val}", font=_font(24, bold=True)))
        draw.text((rx + 16 + vw, y + 56), f"/{cap}", font=_font(13), fill=TEXT_MUTED)
        r_txt = f"+{rate:.1f}/h"
        rw = int(draw.textlength(r_txt, font=_font(14, bold=True)))
        draw.text((rx + card_w - 12 - rw, y + 74), r_txt, font=_font(14, bold=True), fill=GOOD_GREEN)
    y += 114

    # Bottom status split
    half_w = (width - 74) // 2
    _draw_panel(img, (30, y, 30 + half_w, y + 154), fill=theme["card"], outline=(*theme["border"], 150), radius=14)
    _draw_panel(img, (44 + half_w, y, width - 30, y + 154), fill=theme["card"], outline=(*theme["border"], 150), radius=14)
    draw = ImageDraw.Draw(img)

    lx = 48
    draw.text((lx, y + 16), f"人口 {civ.population}/{civ.pop_cap}", font=_font(16, bold=True), fill=TEXT_MAIN)
    happy_col = GOOD_GREEN if civ.happiness >= 80 else (BAD_RED if civ.happiness < 40 else WARN_AMBER)
    happy_tag = "欣欣向荣 +15%" if civ.happiness >= 80 else ("人心浮动 -20%" if civ.happiness < 40 else "安定")
    draw.text((lx + 165, y + 16), f"民心 {civ.happiness}/100 ({happy_tag})", font=_font(15, bold=True), fill=happy_col)
    _draw_progress_bar(img, (lx, y + 44, lx + half_w - 36, y + 58), civ.happiness / 100.0, fill_color=happy_col)

    wonder = WONDERS[civ.wonder_id]
    draw = ImageDraw.Draw(img)
    w_done = wonder.id in civ.wonders_built
    w_txt = f"时代奇观：{wonder.name}  ({civ.wonder_progress}/{civ.wonder_target}{' 已落成' if w_done else ''})"
    draw.text((lx, y + 74), w_txt, font=_font(16, bold=True), fill=theme["accent_soft"])
    _draw_progress_bar(
        img,
        (lx, y + 102, lx + half_w - 36, y + 118),
        civ.wonder_progress / max(1, civ.wonder_target),
        fill_color=theme["accent"],
    )
    draw = ImageDraw.Draw(img)
    draw.text((lx, y + 126), "发送 /建 奇观 集资修建", font=_font(13), fill=TEXT_MUTED)

    rx = 62 + half_w
    explored_n = sum(1 for t in tiles.values() if t.explored)
    built_n = sum(1 for t in tiles.values() if t.building_id and t.building_id != "capital")
    draw.text((rx, y + 16), f"疆域已探 {explored_n}/{total_tiles}  ·  设施 {built_n} 座  ·  科技 {len(civ.unlocked_techs)}/{len(TECHS)}", font=_font(15, bold=True), fill=SILVER)
    if prop is not None:
        av, bv = prop.tally()
        draw.text((rx, y + 50), f"议会表决中：《{_clean(prop.title)}》", font=_font(17, bold=True), fill=WARN_AMBER)
        draw.text((rx, y + 80), f"A [{_clean(prop.option_a_label)}] {av}票   vs   B [{_clean(prop.option_b_label)}] {bv}票", font=_font(15), fill=TEXT_MAIN)
        draw.text((rx, y + 116), "发送 /议会 查看详情，或直接 /投 A / /投 B（免 AP）", font=_font(14), fill=GOOD_GREEN)
    else:
        draw.text((rx, y + 50), "文明议会：当前休会", font=_font(17, bold=True), fill=TEXT_MAIN)
        draw.text((rx, y + 82), "发送 /议会 呈递新时代两难法案", font=_font(15), fill=TEXT_SUB)
        draw.text((rx, y + 114), "或 /提案 标题 | A选项 | B选项 发起公投", font=_font(14), fill=TEXT_MUTED)

    fy = height - 46
    draw = ImageDraw.Draw(img)
    footer = "新手起手：/开干 (一键推荐)   /建 盖房   /研 科技   /探 开图   /议会 投票   |   更多：/伟人  /公报  /壁画  /文明 帮助"
    fw = draw.textlength(footer, font=_font(14))
    draw.text(((width - fw) / 2, fy), footer, font=_font(14), fill=TEXT_MUTED)
    return _to_png_bytes(img)


def render_build_catalog(outcome: ActionOutcome) -> bytes:
    d = outcome.data
    civ: CivState = d["civ"]
    tiles: dict[str, Tile] = d["tiles"]
    player: Player | None = d.get("player")
    ap_cap: int = int(d.get("ap_cap", 6))
    available: list[BuildingSpec] = d.get("available_buildings", [])
    empty_coords: list[str] = d.get("empty_coords", [])
    rec_coords: dict[str, str] = d.get("recommended_coords") or {}
    theme = ERA_THEMES.get(civ.era, ERA_THEMES[1])
    wonder = WONDERS[civ.wonder_id]

    rows = max(1, math.ceil(len(available) / 2))
    width = 1040
    height = 415 + rows * 142 + 66
    img = _bg_canvas(width, height, civ.era)

    y = _draw_header(img, civ, player, ap_cap)

    # Wonder banner with capital crest icon
    _draw_panel(img, (30, y, width - 30, y + 108), fill=(*theme["accent"], 26), outline=(*theme["accent"], 190), radius=14, width=2)
    wic = _scaled_asset("icon_capital.png", 76, 76)
    if wic is not None:
        img.alpha_composite(wic, (46, y + 16))
    draw = ImageDraw.Draw(img)
    w_status = "已巍然落成" if wonder.id in civ.wonders_built else f"进度 {civ.wonder_progress}/{civ.wonder_target} · 单次造价：{format_cost(wonder.step_cost, civ.era)}"
    draw.text((136, y + 14), f"时代奇观 · 【{wonder.name}】  ({w_status})", font=_font(19, bold=True), fill=theme["accent_soft"])
    draw.text((136, y + 44), wonder.desc, font=_font(15), fill=TEXT_MAIN)
    _draw_progress_bar(img, (136, y + 74, width - 235, y + 90), civ.wonder_progress / max(1, civ.wonder_target), fill_color=theme["accent"])
    draw = ImageDraw.Draw(img)
    draw.text((width - 216, y + 70), "指令：/建 奇观", font=_font(16, bold=True), fill=GOOD_GREEN)
    y += 122

    # Empty coords strip
    _draw_panel(img, (30, y, width - 30, y + 66), fill=theme["card"], outline=(*theme["border"], 145), radius=12)
    draw = ImageDraw.Draw(img)
    coord_labels = [f"{c}({TERRAINS[tiles[c].terrain].short})" for c in empty_coords[:12]]
    coord_txt = "  ".join(coord_labels) if coord_labels else "当前无空地（可 /探 开图 或 /建 拆 坐标）"
    draw.text((48, y + 10), f"可动工空地（共 {len(empty_coords)} 处）：", font=_font(15, bold=True), fill=SILVER)
    draw.text((48, y + 36), coord_txt, font=_font(15), fill=theme["accent_soft"])
    y += 80

    # 2-column building cards with 2.5D icons
    col_w = (width - 76) // 2
    for idx, spec in enumerate(available):
        col = idx % 2
        row = idx // 2
        bx = 30 + col * (col_w + 16)
        by = y + row * 142
        badge_col = CATEGORY_BADGE_COLORS.get(spec.category, theme["accent"])
        _draw_panel(
            img,
            (bx, by, bx + col_w, by + 128),
            fill=theme["card"],
            outline=(*theme["border"], 155),
            radius=13,
            top_accent=badge_col,
        )
        bic = _scaled_asset(f"icon_{spec.category}.png", 76, 76)
        if bic is not None:
            img.alpha_composite(bic, (bx + 14, by + 26))
        tx = bx + 102
        _draw_pill(img, tx, by + 14, f"#{spec.no}", bg=(*badge_col, 60), fg=badge_col, font=_font(14, bold=True), pad_x=9, pad_y=2)
        draw = ImageDraw.Draw(img)
        draw.text((tx + 54, by + 13), spec.name, font=_font(20, bold=True), fill=TEXT_MAIN)
        cost_txt = format_cost(spec.cost, civ.era)
        cw = draw.textlength(cost_txt, font=_font(13, bold=True))
        draw.text((bx + col_w - 14 - cw, by + 17), cost_txt, font=_font(13, bold=True), fill=WARN_AMBER)

        y_parts = []
        for rk, rv in spec.yields.items():
            if rv > 0:
                lbl = ERAS[civ.era].wealth_label if rk == "wealth" else {"food": "粮", "materials": "材", "science": "科", "culture": "文"}[rk]
                y_parts.append(f"{lbl}+{rv:g}/h")
        if spec.pop_cap:
            y_parts.append(f"人口+{spec.pop_cap}")
        if spec.happiness:
            y_parts.append(f"民心{spec.happiness:+d}")
        draw.text((tx, by + 48), " · ".join(y_parts), font=_font(15, bold=True), fill=GOOD_GREEN)
        hint_lines = _wrap_text(draw, spec.adjacency_hint, _font(13), col_w - 116, max_lines=1, ellipsis=True)
        draw.text((tx, by + 74), hint_lines[0], font=_font(13), fill=TEXT_SUB)
        rec = rec_coords.get(spec.id, "")
        if rec and rec in tiles:
            rec_txt = f"★ 推荐：/建 {spec.no} {rec}（{TERRAINS[tiles[rec].terrain].name[-2:]}）或直接 /建 {spec.no}"
            draw.text((tx, by + 97), rec_txt, font=_font(13, bold=True), fill=theme["accent_soft"])
        else:
            draw.text((tx, by + 97), f"直接发 /建 {spec.no} 自动选最优空地", font=_font(13), fill=TEXT_MUTED)

    draw = ImageDraw.Draw(img)
    ft = "极简动工：/建 编号（自动挑最优地皮）  或  /建 编号 坐标（例：/建 2 A1）  |  拆除：/建 拆 A1"
    fw = draw.textlength(ft, font=_font(14))
    draw.text(((width - fw) / 2, height - 42), ft, font=_font(14), fill=TEXT_MUTED)
    return _to_png_bytes(img)


def render_tech_tree(outcome: ActionOutcome) -> bytes:
    d = outcome.data
    civ: CivState = d["civ"]
    player: Player | None = d.get("player")
    ap_cap: int = int(d.get("ap_cap", 6))
    theme = ERA_THEMES.get(civ.era, ERA_THEMES[1])

    width = 1080
    height = 1015
    img = _bg_canvas(width, height, civ.era)
    y0 = _draw_header(img, civ, player, ap_cap, subtitle_right=f"可用科研 {int(civ.resources['science'])}  ·  AP {player.ap if player else 0}/{ap_cap}")

    col_x = [38, 378, 718]
    card_w = 320
    card_h = 114
    node_centers: dict[str, tuple[int, int, int, int]] = {}

    by_era: dict[int, list[TechSpec]] = {1: [], 2: [], 3: []}
    for t in TECHS:
        by_era[t.era].append(t)

    for era_i in (1, 2, 3):
        items = by_era[era_i]
        top_y = y0 + 54
        gap_y = 148 if len(items) <= 4 else 138
        for idx, t in enumerate(items):
            x1 = col_x[era_i - 1]
            y1 = top_y + idx * gap_y
            node_centers[t.id] = (x1, y1, x1 + card_w, y1 + card_h)

    draw = ImageDraw.Draw(img)
    for era_i in (1, 2, 3):
        es = ERAS[era_i]
        active = era_i <= civ.era
        col = ERA_THEMES[era_i]["accent_soft"] if active else TEXT_MUTED
        tag = f"第{es.roman}纪元 · {es.name}" + ("" if active else "（未解锁）")
        draw.text((col_x[era_i - 1] + 8, y0 + 16), tag, font=_font(18, bold=True), fill=col)

    line_layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ld = ImageDraw.Draw(line_layer)
    for t in TECHS:
        tx1, ty1, tx2, ty2 = node_centers[t.id]
        t_mid_y = (ty1 + ty2) // 2
        for pre in t.prereqs:
            if pre not in node_centers:
                continue
            px1, py1, px2, py2 = node_centers[pre]
            p_mid_y = (py1 + py2) // 2
            lit = pre in civ.unlocked_techs
            lcol = (*theme["accent"], 220) if lit else (112, 130, 166, 115)
            if px2 < tx1:
                mid_x = (px2 + tx1) // 2
                ld.line([(px2, p_mid_y), (mid_x, p_mid_y), (mid_x, t_mid_y), (tx1, t_mid_y)], fill=lcol, width=3 if lit else 2)
            else:
                edge_x = px1 - 14
                ld.line([(px1, p_mid_y), (edge_x, p_mid_y), (edge_x, t_mid_y), (tx1, t_mid_y)], fill=lcol, width=3 if lit else 2)
    img.alpha_composite(line_layer)

    sci_ic = _scaled_asset("res_science.png", 24, 24)
    for t in TECHS:
        x1, y1, x2, y2 = node_centers[t.id]
        done = t.id in civ.unlocked_techs
        prog = int(civ.tech_progress.get(t.id, 0))
        prereqs_ok = all(p in civ.unlocked_techs for p in t.prereqs)
        can_research = (not done) and (t.era <= civ.era) and prereqs_ok

        if done:
            fill = (28, 62, 54, 236)
            outline = (*GOOD_GREEN, 225)
            status_txt, status_col = "已点亮", GOOD_GREEN
            top_c = GOOD_GREEN
        elif can_research:
            fill = theme["card"]
            outline = (*theme["accent"], 225) if prog > 0 else (142, 184, 236, 185)
            status_txt = f"{prog}/{t.cost}" if prog > 0 else f"需 {t.cost} 科"
            status_col = theme["accent_soft"]
            top_c = theme["accent"]
        else:
            fill = (18, 22, 36, 195)
            outline = (72, 82, 108, 125)
            status_txt, status_col = ("未达纪元" if t.era > civ.era else "缺前置"), TEXT_MUTED
            top_c = None

        _draw_panel(img, (x1, y1, x2, y2), fill=fill, outline=outline, radius=12, width=2 if (done or can_research) else 1, top_accent=top_c)
        if sci_ic is not None and (done or can_research):
            img.alpha_composite(sci_ic, (x1 + 10, y1 + 10))
        draw = ImageDraw.Draw(img)
        tx_off = 38 if (sci_ic is not None and (done or can_research)) else 12
        draw.text((x1 + tx_off, y1 + 11), f"#{t.no} {t.name}", font=_font(17, bold=True), fill=TEXT_MAIN if (done or can_research) else TEXT_MUTED)
        sw = draw.textlength(status_txt, font=_font(14, bold=True))
        draw.text((x2 - 12 - sw, y1 + 13), status_txt, font=_font(14, bold=True), fill=status_col)

        u_lines = _wrap_text(draw, t.unlocks, _font(13), card_w - 24, max_lines=1)
        draw.text((x1 + 12, y1 + 40), u_lines[0], font=_font(13), fill=SILVER if (done or can_research) else TEXT_MUTED)
        d_lines = _wrap_text(draw, t.desc, _font(12), card_w - 24, max_lines=1)
        draw.text((x1 + 12, y1 + 62), d_lines[0], font=_font(12), fill=TEXT_SUB if (done or can_research) else TEXT_MUTED)

        ratio = 1.0 if done else (prog / max(1, t.cost))
        _draw_progress_bar(img, (x1 + 12, y2 - 22, x2 - 12, y2 - 10), ratio, fill_color=GOOD_GREEN if done else theme["accent"])

    draw = ImageDraw.Draw(img)
    ft = "研发指令：/研 编号（例：/研 1）— 消耗 1 AP + 国库科研点，首席学者享 +30% 转化与文化赠礼"
    fw = draw.textlength(ft, font=_font(14))
    draw.text(((width - fw) / 2, height - 40), ft, font=_font(14), fill=TEXT_MUTED)
    return _to_png_bytes(img)


def render_council(outcome: ActionOutcome) -> bytes:
    d = outcome.data
    civ: CivState = d["civ"]
    player: Player | None = d.get("player")
    prop: Proposal | None = d.get("open_proposal")
    ap_cap: int = int(d.get("ap_cap", 6))
    majority: int = int(d.get("majority_needed", 2))
    theme = ERA_THEMES.get(civ.era, ERA_THEMES[1])

    width = 980
    height = 740
    img = _bg_canvas(width, height, civ.era)
    y = _draw_header(img, civ, player, ap_cap, subtitle_right="投票免 AP · 过半即落槌")

    crest = _scaled_asset("emblem_council.png", 108, 108)

    if prop is None:
        _draw_panel(img, (40, y + 20, width - 40, height - 80), fill=theme["card"], outline=(*theme["border"], 165), radius=16, width=2)
        if crest is not None:
            img.alpha_composite(crest, (width - 188, y + 60))
        draw = ImageDraw.Draw(img)
        draw.text((80, y + 110), "文明议会 · 当前休会", font=_font(30, bold=True), fill=theme["accent_soft"])
        draw.text((80, y + 168), "当前时代所有官方两难法案均已表决归档！", font=_font(19), fill=TEXT_MAIN)
        draw.text((80, y + 214), "你可以发送自定义公投，把群里的争论写入正史：", font=_font(17), fill=TEXT_SUB)
        draw.text((80, y + 256), "/提案 给大运河起名 | 叫月白运河 | 叫摸鱼大运河", font=_font(20, bold=True), fill=GOOD_GREEN)
        return _to_png_bytes(img)

    # Proposal decree box with ornate council crest
    _draw_panel(img, (34, y + 4, width - 34, y + 154), fill=theme["card"], outline=(*theme["accent"], 190), radius=14, width=2, top_accent=theme["accent"])
    if crest is not None:
        img.alpha_composite(crest, (52, y + 24))
    tx = 178 if crest is not None else 54
    kind_tag = "时代两难法案" if prop.kind == "dilemma" else f"群友公投 · 发起：{prop.proposer_name}"
    _draw_pill(img, tx, y + 18, kind_tag, bg=(*theme["accent"], 54), fg=theme["accent_soft"], font=_font(14, bold=True))
    draw = ImageDraw.Draw(img)
    draw.text((tx, y + 56), f"《{_clean(prop.title)}》", font=_font(26, bold=True), fill=TEXT_MAIN)
    desc_lines = _wrap_text(draw, prop.description, _font(16), width - tx - 56, max_lines=2)
    for i, ln in enumerate(desc_lines):
        draw.text((tx, y + 94 + i * 24), ln, font=_font(16), fill=TEXT_SUB)

    # Side-by-side Option A & Option B cards
    cy = y + 172
    col_w = (width - 88) // 2
    av, bv = prop.tally()
    voters_a = [v["name"] for v in prop.votes.values() if v.get("choice") == "A"]
    voters_b = [v["name"] for v in prop.votes.values() if v.get("choice") == "B"]

    for idx, (letter, label, desc, cnt, voters, col) in enumerate((
        ("A", prop.option_a_label, prop.option_a_desc, av, voters_a, (108, 192, 248)),
        ("B", prop.option_b_label, prop.option_b_desc, bv, voters_b, (244, 152, 114)),
    )):
        bx = 34 + idx * (col_w + 20)
        _draw_panel(img, (bx, cy, bx + col_w, cy + 258), fill=theme["card"], outline=(*col, 205), radius=14, width=2, top_accent=col)
        _draw_pill(img, bx + 18, cy + 18, f"选项 {letter} · 发送 /投 {letter}", bg=(*col, 55), fg=col, font=_font(15, bold=True))
        draw = ImageDraw.Draw(img)
        draw.text((bx + col_w - 88, cy + 20), f"{cnt} 票", font=_font(24, bold=True), fill=col)
        draw.text((bx + 20, cy + 64), _clean(label), font=_font(22, bold=True), fill=TEXT_MAIN)
        dlines = _wrap_text(draw, desc, _font(16), col_w - 40, max_lines=4)
        for j, ln in enumerate(dlines):
            draw.text((bx + 20, cy + 102 + j * 25), ln, font=_font(16), fill=TEXT_SUB)
        vtxt = "支持者：" + ("、".join(voters) if voters else "尚无人表态")
        vlines = _wrap_text(draw, vtxt, _font(14), col_w - 40, max_lines=2)
        draw.text((bx + 20, cy + 214), vlines[0], font=_font(14), fill=SILVER)

    # Bottom dual-progress majority bar
    by = cy + 278
    _draw_panel(img, (34, by, width - 34, by + 92), fill=theme["panel"], outline=(*theme["border"], 145), radius=14)
    draw = ImageDraw.Draw(img)
    draw.text((54, by + 12), f"实时表决进度（任一选项冲过中线满 {majority} 票即刻落槌生效，超时 24h 自动结算）", font=_font(15, bold=True), fill=TEXT_MAIN)
    bar_x1, bar_x2 = 54, width - 54
    bar_y1, bar_y2 = by + 46, by + 68
    mid_x = (bar_x1 + bar_x2) // 2
    half_span = mid_x - bar_x1
    _draw_panel(img, (bar_x1, bar_y1, bar_x2, bar_y2), fill=(20, 26, 42, 225), outline=(255, 255, 255, 42), radius=10)
    if av > 0:
        a_w = max(16, int(half_span * min(1.0, av / max(1, majority))))
        _draw_panel(img, (bar_x1, bar_y1, min(mid_x, bar_x1 + a_w), bar_y2), fill=(108, 192, 248, 225), radius=10)
    if bv > 0:
        b_w = max(16, int(half_span * min(1.0, bv / max(1, majority))))
        _draw_panel(img, (max(mid_x, bar_x2 - b_w), bar_y1, bar_x2, bar_y2), fill=(244, 152, 114, 225), radius=10)
    draw = ImageDraw.Draw(img)
    draw.line([(mid_x, bar_y1 - 4), (mid_x, bar_y2 + 4)], fill=(*theme["accent"], 245), width=3)
    return _to_png_bytes(img)


def render_chronicle(outcome: ActionOutcome) -> bytes:
    d = outcome.data
    civ: CivState = d["civ"]
    player: Player | None = d.get("player")
    players: list[Player] = d.get("players", [])
    chronicles: list[ChronicleEntry] = d.get("chronicles", [])
    ap_cap: int = int(d.get("ap_cap", 6))
    theme = ERA_THEMES.get(civ.era, ERA_THEMES[1])

    width = 1040
    top_h = 264
    list_h = max(240, len(chronicles[:8]) * 64 + 74)
    height = 190 + top_h + list_h + 40
    img = _bg_canvas(width, height, civ.era)
    y = _draw_header(img, civ, player, ap_cap, subtitle_right=f"已收录史料 {len(chronicles)} 条")

    half_w = (width - 76) // 2
    _draw_panel(img, (30, y, 30 + half_w, y + top_h - 14), fill=theme["card"], outline=(*theme["border"], 155), radius=14, top_accent=theme["accent"])
    _draw_panel(img, (46 + half_w, y, width - 30, y + top_h - 14), fill=theme["card"], outline=(*theme["border"], 155), radius=14, top_accent=SILVER)
    draw = ImageDraw.Draw(img)

    draw.text((48, y + 14), "文明意识形态天平", font=_font(18, bold=True), fill=theme["accent_soft"])
    axes = (
        ("order_freedom", "秩序", "自由", (118, 188, 248)),
        ("efficiency_leisure", "效率", "享乐", (244, 184, 96)),
        ("material_romance", "唯物", "浪漫", (208, 148, 246)),
        ("serious_meme", "正经", "抽象", (120, 224, 162)),
    )
    for i, (akey, left_l, right_l, col) in enumerate(axes):
        ay = y + 54 + i * 46
        val = int(civ.ideology.get(akey, 0))
        draw.text((48, ay), left_l, font=_font(15, bold=True), fill=TEXT_SUB)
        draw.text((30 + half_w - 50, ay), right_l, font=_font(15, bold=True), fill=TEXT_SUB)
        bx1, bx2 = 94, 30 + half_w - 60
        by_mid = ay + 10
        draw.line([(bx1, by_mid), (bx2, by_mid)], fill=(86, 98, 130), width=6)
        mid_x = (bx1 + bx2) // 2
        dot_x = int(mid_x + (bx2 - bx1) * 0.48 * (val / 100.0))
        # Highlight displacement bar from center
        if abs(dot_x - mid_x) > 2:
            draw.line([(mid_x, by_mid), (dot_x, by_mid)], fill=col, width=6)
        draw.line([(mid_x, by_mid - 7), (mid_x, by_mid + 7)], fill=(200, 212, 238), width=2)
        draw.ellipse((dot_x - 8, by_mid - 8, dot_x + 8, by_mid + 8), fill=col, outline=TEXT_MAIN, width=2)
        vtxt = f"{val:+d}"
        vw = draw.textlength(vtxt, font=_font(12))
        draw.text((dot_x - vw / 2, ay + 20), vtxt, font=_font(12), fill=TEXT_MUTED)

    rx = 64 + half_w
    draw.text((rx, y + 14), "开国执政官功勋碑", font=_font(18, bold=True), fill=theme["accent_soft"])
    medal_cols = [(248, 212, 102), (212, 224, 244), (224, 152, 98)]
    for idx, p in enumerate(players[:5]):
        py = y + 54 + idx * 38
        r_short = ROLES.get(p.role, ROLES["architect"]).short
        rank_col = medal_cols[idx] if idx < 3 else TEXT_SUB
        draw.ellipse((rx, py + 3, rx + 22, py + 25), fill=(*rank_col, 65), outline=rank_col, width=2)
        draw.text((rx + 7, py + 4), str(idx + 1), font=_font(13, bold=True), fill=rank_col)
        draw.text((rx + 30, py + 2), f"{_clean(p.user_name)}（{r_short}）", font=_font(16, bold=(idx == 0)), fill=rank_col)
        stat = f"功勋 {p.contribution}  建{p.builds}/研{p.researches}/探{p.explores}"
        sw = draw.textlength(stat, font=_font(13))
        draw.text((width - 48 - sw, py + 5), stat, font=_font(13), fill=TEXT_SUB)
    if not players:
        draw.text((rx, y + 66), "尚无执政官记录", font=_font(15), fill=TEXT_MUTED)

    ty = y + top_h
    _draw_panel(img, (30, ty, width - 30, height - 34), fill=theme["panel"], outline=(*theme["border"], 155), radius=14)
    draw = ImageDraw.Draw(img)
    draw.text((52, ty + 14), "《白银编年史》近期大事件", font=_font(19, bold=True), fill=theme["accent_soft"])

    if chronicles:
        draw.line([(72, ty + 62), (72, ty + 62 + (len(chronicles[:8]) - 1) * 62)], fill=(*theme["border"], 190), width=2)
    for idx, ch in enumerate(chronicles[:8]):
        ey = ty + 54 + idx * 62
        dot_col = theme["accent"] if ch.kind in ("era_up", "wonder", "policy") else SILVER
        draw.ellipse((65, ey + 5, 79, ey + 19), fill=dot_col, outline=TEXT_MAIN, width=2)
        era_rom = ERAS.get(ch.era, ERAS[1]).roman
        head = f"[Era {era_rom} · 第{ch.day}天]  {_clean(ch.title)}"
        draw.text((96, ey), head, font=_font(16, bold=True), fill=TEXT_MAIN)
        dlines = _wrap_text(draw, ch.detail, _font(14), width - 150, max_lines=1)
        draw.text((96, ey + 24), dlines[0], font=_font(14), fill=TEXT_SUB)

    return _to_png_bytes(img)


def render_action_card(outcome: ActionOutcome) -> bytes:
    d = outcome.data or {}
    civ: CivState | None = d.get("civ")
    era = civ.era if civ else 1
    theme = ERA_THEMES.get(era, ERA_THEMES[1])
    tone_col = {
        "epic": theme["accent"],
        "success": GOOD_GREEN,
        "warn": WARN_AMBER,
        "info": SILVER,
    }.get(outcome.tone, SILVER)

    width = 920
    extra_lines = len(outcome.details)
    height = 250 + max(1, extra_lines) * 32
    img = _bg_canvas(width, height, era)
    _draw_panel(img, (32, 32, width - 32, height - 32), fill=theme["card"], outline=(*tone_col, 210), radius=16, width=2, top_accent=tone_col)

    icon_name = "icon_capital.png" if outcome.tone == "epic" else ("icon_culture.png" if outcome.tone == "success" else "emblem_council.png")
    ic = _scaled_asset(icon_name, 96, 96)
    if ic is not None:
        img.alpha_composite(ic, (width - 148, 56))

    draw = ImageDraw.Draw(img)
    badge = outcome.badge or (civ.name if civ else "白银纪元")
    _draw_pill(img, 54, 52, badge, bg=(*tone_col, 52), fg=tone_col, font=_font(15, bold=True))
    draw = ImageDraw.Draw(img)
    draw.text((54, 96), _clean(outcome.title), font=_font(28, bold=True), fill=TEXT_MAIN)

    s_lines = _wrap_text(draw, outcome.summary, _font(18), width - 220, max_lines=3)
    cy = 144
    for ln in s_lines:
        draw.text((54, cy), ln, font=_font(18), fill=SILVER)
        cy += 28

    cy += 10
    for item in outcome.details[:6]:
        for ln in _wrap_text(draw, f"· {item}", _font(16), width - 120, max_lines=2):
            draw.text((58, cy), ln, font=_font(16), fill=TEXT_SUB)
            cy += 26

    return _to_png_bytes(img)


def render_help(civ_name: str = "白银纪元") -> bytes:
    width = 980
    height = 820
    img = _bg_canvas(width, height, 2)
    theme = ERA_THEMES[2]
    _draw_panel(img, (30, 30, width - 30, height - 30), fill=theme["panel"], outline=(*theme["accent"], 180), radius=16, width=2)

    banner = _scaled_asset("banner_era2.png", width - 64, 118, cover=True)
    if banner is not None:
        mask = Image.new("L", (width - 64, 118), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, width - 65, 117), radius=14, fill=255)
        scrim = Image.new("RGBA", (width - 64, 118), (12, 18, 34, 155))
        img.paste(Image.alpha_composite(banner, scrim), (32, 32), mask)

    draw = ImageDraw.Draw(img)
    draw.text((56, 52), f"{_clean(civ_name)} · 10 秒极简上手指南", font=_font(28, bold=True), fill=theme["accent_soft"])
    draw.text((56, 96), "37 格大地图全群共建 · 每天 3 点 AP（最多攒 6 点），议会投票免 AP！", font=_font(16), fill=SILVER)

    # Big zero-friction quick-start highlight box
    cy = 164
    _draw_panel(img, (50, cy, width - 50, cy + 92), fill=(26, 56, 62, 232), outline=(120, 228, 166, 220), radius=14, width=2)
    draw = ImageDraw.Draw(img)
    draw.text((72, cy + 14), "★ 新手万能一键：直接发  /开干 （或 /下一步）", font=_font(21, bold=True), fill=GOOD_GREEN)
    draw.text((72, cy + 50), "不知道玩什么？发 /开干 即可自动执行当前最划算的一步（自动选最优地皮/科技/迷雾）！", font=_font(16), fill=TEXT_MAIN)
    cy += 108

    sections = [
        ("第一步：只要记住这 5 个高频指令（全部支持省略参数！）", [
            "/文明                  看 37 格大地图 + 顶部「月白指路」照着发就行",
            "/建 [编号]             无参看蓝图；只发 /建 2 会自动挑最优地形动工！",
            "/研 [编号 | 自动]      无参看科技树；发 /研 自动 推进最易突破的科技",
            "/探 [坐标 | 自动]      发 /探 自动 揭开迷雾挖宝（边疆外环 D 奖励 +35%）",
            "/议会  与  /投 A|B     两难法案全民公投，免 AP，过半票立刻生效！",
        ]),
        ("第二步：玩熟之后的趣味进阶玩法（随时可体验）", [
            "/伟人 [招募 | 派驻]    把 /抽卡 抽到的群友卡或本土天才派驻进建筑（+25%~65%产出）",
            "/公报  /壁画  /史书    月白亲笔《每日纪元公报》、奇观纪念壁画馆与编年史",
            "/建 奇观  /文明 晋升   全群集资建奇观、攒科技，一起跨入青铜与蒸汽时代！",
            "/文明 采集 | 职业 | 改名    统筹救急物资、换执政官专精、给国家赐名",
        ]),
    ]

    for sec_title, rows in sections:
        box_h = 44 + len(rows) * 34 + 10
        _draw_panel(img, (50, cy, width - 50, cy + box_h), fill=theme["card"], outline=(*theme["border"], 145), radius=12, top_accent=theme["accent"])
        draw = ImageDraw.Draw(img)
        draw.text((70, cy + 12), sec_title, font=_font(18, bold=True), fill=theme["accent_soft"])
        ry = cy + 46
        for r in rows:
            draw.text((70, ry), r, font=_font(15), fill=TEXT_MAIN)
            ry += 34
        cy += box_h + 16

    draw = ImageDraw.Draw(img)
    tip = "终极省事秘籍：懒得打斜杠指令？直接 @月白 用大白话说「帮我建个林场 / 看看差啥升级」就行！"
    tw = draw.textlength(tip, font=_font(15, bold=True))
    draw.text(((width - tw) / 2, height - 62), tip, font=_font(15, bold=True), fill=WARN_AMBER)
    return _to_png_bytes(img)


RARITY_COLORS: dict[str, tuple[int, int, int]] = {
    "R": (132, 190, 250),
    "SR": (204, 152, 252),
    "SSR": (248, 206, 102),
    "UR": (255, 128, 178),
}


def render_great_people(outcome: ActionOutcome) -> bytes:
    d = outcome.data
    civ: CivState = d["civ"]
    tiles: dict[str, Tile] = d["tiles"]
    player: Player | None = d.get("player")
    ap_cap: int = int(d.get("ap_cap", 6))
    stationed: dict[str, Any] = d.get("stationed") or {}
    candidates: list[Any] = d.get("gp_candidates") or []
    slot_limit: int = int(d.get("gp_slot_limit", 2))
    built_coords: list[str] = d.get("gp_built_coords") or []
    theme = ERA_THEMES.get(civ.era, ERA_THEMES[1])

    cand_rows = max(1, math.ceil(len(candidates[:8]) / 2))
    has_notice = bool(outcome.summary and outcome.tone in ("success", "epic"))
    width = 1040
    height = 416 + (58 if has_notice else 0) + cand_rows * 116 + 52
    img = _bg_canvas(width, height, civ.era)
    y = _draw_header(img, civ, player, ap_cap, subtitle_right=f"在岗席位 {len(stationed)}/{slot_limit}  ·  待命 {len(candidates)} 位")

    if has_notice:
        bar_col = theme["accent"] if outcome.tone == "epic" else GOOD_GREEN
        _draw_panel(img, (30, y, width - 30, y + 48), fill=(*bar_col, 30), outline=(*bar_col, 175), radius=10)
        draw = ImageDraw.Draw(img)
        draw.text((48, y + 13), _wrap_text(draw, outcome.summary, _font(15, bold=True), width - 96, max_lines=1)[0], font=_font(15, bold=True), fill=bar_col)
        y += 58

    # Active stationed slots row
    _draw_panel(img, (30, y, width - 30, y + 188), fill=theme["panel"], outline=(*theme["accent"], 165), radius=14, width=2)
    draw = ImageDraw.Draw(img)
    draw.text((48, y + 12), f"在岗历史伟人（第{ERAS[civ.era].roman}纪元席位：{len(stationed)}/{slot_limit}）", font=_font(18, bold=True), fill=theme["accent_soft"])

    slot_gap = 14
    slot_w = (width - 96 - slot_gap * (slot_limit - 1)) // max(1, slot_limit)
    st_items = list(stationed.items())
    for i in range(slot_limit):
        sx = 48 + i * (slot_w + slot_gap)
        sy = y + 48
        if i < len(st_items):
            coord, gp = st_items[i]
            rcol = RARITY_COLORS.get(gp.rarity, SILVER)
            _draw_panel(img, (sx, sy, sx + slot_w, sy + 124), fill=theme["card"], outline=(*rcol, 210), radius=12, width=2, top_accent=rcol)
            _draw_pill(img, sx + 10, sy + 10, gp.rarity, bg=(*rcol, 55), fg=rcol, font=_font(13, bold=True), pad_x=8, pad_y=2)
            draw = ImageDraw.Draw(img)
            src_tag = "图鉴卡" if gp.source == "gacha" else "本土"
            draw.text((sx + slot_w - 58, sy + 13), src_tag, font=_font(12), fill=TEXT_MUTED)
            draw.text((sx + 12, sy + 40), _clean(gp.name)[:10], font=_font(19, bold=True), fill=TEXT_MAIN)
            t = tiles.get(coord)
            bname = ERAS[civ.era].capital_name if (t and t.building_id == "capital") else (BUILDING_BY_ID[t.building_id].name if (t and t.building_id in BUILDING_BY_ID) else coord)
            pct = int(gp.bonus()["tile_pct"] * 100)
            draw.text((sx + 12, sy + 68), f"驻守 {coord} · {bname}", font=_font(14), fill=SILVER)
            draw.text((sx + 12, sy + 92), f"设施产出 +{pct}%", font=_font(15, bold=True), fill=GOOD_GREEN)
        else:
            _draw_panel(img, (sx, sy, sx + slot_w, sy + 124), fill=(18, 22, 36, 170), outline=(92, 108, 144, 120), radius=12)
            draw = ImageDraw.Draw(img)
            draw.text((sx + 18, sy + 42), "虚位以待", font=_font(18, bold=True), fill=TEXT_MUTED)
            draw.text((sx + 18, sy + 72), "/伟人 派驻 编号 坐标", font=_font(13), fill=TEXT_MUTED)
    y += 204

    # Available built coords hint
    draw = ImageDraw.Draw(img)
    c_txt = "可派驻设施坐标：" + ("  ".join(built_coords[:10]) if built_coords else "C0")
    draw.text((38, y), c_txt, font=_font(14, bold=True), fill=SILVER)
    y += 28

    # Candidates 2-column grid
    if not candidates:
        _draw_panel(img, (30, y, width - 30, y + 100), fill=theme["card"], outline=(*theme["border"], 140), radius=12)
        draw = ImageDraw.Draw(img)
        draw.text((52, y + 26), "暂无待命伟人（可在群里 /抽卡 获取群友图鉴卡，或直接发 /伟人 招募 礼聘本土天才！）", font=_font(16), fill=TEXT_SUB)
    else:
        col_w = (width - 76) // 2
        for idx, gp in enumerate(candidates[:8]):
            col = idx % 2
            row = idx // 2
            bx = 30 + col * (col_w + 16)
            by = y + row * 116
            rcol = RARITY_COLORS.get(gp.rarity, SILVER)
            _draw_panel(img, (bx, by, bx + col_w, by + 104), fill=theme["card"], outline=(*rcol, 165), radius=12, top_accent=rcol)
            _draw_pill(img, bx + 12, by + 12, f"#{idx + 1} {gp.rarity}", bg=(*rcol, 55), fg=rcol, font=_font(14, bold=True), pad_x=9, pad_y=2)
            draw = ImageDraw.Draw(img)
            src = "群友图鉴" if gp.source == "gacha" else "本土天才"
            draw.text((bx + 104, by + 13), _clean(gp.name)[:12], font=_font(19, bold=True), fill=TEXT_MAIN)
            sw = draw.textlength(src, font=_font(13))
            draw.text((bx + col_w - 14 - sw, by + 16), src, font=_font(13), fill=TEXT_MUTED)
            pct = int(gp.bonus()["tile_pct"] * 100)
            draw.text((bx + 14, by + 48), f"{_clean(gp.title)[:16]}  ·  特技【{_clean(gp.skill_name)}】  +{pct}%", font=_font(14), fill=GOOD_GREEN)
            q_line = _wrap_text(draw, gp.quote or "随时准备为文明效力！", _font(13), col_w - 28, max_lines=1)[0]
            draw.text((bx + 14, by + 74), q_line, font=_font(13), fill=TEXT_SUB)

    draw = ImageDraw.Draw(img)
    ft = "指令：/伟人 招募（1 AP + 12文化）   |   /伟人 派驻 编号 坐标（免AP）   |   /伟人 撤回 坐标"
    fw = draw.textlength(ft, font=_font(14))
    draw.text(((width - fw) / 2, height - 38), ft, font=_font(14), fill=TEXT_MUTED)
    return _to_png_bytes(img)


def render_gazette(outcome: ActionOutcome) -> bytes:
    """Render the Daily Chronicle Gazette (《白银纪元公报》) front-page newspaper card."""
    d = outcome.data
    civ: CivState = d["civ"]
    chronicles: list[ChronicleEntry] = d.get("chronicles") or []
    eco = d.get("eco")
    copy: dict[str, str] = d.get("gazette_copy") or {}
    prop: Proposal | None = d.get("open_proposal")
    era_spec = ERAS[civ.era]
    theme = ERA_THEMES.get(civ.era, ERA_THEMES[1])

    width = 1020
    height = 980
    img = _bg_canvas(width, height, civ.era)

    # Vintage broadsheet masthead
    _draw_panel(img, (30, 28, width - 30, 146), fill=theme["panel"], outline=(*theme["accent"], 210), radius=16, width=2, top_accent=theme["accent"])
    banner = _scaled_asset(f"banner_era{civ.era}.png", width - 64, 114, cover=True)
    if banner is not None:
        mask = Image.new("L", (width - 64, 114), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, width - 65, 113), radius=14, fill=255)
        scrim = Image.new("RGBA", (width - 64, 114), (14, 18, 30, 178))
        img.paste(Image.alpha_composite(banner, scrim), (32, 30), mask)
    draw = ImageDraw.Draw(img)
    mast = f"《 {civ.name} · 白银纪元公报 》"
    mw = draw.textlength(mast, font=_font(34, bold=True))
    draw.text(((width - mw) / 2, 42), mast, font=_font(34, bold=True), fill=theme["accent_soft"])
    sub = f"第 {civ.day} 期  ·  第{era_spec.roman}纪元【{era_spec.name}】  ·  天象：{_clean(copy.get('weather', '银月微晴'))}"
    sw = draw.textlength(sub, font=_font(16))
    draw.text(((width - sw) / 2, 98), sub, font=_font(16), fill=SILVER)

    # Front-page headline box
    y = 162
    _draw_panel(img, (30, y, width - 30, y + 84), fill=(*theme["accent"], 34), outline=(*theme["accent"], 200), radius=14, width=2)
    draw = ImageDraw.Draw(img)
    hl = _clean(copy.get("headline") or f"{civ.name}第{civ.day}日头条")
    draw.text((52, y + 10), "头版头条", font=_font(14, bold=True), fill=theme["accent"])
    draw.text((52, y + 32), hl, font=_font(30, bold=True), fill=TEXT_MAIN)
    y += 98

    # Two-column broadsheet body
    left_w = 530
    right_x = 30 + left_w + 18
    right_w = width - 30 - right_x
    body_h = 460

    # Left column: Yuebai's Editorial + Rumor column
    _draw_panel(img, (30, y, 30 + left_w, y + 318), fill=theme["card"], outline=(*theme["accent"], 175), radius=14, width=2, top_accent=theme["accent"])
    cat_ic = _scaled_asset("icon_culture.png", 68, 68)
    if cat_ic is not None:
        img.alpha_composite(cat_ic, (46, y + 18))
    draw = ImageDraw.Draw(img)
    draw.text((126, y + 22), "银白大史官 · 月白亲笔社评", font=_font(20, bold=True), fill=theme["accent_soft"])
    auth_tag = "AI 实时执笔" if copy.get("authored_by") == "AI" else "史官编纂"
    draw.text((126, y + 52), f"署期：第 {civ.day} 日  ·  {auth_tag}", font=_font(14), fill=TEXT_MUTED)
    ed_lines = _wrap_text(draw, copy.get("editorial", ""), _font(18), left_w - 44, max_lines=7)
    ey = y + 104
    for ln in ed_lines:
        draw.text((50, ey), ln, font=_font(18), fill=TEXT_MAIN)
        ey += 29

    # Rumor / Great People gossip box below editorial
    _draw_panel(img, (30, y + 332, 30 + left_w, y + body_h), fill=theme["panel"], outline=(*theme["border"], 150), radius=14, top_accent=(214, 152, 248))
    draw = ImageDraw.Draw(img)
    draw.text((50, y + 344), "市井与伟人花絮", font=_font(17, bold=True), fill=(224, 178, 255))
    rum_lines = _wrap_text(draw, copy.get("rumor", ""), _font(16), left_w - 44, max_lines=3)
    for i, ln in enumerate(rum_lines):
        draw.text((50, y + 376 + i * 24), ln, font=_font(16), fill=SILVER)

    # Right column: Recent Chronicle News + Group Chat Ecology Weather Station
    _draw_panel(img, (right_x, y, width - 30, y + 244), fill=theme["card"], outline=(*theme["border"], 150), radius=14)
    draw = ImageDraw.Draw(img)
    draw.text((right_x + 18, y + 14), "昨日城邦要闻", font=_font(18, bold=True), fill=theme["accent_soft"])
    ny = y + 48
    for ch in chronicles[:4]:
        tln = _wrap_text(draw, f"· {_clean(ch.title)}", _font(15, bold=True), right_w - 36, max_lines=1, ellipsis=True)[0]
        draw.text((right_x + 18, ny), tln, font=_font(15, bold=True), fill=TEXT_MAIN)
        dln = _wrap_text(draw, ch.detail, _font(13), right_w - 44, max_lines=1, ellipsis=True)[0]
        draw.text((right_x + 26, ny + 22), dln, font=_font(13), fill=TEXT_SUB)
        ny += 46

    _draw_panel(img, (right_x, y + 258, width - 30, y + body_h), fill=theme["card"], outline=(*theme["border"], 150), radius=14, top_accent=GOOD_GREEN)
    draw = ImageDraw.Draw(img)
    draw.text((right_x + 18, y + 272), "群聊生态气象站", font=_font(18, bold=True), fill=GOOD_GREEN)
    if eco is not None and getattr(eco, "available", False):
        draw.text((right_x + 18, y + 304), f"24h 活跃：{eco.msg_count_24h} 条 / {eco.active_speakers} 位群友", font=_font(15), fill=TEXT_MAIN)
        if eco.night_owl_name:
            draw.text((right_x + 18, y + 330), f"深夜熬夜星象官：{eco.night_owl_name}（{eco.night_owl_msgs}条）", font=_font(14), fill=(132, 204, 255))
        by_e = y + 360
        for bf in eco.buffs[:3]:
            draw.text((right_x + 18, by_e), f"★ {bf.name}", font=_font(15, bold=True), fill=WARN_AMBER)
            by_e += 26
        if not eco.buffs:
            draw.text((right_x + 18, y + 360), "群里静谧祥和，无额外生态波动。", font=_font(14), fill=TEXT_SUB)
    else:
        draw.text((right_x + 18, y + 312), "当前未接入实时群史数据库", font=_font(15), fill=TEXT_SUB)
        draw.text((right_x + 18, y + 342), "挂载 state.db 后自动捕捉群热梗与熬夜 Buff！", font=_font(13), fill=TEXT_MUTED)

    # Bottom concise treasury & wonder strip
    y += body_h + 18
    _draw_panel(img, (30, y, width - 30, y + 180), fill=theme["panel"], outline=(*theme["border"], 155), radius=14)
    draw = ImageDraw.Draw(img)
    wonder = WONDERS[civ.wonder_id]
    draw.text((52, y + 16), f"国库速报  ·  人口 {civ.population}/{civ.pop_cap}  ·  民心 {civ.happiness}/100  ·  奇观【{wonder.name}】{civ.wonder_progress}/{civ.wonder_target}", font=_font(16, bold=True), fill=SILVER)
    rx = 52
    for k in RESOURCE_KEYS:
        lbl = era_spec.wealth_label if k == "wealth" else {"food": "粮食", "materials": "建材", "science": "科研", "culture": "文化"}[k]
        ric = _scaled_asset(f"res_{k}.png", 28, 28)
        if ric is not None:
            img.alpha_composite(ric, (rx, y + 54))
        draw = ImageDraw.Draw(img)
        draw.text((rx + 34, y + 50), f"{lbl} {int(civ.resources[k])}", font=_font(16, bold=True), fill=TEXT_MAIN)
        draw.text((rx + 34, y + 72), f"+{civ.rates[k]:.1f}/h", font=_font(13), fill=GOOD_GREEN)
        rx += 186
    prop_line = f"议会正在表决：《{prop.title}》— 发送 /议会 或 /投 A|B 参与" if prop else "议会休会中 — 发送 /议会 开启新时代法案或群梗特案"
    draw.text((52, y + 126), prop_line, font=_font(15, bold=True), fill=WARN_AMBER)

    return _to_png_bytes(img)


def render_mural_gallery(outcome: ActionOutcome) -> bytes:
    """Render the Commemorative Mural Gallery (《史诗壁画馆》)."""
    d = outcome.data
    civ: CivState = d["civ"]
    player: Player | None = d.get("player")
    ap_cap: int = int(d.get("ap_cap", 6))
    murals: list[dict[str, Any]] = d.get("murals") or []
    theme = ERA_THEMES.get(civ.era, ERA_THEMES[1])

    width = 1020
    height = 776
    img = _bg_canvas(width, height, civ.era)
    y = _draw_header(img, civ, player, ap_cap, subtitle_right=f"馆藏史诗壁画 {len(murals)} 幅")

    if not murals:
        _draw_panel(img, (36, y + 18, width - 36, height - 48), fill=theme["card"], outline=(*theme["accent"], 175), radius=16, width=2)
        banner = _scaled_asset(f"banner_era{civ.era}.png", width - 140, 220, cover=True)
        if banner is not None:
            img.paste(banner, (70, y + 54))
            _draw_panel(img, (70, y + 54, width - 70, y + 274), fill=(0, 0, 0, 0), outline=(*theme["accent"], 210), radius=8, width=3)
        draw = ImageDraw.Draw(img)
        draw.text((70, y + 310), "史诗壁画馆 · 第一幅画框已备好", font=_font(26, bold=True), fill=theme["accent_soft"])
        draw.text((70, y + 356), "每当全群建成时代奇观（/建 奇观）或跃迁至新纪元（/文明 晋升），", font=_font(18), fill=TEXT_MAIN)
        draw.text((70, y + 388), "月白都将根据你们的国号与意识形态亲笔绘制专属纪念壁画并永久收藏于此！", font=_font(18), fill=SILVER)
        return _to_png_bytes(img)

    latest = murals[0]
    frame_box = (44, y + 10, width - 44, y + 430)
    _draw_panel(img, frame_box, fill=(16, 18, 28, 240), outline=(*theme["accent"], 235), radius=14, width=4)
    art_w, art_h = frame_box[2] - frame_box[0] - 24, frame_box[3] - frame_box[1] - 24
    art_loaded = None
    img_path_str = str(latest.get("image_path") or "").strip()
    if img_path_str and Path(img_path_str).is_file():
        try:
            art_loaded = ImageOps.fit(Image.open(img_path_str).convert("RGBA"), (art_w, art_h), method=Image.Resampling.LANCZOS)
        except Exception:
            art_loaded = None
    if art_loaded is None:
        art_loaded = _scaled_asset(f"banner_era{int(latest.get('era') or civ.era)}.png", art_w, art_h, cover=True)
    if art_loaded is not None:
        img.paste(art_loaded, (frame_box[0] + 12, frame_box[1] + 12))

    # Plaque below frame
    py = y + 448
    _draw_panel(img, (44, py, width - 44, height - 38), fill=theme["card"], outline=(*theme["border"], 160), radius=14, top_accent=theme["accent"])
    draw = ImageDraw.Draw(img)
    st_lbl = "AI 馆藏真迹" if latest.get("status") == "ready" else "典藏版画（等待 AMKR 生图绘就）"
    draw.text((64, py + 16), f"《{_clean(latest.get('title', '文明丰碑'))}》  ·  {st_lbl}", font=_font(22, bold=True), fill=theme["accent_soft"])
    dlines = _wrap_text(draw, str(latest.get("detail") or ""), _font(16), width - 130, max_lines=2)
    for i, ln in enumerate(dlines):
        draw.text((64, py + 54 + i * 24), ln, font=_font(16), fill=TEXT_MAIN)

    if len(murals) > 1:
        draw.text((64, py + 102), "其余馆藏目录：" + "  |  ".join(f"《{_clean(m.get('title'))}》" for m in murals[1:4]), font=_font(14), fill=TEXT_SUB)
    else:
        era_rom = ERAS.get(int(latest.get("era") or civ.era), ERAS[1]).roman
        meta = f"铭刻于 第{era_rom}纪元 · 第 {latest.get('day', civ.day)} 天  |  白银大史官 · 月白监制"
        draw.text((64, py + 96), meta, font=_font(14), fill=TEXT_MUTED)
    return _to_png_bytes(img)


def render_outcome(outcome: ActionOutcome) -> bytes:
    """Dispatch the appropriate visual card for an ActionOutcome."""
    view = outcome.view
    if view == "help":
        civ = (outcome.data or {}).get("civ")
        return render_help(civ.name if civ else "白银纪元")
    if not outcome.ok and view == "action":
        return render_action_card(outcome)
    if view == "overview" and outcome.data and "civ" in outcome.data:
        return render_overview(outcome)
    if view == "build" and outcome.data and "civ" in outcome.data:
        return render_build_catalog(outcome)
    if view == "tech" and outcome.data and "civ" in outcome.data:
        return render_tech_tree(outcome)
    if view == "council" and outcome.data and "civ" in outcome.data:
        return render_council(outcome)
    if view == "chronicle" and outcome.data and "civ" in outcome.data:
        return render_chronicle(outcome)
    if view == "great_people" and outcome.data and "civ" in outcome.data:
        return render_great_people(outcome)
    if view == "gazette" and outcome.data and "civ" in outcome.data:
        return render_gazette(outcome)
    if view == "mural" and outcome.data and "civ" in outcome.data:
        return render_mural_gallery(outcome)
    return render_action_card(outcome)
