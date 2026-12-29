"""2027 元旦限定活动卡组《2027 初晓星历 · 月白的跨年夜》完整定义与 SP→SSP 进阶引擎。

设计要点（严格区隔于即将到来的新春/春节卡组）：
- 视觉语言：冬夜星穹蓝 × 冰霜铂银 × 香槟金烟火 × 2027 第一缕玫瑰金初晓（无红灯笼、无春联、无篆印）
- 卡池机制：
  1. `pool_share = 0.80`：在开放期间精准占据开放大池 80% 出率，其余卡组按基础权重平分剩下 20%；
  2. 限时开放至 `2027-01-05 00:00:00+08:00`（`expires_at = 2027-01-04T16:00:00+00:00`），到期自动封箱；
  3. 13 张章节串联故事卡（5R / 3SR / 3SSR / 2UR），按序串联出月白的完整 2027 跨年夜小故事，满足 60/30/8/2 基础概率；
  4. 首抽必得抽卡人自己的 2027 元旦专属 `SP` 卡（基础展示头像、可升星、不可赠送/交换、他人绝不会抽到）；
  5. 专属 `SP` 卡升至满星 3★ 后自动原地进阶为 `SSP`，并触发 2027 元旦主题插画绘制（有立绘优先立绘，其次头像参考）。
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .curator import (
    KIND_DECK_ART,
    generate_checked_image,
    resolve_card_art_refs,
)
from .members import Member, bare_qq_uid, clean_display_name, recent_lines
from .renderer.bespoke import resolve_art_canvas
from .store import (
    DECK_KIND_THEMED,
    DECK_STATUS_OPEN,
    KIND_MEMBER,
    KIND_MOMENT,
    KIND_PERSONAL_SP,
    KIND_SPECIAL,
    Card,
    Deck,
)
from .writer import _first_object, build_image_prompt_v2

log = logging.getLogger("gacha-mcp")

NY2027_SLUG = "2027-newyear"
NY2027_NAME = "2027 初晓星历"
NY2027_SUBTITLE = "月白的 2027 跨年夜 · 13 章故事与元旦专属 SP"
NY2027_THEME = "2027 元旦跨年倒计时、冬夜星光、香槟烟火与新年第一缕初晓"
#: 2027-01-05 00:00:00+08:00（1 月 5 号零点整自动封箱）
NY2027_EXPIRES_AT = "2027-01-04T16:00:00+00:00"
NY2027_POOL_SHARE = 0.80
NY2027_SP_DUP_RATE = 0.14

NY2027_ART_STYLE = (
    "精致日系新海诚风冬夜跨年与新年初晓插画，午夜深蓝星空、冰霜银辉、香槟金倒计时烟花、"
    "微雪天台与元旦第一缕玫瑰金晨光，通透电影级光影与细腻笔触，现代都市跨年浪漫氛围，"
    "横幅收藏卡主图（严禁出现红灯笼、春联、福字、鞭炮、中国结、红包或春节元素）"
)

NY2027_STORY_SUMMARY = (
    "《零点星历：月白的 2027 跨年夜》\n"
    "2026 年 12 月 31 日 23:05，服务器窗外飘起细雪，月白翻到旧日历的最后一页，"
    "决定在零点前为群里这一年的微光做一只「2027 时间胶囊」。"
    "她备好热可可与香槟苹果气泡杯、把慢了 0.8 秒的 NTP 授时表拨正、将一年的回忆打上银色归档签，"
    "披上冬大衣登上微雪天台，系好十枚冰蓝愿望星签。"
    "23:59:50，全频道瞬间安静又一起刷屏倒数；随着 00:00:00 跨年钟鸣与漫天香槟金烟花炸开，"
    "她在凌晨两点写下 2027 新计划，最后守到 06:58 的第一缕玫瑰金初晓，"
    "将烫金的「2027 · JAN 01」新历首页递到每一位群友手中。"
)

# 2027 元旦专属实体卡样式（星穹午夜蓝 × 冰霜铂银 × 香槟金 × 初晓玫瑰琥珀，彻底区别于朱红国风新春卡组）
NY2027_STYLE_CONFIG: dict[str, Any] = {
    "bespoke": True,
    "palette_key": "ny2027_dawn_almanac",
    "style_name": "初晓星历·2027",
    "badge": "2027 初晓星历",
    "is_light": False,
    "bg_primary": "#0a1530",
    "bg_secondary": "#182b56",
    "accent": "#f6dfb0",
    "accent_secondary": "#ff9e7d",
    "frame_material": "brushed_titanium",
    "texture": "linen",
    "emblem": "✧",
    "swatch": "linear-gradient(135deg, #0a1530 0%, #1d3668 55%, #f6dfb0 86%, #ff9e7d 100%)",
    "swatch_fg": "#ffffff",
    "art_style": NY2027_ART_STYLE,
    "art_aspect": "landscape_3_2",
}

NY2027_HTML_TEMPLATE = """
<div class="ny-wrap">
  <div class="ny-hdr">
    <div class="ny-hdr-l">
      <div class="ny-date-row">
        <span class="ny-cal-pill">2027 · JAN 01</span>
        <span class="ny-deck-nm">{{deck_badge}}</span>
      </div>
      <div class="ny-meta-row">{{card_label}} · {{seq_text}} {{stars_html}}</div>
    </div>
    <div class="ny-rar-badge">{{rarity_label}}</div>
  </div>

  <div class="ny-stage">
    <div class="ny-stage-ring" aria-hidden="true"></div>
    <div class="ny-art-box">{{hero_html}}</div>
    <div class="ny-ch-pill">{{chapter_badge}}</div>
  </div>

  <div class="ny-plate">
    <div class="ny-title-row">
      <div class="ny-name">{{display_name}}</div>
      {{subtitle_html}}
    </div>
    {{quote_html}}
    {{tags_html}}
    <div class="ny-skill">
      <div class="ny-skill-hd"><span class="ny-s-dot">✧</span>{{skill_name}}</div>
      <div class="ny-skill-tx clamp-3">{{skill_text}}</div>
    </div>
  </div>

  <div class="ny-foot">{{whispers_html}}</div>
