#!/usr/bin/env python3
"""Generate cohesive high-craft illustrated art assets for Albedo Civ (白银纪元).

Produces 24 crisp RGBA/RGB PNG assets into `mcp/civ/assets/`:
  - 3 wide era banners (banner_era1..3.png, 1040x210)
  - 7 hex terrain illustrations (terrain_*.png, 256x256)
  - 8 miniature 2.5D building emblem icons (icon_*.png, 192x192)
  - 5 resource micro-emblems (res_*.png, 64x64)
  - 1 ornate council gavel & scales crest (emblem_council.png, 180x180)

Usage:
  uv run --with resvg-py --with pillow python -m mcp.civ.art_gen
"""

from __future__ import annotations

import io
from pathlib import Path

from PIL import Image
import resvg_py

ASSETS_DIR = Path(__file__).resolve().parent / "assets"


def _bake_svg(svg: str, out_path: Path, width: int, height: int, *, rgb: bool = False) -> None:
    png_bytes = resvg_py.svg_to_bytes(svg, width=width, height=height)
    im = Image.open(io.BytesIO(png_bytes))
    if rgb:
        im = im.convert("RGB")
    else:
        im = im.convert("RGBA")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    im.save(out_path, format="PNG", optimize=True)


# ---------------------------------------------------------------------------
# 1. Three Era Panoramic Concept Banners (viewBox 1040 x 210)
# ---------------------------------------------------------------------------

BANNER_ERA1 = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1040 210">
  <defs>
    <linearGradient id="sky1" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#111832"/>
      <stop offset="55%" stop-color="#262447"/>
      <stop offset="100%" stop-color="#4e3138"/>
    </linearGradient>
    <radialGradient id="fireGlow" cx="68%" cy="82%" r="36%">
      <stop offset="0%" stop-color="#ffbb52" stop-opacity="0.72"/>
      <stop offset="45%" stop-color="#e56d32" stop-opacity="0.28"/>
      <stop offset="100%" stop-color="#261828" stop-opacity="0"/>
    </radialGradient>
    <radialGradient id="moonGlow" cx="84%" cy="28%" r="22%">
      <stop offset="0%" stop-color="#eef4ff" stop-opacity="0.62"/>
      <stop offset="45%" stop-color="#a6c4f8" stop-opacity="0.18"/>
      <stop offset="100%" stop-color="#111832" stop-opacity="0"/>
    </radialGradient>
    <linearGradient id="mtnFar" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#2c2d50"/>
      <stop offset="100%" stop-color="#1b1c32"/>
    </linearGradient>
    <linearGradient id="mtnNear" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#241e33"/>
      <stop offset="100%" stop-color="#13101d"/>
    </linearGradient>
    <linearGradient id="flame" x1="0" y1="1" x2="0" y2="0">
      <stop offset="0%" stop-color="#ff6e24"/>
      <stop offset="55%" stop-color="#ffba44"/>
      <stop offset="100%" stop-color="#fff4b8"/>
    </linearGradient>
  </defs>
  <rect width="1040" height="210" fill="url(#sky1)"/>
  <rect width="1040" height="210" fill="url(#moonGlow)"/>
  <rect width="1040" height="210" fill="url(#fireGlow)"/>
  <!-- Starfield & delicate astrolabe arcs -->
  <g fill="#eef4ff" opacity="0.75">
    <circle cx="90" cy="36" r="1.4"/><circle cx="152" cy="64" r="1.1"/><circle cx="218" cy="28" r="1.8"/>
    <circle cx="310" cy="48" r="1.2"/><circle cx="425" cy="24" r="1.6"/><circle cx="512" cy="54" r="1.1"/>
    <circle cx="595" cy="30" r="1.9"/><circle cx="670" cy="52" r="1.3"/><circle cx="748" cy="22" r="1.6"/>
    <circle cx="945" cy="42" r="1.7"/><circle cx="988" cy="76" r="1.2"/><circle cx="804" cy="68" r="1.1"/>
  </g>
  <g fill="none" stroke="#c8d8f8" stroke-opacity="0.16" stroke-width="1">
    <circle cx="872" cy="58" r="76"/><circle cx="872" cy="58" r="122" stroke-dasharray="4 6"/>
  </g>
  <!-- Crescent Silver Moon -->
  <circle cx="872" cy="58" r="24" fill="#eef5ff"/>
  <circle cx="881" cy="52" r="21" fill="#1e2240"/>
  <!-- Far mountain range -->
  <path d="M0 165 L110 102 L220 142 L345 86 L465 138 L590 92 L720 144 L860 98 L975 134 L1040 112 L1040 210 L0 210 Z" fill="url(#mtnFar)"/>
  <!-- Snow ridges -->
  <path d="M345 86 L372 104 L356 106 L342 98 L326 107 Z" fill="#c9d8f0" opacity="0.32"/>
  <path d="M590 92 L616 110 L598 112 L584 103 L570 112 Z" fill="#c9d8f0" opacity="0.28"/>
  <path d="M860 98 L882 115 L862 116 L846 108 Z" fill="#dce8ff" opacity="0.35"/>
  <!-- Pine forest silhouettes -->
  <g fill="#19192b">
    <path d="M40 170 L56 122 L72 170 Z M66 172 L84 116 L102 172 Z M96 172 L112 130 L128 172 Z"/>
    <path d="M450 174 L468 126 L486 174 Z M482 174 L498 134 L514 174 Z"/>
    <path d="M915 174 L934 120 L953 174 Z M948 176 L968 128 L988 176 Z"/>
  </g>
  <!-- Foreground hillside -->
  <path d="M0 170 Q240 142 490 168 T1040 156 L1040 210 L0 210 Z" fill="url(#mtnNear)"/>
  <!-- Tribal tents bathed in firelight -->
  <g>
    <polygon points="566,178 606,118 646,178" fill="#5e3e36" stroke="#c88d5c" stroke-width="1.5"/>
    <polygon points="606,118 646,178 614,178" fill="#8b5944"/>
    <polygon points="598,178 606,154 614,178" fill="#231618"/>
    <polygon points="754,178 788,126 822,178" fill="#4f3532" stroke="#b98055" stroke-width="1.5"/>
    <polygon points="754,178 788,126 780,178" fill="#7c523e"/>
  </g>
  <!-- Central crackling campfire -->
  <g>
    <rect x="688" y="176" width="38" height="6" rx="3" fill="#46281c" transform="rotate(-12 707 179)"/>
    <rect x="688" y="176" width="38" height="6" rx="3" fill="#5a3423" transform="rotate(14 707 179)"/>
    <path d="M707 178 C690 174 686 154 700 142 C698 152 705 152 708 134 C719 148 725 162 716 176 Z" fill="url(#flame)"/>
    <path d="M707 178 C700 174 699 162 707 152 C714 162 715 172 707 178 Z" fill="#fff8d6"/>
    <!-- Sparks rising -->
    <circle cx="702" cy="122" r="2" fill="#ffd97d"/><circle cx="716" cy="112" r="1.5" fill="#ffae42"/>
    <circle cx="694" cy="102" r="1.3" fill="#ffe69e"/><circle cx="712" cy="94" r="1.2" fill="#ffc966"/>
  </g>
  <!-- Graceful Silver Cat (Yuebai) sitting on rock watching the stars -->
  <g transform="translate(848, 126)">
    <path d="M-14 48 Q8 32 38 48 Z" fill="#171422"/>
    <path d="M12 42 C10 26 14 16 20 12 L17 4 L23 8 L28 4 L26 12 C32 16 32 28 28 42 Z" fill="#e6eeff"/>
    <path d="M12 40 C2 38 -2 30 4 24" fill="none" stroke="#dce6ff" stroke-width="3.2" stroke-linecap="round"/>
  </g>
