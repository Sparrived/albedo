"""用 Pillow 在内存里画卡面和图鉴，不落临时文件。

风格跟着「月白的小屋」走：深夜的蓝、月光的银，称号用一点暖金。
"""

from __future__ import annotations

import io
import os
import random
import re
from functools import lru_cache
from collections.abc import Callable
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .members import STAT_KEYS
from .store import KIND_AWAKENED, KIND_MOMENT, KIND_MOOD, MAX_STARS, Card, Owned

CARD_W, CARD_H = 600, 900
#: 插画卡比普通卡高出的部分，全部给主图。
_ART_LIFT = 120
#: 被画的人看自己那张卡时，底部"谁收藏了你"那一条的高度。
_FANS_H = 40

_NIGHT_TOP = (15, 22, 46)
_NIGHT_BOTTOM = (34, 46, 84)
_SILVER = (232, 238, 252)
_SOFT = (182, 194, 226)
_FAINT = (130, 144, 182)
_GOLD = (248, 218, 138)
_PANEL = (12, 18, 38, 128)
_GLASS = (255, 255, 255, 18)

RARITY_COLORS = {
    "R": (132, 184, 248),
    "SR": (196, 152, 250),
    "SSR": (248, 204, 108),
    "UR": (255, 126, 178),
}

_RARITY_PALETTES = {
    "R": ((13, 22, 48), (28, 46, 88), (82, 156, 240), (146, 206, 255)),
    "SR": ((22, 16, 52), (46, 30, 92), (168, 118, 245), (224, 178, 255)),
    "SSR": ((24, 20, 42), (54, 40, 62), (242, 188, 86), (255, 232, 162)),
    "UR": ((30, 14, 46), (62, 26, 68), (255, 108, 168), (255, 204, 148)),
}


@lru_cache(maxsize=32)
def _font(size: int, bold: bool = False, cute: bool = False) -> ImageFont.FreeTypeFont:
    assets_dir = Path(__file__).resolve().parent / "assets"
    local_cute = assets_dir / "ZCOOLKuaiLe-Regular.ttf"
    local_wenkai = assets_dir / "LXGWWenKai-Medium.ttf"
    container_cute = Path("/app/sirius_pulse/tools/builtin/_internal/assets/ZCOOLKuaiLe-Regular.ttf")
    windows = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    candidates: list[Path] = [local_cute, container_cute] if cute else []
    candidates += [
        local_wenkai,
        windows / ("msyhbd.ttc" if bold else "msyh.ttc"),
        Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
        Path("/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc"),
        Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"),
        Path("/System/Library/Fonts/PingFang.ttc"),
        local_cute,
        container_cute,
    ]
    for path in candidates:
        if path.is_file():
            return ImageFont.truetype(str(path), size)
    raise OSError("缺少中文字体，请安装 LXGW WenKai / Noto Sans CJK / WenQuanYi Zen Hei。")


# 不可见的双向控制符/零宽字符：群昵称里带进来时，字体会画成方框或空白。
_INVISIBLE_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff\u00ad]")


def _clean_text(text: object) -> str:
    return _INVISIBLE_RE.sub("", str(text or ""))


@lru_cache(maxsize=32)
def _fallback_fonts(size: int) -> tuple[ImageFont.FreeTypeFont, ...]:
    """Symbol/kaomoji/SMP fallback fonts for characters missing from primary fonts."""
    assets_dir = Path(__file__).resolve().parent / "assets"
    windows = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    paths = [
        assets_dir / "LXGWWenKai-Medium.ttf",
        Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"),
        Path("/usr/share/fonts/truetype/freefont/FreeSans.ttf"),
        Path("/usr/share/fonts/opentype/unifont/unifont.otf"),
        Path("/usr/share/fonts/opentype/unifont/unifont_upper.otf"),
        windows / "msyh.ttc",
        windows / "seguisym.ttf",
        windows / "arialuni.ttf",
    ]
    loaded: list[ImageFont.FreeTypeFont] = []
    for p in paths:
        if p.is_file():
            try:
                loaded.append(ImageFont.truetype(str(p), size))
            except OSError:
                pass
    return tuple(loaded)


@lru_cache(maxsize=4096)
def _glyph_supported_cached(font_path: str, size: int, char: str) -> bool:
    if char.isspace():
        return True
    try:
        font = ImageFont.truetype(font_path, size)
        missing = Image.Image()._new(font.getmask("\ue000"))
        current = Image.Image()._new(font.getmask(char))
        return not (current.size == missing.size and current.tobytes() == missing.tobytes())
    except Exception:
        return True


def _glyph_supported(font: ImageFont.FreeTypeFont, char: str) -> bool:
    """字体缺字时会画 .notdef 方框；用私用区字符的掩码当基准判断（带缓存）。"""
    if char.isspace():
        return True
    path = getattr(font, "path", "")
    size = getattr(font, "size", 0)
    if path and size:
        return _glyph_supported_cached(str(path), int(size), char)
    try:
        missing = Image.Image()._new(font.getmask("\ue000"))
        current = Image.Image()._new(font.getmask(char))
    except Exception:
        return True
    return not (current.size == missing.size and current.tobytes() == missing.tobytes())


class _FallbackDraw:
    """Thin ImageDraw wrapper providing per-character font fallback so tofu boxes never appear."""

    def __init__(self, raw: ImageDraw.ImageDraw) -> None:
        self._raw = raw

    def __getattr__(self, name: str):
        return getattr(self._raw, name)

    def _runs(self, text: str, font: ImageFont.FreeTypeFont) -> list[tuple[str, ImageFont.FreeTypeFont]]:
        if not text or all(_glyph_supported(font, ch) for ch in text):
            return [(text, font)]
        size = int(getattr(font, "size", 20) or 20)
        fallbacks = _fallback_fonts(size)
        runs: list[tuple[str, ImageFont.FreeTypeFont]] = []
        for ch in text:
            chosen: ImageFont.FreeTypeFont | None = font if _glyph_supported(font, ch) else None
            if chosen is None:
                for fb in fallbacks:
                    if _glyph_supported(fb, ch):
                        chosen = fb
                        break
            if chosen is None:
                # Skip unrenderable orphan symbols/emoji rather than drawing a tofu box.
                continue
            if runs and runs[-1][1] is chosen:
                runs[-1] = (runs[-1][0] + ch, chosen)
            else:
                runs.append((ch, chosen))
        return runs

    def textlength(self, text: str, font: ImageFont.FreeTypeFont | None = None, **kwargs) -> float:
        if font is None or not text:
            return self._raw.textlength(text, font=font, **kwargs)
        runs = self._runs(text, font)
        if len(runs) == 1 and runs[0][1] is font:
            return self._raw.textlength(runs[0][0], font=font, **kwargs)
        return sum(self._raw.textlength(seg, font=f, **kwargs) for seg, f in runs)

    def text(self, xy: tuple[float, float], text: str, fill=None, font: ImageFont.FreeTypeFont | None = None, **kwargs) -> None:
        if font is None or not text:
            self._raw.text(xy, text, fill=fill, font=font, **kwargs)
            return
        runs = self._runs(text, font)
        if len(runs) == 1 and runs[0][1] is font:
            self._raw.text(xy, runs[0][0], fill=fill, font=font, **kwargs)
            return
        x, y = xy
        for seg, f in runs:
            self._raw.text((x, y), seg, fill=fill, font=f, **kwargs)
            x += self._raw.textlength(seg, font=f)