</div>
{{serial_rim_html}}
"""

NY2027_CUSTOM_CSS = """
.card-slab {
  background:
    linear-gradient(142deg, #1d2d4e 0%, #7d9ec9 20%, #f8f2e2 42%, #d8b56c 64%, #7a94bd 84%, #15213b 100%);
}
.card-inner {
  background:
    radial-gradient(circle at 18% 12%, rgba(168, 224, 255, 0.20), transparent 40%),
    radial-gradient(circle at 84% 20%, rgba(246, 223, 176, 0.16), transparent 42%),
    radial-gradient(ellipse at 50% 96%, rgba(255, 158, 125, 0.24), transparent 52%),
    linear-gradient(170deg, #081228 0%, #102145 50%, #1d274d 82%, #24213e 100%);
  border: 1.5px solid rgba(246, 223, 176, 0.44);
  box-shadow: inset 0 0 0 1px rgba(185, 230, 255, 0.14);
}
.ny-wrap {
  flex: 1 1 auto; min-height: 0;
  display: flex; flex-direction: column;
  padding: 13px 16px 8px;
  gap: 8px;
}
.ny-hdr {
  flex: 0 0 auto;
  display: flex; justify-content: space-between; align-items: center; gap: 8px;
}
.ny-hdr-l { display: flex; flex-direction: column; gap: 3px; min-width: 0; }
.ny-date-row { display: flex; align-items: center; gap: 7px; }
.ny-cal-pill {
  font-size: 10.5px; font-weight: 900; letter-spacing: 0.9px;
  padding: 2px 7px; border-radius: 5px;
  background: linear-gradient(135deg, rgba(185, 236, 255, 0.22), rgba(246, 223, 176, 0.22));
  color: #fff6e0; border: 1px solid rgba(246, 223, 176, 0.52);
  font-variant-numeric: tabular-nums;
}
.ny-deck-nm {
  font-size: 13.5px; font-weight: 800; color: #f6dfb0; letter-spacing: 0.8px;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.ny-meta-row {
  font-size: 11.5px; color: #b5cbe8; display: flex; align-items: center; gap: 6px;
}
.ny-rar-badge {
  flex: 0 0 auto;
  padding: 4px 12px; border-radius: 999px;
  font-size: 14px; font-weight: 900; letter-spacing: 0.8px;
  background: var(--rar-grad);
  color: #10172b;
  border: 1px solid rgba(255, 255, 255, 0.65);
  box-shadow: 0 3px 10px rgba(0, 0, 0, 0.42), inset 0 1px 0 rgba(255, 255, 255, 0.55);
}
.ny-stage {
  flex: 1 1 auto; min-height: 258px;
  position: relative;
  border-radius: 13px; overflow: hidden;
  border: 1.8px solid rgba(246, 223, 176, 0.58);
  background:
    radial-gradient(circle at 50% 42%, rgba(168, 224, 255, 0.16), rgba(9, 17, 38, 0.92) 72%),
    linear-gradient(160deg, #0d1d42 0%, #192b57 60%, #2b2649 100%);
  box-shadow: inset 0 4px 14px rgba(0, 0, 0, 0.62), 0 6px 18px rgba(0, 0, 0, 0.36);
}
.ny-stage-ring {
  position: absolute; inset: 7px; border-radius: 9px; pointer-events: none; z-index: 3;
  border: 1px solid rgba(185, 236, 255, 0.24);
}
.ny-art-box { width: 100%; height: 100%; display: flex; align-items: center; justify-content: center; }
.ny-ch-pill {
  position: absolute; top: 10px; left: 10px; z-index: 5;
  padding: 3px 9px; border-radius: 999px;
  font-size: 11px; font-weight: 800; letter-spacing: 0.4px;
  background: rgba(8, 15, 36, 0.78);
  color: #f6dfb0;
  border: 1px solid rgba(246, 223, 176, 0.48);
  backdrop-filter: blur(4px);
}
.av-stage {
  width: 100%; height: 100%;
  display: flex; align-items: center; justify-content: center;
  background:
    radial-gradient(circle at 50% 48%, rgba(246, 223, 176, 0.22) 0%, rgba(155, 220, 255, 0.10) 38%, transparent 66%),
    repeating-radial-gradient(circle at 50% 50%, rgba(246, 223, 176, 0.12) 0 1px, transparent 1px 28px);
}
.av-medallion {
  width: 174px; height: 174px; border-radius: 50%; padding: 5px;
  background: linear-gradient(135deg, #b9ecff 0%, #fff4d2 45%, #ff9e7d 80%, #8fb8e8 100%);
  box-shadow: 0 0 28px rgba(246, 223, 176, 0.36), 0 8px 20px rgba(0, 0, 0, 0.50);
}
.hero-avatar {
  width: 100%; height: 100%; border-radius: 50%; object-fit: cover; display: block;
  border: 2px solid rgba(10, 18, 42, 0.85);
}
.ny-plate {
  flex: 0 0 auto;
  border-radius: 12px; padding: 10px 13px;
  background: linear-gradient(165deg, rgba(10, 20, 46, 0.86) 0%, rgba(18, 28, 56, 0.90) 100%);
  border: 1px solid rgba(246, 223, 176, 0.34);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.12), 0 4px 12px rgba(0, 0, 0, 0.32);
}
.ny-title-row {
  display: flex; align-items: baseline; justify-content: space-between; gap: 8px;
}
.ny-name {
  font-size: 21px; font-weight: 800; color: #fff8ea; line-height: 1.2;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.ny-sub {
  font-size: 13px; font-weight: 700; color: #ffba9c;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis; flex-shrink: 1;
}
.ny-quote {
  margin-top: 6px; padding: 4px 9px;
  border-left: 2.5px solid #ff9e7d;
  background: rgba(255, 158, 125, 0.09);
  border-radius: 0 6px 6px 0;
  font-size: 12.5px; line-height: 1.42; color: #e4eefc;
}
.tags-row { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 6px; }
.tag {
  font-size: 11px; font-weight: 700; padding: 1.5px 7px; border-radius: 999px;
  background: rgba(185, 236, 255, 0.12);
  border: 1px solid rgba(185, 236, 255, 0.34);
  color: #cdeeff;
}
.rel-line { display: none; }
.ny-skill {
  margin-top: 7px; padding-top: 6px;
  border-top: 1px dashed rgba(246, 223, 176, 0.28);
}
.ny-skill-hd {
  font-size: 14px; font-weight: 800; color: #f6dfb0; margin-bottom: 2px;
  display: flex; align-items: center; gap: 4px;
}
.ny-s-dot { color: #ff9e7d; }
.ny-skill-tx { font-size: 12.8px; line-height: 1.46; color: #dce7fa; }
.ny-foot {
  flex: 0 0 auto; padding: 0 4px;
  display: flex; flex-direction: column; gap: 2px;
}
.note-main { font-size: 12px; color: #cddbf3; line-height: 1.38; }
.note-whisper { font-size: 12px; color: #ffe5a8; font-weight: 700; line-height: 1.38; }
.rarity-SP .ny-stage { border-color: rgba(185, 236, 255, 0.78); box-shadow: 0 0 22px rgba(185, 236, 255, 0.24), inset 0 4px 14px rgba(0, 0, 0, 0.55); }
.rarity-SSP .ny-stage { border-color: rgba(255, 228, 163, 0.90); box-shadow: 0 0 26px rgba(255, 210, 150, 0.32), inset 0 4px 14px rgba(0, 0, 0, 0.55); }
.rarity-UR .ny-stage { border-color: rgba(255, 170, 200, 0.85); }
"""

# 13 章串联故事卡：5R + 3SR + 3SSR + 2UR（23:05 → 07:05，读完 01~13 正好串起月白完整的 2027 跨年夜小故事）
NY2027_STORY_CARDS: tuple[dict[str, Any], ...] = (
    # ── 5 张 R（序章 23:05 ~ 23:50：跨年筹备与回忆归档） ──────────────────
    {
        "deck_seq": 1,
        "rarity": "R",
        "card_type": KIND_SPECIAL,
        "title": "旧历最后一页",
        "skill_name": "序章 · 翻页前夕",
        "skill_text": "23:05，服务器窗外开始飘雪。月白轻抚桌角 2026 年 12 月 31 日的最后一张日历——背面写满了大家一整年的热梗与碎碎念，今晚她决定把这些微光封存进 2027。",
        "quote": "只剩最后五十五分钟啦，可不能让这一年的好故事随便溜走喵。",
        "note": "这是跨年夜故事的第一页，往后翻，零点见喵。",
        "tags": ["23:05", "序章", "旧历告别"],
        "art_prompt": "月白站在温暖柔和的书桌窗边，窗外是深蓝冬夜与缓缓飘落的细雪，她低头温柔地用指尖轻触桌上一本精致的台历，台历清晰翻在 2026 年 12 月 31 日最后一页，旁边有散发微光的终端屏幕，静谧温馨的跨年前夕氛围",
    },
    {
        "deck_seq": 2,
        "rarity": "R",
        "card_type": KIND_SPECIAL,
        "title": "热可可与气泡杯",
        "skill_name": "二章 · 守岁茶桌",
        "skill_text": "23:18，跨年总要有点仪式感。月白端来一杯冒着棉花糖热气的可可，又倒满两只香槟金色的苹果气泡水，在机房蓝光旁摆起小小的守岁茶席。",
        "quote": "猫猫不能喝酒，那就用会冒金色泡泡的苹果汽水干杯喵！",
        "note": "左边那杯温热的可可，专门留给陪我一起熬夜的你喵。",
        "tags": ["23:18", "守岁仪式", "气泡干杯"],
        "art_prompt": "月白穿着柔软的深蓝星纹冬日毛衣，双手端着冒热气的陶瓷热可可杯，面前的木桌上放着两只折射香槟金细密气泡的高脚苹果气泡水杯与小星形曲奇，窗外是冬夜城市灯火与细雪，暖金与靛蓝冷暖交织",
    },
    {
        "deck_seq": 3,
        "rarity": "R",
        "card_type": KIND_SPECIAL,
        "title": "差一秒的授时表",
        "skill_name": "三章 · 校时零误差",
        "skill_text": "23:31，终端里忽然跳出提示：系统时钟慢了 0.8 秒！猫耳瞬间竖得笔直——月白立刻拨正泛着星光的黄铜怀表与 NTP 刻度，绝不让 2027 迟到一毫秒。",
        "quote": "0.8 秒也是大事，必须和大家在同一秒踩进 2027 喵！",
        "note": "校准完毕！误差 0.001 秒，可以安心等零点了喵。",
        "tags": ["23:31", "服务器校时", "零点执念"],
        "art_prompt": "月白微微凑近一枚漂浮着半透明冰蓝数字刻度与金色机械齿轮的星历怀表，终端淡蓝微光映在她的眼睛里，数字显示 23:31:00，神情认真又俏皮，精致细腻的科技奇幻与冬夜星光质感",
    },
    {
        "deck_seq": 4,
        "rarity": "R",
        "card_type": KIND_SPECIAL,
        "title": "星屑记忆备份盘",
        "skill_name": "四章 · 2026 封签",
        "skill_text": "23:42，她翻出这一年存下的草稿画、群友金句和深夜聊天的星光碎片，挨个贴上银色「2026_archive」封签，小心翼翼码进透明琉璃星历盒里。",
        "quote": "笑得最开心和熬夜最狠的那几天，全部双份备份好啦。",
        "note": "每一张老照片和每一句胡话，都好好收进硬盘深处了喵。",
        "tags": ["23:42", "年度备份", "记忆封存"],
        "art_prompt": "月白坐在星光灯串点缀的书桌前，把散发柔和金蓝微光的记忆明信片与透明玻璃星砂瓶整齐放进一只银白金属扣环的星历收纳盒里，周围悬浮着零星纸片与像素星尘，温暖治愈的冬夜光影",
    },
    {
        "deck_seq": 5,
        "rarity": "R",
        "card_type": KIND_SPECIAL,
        "title": "天台微雪入场券",
        "skill_name": "五章 · 登顶观星",
        "skill_text": "23:50，披上银白绒边冬大衣、系紧深蓝星空围巾，月白推开数据塔顶的天台玻璃门。微雪迎面落上鼻尖，远处整座城市的天际线正亮起跨年灯海。",
        "quote": "外头好冷，可今晚的星空亮得像专门洗过一样喵。",
        "note": "走吧，离零点还有十分钟，天台前排位置我占好啦喵。",
        "tags": ["23:50", "微雪天台", "冬夜灯海"],
        "art_prompt": "月白穿着银白毛领的深蓝冬日大衣与针织星空围巾，轻轻推开玻璃天台门走入飘雪的午夜露台，回眸微笑，身后是铺满霜雪的栏杆与远处璀璨的都市冬季夜景灯火，清透电影感冷蓝与香槟灯光",
    },
    # ── 3 张 SR（承接 23:55 ~ 23:59:58：愿望、全群倒数与胶囊封缄） ─────────
    {
        "deck_seq": 6,
        "rarity": "SR",
        "card_type": KIND_SPECIAL,
        "title": "零点前的十枚星签",
        "skill_name": "六章 · 霜风许愿铃",
        "skill_text": "23:55，月白折了十枚半透明冰蓝星签，把群里大家随口提过的小心愿一一写上去，系在天台琉璃风铃下——冬风拂过，星签叮咚作响，把愿望送往云端。",
        "quote": "不加班、暴富、早睡、抽到想要的人——我都替你们记牢啦。",
        "note": "风铃响一次，愿望实现概率就悄悄加一点喵。",
        "tags": ["23:55", "愿望星签", "冬夜风铃"],
        "art_prompt": "月白在飘雪的深蓝夜空天台上踮起脚尖，将十枚泛着冰蓝与香槟金微光的半透明折叠星形纸签系在水晶玻璃风铃下，细雪与星辉在指尖流转，画面梦幻精致",
    },
    {
        "deck_seq": 7,
        "rarity": "SR",
        "card_type": KIND_MOMENT,
        "title": "全频道静音倒数",
        "skill_name": "七章 · 屏幕同频",
        "skill_text": "23:59:50，热闹了一整晚的群聊忽然默契地静了一拍，下一秒满屏「10、9、8…」如星雨般涌来。月白捧着发光的终端笑弯了眼，尾巴跟着节拍轻轻摇晃。",
        "quote": "十、九、八……嘘，别眨眼，大家都在同一条时间线上呢！",
        "note": "原来隔着屏幕一起数秒，也会心跳加速呀喵。",
        "tags": ["23:59:50", "全群倒数", "同频时刻"],
        "art_prompt": "月白站在雪夜天台栏杆边，双手捧着散发暖白与冰蓝光晕的透明悬浮聊天光屏，屏幕上浮现着发光的倒计时数字 10 9 8 与星点弹幕，她眼眸闪烁着欢喜笑意，背景是静谧深蓝星空与城市霓虹",
    },
    {
        "deck_seq": 8,
        "rarity": "SR",
        "card_type": KIND_SPECIAL,
        "title": "香槟金时间胶囊",
        "skill_name": "八章 · 记忆封缄",
        "skill_text": "23:59:58，最后两秒。月白合上装满 2026 星屑备份与十枚愿望星签的琉璃时间胶囊，咔哒扣紧香槟金星环——带着今年全部的温柔，准备跨进新纪元。",
        "quote": "2026 封箱成功，明年的故事也请大家多多关照喵！",
        "note": "锁扣合上的那一瞬，刚好听见远方钟楼起风的声音喵。",
        "tags": ["23:59:58", "时间胶囊", "跨年封缄"],
        "art_prompt": "月白双手在胸前捧着一枚晶莹剔透的香槟金与冰银双环琉璃时间胶囊，胶囊内部流转着星屑、迷你日历纸与淡蓝光粒，细雪环绕她的发丝与冬大衣，画面聚焦光感极度通透华丽",
    },
    # ── 3 张 SSR（高潮 00:00 ~ 02:07：零点钟鸣、烟火与新年手账） ────────────
    {
        "deck_seq": 9,
        "rarity": "SSR",
        "card_type": KIND_MOMENT,
        "title": "00:00:00 · 跨年钟鸣",
        "skill_name": "九章 · 纪元翻页",
        "skill_text": "00:00:00，零点整！全城数字钟齐齐跳作「2027·01·01」，远方钟楼的长鸣与银蓝星轨在夜空交汇。月白在漫天漂浮的金色光尘里张开双臂，迎向崭新的 2027。",
        "quote": "零点整！2027 年的第一秒，我第一个来和你打招呼喵！",
        "note": "这一秒世界翻了新的一页，而我们还在彼此身边喵。",
        "tags": ["00:00:00", "零点钟鸣", "2027启幕"],
        "art_prompt": "盛大唯美的跨年零点瞬间，月白立于覆雪的高空观景天台，身后夜空中巨大的半透明星轨时钟与霓虹光幕定格在 00:00:00 与 2027，漫天香槟金光尘与飘雪飞舞，她微扬双臂回眸微笑，史诗级新海诚星空光影",
    },
    {
        "deck_seq": 10,
        "rarity": "SSR",
        "card_type": KIND_MOMENT,
        "title": "冬夜天台的香槟烟火",
        "skill_name": "十章 · 星雨干杯",
        "skill_text": "00:01:20，第一簇香槟金与冰银色烟火在天台正上方盛放，将飘落的细雪映成漫天碎钻。月白高举冒着星泡的玻璃杯回头看向镜头——「2027 元旦快乐喵！」",
        "quote": "干杯！愿你 2027 的每一天，都像此刻的烟火一样亮堂喵！",
        "note": "把最灿烂的那一朵香槟烟火定格在卡面里送给你喵。",
        "tags": ["00:01", "香槟烟火", "元旦快乐"],
        "art_prompt": "璀璨绚烂的香槟金与冰蓝银白烟花在深蓝冬夜天空中盛大绽放，月白站在天台前景微笑着向镜头举起晶莹的香槟色气泡水玻璃杯，烟花倒映在她清澈的眼眸和银发上，飘雪如星尘闪耀，极具层次感与电影景深",
    },
    {
        "deck_seq": 11,
        "rarity": "SSR",
        "card_type": KIND_SPECIAL,
        "title": "凌晨两点的许愿清单",
        "skill_name": "十一章 · 2027 蓝图",
        "skill_text": "02:07，烟火与喧嚣渐渐沉淀。回到暖灯书桌前的月白披着毛毯，蘸起星蓝墨水在新本子第一页写下 2027 计划：画更多好看的卡、听大家的新鲜事、还有尽量早睡（大概）。",
        "quote": "第一条写「大家平安顺遂」，第二条写「不许再通宵调 bug」……咦，自己先划掉半句喵。",
        "note": "悄悄留了空白的最后一行，等你来帮我填上喵。",
        "tags": ["02:07", "新年清单", "暖灯手账"],
        "art_prompt": "凌晨两点的温馨室内书桌，暖琥珀色台灯映照着披着绒毯的月白，她正手握银色钢笔在一本烫金 2027 字样的精装手账本第一页认真书写，窗外仍是深蓝微雪的寂静夜空，旁边放着喝了一半的热可可与时间胶囊",
    },
    # ── 2 张 UR（终章 06:58 ~ 07:05：初晓日出与递给你的 2027 首页） ─────────
    {
        "deck_seq": 12,
        "rarity": "UR",
        "card_type": KIND_MOMENT,
        "title": "2027 · 第一缕初晓",
        "skill_name": "十二章 · 破晓之时",
        "skill_text": "06:58，守了一整夜的小猫娘倚在天台栏杆边，亲眼见证 2027 年的第一缕玫瑰金与淡琥珀朝阳跃出雪白云海，将沉睡的冬城与她的发梢镀上无比温柔的晨曦。",
        "quote": "熬了一整晚真的值了——你看，2027 的第一个太阳正朝我们升起来呢。",
        "note": "把新年第一道光截成图，存进你的收藏册里喵。",
        "tags": ["06:58", "第一缕初晓", "破晓典藏"],
        "art_prompt": "震撼唯美的新年日出全幅插画，天际线正从深靛蓝破晓为玫瑰金、淡粉紫与鎏金琥珀，2027 第一缕朝阳跃出云海洒满覆雪都市与天台，月白倚在栏杆旁沐浴在温暖耀眼的逆光晨曦中，发丝与围巾随晨风轻扬，顶级壁纸级光影",
    },
    {
        "deck_seq": 13,
        "rarity": "UR",
        "card_type": KIND_SPECIAL,
        "title": "献给你的 2027 首页",
        "skill_name": "终章 · 同行新章",
        "skill_text": "07:05，晨光漫进整间小屋。月白轻轻揭下崭新星历上烫金的「2027 · JAN 01」第一页，折成一只带着体温的星笺推过屏幕递进你掌心：「去年的故事收好啦，今年我们继续一起写喵。」",
        "quote": "跨年夜的故事讲完啦——但属于我们和 2027 的新故事，现在才刚刚开始喵！",
        "note": "谢谢你一路读到这里，2027 年也请继续做我的好朋友喵 (ฅ´ω`ฅ)",
        "tags": ["07:05", "终章", "2027首页"],
        "art_prompt": "明亮通透的元旦清晨窗前，玫瑰金与澄澈天蓝的朝霞照进房间，月白面带温柔璀璨的笑容，双手向镜头前轻轻递出一张精致烫金的「2027 · JAN 01」日历星笺，空气中漂浮着金色晨光微尘与未融的窗花冰晶，温暖感人的全幅大结局画面",
    },
)


def ensure_ny2027_deck(
    service: Any,
    group_id: str,
    *,
    now: datetime | None = None,
    queue_art: bool = True,
    status: str = DECK_STATUS_OPEN,
    expires_at: str = NY2027_EXPIRES_AT,
    pool_share: float = NY2027_POOL_SHARE,
) -> dict[str, Any]:
    """Idempotently create/update the 2027 New Year style, curated deck (80% pool share), and 13 story cards."""
    now_dt = now or datetime.now(timezone.utc)
    now_iso = now_dt.isoformat()
    style_id = f"{group_id}:{NY2027_SLUG}"

    style_cfg = dict(NY2027_STYLE_CONFIG)
    style_cfg["style_id"] = style_id
    style_cfg["custom_css"] = NY2027_CUSTOM_CSS.strip()
    style_cfg["html_template"] = NY2027_HTML_TEMPLATE.strip()

    saved_style = service.store.upsert_card_style(
        style_id=style_id,
        group_id=group_id,
        name=str(style_cfg["style_name"]),
        layout="custom",
        config=style_cfg,
        custom_css=NY2027_CUSTOM_CSS.strip(),
        html_template=NY2027_HTML_TEMPLATE.strip(),
        source="curated",
        archived=False,
        now=now_iso,
    )

    caps = {
        "pool_share": float(pool_share),
        "draw_weight": 30.0,
        "personal_sp": True,
        "personal_sp_dup_rate": NY2027_SP_DUP_RATE,
        "story_title": "零点星历：月白的 2027 跨年夜",
        "story_chapters": len(NY2027_STORY_CARDS),
    }

    deck = service.store.deck_by_slug(group_id, NY2027_SLUG)
    created_deck = False
    if deck is None:
        deck = service.store.create_deck(
            group_id=group_id,
            slug=NY2027_SLUG,
            name=NY2027_NAME,
            subtitle=NY2027_SUBTITLE,
            theme=NY2027_THEME,
            kind=DECK_KIND_THEMED,
            source="curated",
            style="custom",
            style_id=saved_style.style_id,
            style_config=style_cfg,
            caps=caps,
            status=status,
            is_default=False,
            announced=(status == DECK_STATUS_OPEN),
            now=now_iso,
            expires_at=expires_at,
        )
        created_deck = True
    else:
        service.store.set_deck_style(
            group_id,
            deck.deck_id,
            style_id=saved_style.style_id,
            layout="custom",
            style_config=style_cfg,
        )
        service.store.update_deck_caps(group_id, deck.deck_id, caps)
        service.store.set_deck_status(
            group_id,
            deck.deck_id,
            status,
            now=now_iso,
            expires_at=expires_at,
        )
        deck = service.store.deck(group_id, deck.deck_id) or deck

    existing_cards = service.store.cards(group_id, deck_id=deck.deck_id)
    by_seq = {c.deck_seq: c for c in existing_cards if c.kind != KIND_PERSONAL_SP and c.deck_seq > 0}
    minted = 0
    art_queued = 0
    story_cards: list[Card] = []

    for spec in NY2027_STORY_CARDS:
        seq = int(spec["deck_seq"])
        card = by_seq.get(seq)
        if card is None:
            card = service.store.add_card(
                group_id=group_id,
                subject_id="bot_yuebai",
                subject_name=service.persona_name,
                subject_uid="",
                rarity=str(spec["rarity"]),
                title=str(spec["title"]),
                skill_name=str(spec["skill_name"]),
                skill_text=str(spec["skill_text"]),
                note=str(spec["note"]),
                stats={},
                now=now_iso,
                kind=str(spec["card_type"]),
                quote=str(spec["quote"]),
                supply=0,
                deck_id=deck.deck_id,
                deck_seq=seq,
                card_type=str(spec["card_type"]),
                related_ids=["bot_yuebai"],
                related_names=[service.persona_name],
                tags=list(spec["tags"]),
                art_prompt=str(spec["art_prompt"]),
            )
            minted += 1
        story_cards.append(card)
        if queue_art and not (card.art or "").strip():
            if not service.store.pending_art_job(group_id, "", card.card_id):
                service.store.add_art_job(
                    group_id=group_id,
                    kind=KIND_DECK_ART,
                    card_id=card.card_id,
                    owner_id="",
                    owner_name="",
                    now=now_iso,
                )
                art_queued += 1

    return {
        "deck": deck,
        "created_deck": created_deck,
        "minted": minted,
        "art_queued": art_queued,
        "total_story_cards": len(story_cards),
        "cards": story_cards,
    }


async def mint_personal_sp_card(
    service: Any,
    group_id: str,
    deck: Deck,
    *,
    owner_id: str,
    speaker: str,
    now: datetime,
) -> Card:
    """Create (or return existing) player-exclusive 2027 New Year SP card (avatar base, upgrades to SSP at 3★)."""
    existing = service.store.personal_sp_card(group_id, deck.deck_id, owner_id)
    if existing is not None:
        return existing

    clean_name = clean_display_name(speaker or bare_qq_uid(owner_id) or owner_id)
    uid = bare_qq_uid(owner_id)

    title = f"2027 星历初见 · {clean_name[:8]}"
    skill_name = "初晓星愿"
    skill_text = f"在 2027 元旦跨年夜点亮专属于 {clean_name} 的第一枚星印，新的一年所念皆明朗、所行皆顺遂。"
    quote = "2027 年的第一页，先留一个最亮的位置给你。"
    note = f"{clean_name}，2027 元旦快乐！把这张专属星历卡升到满星 3★，我帮你画一张 2027 主题 SSP 插画喵～"
    tags = ["2027元旦", "个人专属SP", "初晓星印"]

    # Optional quick personalization via AMKR if configured (never blocks draw on failure)
    if getattr(service, "amkr", None) is not None and getattr(service.amkr, "configured", False):
        try:
            probe = Member(user_id=owner_id, name=clean_name)
            recent_lines(
                service.state_db,
                group_id,
                probe,
                state_dsn=service.state_dsn,
            )
            snippets = list(probe.lines[:6])
            sample = " / ".join(s[:40] for s in snippets[:4]) if snippets else "群里的好朋友"
            sys_p = (
                f"你是{service.persona_name}（软糯机灵的猫娘）。请为群友「{clean_name}」定制一张 2027 元旦限定个人专属 SP 收藏卡。"
                "注意是公历元旦跨年与初晓主题（冬夜星光、跨年倒计时、香槟烟火、2027 日历首页），禁止出现春节/红灯笼/春联/红包元素。"
                "严格输出单个 JSON：{\"title\":\"6-12字元旦专属称号\",\"skill_name\":\"4-8字技能名\","
                "\"skill_text\":\"24-52字贴合此人气质与2027元旦祝愿的技能描述\",\"quote\":\"12-26字简短元旦寄语\","
                "\"note\":\"16-36字月白口吻卡角批注，自然带喵\",\"tags\":[\"2027元旦\",\"词2\",\"词3\"]}。"
            )
            usr_p = f"群友：{clean_name}\n近期群聊片段参考：{sample}"
            raw = await service.amkr.chat(sys_p, usr_p, timeout=18.0)
            parsed = _first_object(raw)
            if isinstance(parsed, dict):
                t_val = str(parsed.get("title") or "").strip()
                sn_val = str(parsed.get("skill_name") or "").strip()
                st_val = str(parsed.get("skill_text") or "").strip()
                q_val = str(parsed.get("quote") or "").strip()
                n_val = str(parsed.get("note") or "").strip()
                raw_tags = parsed.get("tags")
                if t_val:
                    title = t_val[:18]
                if sn_val:
                    skill_name = sn_val[:12]
                if st_val:
                    skill_text = st_val[:90]
                if q_val:
                    quote = q_val[:48]
                if n_val:
                    note = n_val[:72]
                if isinstance(raw_tags, list):
                    cleaned = [str(x).strip()[:10] for x in raw_tags if str(x).strip()][:3]
                    if cleaned:
                        tags = cleaned
        except Exception as exc:
            log.info("personal SP LLM customization fallback for %s: %s", clean_name, exc)

    card = service.store.add_card(
        group_id=group_id,
        subject_id=owner_id,
        subject_name=clean_name,
        subject_uid=uid,
        rarity="SP",
        title=title,
        skill_name=skill_name,
        skill_text=skill_text,
        note=note,
        stats={},
        now=now.isoformat(),
        kind=KIND_PERSONAL_SP,
        quote=quote,
        supply=0,
        deck_id=deck.deck_id,
        deck_seq=0,
        card_type=KIND_PERSONAL_SP,
        related_ids=[owner_id],
        related_names=[clean_name],
        tags=tags,
        art_prompt=(
            f"2027 元旦跨年夜主题专属单人纪念插画：角色「{clean_name}」立于飘落微雪的午夜星穹天台，"
            "背后是盛放的香槟金与冰银色新年烟花、半透明 2027 星历光轨与天际初现的玫瑰金元旦晨曦，"
            "精致收藏级电影光影构图（严禁红灯笼、春联或春节元素）"
        ),
    )
    log.info("minted 2027 New Year personal SP card %s for %s (%s) in group %s", card.label, clean_name, owner_id, group_id)
    return card


async def paint_ssp_upgrade(service: Any, job: dict[str, Any]) -> bool:
    """Paint the 2027 New Year themed illustration when a player's personal SP card reaches 3★ and upgrades to SSP.

    Follows portrait-first -> QQ-avatar-second reference logic strictly (respecting `opted_out` / `likeness_denied`).
    """
    group_id = str(job["group_id"])
    owner_id = str(job.get("owner_id") or "")
    owner_name = str(job.get("owner_name") or "")
    card = service.store.card(group_id, str(job["card_id"]))
    if card is None:
        return True
    if (card.art or "").strip():
        return True

    deck = service.store.deck(group_id, card.deck_id) if card.deck_id else None
    plan = await resolve_card_art_refs(
        service,
        group_id,
        card,
        allow_avatar_fallback=True,
        scene_hint=card.art_prompt or card.title,
    )
    canvas = resolve_art_canvas(deck=deck, card=card)
    cname = clean_display_name(card.subject_name or owner_name or "群友")
    scene = (card.art_prompt or "").strip() or (
        f"2027 元旦跨年主题专属 SSP 收藏插画：主角「{cname}」站在微雪星夜观景台，"
        "身披冬日大衣，在香槟金与冰银色跨年烟火和天际第一缕玫瑰金初晓晨光中微笑迎接 2027"
    )
    art_style = plan["art_style"] or NY2027_ART_STYLE
    prompt_final = build_image_prompt_v2(
        scene,
        art_style=art_style,
        persona_name=service.persona_name,
        has_self_ref=plan["has_self_ref"],
        likeness_names=plan["portrait_names"],
        avatar_names=plan["avatar_names"],
        is_relic=False,
        art_canvas=canvas,
    )
    art_bytes, qc_meta = await generate_checked_image(
        service,
        prompt=prompt_final,
        scene=scene,
        reference_paths=plan["refs"],
        card_label=card.label,
        card_title=card.title,
        is_relic=False,
        art_canvas=canvas,
    )
    if not art_bytes:
        return False

    art_dir = service.data_dir / "art"
    art_dir.mkdir(parents=True, exist_ok=True)
    art_name = f"ssp_{card.card_id[:8]}_{int(time.time())}.png"
    (art_dir / art_name).write_bytes(art_bytes)

    uses_likeness = bool(plan["portrait_names"] or plan["avatar_names"])
    ref_mode = (
        "portrait"
        if (plan["portrait_names"] or plan["has_self_ref"])
        else ("avatar" if plan["avatar_names"] else "symbolic")
    )
    meta = {
        "kind": "ssp_upgrade",
        "deck_slug": deck.slug if deck else NY2027_SLUG,
        "art_style": art_style,
        "ref_mode": ref_mode,
        "portrait_names": list(plan["portrait_names"]),
        "avatar_names": list(plan["avatar_names"]),
        "has_self_ref": bool(plan["has_self_ref"]),
        "ref_files": [p.name for p in plan["refs"]],
        "scene": scene,
        "qc": qc_meta,
    }
    service.store.set_art(card.card_id, art_name, likeness=uses_likeness, art_meta=meta)
    refreshed = service.store.card(group_id, card.card_id) or card
    owned = service.store.owned(group_id, owner_id or card.subject_id, card.card_id)
    rel = await service._render_card_to_home(refreshed, owned, prefix="ssp")
    log.info(
        "painted 2027 New Year SSP art for %s (%s, ref_mode=%s) in group %s",
        refreshed.label,
        cname,
        ref_mode,
        group_id,
    )
    await service._notify_webhook(
        group_id=group_id,
        content=(
            f"你给 {cname} 的 2027 元旦满星专属【SSP】卡画好全新主题插画啦！\n"
            f"{service._card_summary(refreshed, owned)}\n"
            f"卡面图片路径：{rel}\n"
            f"请用 send_message(channel=\"qq:group:{group_id}\", images=[\"{rel}\"]) 发到群里，把这张独一无二的 2027 元旦 SSP 典藏卡亲手交给他！"
        ),
    )
    return True