</svg>"""

BANNER_ERA2 = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1040 210">
  <defs>
    <linearGradient id="sky2" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#0a1630"/>
      <stop offset="60%" stop-color="#17325c"/>
      <stop offset="100%" stop-color="#224c78"/>
    </linearGradient>
    <radialGradient id="beacon" cx="79%" cy="34%" r="32%">
      <stop offset="0%" stop-color="#fff0b4" stop-opacity="0.72"/>
      <stop offset="40%" stop-color="#76d4e6" stop-opacity="0.22"/>
      <stop offset="100%" stop-color="#17325c" stop-opacity="0"/>
    </radialGradient>
    <linearGradient id="sea2" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#112b4d"/>
      <stop offset="100%" stop-color="#09162b"/>
    </linearGradient>
    <linearGradient id="marble" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#d4e2f6"/>
      <stop offset="100%" stop-color="#7c98be"/>
    </linearGradient>
  </defs>
  <rect width="1040" height="210" fill="url(#sky2)"/>
  <rect width="1040" height="210" fill="url(#beacon)"/>
  <!-- Stars & constellation lines -->
  <g stroke="#92d8f0" stroke-opacity="0.24" stroke-width="1" fill="none">
    <polyline points="120,38 178,56 244,32 306,62"/>
    <circle cx="822" cy="70" r="64" stroke-dasharray="3 5"/>
  </g>
  <g fill="#f0f6ff" opacity="0.82">
    <circle cx="120" cy="38" r="2"/><circle cx="178" cy="56" r="1.5"/><circle cx="244" cy="32" r="2"/>
    <circle cx="306" cy="62" r="1.6"/><circle cx="480" cy="28" r="1.8"/><circle cx="620" cy="40" r="1.5"/>
    <circle cx="940" cy="34" r="2"/><circle cx="980" cy="64" r="1.4"/>
  </g>
  <!-- Silver Moon -->
  <circle cx="660" cy="48" r="21" fill="#eef6ff" opacity="0.92"/>
  <!-- Classical aqueduct arches -->
  <path d="M0 150 L460 150 L460 174 L0 174 Z" fill="#1b3559"/>
  <g fill="#122744">
    <path d="M30 174 A18 20 0 0 1 66 174 Z"/><path d="M90 174 A18 20 0 0 1 126 174 Z"/>
    <path d="M150 174 A18 20 0 0 1 186 174 Z"/><path d="M210 174 A18 20 0 0 1 246 174 Z"/>
    <path d="M270 174 A18 20 0 0 1 306 174 Z"/><path d="M330 174 A18 20 0 0 1 366 174 Z"/>
  </g>
  <!-- Grand Starlight Library Dome & Columns -->
  <g transform="translate(555, 72)">
    <path d="M20 62 A58 48 0 0 1 136 62 Z" fill="#2c537e" stroke="#9be2ee" stroke-width="1.5"/>
    <circle cx="78" cy="12" r="5" fill="#f5d47a"/>
    <rect x="10" y="62" width="136" height="40" fill="url(#marble)" opacity="0.88"/>
    <g fill="#183254">
      <rect x="24" y="68" width="10" height="34"/><rect x="44" y="68" width="10" height="34"/>
      <rect x="64" y="68" width="10" height="34"/><rect x="84" y="68" width="10" height="34"/>
      <rect x="104" y="68" width="10" height="34"/><rect x="124" y="68" width="10" height="34"/>
    </g>
    <rect x="4" y="58" width="148" height="6" fill="#e6c87c"/>
  </g>
  <!-- Harbor Lighthouse with radiant beam -->
  <polygon points="822,68 1040,14 1040,118" fill="#ffeaa8" opacity="0.16"/>
  <polygon points="822,68 620,24 620,96" fill="#ffeaa8" opacity="0.10"/>
  <g transform="translate(804, 48)">
    <polygon points="8,124 14,26 26,26 32,124" fill="url(#marble)"/>
    <rect x="11" y="16" width="18" height="12" fill="#ffe99c"/>
    <polygon points="8,16 20,2 32,16" fill="#d9a84e"/>
    <circle cx="20" cy="22" r="5" fill="#ffffff"/>
  </g>
  <!-- Shimmering sea & reflections -->
  <rect x="0" y="168" width="1040" height="42" fill="url(#sea2)"/>
  <g stroke="#92def0" stroke-opacity="0.38" stroke-width="2" stroke-linecap="round">
    <line x1="635" y1="178" x2="685" y2="178"/><line x1="646" y1="186" x2="676" y2="186"/>
    <line x1="802" y1="180" x2="846" y2="180"/><line x1="812" y1="190" x2="836" y2="190"/>
    <line x1="585" y1="194" x2="645" y2="194" stroke="#f5d47a" stroke-opacity="0.45"/>
  </g>
  <!-- Sailboat silhouette -->
  <g transform="translate(895, 146)">
    <path d="M0 24 L42 24 L34 31 L8 31 Z" fill="#182b47"/>
    <path d="M18 22 L18 2 L35 20 Z" fill="#dce8fa" opacity="0.85"/>
    <path d="M15 22 L15 7 L4 20 Z" fill="#b4cce8" opacity="0.72"/>
  </g>
</svg>"""