def _font_for(
    text: str, size: int, bold: bool = False, cute: bool = False
) -> ImageFont.FreeTypeFont:
    """标题/称号优先用站酷快乐体；单个缺字（假名、符号）交由 _FallbackDraw 逐字无缝回退到霞鹜文楷。"""
    if cute:
        return _font(size, bold=bold, cute=True)
    return _font(size, bold=bold, cute=False)


def _wrap(
    draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, width: int
) -> list[str]:
    lines: list[str] = []
    line = ""
    for char in text:
        if draw.textlength(line + char, font=font) > width and line:
            lines.append(line)
            line = char
        else:
            line += char
    if line:
        lines.append(line)
    return lines


def _centered(
    draw: ImageDraw.ImageDraw, y: int, text: str, font, fill, width: int = CARD_W
) -> None:
    x = (width - draw.textlength(text, font=font)) / 2
    draw.text((x, y), text, font=font, fill=fill)


def _draw_sparkle(draw: ImageDraw.ImageDraw, cx: float, cy: float, r: float, fill: tuple) -> None:
    """Draw a crisp 4-point celestial star sparkle."""
    inner = max(1.0, r * 0.28)
    pts = [
        (cx, cy - r),
        (cx + inner, cy - inner),
        (cx + r, cy),
        (cx + inner, cy + inner),
        (cx, cy + r),
        (cx - inner, cy + inner),
        (cx - r, cy),
        (cx - inner, cy - inner),
    ]
    draw.polygon(pts, fill=fill)


def _draw_ornate_frame(
    draw: ImageDraw.ImageDraw,
    width: int,
    height: int,
    accent: tuple[int, int, int],
    *,
    extra_ring: bool = False,
) -> None:
    """Luxury collector card border: metallic outer bevel, glass hairline, corner filigree & diamonds."""
    # Outer metallic border
    draw.rounded_rectangle([10, 10, width - 11, height - 11], radius=28, outline=(*accent, 230), width=3)
    # Soft inner specular ring
    draw.rounded_rectangle([18, 18, width - 19, height - 19], radius=22, outline=(255, 255, 255, 58), width=1)
    if extra_ring:
        draw.rounded_rectangle([14, 14, width - 15, height - 15], radius=25, outline=(*accent, 130), width=2)
    # Inner dark-bordered frame
    draw.rounded_rectangle([24, 24, width - 25, height - 25], radius=18, outline=(*accent, 110), width=1)

    # Corner L-filigree brackets + tiny corner diamonds
    arm = 24
    pad = 28
    corners = [
        (pad, pad, 1, 1),
        (width - 1 - pad, pad, -1, 1),
        (pad, height - 1 - pad, 1, -1),
        (width - 1 - pad, height - 1 - pad, -1, -1),
    ]
    for cx, cy, dx, dy in corners:
        draw.line([(cx, cy), (cx + dx * arm, cy)], fill=(*accent, 210), width=2)
        draw.line([(cx, cy), (cx, cy + dy * arm)], fill=(*accent, 210), width=2)
        _draw_sparkle(draw, cx + dx * 6, cy + dy * 6, 4.5, (*_GOLD, 215))


def _draw_glass_panel(
    draw: ImageDraw.ImageDraw,
    box: list[float],
    *,
    radius: int = 16,
    accent: tuple[int, int, int] = _SILVER,
    fill: tuple[int, int, int, int] = _PANEL,
    left_bar: bool = False,
) -> None:
    """Frosted glass card panel with crisp top highlight edge and optional glowing left accent bar."""
    x0, y0, x1, y1 = box
    draw.rounded_rectangle(box, radius=radius, fill=fill, outline=(*accent, 95), width=1)
    # Subtle top-edge specular sheen
    draw.line([(x0 + radius, y0 + 1), (x1 - radius, y0 + 1)], fill=(255, 255, 255, 64), width=1)
    if left_bar:
        draw.rounded_rectangle(
            [x0 + 2, y0 + 12, x0 + 7, y1 - 12],
            radius=3,
            fill=(*accent, 235),
        )


def _draw_gradient_bar(
    base_overlay: Image.Image,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    color_a: tuple[int, int, int],
    color_b: tuple[int, int, int],
) -> None:
    """Paint a smooth horizontal metallic gradient pill bar."""
    w = max(2, int(x1 - x0))
    h = max(2, int(y1 - y0))
    bar = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    bd = ImageDraw.Draw(bar)
    for dx in range(w):
        t = dx / max(1, w - 1)
        c = tuple(round(a + (b - a) * t) for a, b in zip(color_a, color_b))
        bd.line([(dx, 0), (dx, h - 1)], fill=(*c, 240))
    # Top glass highlight inside bar
    bd.line([(2, 1), (w - 3, 1)], fill=(255, 255, 255, 110), width=1)
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, w - 1, h - 1], radius=h // 2, fill=255)
    base_overlay.paste(bar, (int(x0), int(y0)), mask)