BANNER_ERA3 = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1040 210">
  <defs>
    <linearGradient id="sky3" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#101322"/>
      <stop offset="58%" stop-color="#22233b"/>
      <stop offset="100%" stop-color="#3c2f3c"/>
    </linearGradient>
    <radialGradient id="clockGlow" cx="76%" cy="44%" r="30%">
      <stop offset="0%" stop-color="#ffd578" stop-opacity="0.65"/>
      <stop offset="50%" stop-color="#d48c3c" stop-opacity="0.18"/>
      <stop offset="100%" stop-color="#101322" stop-opacity="0"/>
    </radialGradient>
    <linearGradient id="brass" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#f6d586"/>
      <stop offset="100%" stop-color="#a87634"/>
    </linearGradient>
  </defs>
  <rect width="1040" height="210" fill="url(#sky3)"/>
  <rect width="1040" height="210" fill="url(#clockGlow)"/>
  <!-- Background interlocking giant gears -->
  <g fill="none" stroke="#c89a52" stroke-opacity="0.22">
    <circle cx="885" cy="96" r="56" stroke-width="10" stroke-dasharray="14 10"/>
    <circle cx="885" cy="96" r="38" stroke-width="3"/>
    <circle cx="676" cy="116" r="42" stroke-width="8" stroke-dasharray="11 8"/>
    <circle cx="676" cy="116" r="26" stroke-width="2"/>
  </g>
  <!-- City skyline & observatory dome -->
  <g fill="#191b2e">
    <rect x="460" y="106" width="54" height="104"/><rect x="524" y="88" width="46" height="122"/>
    <path d="M590 128 A42 36 0 0 1 674 128 Z" fill="#232a45" stroke="#8eb4e6" stroke-width="1.5"/>
    <rect x="590" y="128" width="84" height="82"/>
    <line x1="632" y1="92" x2="664" y2="58" stroke="#c6dcf8" stroke-width="4" stroke-linecap="round"/>
    <rect x="860" y="114" width="60" height="96"/><rect x="930" y="96" width="56" height="114"/>
  </g>
  <!-- Warm glowing metropolis windows -->
  <g fill="#ffd478" opacity="0.72">
    <rect x="472" y="120" width="8" height="10"/><rect x="490" y="120" width="8" height="10"/>
    <rect x="536" y="104" width="8" height="12"/><rect x="552" y="104" width="8" height="12"/>
    <rect x="876" y="128" width="8" height="10"/><rect x="894" y="128" width="8" height="10"/>
    <rect x="944" y="114" width="8" height="12"/><rect x="962" y="114" width="8" height="12"/>
  </g>
  <!-- Silver Steam Clocktower -->
  <g transform="translate(744, 18)">
    <polygon points="44,0 24,42 64,42" fill="url(#brass)"/>
    <rect x="18" y="42" width="52" height="150" fill="#23263d" stroke="#d9aa56" stroke-width="2"/>
    <circle cx="44" cy="76" r="22" fill="#fff3cf" stroke="#e4b65c" stroke-width="3"/>
    <line x1="44" y1="76" x2="44" y2="61" stroke="#23263d" stroke-width="2.5" stroke-linecap="round"/>
    <line x1="44" y1="76" x2="56" y2="82" stroke="#23263d" stroke-width="2.2" stroke-linecap="round"/>
    <circle cx="44" cy="76" r="2.5" fill="#a87634"/>
  </g>
  <!-- Elevated steel viaduct & steam train -->
  <rect x="0" y="166" width="1040" height="8" fill="#444864"/>
  <g fill="#121422">
    <path d="M50 210 A28 32 0 0 1 106 210 Z"/><path d="M150 210 A28 32 0 0 1 206 210 Z"/>
    <path d="M250 210 A28 32 0 0 1 306 210 Z"/><path d="M350 210 A28 32 0 0 1 406 210 Z"/>
    <path d="M450 210 A28 32 0 0 1 506 210 Z"/><path d="M880 210 A28 32 0 0 1 936 210 Z"/>
  </g>
  <!-- Steam clouds & locomotive -->
  <g opacity="0.45" fill="#dce8ff">
    <circle cx="578" cy="138" r="14"/><circle cx="556" cy="132" r="18"/><circle cx="526" cy="128" r="13"/>
  </g>
  <g transform="translate(566, 144)">
    <rect x="0" y="8" width="58" height="14" rx="3" fill="#b8843c"/>
    <rect x="14" y="0" width="10" height="10" fill="#e6be6c"/>
    <circle cx="58" cy="14" r="4" fill="#fff2b2"/>
    <rect x="-54" y="10" width="48" height="12" rx="2" fill="#3a4468" stroke="#9ab8e4" stroke-width="1"/>
  </g>
</svg>"""


# ---------------------------------------------------------------------------
# 2. Seven Hex Terrain Illustrations (viewBox 256 x 256)
# ---------------------------------------------------------------------------

TERRAINS_SVG: dict[str, str] = {
    "plains": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256">
      <defs>
        <linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0%" stop-color="#8ec776"/><stop offset="55%" stop-color="#609b58"/><stop offset="100%" stop-color="#3c6e46"/>
        </linearGradient>
        <linearGradient id="wheat" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="#e5c868"/><stop offset="100%" stop-color="#b8923e"/>
        </linearGradient>
      </defs>
      <rect width="256" height="256" fill="url(#g)"/>
      <path d="M-10 155 Q70 112 155 148 T270 132 L270 266 L-10 266 Z" fill="#528a4f"/>
      <path d="M-10 198 Q95 162 190 196 T270 184 L270 266 L-10 266 Z" fill="#427442"/>
      <!-- Sunlit golden meadow / wheat patches -->
      <path d="M36 92 Q86 68 142 94 Q108 118 52 114 Z" fill="url(#wheat)" opacity="0.68"/>
      <path d="M138 158 Q186 142 228 164 Q194 188 142 180 Z" fill="url(#wheat)" opacity="0.62"/>
      <g stroke="#f6e49e" stroke-width="2" stroke-linecap="round" opacity="0.65">
        <line x1="64" y1="92" x2="72" y2="82"/><line x1="82" y1="96" x2="90" y2="84"/><line x1="102" y1="98" x2="110" y2="88"/>
        <line x1="164" y1="166" x2="172" y2="156"/><line x1="184" y1="168" x2="192" y2="158"/>
      </g>
      <!-- Tiny wildflowers -->
      <g fill="#fff8dc" opacity="0.85">
        <circle cx="52" cy="158" r="2.8"/><circle cx="72" cy="172" r="2.2"/><circle cx="196" cy="96" r="2.6"/>
        <circle cx="212" cy="112" r="2.2"/><circle cx="122" cy="212" r="2.5"/>
      </g>
    </svg>""",
    "forest": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256">
      <defs>
        <radialGradient id="fg" cx="45%" cy="35%" r="72%">
          <stop offset="0%" stop-color="#3c7d5c"/><stop offset="65%" stop-color="#224e3f"/><stop offset="100%" stop-color="#14322a"/>
        </radialGradient>
      </defs>
      <rect width="256" height="256" fill="url(#fg)"/>
      <!-- Dappled moonlight glade -->
      <ellipse cx="128" cy="134" rx="68" ry="44" fill="#5da678" opacity="0.24"/>
      <!-- Layered pine & silver-birch canopies -->
      <g>
        <circle cx="66" cy="72" r="34" fill="#183d30"/><circle cx="62" cy="66" r="28" fill="#2b644b"/><circle cx="56" cy="58" r="14" fill="#569c72" opacity="0.65"/>
        <circle cx="176" cy="68" r="36" fill="#16382c"/><circle cx="172" cy="62" r="29" fill="#2e6a50"/><circle cx="164" cy="54" r="15" fill="#6ab084" opacity="0.58"/>
        <circle cx="122" cy="54" r="28" fill="#235642"/><circle cx="118" cy="48" r="14" fill="#72ba8c" opacity="0.55"/>
        <circle cx="54" cy="154" r="36" fill="#15352a"/><circle cx="50" cy="148" r="28" fill="#2a624a"/><circle cx="44" cy="140" r="14" fill="#5aa074" opacity="0.6"/>
        <circle cx="198" cy="158" r="38" fill="#16362b"/><circle cx="192" cy="150" r="30" fill="#2d684f"/><circle cx="186" cy="142" r="15" fill="#63ab7e" opacity="0.58"/>
        <circle cx="126" cy="196" r="34" fill="#183c30"/><circle cx="122" cy="190" r="26" fill="#327256"/><circle cx="114" cy="182" r="12" fill="#7cc496" opacity="0.52"/>
      </g>
      <!-- Tiny silver fireflies -->
      <g fill="#e6fff2" opacity="0.8">
        <circle cx="118" cy="118" r="2.2"/><circle cx="144" cy="134" r="2.8"/><circle cx="96" cy="148" r="1.8"/>
      </g>
    </svg>""",
    "river": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256">
      <defs>
        <linearGradient id="bank" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0%" stop-color="#5c9466"/><stop offset="100%" stop-color="#2e5c4a"/>
        </linearGradient>
        <linearGradient id="water" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0%" stop-color="#60b6e8"/><stop offset="50%" stop-color="#2e78b8"/><stop offset="100%" stop-color="#1b4d82"/>
        </linearGradient>
      </defs>
      <rect width="256" height="256" fill="url(#bank)"/>
      <!-- Sandy riverbank glow -->
      <path d="M168 -12 C110 48 206 112 126 178 C84 214 96 244 86 270" fill="none" stroke="#9ec49c" stroke-width="84" stroke-linecap="round"/>
      <!-- Winding silver-blue river -->
      <path d="M168 -12 C110 48 206 112 126 178 C84 214 96 244 86 270" fill="none" stroke="url(#water)" stroke-width="64" stroke-linecap="round"/>
      <!-- Shimmering water ripples -->
      <g fill="none" stroke="#d4f2ff" stroke-width="2.5" stroke-linecap="round" opacity="0.72">
        <path d="M150 28 Q160 36 146 46"/><path d="M158 92 Q172 108 156 122"/>
        <path d="M128 156 Q116 168 124 182"/><path d="M98 208 Q106 220 96 232"/>
      </g>
      <!-- Mossy stones & reeds -->
      <g fill="#264d3b">
        <circle cx="48" cy="76" r="14"/><circle cx="62" cy="86" r="10"/>
        <circle cx="208" cy="176" r="16"/><circle cx="192" cy="190" r="11"/>
      </g>
    </svg>""",
    "mountain": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256">
      <defs>
        <linearGradient id="mbg" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="#5e647c"/><stop offset="100%" stop-color="#303244"/>
        </linearGradient>
        <linearGradient id="rockL" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0%" stop-color="#9ca4be"/><stop offset="100%" stop-color="#5a5f78"/>
        </linearGradient>
        <linearGradient id="rockR" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0%" stop-color="#52566e"/><stop offset="100%" stop-color="#2c2e40"/>
        </linearGradient>
      </defs>
      <rect width="256" height="256" fill="url(#mbg)"/>
      <!-- Back peak -->
      <polygon points="184,38 112,180 252,180" fill="url(#rockR)"/>
      <polygon points="184,38 112,180 184,180" fill="url(#rockL)"/>
      <polygon points="184,38 164,76 184,68 202,78" fill="#eef4ff"/>
      <!-- Main central peak -->
      <polygon points="118,52 24,224 218,224" fill="url(#rockR)"/>
      <polygon points="118,52 24,224 122,224" fill="url(#rockL)"/>
      <polygon points="118,52 90,104 114,94 126,106 146,102" fill="#f4f8ff"/>
      <!-- Shimmering bronze/gold ore veins -->
      <g stroke="#f4c464" stroke-width="3" stroke-linecap="round" opacity="0.88">
        <polyline points="68,174 82,162 96,172" fill="none"/>
        <polyline points="148,186 164,174 176,184" fill="none"/>
      </g>
      <g fill="#ffe7a8">
        <polygon points="78,196 86,188 94,196 86,204"/>
        <polygon points="168,154 175,148 182,154 175,160"/>
      </g>
    </svg>""",
    "ruins": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256">
      <defs>
        <radialGradient id="rbg" cx="50%" cy="50%" r="70%">
          <stop offset="0%" stop-color="#6c528c"/><stop offset="65%" stop-color="#44345c"/><stop offset="100%" stop-color="#281e3a"/>
        </radialGradient>
        <radialGradient id="runeGlow" cx="50%" cy="54%" r="36%">
          <stop offset="0%" stop-color="#df9eff" stop-opacity="0.72"/>
          <stop offset="100%" stop-color="#6c528c" stop-opacity="0"/>
        </radialGradient>
      </defs>
      <rect width="256" height="256" fill="url(#rbg)"/>
      <rect width="256" height="256" fill="url(#runeGlow)"/>
      <!-- Glowing star-rune observatory floor -->
      <g fill="none" stroke="#e4b4ff" stroke-opacity="0.75" stroke-width="2">
        <circle cx="128" cy="140" r="54"/><circle cx="128" cy="140" r="36" stroke-dasharray="6 5"/>
        <polygon points="128,90 166,162 90,162" stroke-opacity="0.55"/>
        <polygon points="128,190 90,118 166,118" stroke-opacity="0.55"/>
      </g>
      <!-- Broken ancient stone pillars -->
      <g fill="#b8b0cc" stroke="#4a4060" stroke-width="2">
        <path d="M52 64 L76 64 L76 168 L52 168 Z"/>
        <polygon points="52,64 62,52 76,64" fill="#d8d2ea"/>
        <path d="M180 86 L204 86 L204 172 L180 172 Z"/>
        <polygon points="180,86 196,74 204,86" fill="#d8d2ea"/>
      </g>
      <!-- Mossy vines -->
      <path d="M54 96 Q74 114 60 142" fill="none" stroke="#5ca46e" stroke-width="4" stroke-linecap="round"/>
      <path d="M182 114 Q202 132 188 158" fill="none" stroke="#5ca46e" stroke-width="4" stroke-linecap="round"/>
    </svg>""",
    "spring": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256">
      <defs>
        <radialGradient id="sbg" cx="50%" cy="50%" r="65%">
          <stop offset="0%" stop-color="#9cf2f0"/><stop offset="42%" stop-color="#3ea6b2"/><stop offset="76%" stop-color="#225e6e"/><stop offset="100%" stop-color="#183e4a"/>
        </radialGradient>
      </defs>
      <rect width="256" height="256" fill="url(#sbg)"/>
      <!-- Smooth shoreline rocks -->
      <g fill="#4c6e78" opacity="0.82">
        <ellipse cx="48" cy="72" rx="28" ry="18"/><ellipse cx="206" cy="78" rx="30" ry="20"/>
        <ellipse cx="52" cy="196" rx="32" ry="20"/><ellipse cx="204" cy="192" rx="28" ry="18"/>
      </g>
      <!-- Luminous moonlight ripples -->
      <g fill="none" stroke="#eaffff" stroke-opacity="0.72" stroke-width="2.5">
        <ellipse cx="128" cy="128" rx="28" ry="20"/>
        <ellipse cx="128" cy="128" rx="52" ry="38" stroke-opacity="0.5"/>
        <ellipse cx="128" cy="128" rx="76" ry="56" stroke-opacity="0.28"/>
      </g>
      <!-- Floating silver-white blossoms & sparkles -->
      <g fill="#ffffff" opacity="0.92">
        <circle cx="94" cy="96" r="4"/><circle cx="164" cy="108" r="3.5"/><circle cx="144" cy="162" r="4"/>
        <circle cx="112" cy="148" r="2.8"/><circle cx="128" cy="128" r="6"/>
      </g>
    </svg>""",
    "fog": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256">
      <defs>
        <radialGradient id="fogbg" cx="50%" cy="45%" r="72%">
          <stop offset="0%" stop-color="#2a3556"/><stop offset="68%" stop-color="#192138"/><stop offset="100%" stop-color="#101526"/>
        </radialGradient>
      </defs>
      <rect width="256" height="256" fill="url(#fogbg)"/>
      <!-- Swirling soft mist clouds -->
      <g fill="#7c96c8" opacity="0.16">
        <ellipse cx="86" cy="92" rx="64" ry="34"/><ellipse cx="172" cy="162" rx="70" ry="36"/>
        <ellipse cx="132" cy="126" rx="54" ry="26"/>
      </g>
      <!-- Antique golden astrolabe watermark -->
      <g fill="none" stroke="#d9b46c" stroke-opacity="0.28" stroke-width="1.5">
        <circle cx="128" cy="128" r="66" stroke-dasharray="5 6"/>
        <circle cx="128" cy="128" r="42"/>
        <line x1="50" y1="128" x2="206" y2="128"/><line x1="128" y1="50" x2="128" y2="206"/>
      </g>
      <g fill="#dce8ff" opacity="0.55">
        <circle cx="72" cy="64" r="2"/><circle cx="188" cy="76" r="1.8"/><circle cx="184" cy="186" r="2.2"/><circle cx="68" cy="182" r="1.6"/>
      </g>
    </svg>""",
}