def _night(size: tuple[int, int], seed: str, rarity: str = "R") -> Image.Image:
    """Celestial luxury background: rarity-tinted velvet gradient, nebula aura, holo foil sheen, and stars."""
    width, height = size
    top_c, bot_c, glow_a, glow_b = _RARITY_PALETTES.get(rarity, _RARITY_PALETTES["R"])

    # Fast vertical gradient (1px wide strip stretched horizontally)
    grad = Image.new("RGB", (1, height), top_c)
    gpx = grad.load()
    for y in range(height):
        t = y / max(1, height - 1)
        # Smooth ease curve for deeper rich top
        e = t * t * (3 - 2 * t)
        gpx[0, y] = tuple(round(a + (b - a) * e) for a, b in zip(top_c, bot_c))
    image = grad.resize((width, height), Image.Resampling.BILINEAR).convert("RGBA")

    # Soft multi-point nebula aura blooms
    aurora = Image.new("RGBA", size, (0, 0, 0, 0))
    ad = ImageDraw.Draw(aurora)
    ad.ellipse([-width * 0.15, -height * 0.08, width * 0.85, height * 0.44], fill=(*glow_a, 54))
    ad.ellipse([width * 0.25, height * 0.48, width * 1.18, height * 1.05], fill=(*glow_b, 38))
    if rarity in ("SSR", "UR"):
        ad.ellipse([width * 0.1, height * 0.12, width * 0.9, height * 0.56], fill=(*glow_b, 42))
    image = Image.alpha_composite(image, aurora.filter(ImageFilter.GaussianBlur(max(24, width // 10))))

    # Subtle diagonal holographic foil sheen bands
    foil = Image.new("RGBA", size, (0, 0, 0, 0))
    fd = ImageDraw.Draw(foil)
    sheen_alpha = 22 if rarity in ("SSR", "UR") else 14
    for offset, band_w in ((0.18, 72), (0.48, 34), (0.76, 56)):
        x_start = int(width * offset) - height // 3
        fd.polygon(
            [
                (x_start, 0),
                (x_start + band_w, 0),
                (x_start + band_w + height // 2, height),
                (x_start + height // 2, height),
            ],
            fill=(255, 255, 255, sheen_alpha),
        )
    image = Image.alpha_composite(image, foil.filter(ImageFilter.GaussianBlur(10)))

    # Subtle starry sky + 4-point sparkles + faint vignette
    stars_layer = Image.new("RGBA", size, (0, 0, 0, 0))
    sd = ImageDraw.Draw(stars_layer)
    rng = random.Random(seed)
    for _ in range(max(24, width * height // 7500)):
        x, y = rng.randrange(width), rng.randrange(height)
        r = rng.choice((1, 1, 1, 2))
        alpha = rng.randrange(70, 175)
        sd.ellipse([x - r, y - r, x + r, y + r], fill=(230, 238, 255, alpha))
    sparkle_count = 10 if rarity in ("SSR", "UR") else 6
    for _ in range(sparkle_count):
        sx = rng.randrange(36, max(37, width - 36))
        sy = rng.randrange(36, max(37, height - 36))
        sr = rng.uniform(4.0, 8.0)
        sc = glow_b if rng.random() < 0.5 else (245, 248, 255)
        _draw_sparkle(sd, sx, sy, sr, (*sc, rng.randrange(110, 200)))
    image = Image.alpha_composite(image, stars_layer)
    return image.convert("RGB")


def _avatar(avatar: bytes | None, name: str, size: int) -> Image.Image:
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse([0, 0, size - 1, size - 1], fill=255)
    face: Image.Image | None = None
    if avatar:
        try:
            with Image.open(io.BytesIO(avatar)) as loaded:
                face = loaded.convert("RGB").resize((size, size), Image.Resampling.LANCZOS)
        except Exception:
            face = None
    if face is None:
        # 没有头像时画名字的第一个字，像一枚月亮上的印章。
        face = Image.new("RGB", (size, size), (64, 78, 128))
        draw = ImageDraw.Draw(face)
        initial = _clean_text(name)[:1] or "?"
        font = _font_for(initial, size // 2, cute=True)
        box = draw.textbbox((0, 0), initial, font=font)
        draw.text(
            ((size - (box[2] - box[0])) / 2 - box[0], (size - (box[3] - box[1])) / 2 - box[1]),
            initial,
            font=font,
            fill=_SILVER,
        )
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(face, (0, 0), mask)
    return out


def _stars(stars: int) -> str:
    return "★" * stars + "☆" * (MAX_STARS - stars)


def _version(card: Card) -> str:
    stamp = card.minted_at[:10].replace("-", ".") if card.minted_at else ""
    if card.kind == KIND_MOMENT:
        return f"名场面 · {stamp}" if stamp else "名场面"
    if card.kind == KIND_AWAKENED:
        owner = card.cast_names[0] if card.cast_names else ""
        return f"觉醒 · 专属给{owner[:8]}" if owner else "觉醒"
    label = "心情卡" if card.kind == KIND_MOOD else "初版"
    return f"{label} · {stamp[:7]}" if stamp else label


def render_card(
    card: Card,
    *,
    avatar: bytes | None,
    persona_name: str,
    stars: int = 1,
    extra_notes: list[str] | None = None,
    art: bytes | None = None,
    fans: str = "",
) -> bytes:
    """一张收藏卡（600 宽）。升过星的卡会多出她写给收藏者的话，卡也跟着变长。

    ``fans`` 只在被画的人看自己那张时给：底部多一条"谁收藏了你"。
    """
    rarity_color = RARITY_COLORS.get(card.rarity, RARITY_COLORS["R"])
    measure = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    subject_name = _clean_text(card.subject_name)
    note_texts = [f"—— {_clean_text(persona_name)}：{_clean_text(card.note)}"]
    note_texts += [f"悄悄话：{_clean_text(note)}" for note in (extra_notes or [])]
    note_font = _font_for("".join(note_texts), 21, cute=True)
    note_lines = _wrap(measure, note_texts[0], note_font, CARD_W - 120)[:3]
    extra_lines = [
        line
        # 可爱字体里没有 ✦ 这类符号，前缀只用汉字。
        for text in note_texts[1:]
        for line in _wrap(measure, text, note_font, CARD_W - 120)[:2]
    ]
    # 插画卡的主图更高一些，卡面整体跟着变长。
    lift = _ART_LIFT if art else 0
    fans_text = _clean_text(fans)
    fans_h = _FANS_H if fans_text else 0
    height = CARD_H + 30 * len(extra_lines) + lift + fans_h

    base = _night((CARD_W, height), card.card_id, rarity=card.rarity).convert("RGBA")
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw = _FallbackDraw(ImageDraw.Draw(overlay))

    # 奢华收藏卡外框与四角星芒纹饰
    _draw_ornate_frame(draw, CARD_W, height, rarity_color, extra_ring=card.rarity in ("SSR", "UR"))

    # 顶栏：编号与星级、版本、稀有度金属徽章
    small = _font(19)
    draw.text((46, 40), card.label, font=_font(22, bold=True), fill=_SILVER)
    if stars > 1:
        draw.text((46, 68), _stars(stars), font=_font(18, bold=True), fill=_GOLD)

    rarity_label = f"★ {card.rarity}" if card.rarity in ("SR", "SSR", "UR") else card.rarity
    badge = _font(21, bold=True)
    badge_w = int(draw.textlength(rarity_label, font=badge)) + 30
    bx0, by0, bx1, by1 = CARD_W - 46 - badge_w, 36, CARD_W - 46, 72
    _, _, pal_a, pal_b = _RARITY_PALETTES.get(card.rarity, _RARITY_PALETTES["R"])
    _draw_gradient_bar(overlay, bx0, by0, bx1, by1, pal_a, pal_b)
    draw.rounded_rectangle([bx0, by0, bx1, by1], radius=18, outline=(255, 255, 255, 160), width=1)
    draw.text((bx0 + 15, by0 + 5), rarity_label, font=badge, fill=(16, 20, 38))

    _centered(draw, 44, _version(card), small, _SOFT)
    if card.supply and card.kind != KIND_AWAKENED:
        _centered(draw, 70, f"限量 {card.issued}/{card.supply}", _font(17), rarity_color)

    size = 160 if card.kind == KIND_MOMENT else 236
    cx, top = CARD_W // 2, 102 if card.kind == KIND_MOMENT else 98
    painting = _art_panel(art, size=(CARD_W - 84, size + 8 + lift)) if art else None
    glow = Image.new("RGBA", base.size, (0, 0, 0, 0))
    if painting is not None:
        ImageDraw.Draw(glow).rounded_rectangle(
            [32, top - 12, CARD_W - 32, top + painting.height + 10],
            radius=24,
            fill=(*rarity_color, 165),
        )
    else:
        ImageDraw.Draw(glow).ellipse(
            [cx - size // 2 - 22, top - 22, cx + size // 2 + 22, top + size + 22],
            fill=(*rarity_color, 135),
        )
    base = Image.alpha_composite(base, glow.filter(ImageFilter.GaussianBlur(20)))
    if painting is not None:
        draw.rounded_rectangle(
            [38, top - 8, CARD_W - 38, top + painting.height + 4],
            radius=20,
            outline=(*rarity_color, 230),
            width=3,
        )
        draw.rounded_rectangle(
            [41, top - 5, CARD_W - 41, top + painting.height + 1],
            radius=18,
            outline=(255, 255, 255, 165),
            width=1,
        )
    else:
        # 天球星环 + 双层金属头像框
        ring_r = size // 2 + 16
        cy = top + size // 2
        draw.ellipse(
            [cx - ring_r, cy - ring_r, cx + ring_r, cy + ring_r],
            outline=(*rarity_color, 95),
            width=1,
        )
        _draw_sparkle(draw, cx - ring_r, cy, 6.0, (*_GOLD, 210))
        _draw_sparkle(draw, cx + ring_r, cy, 6.0, (*_GOLD, 210))
        _draw_sparkle(draw, cx, cy - ring_r, 5.0, (*rarity_color, 220))
        draw.ellipse(
            [cx - size // 2 - 7, top - 7, cx + size // 2 + 7, top + size + 7],
            outline=(*rarity_color, 225),
            width=3,
        )
        draw.ellipse(
            [cx - size // 2 - 3, top - 3, cx + size // 2 + 3, top + size + 3],
            outline=(255, 255, 255, 200),
            width=1,
        )

    if card.kind == KIND_MOMENT:
        y = _moment_body(draw, card, rarity_color, dy=lift if painting is not None else 0)
    else:
        y = _member_body(draw, overlay, card, rarity_color, dy=lift if painting is not None else 0)

    # 技能毛玻璃卡片（带发光左侧强调条）
    skill_top = y + 14
    skill_font = _font(20)
    skill_lines = _wrap(draw, _clean_text(card.skill_text), skill_font, CARD_W - 148)[:3]
    skill_bottom = skill_top + 50 + 29 * len(skill_lines)
    _draw_glass_panel(
        draw,
        [46, skill_top, CARD_W - 46, skill_bottom],
        radius=16,
        accent=rarity_color,
        left_bar=True,
    )
    skill_title = f"技能 · {_clean_text(card.skill_name)}"
    draw.text(
        (68, skill_top + 11),
        skill_title,
        font=_font_for(skill_title, 23, cute=True),
        fill=_GOLD,
    )
    for index, line in enumerate(skill_lines):
        draw.text((68, skill_top + 46 + 29 * index), line, font=skill_font, fill=_SILVER)

    # 分隔星线 + 她的批注与升星悄悄话
    note_top = height - 48 - fans_h - 30 * (len(note_lines) + len(extra_lines))
    div_y = note_top - 16
    if div_y > skill_bottom + 8:
        draw.line([(72, div_y), (CARD_W // 2 - 22, div_y)], fill=(*rarity_color, 90), width=1)
        draw.line([(CARD_W // 2 + 22, div_y), (CARD_W - 72, div_y)], fill=(*rarity_color, 90), width=1)
        _draw_sparkle(draw, CARD_W // 2, div_y, 6.0, (*_GOLD, 210))

    if fans_text:
        fans_font = _font(18)
        fwidth = min(CARD_W - 96, draw.textlength(fans_text, font=fans_font) + 40)
        left = (CARD_W - fwidth) / 2
        draw.rounded_rectangle(
            [left, height - 48 - fans_h + 6, left + fwidth, height - 48 - 4],
            radius=15,
            fill=(*rarity_color, 46),
            outline=(*rarity_color, 175),
            width=1,
        )
        _centered(draw, height - 48 - fans_h + 10, fans_text, fans_font, _GOLD)
    for index, line in enumerate(note_lines):
        draw.text((60, note_top + 30 * index), line, font=note_font, fill=_SOFT)
    for index, line in enumerate(extra_lines):
        draw.text((60, note_top + 30 * (len(note_lines) + index)), line, font=note_font, fill=_GOLD)

    base = Image.alpha_composite(base, overlay)
    if painting is not None:
        base.alpha_composite(painting, (42, top - 4))
    else:
        base.alpha_composite(_avatar(avatar, subject_name, size), (cx - size // 2, top))
    out = io.BytesIO()
    base.convert("RGB").save(out, format="PNG", optimize=True)
    return out.getvalue()


def _member_body(
    draw: ImageDraw.ImageDraw,
    overlay: Image.Image,
    card: Card,
    rarity_color,
    *,
    dy: int = 0,
) -> int:
    """人物卡：名字、称号、磨砂玻璃五维属性槽（渐变进度条）。返回下一块的起点。"""
    name_text = _clean_text(card.subject_name)[:14]
    title_text = f"「{_clean_text(card.title)}」"
    _centered(draw, 356 + dy, name_text, _font(36, bold=True), _SILVER)
    _centered(draw, 404 + dy, title_text, _font_for(title_text, 29, cute=True), _GOLD)

    panel_top = 452 + dy
    panel_bot = panel_top + len(STAT_KEYS) * 34 + 22
    _draw_glass_panel(draw, [46, panel_top, CARD_W - 46, panel_bot], radius=16, accent=rarity_color)

    _, _, pal_a, pal_b = _RARITY_PALETTES.get(card.rarity, _RARITY_PALETTES["R"])
    y = panel_top + 13
    label_font, value_font = _font(20), _font(20, bold=True)
    for key in STAT_KEYS:
        value = card.stats.get(key)
        draw.text((66, y), key, font=label_font, fill=_SOFT)
        left, right = 132, CARD_W - 118
        draw.rounded_rectangle(
            [left, y + 8, right, y + 20],
            radius=6,
            fill=(255, 255, 255, 22),
            outline=(255, 255, 255, 34),
            width=1,
        )
        if isinstance(value, int) and value > 0:
            filled = max(left + 12, int(left + (right - left) * value / 99))
            _draw_gradient_bar(overlay, left, y + 8, filled, y + 20, pal_a, pal_b)
        text = "??" if value is None else str(value)
        draw.text(
            (CARD_W - 66 - draw.textlength(text, font=value_font), y),
            text,
            font=value_font,
            fill=_SILVER,
        )
        y += 34
    return panel_bot


def _moment_body(draw: ImageDraw.ImageDraw, card: Card, rarity_color, *, dy: int = 0) -> int:
    """名场面：名字、那句原话和说话的人、出演名单。返回下一块的起点。"""
    title_text = f"「{_clean_text(card.title)}」"
    _centered(draw, 284 + dy, title_text, _font_for(title_text, 34, cute=True), _GOLD)
    quote_font = _font(25, bold=True)
    quote_lines = _wrap(draw, f"“{_clean_text(card.quote)}”", quote_font, CARD_W - 130)[:4]
    y = 344 + dy
    for line in quote_lines:
        _centered(draw, y, line, quote_font, _SILVER)
        y += 36
    who = f"—— {_clean_text(card.subject_name)}"
    font = _font(20)
    draw.text((CARD_W - 70 - draw.textlength(who, font=font), y + 4), who, font=font, fill=_SOFT)
    y += 44
    cast_font = _font(19)
    cast_text = "出演：" + "、".join(_clean_text(name) for name in card.cast_names)
    for line in _wrap(draw, cast_text, cast_font, CARD_W - 130)[:2]:
        draw.text((64, y), line, font=cast_font, fill=rarity_color)
        y += 28
    return max(y, 560 + dy)


_CELL_W, _CELL_H, _GAP, _COLS = 220, 132, 16, 4


def render_collection(
    *,
    owner_name: str,
    owned: list[Owned],
    pool: list[Card],
    persona_name: str,
    badges: list[str] | None = None,
) -> bytes:
    """图鉴：本群卡池里的每一张，收到的亮着，没收到的是问号；顶部带收集徽章。"""
    have = {item.card.card_id: item for item in owned}
    rows = max(1, -(-len(pool) // _COLS))
    width = _COLS * _CELL_W + (_COLS + 1) * _GAP
    badge_list = [b for b in (badges or []) if b][:3]
    header_h = 166 if not badge_list else 200
    pad_x = 34
    width = _COLS * _CELL_W + (_COLS - 1) * _GAP + pad_x * 2
    height = header_h + rows * (_CELL_H + _GAP) + 44
    base = _night((width, height), owner_name, rarity="SR").convert("RGBA")
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw = _FallbackDraw(ImageDraw.Draw(overlay))

    _draw_ornate_frame(draw, width, height, _GOLD)

    owner = _clean_text(owner_name)
    persona = _clean_text(persona_name)
    draw.text((pad_x + 4, 34), f"{owner[:12]}的图鉴", font=_font(38, bold=True, cute=True), fill=_SILVER)
    progress = f"已收集 {len(have)}/{len(pool)}"
    draw.text((pad_x + 6, 86), progress, font=_font(22), fill=_GOLD)

    # 顶栏精致收集进度条
    bar_x0 = pad_x + 178
    bar_x1 = min(width - pad_x - 220, bar_x0 + 260)
    if bar_x1 - bar_x0 >= 80:
        draw.rounded_rectangle(
            [bar_x0, 94, bar_x1, 106],
            radius=6,
            fill=(255, 255, 255, 24),
            outline=(255, 255, 255, 45),
            width=1,
        )
        ratio = len(have) / max(1, len(pool))
        if ratio > 0:
            filled = max(bar_x0 + 12, int(bar_x0 + (bar_x1 - bar_x0) * ratio))
            _draw_gradient_bar(overlay, bar_x0, 94, filled, 106, RARITY_COLORS["SR"], _GOLD)

    sign = f"—— {persona}画的卡"
    small = _font_for(sign, 19, cute=True)
    draw.text(
        (width - pad_x - 6 - draw.textlength(sign, font=small), 90), sign, font=small, fill=_SOFT
    )

    if badge_list:
        bx = pad_x + 6
        by = 132
        bfont = _font(17, bold=True)
        for idx, badge in enumerate(badge_list):
            label = f"★ {_clean_text(badge)}"
            bw = int(draw.textlength(label, font=bfont)) + 26
            accent = _GOLD if idx == 0 else RARITY_COLORS["SR"] if idx == 1 else RARITY_COLORS["R"]
            draw.rounded_rectangle(
                [bx, by, bx + bw, by + 32],
                radius=16,
                fill=(*accent, 42),
                outline=(*accent, 220),
                width=2,
            )
            draw.line([(bx + 14, by + 1), (bx + bw - 14, by + 1)], fill=(255, 255, 255, 110), width=1)
            draw.text((bx + 13, by + 5), label, font=bfont, fill=accent)
            bx += bw + 12

    for index, card in enumerate(pool):
        col, row = index % _COLS, index // _COLS
        x = pad_x + col * (_CELL_W + _GAP)
        y = header_h + row * (_CELL_H + _GAP)
        color = RARITY_COLORS.get(card.rarity, RARITY_COLORS["R"])
        item = have.get(card.card_id)
        if item:
            draw.rounded_rectangle(
                [x, y, x + _CELL_W, y + _CELL_H],
                radius=15,
                fill=(12, 18, 38, 155),
                outline=(*color, 215),
                width=2,
            )
            # 顶部稀有度色带高光
            draw.rounded_rectangle(
                [x + 2, y + 2, x + _CELL_W - 2, y + 32],
                radius=13,
                fill=(*color, 34),
            )
            draw.line([(x + 14, y + 1), (x + _CELL_W - 14, y + 1)], fill=(255, 255, 255, 95), width=1)
            draw.text((x + 14, y + 7), f"{card.label} · {card.rarity}", font=_font(16, bold=True), fill=color)
            if item.stars > 1:
                mark = _stars(item.stars)
                font = _font(15, bold=True)
                draw.text(
                    (x + _CELL_W - 12 - draw.textlength(mark, font=font), y + 8),
                    mark,
                    font=font,
                    fill=_GOLD,
                )
            draw.text(
                (x + 14, y + 40),
                _clean_text(card.name)[:8],
                font=_font(23, bold=True),
                fill=_SILVER,
            )
            subtitle = card.subject_name if card.kind == KIND_MOMENT else card.title
            subtitle_text = _clean_text(subtitle)[:10]
            draw.text(
                (x + 14, y + 74),
                subtitle_text,
                font=_font_for(subtitle_text, 18, cute=True),
                fill=_GOLD,
            )
            if item.copies > 1:
                mark = f"×{item.copies}"
                font = _font(15, bold=True)
                mw = int(draw.textlength(mark, font=font)) + 14
                draw.rounded_rectangle(
                    [x + _CELL_W - 10 - mw, y + 100, x + _CELL_W - 10, y + 122],
                    radius=10,
                    fill=(*color, 44),
                    outline=(*color, 130),
                    width=1,
                )
                draw.text((x + _CELL_W - 10 - mw + 7, y + 101), mark, font=font, fill=_SILVER)
        else:
            draw.rounded_rectangle(
                [x, y, x + _CELL_W, y + _CELL_H],
                radius=15,
                fill=(10, 14, 30, 105),
                outline=(*_FAINT, 95),
                width=1,
            )
            draw.text((x + 14, y + 9), card.label, font=_font(16), fill=_FAINT)
            _centered_in(draw, x, y + 42, _CELL_W, "？？？", _font(28, bold=True), _FAINT)
            if card.supply:
                hint = "已发完" if card.sold_out else f"限量 {card.issued}/{card.supply}"
                _centered_in(draw, x, y + 92, _CELL_W, hint, _font(15), color)

    base = Image.alpha_composite(base, overlay)
    out = io.BytesIO()
    base.convert("RGB").save(out, format="PNG", optimize=True)
    return out.getvalue()


def _centered_in(
    draw: ImageDraw.ImageDraw, x: int, y: int, width: int, text: str, font, fill
) -> None:
    draw.text((x + (width - draw.textlength(text, font=font)) / 2, y), text, font=font, fill=fill)


def _art_panel(art: bytes, *, size: tuple[int, int]) -> Image.Image | None:
    """把插画裁成卡面主图的尺寸（居中裁切），圆角。读不了就当没有插画。"""
    width, height = size
    try:
        with Image.open(io.BytesIO(art)) as loaded:
            image = loaded.convert("RGB")
    except Exception:
        return None
    scale = max(width / image.width, height / image.height)
    resized = image.resize(
        (max(width, round(image.width * scale)), max(height, round(image.height * scale))),
        Image.Resampling.LANCZOS,
    )
    left = (resized.width - width) // 2
    top = (resized.height - height) // 2
    cropped = resized.crop((left, top, left + width, top + height))
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, width - 1, height - 1], radius=16, fill=255)
    panel = Image.new("RGBA", size, (0, 0, 0, 0))
    panel.paste(cropped, (0, 0), mask)
    return panel


# ---------------------------------------------------------------------------
# 玩法卡：/抽卡 帮助
# ---------------------------------------------------------------------------

HELP_W = 900
_HELP_PAD = 36
_HELP_CMD_W = 320
_HELP_LINE = 30
#: 玩法卡的面板比卡面的深一些，盖住背后的星星，字更清楚。
_HELP_PANEL = (14, 20, 42, 175)


def _wrap_words(
    draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, width: int
) -> list[str]:
    """按空格折行（指令和参数不从中间断开）；单个词太长才逐字折。"""
    lines: list[str] = []
    line = ""
    for word in text.split(" "):
        candidate = f"{line} {word}" if line else word
        if draw.textlength(candidate, font=font) <= width:
            line = candidate
            continue
        if line:
            lines.append(line)
        if draw.textlength(word, font=font) <= width:
            line = word
        else:
            *head, line = _wrap(draw, word, font, width)
            lines.extend(head)
    if line:
        lines.append(line)
    return lines


def _help_layout(
    draw: ImageDraw.ImageDraw,
    sections: list[tuple[str, list[tuple[str, str]]]],
) -> list[tuple[str, list[tuple[list[str], list[str]]]]]:
    """每一条拆成 (指令的几行, 说明的几行)，量好宽度再画。"""
    cmd_font, desc_font = _font(22, bold=True), _font(21)
    desc_w = HELP_W - 2 * _HELP_PAD - 48 - _HELP_CMD_W
    laid = []
    for title, items in sections:
        rows = []
        for cmd, desc in items:
            rows.append(
                (
                    _wrap_words(draw, _clean_text(cmd), cmd_font, _HELP_CMD_W - 16),
                    _wrap(draw, _clean_text(desc), desc_font, desc_w),
                )
            )
        laid.append((title, rows))
    return laid


def render_help(
    sections: list[tuple[str, list[tuple[str, str]]]],
    *,
    persona_name: str,
    facts: list[str],
) -> bytes:
    """玩法卡：一张图讲清楚图鉴怎么玩。

    ``sections`` 是 (分组标题, [(指令, 说明), ...])；``facts`` 是本群眼下的规则
    （每轮几抽、几点刷新、保底），画在顶上。
    """
    measure = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    laid = _help_layout(measure, sections)
    fact_font = _font(20)
    fact_lines = _wrap(
        measure, "  ·  ".join(_clean_text(f) for f in facts), fact_font, HELP_W - 120
    )

    header_h = 150 + _HELP_LINE * len(fact_lines)
    body_h = 0
    for _title, rows in laid:
        body_h += 62 + sum(max(len(c), len(d)) * _HELP_LINE + 12 for c, d in rows) + 18
    rarity_h = 120
    height = header_h + body_h + rarity_h + 70

    base = _night((HELP_W, height), "gacha-help").convert("RGBA")
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw = _FallbackDraw(ImageDraw.Draw(overlay))
    draw.rounded_rectangle([10, 10, HELP_W - 11, height - 11], radius=28, outline=_GOLD, width=3)
    draw.rounded_rectangle(
        [22, 22, HELP_W - 23, height - 23], radius=20, outline=(*_SILVER, 90), width=1
    )

    # 顶栏：标题、她的签名、本群眼下的规则
    title = "群友图鉴 · 怎么玩"
    _centered(draw, 46, title, _font_for(title, 44, cute=True), _SILVER, width=HELP_W)
    sign = f"—— 卡都是{_clean_text(persona_name)[:10]}画的"
    _centered(draw, 104, sign, _font_for(sign, 20, cute=True), _FAINT, width=HELP_W)
    for index, line in enumerate(fact_lines):
        _centered(draw, 140 + _HELP_LINE * index, line, fact_font, _GOLD, width=HELP_W)

    cmd_font, desc_font = _font(22, bold=True), _font(21)
    y = header_h
    for title, rows in laid:
        block_h = 62 + sum(max(len(c), len(d)) * _HELP_LINE + 12 for c, d in rows)
        draw.rounded_rectangle(
            [_HELP_PAD, y, HELP_W - _HELP_PAD, y + block_h], radius=18, fill=_HELP_PANEL
        )
        section_title = _clean_text(title)
        draw.text(
            (_HELP_PAD + 24, y + 16),
            section_title,
            font=_font_for(section_title, 26, cute=True),
            fill=_GOLD,
        )
        row_y = y + 60
        for cmd_lines, desc_lines in rows:
            for index, line in enumerate(cmd_lines):
                draw.text(
                    (_HELP_PAD + 24, row_y + _HELP_LINE * index), line, font=cmd_font, fill=_SILVER
                )
            for index, line in enumerate(desc_lines):
                draw.text(
                    (_HELP_PAD + 24 + _HELP_CMD_W, row_y + _HELP_LINE * index),
                    line,
                    font=desc_font,
                    fill=_SOFT,
                )
            row_y += max(len(cmd_lines), len(desc_lines)) * _HELP_LINE + 12
        y += block_h + 18

    # 四种卡
    chips = [
        ("R", "常驻卡", "活跃群友基础卡"),
        ("SR", "进阶卡", "主题/搭档/梗物"),
        ("SSR", "典藏卡", "主题插画与觉醒"),
        ("UR", "限量卡", "稀有限量特装"),
    ]
    chip_w = (HELP_W - 2 * _HELP_PAD - 3 * 14) // 4
    for index, (rarity, name, hint) in enumerate(chips):
        x = _HELP_PAD + index * (chip_w + 14)
        color = RARITY_COLORS[rarity]
        draw.rounded_rectangle(
            [x, y + 4, x + chip_w, y + rarity_h - 10],
            radius=16,
            fill=(*color, 40),
            outline=color,
            width=2,
        )
        _centered_in(draw, x, y + 14, chip_w, rarity, _font(26, bold=True), color)
        _centered_in(draw, x, y + 50, chip_w, name, _font(20, bold=True), _SILVER)
        _centered_in(draw, x, y + 78, chip_w, hint, _font(16), _SOFT)

    footer = "不想被画进图鉴？发 /我的卡 退出，随时可以回来"
    _centered(draw, height - 52, footer, _font(18), _FAINT, width=HELP_W)

    base = Image.alpha_composite(base, overlay)
    out = io.BytesIO()
    base.convert("RGB").save(out, format="PNG", optimize=True)
    return out.getvalue()


BATCH_NAMES = {n: f"{name}连" for n, name in enumerate("二三四五六七八九十", start=2)}


def _fit_fullcard_slot(raw_card: bytes, slot_w: int, slot_h: int) -> Image.Image:
    """Scale a full rendered card PNG cleanly into a (slot_w, slot_h) RGBA showcase slot."""
    with Image.open(io.BytesIO(raw_card)) as src:
        im = src.convert("RGBA")
        # Transparent V2 Playwright cards already include their die-cut slab, chamfer, shadow, and 2★/3★ outer halo.
        has_alpha_margin = im.getpixel((0, 0))[3] < 24 and im.getpixel((im.width - 1, im.height - 1))[3] < 24
        canvas = Image.new("RGBA", (slot_w, slot_h), (0, 0, 0, 0))
        if has_alpha_margin:
            scale = min(slot_w / max(1, im.width), slot_h / max(1, im.height))
            nw = max(1, int(round(im.width * scale)))
            nh = max(1, int(round(im.height * scale)))
            resized = im.resize((nw, nh), Image.Resampling.LANCZOS)
            canvas.alpha_composite(resized, ((slot_w - nw) // 2, (slot_h - nh) // 2))
            return canvas

        # Opaque legacy S0 / Pillow cards: fit into the inner physical slab box with rounded corners and soft shadow.
        inner_w, inner_h = slot_w - 20, slot_h - 20
        scale = min(inner_w / max(1, im.width), inner_h / max(1, im.height))
        nw = max(1, int(round(im.width * scale)))
        nh = max(1, int(round(im.height * scale)))
        resized = im.resize((nw, nh), Image.Resampling.LANCZOS)
        mask = Image.new("L", (nw, nh), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, nw - 1, nh - 1), radius=15, fill=255)
        resized.putalpha(mask)

        ox = (slot_w - nw) // 2
        oy = (slot_h - nh) // 2
        shadow = Image.new("RGBA", (slot_w, slot_h), (0, 0, 0, 0))
        ImageDraw.Draw(shadow).rounded_rectangle(
            (ox, oy + 4, ox + nw - 1, oy + nh + 3), radius=16, fill=(0, 0, 0, 145)
        )
        shadow = shadow.filter(ImageFilter.GaussianBlur(5))
        canvas.alpha_composite(shadow, (0, 0))
        canvas.alpha_composite(resized, (ox, oy))
        return canvas


def render_draw_batch(
    rows: list[tuple[Card, int]],
    remaining: int,
    load_art: Callable[[Card], bytes | None],
    *,
    shards_gained: int = 0,
    draws_exchanged: int = 0,
    shards_now: int = 0,
    card_images: dict[str, bytes] | None = None,
) -> bytes:
    """Render 2 to 10 pulls showcasing full physical card faces (up to 5 per row).

    Copies == 0 marks a maxed-3★ pull converted into an Astral Shard.
    """
    if len(rows) not in BATCH_NAMES:
        raise ValueError("expected 2 to 10 draws")
    count = len(rows)
    height_rows = 1 if count <= 5 else 2
    columns = (count + height_rows - 1) // height_rows
    slot_w, slot_h = 360, 540
    step_x, step_y = 376, 604
    width = 48 + step_x * columns
    height = 116 + step_y * height_rows

    # Rich midnight velvet collector-table backdrop
    image = Image.new("RGBA", (width, height), (10, 14, 28, 255))
    bg_draw = ImageDraw.Draw(image)
    for gy in range(height):
        t = gy / max(1, height - 1)
        # Subtle warm-indigo spotlight center curve
        lift = 1.0 - abs(t - 0.36) * 1.15
        lift = max(0.0, min(1.0, lift))
        r = int(9 + 9 * lift)
        g = int(13 + 12 * lift)
        b = int(26 + 22 * lift)
        bg_draw.line([(0, gy), (width, gy)], fill=(r, g, b, 255))
    # Champagne-gold hairline under header
    bg_draw.line([(32, 90), (width - 32, 90)], fill=(242, 200, 107, 74), width=1)

    pen = _FallbackDraw(ImageDraw.Draw(image))
    title_font = _font(38)
    title = f"{BATCH_NAMES[count]}抽"
    if columns >= 3 or shards_gained == 0:
        title = "群友图鉴  /  " + title
    pen.text((32, 24), title, font=title_font, fill=_GOLD)
    title_right = 32 + pen.textlength(title, title_font)

    shard_color = (120, 224, 255)
    summary_segs: list[tuple[str, tuple[int, int, int]]] = [
        (f"新卡 {sum(n == 1 for _, n in rows)} 张", _SILVER),
    ]
    if shards_gained > 0:
        if draws_exchanged > 0:
            ex_txt = f"已自动兑 +{draws_exchanged} 抽" if columns >= 3 else f"兑+{draws_exchanged}抽"
            sh_txt = f"星象碎片 +{shards_gained}（{ex_txt}）"
        else:
            sh_txt = f"星象碎片 +{shards_gained}"
        summary_segs.append((sh_txt, shard_color))
    summary_segs.append((f"剩余 {remaining} 抽", _SILVER))

    sep = "  ·  " if columns >= 3 else " · "
    sum_size = 28
    font = _font(sum_size)

    def _seg_widths(f: ImageFont.FreeTypeFont) -> tuple[list[float], float, float]:
        ws = [pen.textlength(t, f) - (f.size * 0.38 if t.endswith("）") else 0.0) for t, _ in summary_segs]
        sw = pen.textlength(sep, f)
        tot = sum(ws) + sw * (len(summary_segs) - 1)
        return ws, sw, tot

    while sum_size > 18:
        font = _font(sum_size)
        _, _, total_w = _seg_widths(font)
        if title_right + 24 <= width - 32 - total_w:
            break
        sum_size -= 2
    seg_ws, sep_w, total_w = _seg_widths(font)
    sx = width - 32 - total_w
    sy = 31 + (28 - sum_size) // 2
    for idx_s, (seg_txt, seg_col) in enumerate(summary_segs):
        pen.text((sx, sy), seg_txt, font=font, fill=seg_col)
        sx += seg_ws[idx_s]
        if idx_s + 1 < len(summary_segs):
            pen.text((sx, sy), sep, font=font, fill=_FAINT)
            sx += sep_w

    card_panels: dict[str, Image.Image] = {}
    provided = card_images or {}
    for index, (card, copies) in enumerate(rows):
        row, col = divmod(index, columns)
        filled = min(columns, count - row * columns)
        x = 32 + (columns - filled) * (step_x // 2) + step_x * col
        y = 104 + step_y * row

        if card.card_id not in card_panels:
            raw_card = provided.get(card.card_id)
            if not raw_card:
                raw_card = render_card(card, art=load_art(card))
            card_panels[card.card_id] = _fit_fullcard_slot(raw_card, slot_w, slot_h)

        image.alpha_composite(card_panels[card.card_id], (x, y))

        color = RARITY_COLORS.get(card.rarity, _GOLD)
        pill_box = (x + 36, y + 544, x + 324, y + 586)
        if copies == 0:
            badge = "✦ 星象碎片 +1"
            pen.rounded_rectangle(pill_box, 16, shard_color)
            badge_ink = _NIGHT_TOP
        elif copies == 1:
            badge = "✦ NEW"
            pen.rounded_rectangle(pill_box, 16, _GOLD)
            badge_ink = _NIGHT_TOP
        else:
            badge = f"持有 {copies} 张"
            pen.rounded_rectangle(pill_box, 16, (18, 28, 56), color, 2)
            badge_ink = color

        b_font = _font(24 if copies == 0 else 25)
        line = _clean_text(badge)
        bbox = b_font.getbbox(line)
        ty = y + 565 - (bbox[1] + bbox[3]) / 2
        pen.text((x + slot_w / 2 - pen.textlength(line, b_font) / 2, ty), line, font=b_font, fill=badge_ink)

    out = io.BytesIO()
    image.convert("RGB").save(out, format="JPEG", quality=91, subsampling=0, optimize=True)
    return out.getvalue()