# ---------------------------------------------------------------------------
# 3. Eight 2.5D Miniature Building Emblem Icons (viewBox 192 x 192)
# ---------------------------------------------------------------------------

def _icon_frame(accent_top: str, accent_bot: str, inner_svg: str) -> str:
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 192 192">
      <defs>
        <radialGradient id="ib" cx="50%" cy="35%" r="65%">
          <stop offset="0%" stop-color="#263458"/><stop offset="72%" stop-color="#131b32"/><stop offset="100%" stop-color="#0b1020"/>
        </radialGradient>
        <linearGradient id="rim" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0%" stop-color="{accent_top}"/><stop offset="100%" stop-color="{accent_bot}"/>
        </linearGradient>
      </defs>
      <circle cx="96" cy="96" r="90" fill="url(#ib)" stroke="url(#rim)" stroke-width="7"/>
      <circle cx="96" cy="96" r="81" fill="none" stroke="#ffffff" stroke-opacity="0.18" stroke-width="1.5"/>
      {inner_svg}
    </svg>"""


ICONS_SVG: dict[str, str] = {
    "capital": _icon_frame(
        "#fff2b8",
        "#d89b38",
        """
        <radialGradient id="cg" cx="50%" cy="62%" r="42%">
          <stop offset="0%" stop-color="#ffd978" stop-opacity="0.55"/><stop offset="100%" stop-color="#ffd978" stop-opacity="0"/>
        </radialGradient>
        <circle cx="96" cy="108" r="64" fill="url(#cg)"/>
        <!-- Silver citadel spire -->
        <polygon points="96,26 78,66 114,66" fill="#e6f0ff"/>
        <rect x="74" y="66" width="44" height="68" fill="#c8d8f4"/>
        <rect x="96" y="66" width="22" height="68" fill="#92aacf"/>
        <!-- Side turrets -->
        <rect x="52" y="88" width="22" height="46" fill="#a8bce0"/>
        <polygon points="63,68 48,88 78,88" fill="#f2c464"/>
        <rect x="118" y="88" width="22" height="46" fill="#7c94bc"/>
        <polygon points="129,68 114,88 144,88" fill="#d9a042"/>
        <!-- Glowing hearth arch & crescent -->
        <path d="M84 134 L84 112 A12 12 0 0 1 108 112 L108 134 Z" fill="#ffba44"/>
        <path d="M90 134 L90 118 A6 6 0 0 1 102 118 L102 134 Z" fill="#fff6cc"/>
        <rect x="44" y="132" width="104" height="12" rx="4" fill="#e6b85c"/>
        <circle cx="96" cy="46" r="7" fill="#ffe694"/>
        """,
    ),
    "housing": _icon_frame(
        "#ffd8a8",
        "#c97c42",
        """
        <!-- Cozy cottages cluster -->
        <rect x="46" y="128" width="100" height="10" rx="5" fill="#46724c"/>
        <!-- Back cottage -->
        <rect x="94" y="78" width="44" height="50" fill="#d8cbb8"/>
        <polygon points="86,80 116,52 146,80" fill="#c45c44"/>
        <rect x="108" y="94" width="14" height="14" rx="2" fill="#ffd972"/>
        <!-- Front main cottage -->
        <rect x="52" y="86" width="56" height="44" fill="#ece2d2"/>
        <polygon points="44,88 80,56 116,88" fill="#d86c48"/>
        <rect x="88" y="54" width="10" height="18" fill="#8b6e60"/>
        <circle cx="94" cy="44" r="6" fill="#dce8ff" opacity="0.55"/>
        <circle cx="101" cy="35" r="8" fill="#dce8ff" opacity="0.38"/>
        <rect x="64" y="98" width="14" height="14" rx="2" fill="#ffe27a"/>
        <path d="M86 130 L86 108 A7 7 0 0 1 100 108 L100 130 Z" fill="#7c4e36"/>
        """,
    ),
    "food": _icon_frame(
        "#b4f2a6",
        "#489c56",
        """
        <!-- Green hill & windmill -->
        <path d="M36 138 Q96 104 156 138 Z" fill="#5aa858"/>
        <polygon points="82,132 90,74 106,74 114,132" fill="#e8dbc4"/>
        <path d="M88 74 A10 10 0 0 1 108 74 Z" fill="#c46644"/>
        <!-- Windmill sails -->
        <g stroke="#fff2d0" stroke-width="5" stroke-linecap="round">
          <line x1="98" y1="76" x2="62" y2="46"/><line x1="98" y1="76" x2="134" y2="106"/>
          <line x1="98" y1="76" x2="128" y2="42"/><line x1="98" y1="76" x2="68" y2="110"/>
        </g>
        <circle cx="98" cy="76" r="6" fill="#f4c454"/>
        <!-- Golden wheat sheaves -->
        <g fill="#f6cf62">
          <ellipse cx="56" cy="118" rx="6" ry="12" transform="rotate(-24 56 118)"/>
          <ellipse cx="64" cy="124" rx="6" ry="12" transform="rotate(-12 64 124)"/>
          <ellipse cx="138" cy="118" rx="6" ry="12" transform="rotate(24 138 118)"/>
          <ellipse cx="130" cy="124" rx="6" ry="12" transform="rotate(12 130 124)"/>
        </g>
        """,
    ),
    "industry": _icon_frame(
        "#f6b47e",
        "#b85c34",
        """
        <!-- Brass gear & foundry furnace -->
        <circle cx="118" cy="74" r="24" fill="none" stroke="#e4aa54" stroke-width="10" stroke-dasharray="10 6"/>
        <circle cx="118" cy="74" r="10" fill="#18223a" stroke="#f6ce7a" stroke-width="3"/>
        <rect x="46" y="74" width="66" height="58" rx="4" fill="#6e5a56" stroke="#d49662" stroke-width="2"/>
        <rect x="56" y="42" width="16" height="34" fill="#524444"/>
        <circle cx="64" cy="34" r="8" fill="#cfd8ea" opacity="0.55"/>
        <circle cx="75" cy="28" r="10" fill="#cfd8ea" opacity="0.35"/>
        <!-- Glowing furnace mouth & anvil -->
        <path d="M64 132 L64 106 A15 15 0 0 1 94 106 L94 132 Z" fill="#ff7828"/>
        <path d="M70 132 L70 112 A9 9 0 0 1 88 112 L88 132 Z" fill="#ffe68a"/>
        <path d="M98 124 L148 124 L140 136 L108 136 Z" fill="#b4bccf"/>
        """,
    ),
    "science": _icon_frame(
        "#a8e2ff",
        "#3e86d8",
        """
        <!-- Ornate brass armillary sphere & starlight core -->
        <radialGradient id="sg" cx="50%" cy="46%" r="36%">
          <stop offset="0%" stop-color="#8ae2ff" stop-opacity="0.8"/><stop offset="100%" stop-color="#3e86d8" stop-opacity="0"/>
        </radialGradient>
        <circle cx="96" cy="88" r="54" fill="url(#sg)"/>
        <g fill="none" stroke="#f2c86e" stroke-width="4.5">
          <circle cx="96" cy="88" r="42"/>
          <ellipse cx="96" cy="88" rx="42" ry="18" transform="rotate(-28 96 88)"/>
          <ellipse cx="96" cy="88" rx="42" ry="18" transform="rotate(28 96 88)"/>
        </g>
        <circle cx="96" cy="88" r="11" fill="#e6f8ff"/>
        <circle cx="96" cy="88" r="16" fill="none" stroke="#78d4ff" stroke-width="2.5"/>
        <!-- Pedestal -->
        <rect x="92" y="128" width="8" height="16" fill="#d8a248"/>
        <path d="M68 148 L124 148 L116 138 L76 138 Z" fill="#e8be66"/>
        """,
    ),
    "culture": _icon_frame(
        "#eec4ff",
        "#9c5ad8",
        """
        <!-- Moonlit Marble Cat Statue (Yuebai motif) -->
        <circle cx="96" cy="84" r="44" fill="#d6a4ff" opacity="0.22"/>
        <!-- Crescent moon behind cat -->
        <circle cx="96" cy="76" r="34" fill="#f4e6ff" opacity="0.85"/>
        <circle cx="106" cy="70" r="29" fill="#1b2442"/>
        <!-- Graceful white cat statue -->
        <path d="M74 134 C72 108 78 88 86 78 L80 60 L92 70 L100 70 L112 60 L106 78 C114 88 120 108 118 134 Z" fill="#f4f7ff"/>
        <!-- Eyes & collar gem -->
        <circle cx="88" cy="84" r="2.4" fill="#4672d4"/><circle cx="104" cy="84" r="2.4" fill="#4672d4"/>
        <circle cx="96" cy="100" r="4.5" fill="#f6c85e"/>
        <!-- Marble pedestal -->
        <rect x="62" y="132" width="68" height="12" rx="4" fill="#d4b2f4"/>
        """,
    ),
    "commerce": _icon_frame(
        "#ffec9e",
        "#d49028",
        """
        <!-- Grand Bazaar striped tent & golden coins -->
        <rect x="52" y="88" width="88" height="44" fill="#4a3852"/>
        <polygon points="40,90 96,46 152,90" fill="#d84e4e"/>
        <polygon points="62,90 96,46 130,90" fill="#f6d268"/>
        <polygon points="82,90 96,46 110,90" fill="#d84e4e"/>
        <rect x="58" y="90" width="8" height="42" fill="#e8c26e"/>
        <rect x="126" y="90" width="8" height="42" fill="#e8c26e"/>
        <!-- Golden coin pile -->
        <g fill="#ffd452" stroke="#b6781c" stroke-width="2">
          <ellipse cx="82" cy="134" rx="16" ry="7"/><ellipse cx="82" cy="126" rx="16" ry="7"/>
          <ellipse cx="110" cy="136" rx="16" ry="7"/><ellipse cx="110" cy="128" rx="16" ry="7"/>
          <ellipse cx="96" cy="118" rx="14" ry="6"/>
        </g>
        """,
    ),
    "infra": _icon_frame(
        "#b6dcff",
        "#5c86b8",
        """
        <!-- Viaduct & brass steam locomotive -->
        <rect x="34" y="120" width="124" height="10" fill="#8ea4c8"/>
        <path d="M48 148 A18 18 0 0 1 84 148 Z M108 148 A18 18 0 0 1 144 148 Z" fill="#465878"/>
        <!-- Steam puffs -->
        <circle cx="116" cy="54" r="10" fill="#e4f0ff" opacity="0.65"/>
        <circle cx="96" cy="46" r="13" fill="#e4f0ff" opacity="0.45"/>
        <!-- Locomotive body -->
        <rect x="50" y="76" width="82" height="36" rx="6" fill="#4e6288" stroke="#e4bc68" stroke-width="3"/>
        <rect x="50" y="64" width="30" height="48" rx="4" fill="#c8923e"/>
        <rect x="110" y="60" width="14" height="18" fill="#e4bc68"/>
        <circle cx="132" cy="94" r="7" fill="#fff2aa"/>
        <!-- Wheels -->
        <g fill="#f0c462" stroke="#222a3e" stroke-width="3">
          <circle cx="66" cy="116" r="10"/><circle cx="96" cy="116" r="10"/><circle cx="122" cy="116" r="8"/>
        </g>
        """,
    ),
}


# ---------------------------------------------------------------------------
# 4. Five Resource Micro-Emblems (64x64) + Ornate Council Crest (180x180)
# ---------------------------------------------------------------------------

RESOURCES_SVG: dict[str, str] = {
    "food": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
      <circle cx="32" cy="32" r="29" fill="#1d3828" stroke="#76d884" stroke-width="3"/>
      <path d="M32 50 L32 16" stroke="#f6d468" stroke-width="3.2" stroke-linecap="round"/>
      <g fill="#f6d468">
        <ellipse cx="25" cy="24" rx="5" ry="3" transform="rotate(-35 25 24)"/>
        <ellipse cx="39" cy="24" rx="5" ry="3" transform="rotate(35 39 24)"/>
        <ellipse cx="24" cy="34" rx="5.5" ry="3.2" transform="rotate(-35 24 34)"/>
        <ellipse cx="40" cy="34" rx="5.5" ry="3.2" transform="rotate(35 40 34)"/>
        <ellipse cx="32" cy="16" rx="3.5" ry="5.5"/>
      </g>
    </svg>""",
    "materials": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
      <circle cx="32" cy="32" r="29" fill="#3a2820" stroke="#e4965c" stroke-width="3"/>
      <polygon points="18,42 32,20 46,42" fill="#b4bac8" stroke="#52586a" stroke-width="2"/>
      <polygon points="24,44 38,26 50,44" fill="#8c94a8"/>
      <rect x="16" y="38" width="32" height="9" rx="4" fill="#c87c44" stroke="#66381c" stroke-width="2"/>
    </svg>""",
    "science": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
      <circle cx="32" cy="32" r="29" fill="#162c48" stroke="#6cc2fa" stroke-width="3"/>
      <g fill="none" stroke="#96e0ff" stroke-width="2.4">
        <ellipse cx="32" cy="32" rx="18" ry="8" transform="rotate(-35 32 32)"/>
        <ellipse cx="32" cy="32" rx="18" ry="8" transform="rotate(35 32 32)"/>
      </g>
      <circle cx="32" cy="32" r="6" fill="#eef9ff"/>
    </svg>""",
    "culture": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
      <circle cx="32" cy="32" r="29" fill="#2e1d44" stroke="#d492f8" stroke-width="3"/>
      <circle cx="32" cy="32" r="14" fill="#f2dcff"/>
      <circle cx="37" cy="29" r="12" fill="#2e1d44"/>
      <polygon points="39,20 41,25 46,27 41,29 39,34 37,29 32,27 37,25" fill="#ffe48a"/>
    </svg>""",
    "wealth": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
      <circle cx="32" cy="32" r="29" fill="#3a2f16" stroke="#f6cf5c" stroke-width="3"/>
      <g fill="#ffd864" stroke="#a6721a" stroke-width="2">
        <ellipse cx="32" cy="42" rx="15" ry="6"/>
        <ellipse cx="32" cy="34" rx="15" ry="6"/>
        <ellipse cx="32" cy="26" rx="15" ry="6"/>
      </g>
      <polygon points="32,14 34,19 39,21 34,23 32,28 30,23 25,21 30,19" fill="#fff8d2"/>
    </svg>""",
}

EMBLEM_COUNCIL_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 180 180">
  <defs>
    <radialGradient id="eb" cx="50%" cy="40%" r="65%">
      <stop offset="0%" stop-color="#2b3a66"/><stop offset="70%" stop-color="#151d38"/><stop offset="100%" stop-color="#0d1224"/>
    </radialGradient>
    <linearGradient id="gold" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#fff0b4"/><stop offset="50%" stop-color="#e8b852"/><stop offset="100%" stop-color="#a87424"/>
    </linearGradient>
  </defs>
  <circle cx="90" cy="90" r="84" fill="url(#eb)" stroke="url(#gold)" stroke-width="5"/>
  <circle cx="90" cy="90" r="75" fill="none" stroke="#f6d88a" stroke-opacity="0.35" stroke-width="1.5" stroke-dasharray="4 4"/>
  <!-- Silver cat-ear moon crest at top -->
  <path d="M74 44 L78 28 L86 38 L94 38 L102 28 L106 44 Z" fill="#e8f0ff"/>
  <!-- Golden balance scales -->
  <rect x="86" y="44" width="8" height="86" rx="3" fill="url(#gold)"/>
  <path d="M62 134 L118 134 L110 124 L70 124 Z" fill="url(#gold)"/>
  <line x1="42" y1="62" x2="138" y2="62" stroke="url(#gold)" stroke-width="5" stroke-linecap="round"/>
  <!-- Left & Right scale pans -->
  <line x1="48" y1="64" x2="36" y2="96" stroke="#f2cf7e" stroke-width="2"/>
  <line x1="48" y1="64" x2="60" y2="96" stroke="#f2cf7e" stroke-width="2"/>
  <path d="M32 96 A16 12 0 0 0 64 96 Z" fill="url(#gold)"/>
  <line x1="132" y1="64" x2="120" y2="96" stroke="#f2cf7e" stroke-width="2"/>
  <line x1="132" y1="64" x2="144" y2="96" stroke="#f2cf7e" stroke-width="2"/>
  <path d="M116 96 A16 12 0 0 0 148 96 Z" fill="url(#gold)"/>
  <!-- Center star -->
  <circle cx="90" cy="62" r="7" fill="#fff6cc" stroke="#b67d24" stroke-width="2"/>
</svg>"""


def generate_all(out_dir: Path = ASSETS_DIR) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []

    for name, svg in (
        ("banner_era1.png", BANNER_ERA1),
        ("banner_era2.png", BANNER_ERA2),
        ("banner_era3.png", BANNER_ERA3),
    ):
        p = out_dir / name
        _bake_svg(svg, p, 1040, 210, rgb=True)
        written.append(p)

    for key, svg in TERRAINS_SVG.items():
        p = out_dir / f"terrain_{key}.png"
        _bake_svg(svg, p, 256, 256, rgb=True)
        written.append(p)

    for key, svg in ICONS_SVG.items():
        p = out_dir / f"icon_{key}.png"
        _bake_svg(svg, p, 192, 192, rgb=False)
        written.append(p)

    for key, svg in RESOURCES_SVG.items():
        p = out_dir / f"res_{key}.png"
        _bake_svg(svg, p, 64, 64, rgb=False)
        written.append(p)

    p_council = out_dir / "emblem_council.png"
    _bake_svg(EMBLEM_COUNCIL_SVG, p_council, 180, 180, rgb=False)
    written.append(p_council)
    return written


if __name__ == "__main__":
    paths = generate_all()
    print(f"Baked {len(paths)} art assets into {ASSETS_DIR}")
