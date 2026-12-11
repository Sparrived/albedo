"""Era I-III game content catalog for Albedo Civ (白银纪元)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

MAX_PHASE1_ERA = 3
DAILY_AP_GAIN = 3
BASE_AP_CAP = 6


@dataclass(frozen=True)
class EraSpec:
    era: int
    roman: str
    name: str
    subtitle: str
    capital_name: str
    wealth_label: str
    wonder_id: str
    storage_cap: dict[str, int]
    advance_techs: tuple[str, ...]
    advance_min_pop: int
    advance_min_buildings: int
    theme_key: str


ERAS: dict[int, EraSpec] = {
    1: EraSpec(
        era=1,
        roman="I",
        name="篝火与陶罐",
        subtitle="部落黎明 · 群星下的第一缕炊烟",
        capital_name="星火营地",
        wealth_label="贝壳",
        wonder_id="eternal_hearth",
        storage_cap={"food": 260, "materials": 260, "science": 180, "culture": 180, "wealth": 200},
        advance_techs=("bronze_smelting", "storytelling"),
        advance_min_pop=10,
        advance_min_buildings=4,
        theme_key="hearth",
    ),
    2: EraSpec(
        era=2,
        roman="II",
        name="青铜与城邦",
        subtitle="古典黎明 · 法典、市集与星辰学园",
        capital_name="银月城邦",
        wealth_label="金币",
        wonder_id="starlight_library",
        storage_cap={"food": 520, "materials": 520, "science": 380, "culture": 380, "wealth": 480},
        advance_techs=("mechanics", "commerce"),
        advance_min_pop=18,
        advance_min_buildings=8,
        theme_key="bronze",
    ),
    3: EraSpec(
        era=3,
        roman="III",
        name="齿轮与蒸汽",
        subtitle="工业轰鸣 · 铁轨、报社与苍穹观测",
        capital_name="白银大都会",
        wealth_label="产值",
        wonder_id="silver_clocktower",
        storage_cap={"food": 900, "materials": 950, "science": 750, "culture": 750, "wealth": 900},
        advance_techs=("electrification", "railways"),
        advance_min_pop=28,
        advance_min_buildings=12,
        theme_key="steam",
    ),
}


@dataclass(frozen=True)
class RoleSpec:
    id: str
    name: str
    short: str
    desc: str
    aliases: tuple[str, ...]


ROLES: dict[str, RoleSpec] = {
    "architect": RoleSpec(
        id="architect",
        name="大工匠",
        short="工匠",
        desc="建造与奇观建材 -15%，推进奇观进度额外 +1",
        aliases=("architect", "工匠", "大工匠", "建筑", "基建"),
    ),
    "scholar": RoleSpec(
        id="scholar",
        name="首席学者",
        short="学者",
        desc="科研投入效率 +30%，完成科技额外赠 +15 文化",
        aliases=("scholar", "学者", "首席学者", "科研", "学术"),
    ),
    "explorer": RoleSpec(
        id="explorer",
        name="大开拓家",
        short="开拓",
        desc="探险耗粮减半，奇遇资源收益 +30%",
        aliases=("explorer", "开拓", "大开拓家", "探险", "探险家"),
    ),
    "steward": RoleSpec(
        id="steward",
        name="执政财长",
        short="财长",
        desc="采集统筹收益 +35%，每日首建返还 15% 储备",
        aliases=("steward", "财长", "执政财长", "财政", "经济"),
    ),
}


def resolve_role(raw: str) -> RoleSpec | None:
    key = (raw or "").strip().lower()
    if not key:
        return None
    for spec in ROLES.values():
        if key == spec.id or key in [a.lower() for a in spec.aliases]:
            return spec
    return None


@dataclass(frozen=True)
class TerrainSpec:
    id: str
    name: str
    short: str
    desc: str


TERRAINS: dict[str, TerrainSpec] = {
    "plains": TerrainSpec("plains", "沃野平原", "平", "平坦开阔，适宜民居、农田与枢纽布局"),
    "forest": TerrainSpec("forest", "翠影林地", "林", "林木丰茂，狩猎林场与伐木建材大幅加成"),
    "river": TerrainSpec("river", "银流河畔", "河", "水源充沛，渔场、农田与水力商贸绝佳选址"),
    "mountain": TerrainSpec("mountain", "苍岩矿脉", "矿", "矿石富集，采石、铸坊与工业工坊核心区"),
    "ruins": TerrainSpec("ruins", "远古遗迹", "遗", "埋藏失落残卷，学园与天文台建于旁侧科研飙升"),
    "spring": TerrainSpec("spring", "月华灵泉", "泉", "罕见银泉，毗邻建筑大幅提升民心与文化"),
}


@dataclass(frozen=True)
class TechSpec:
    id: str
    no: int
    era: int
    name: str
    cost: int
    prereqs: tuple[str, ...]
    unlocks: str
    desc: str
    bonus_mods: dict[str, float] = field(default_factory=dict)


TECHS: tuple[TechSpec, ...] = (
    # Era I
    TechSpec(
        id="firecraft",
        no=1,
        era=1,
        name="钻木与陶艺",
        cost=28,
        prereqs=(),
        unlocks="解锁【粗石采场】",
        desc="掌握火候与制陶，全文明基础建材产出 +10%",
        bonus_mods={"materials_pct": 0.10},
    ),
    TechSpec(
        id="fishing",
        no=2,
        era=1,
        name="编网捕鱼",
        cost=25,
        prereqs=(),
        unlocks="解锁【河畔渔场】",
        desc="利用河流水网稳定供粮，全文明粮食产出 +10%",
        bonus_mods={"food_pct": 0.10},
    ),
    TechSpec(
        id="storytelling",
        no=3,
        era=1,
        name="篝火歌谣",
        cost=30,
        prereqs=(),
        unlocks="解锁【猫神图腾】与完整议会",
        desc="以故事凝聚群心，文化产出 +12%、民心 +4",
        bonus_mods={"culture_pct": 0.12, "happiness_flat": 4.0},
    ),
    TechSpec(
        id="bronze_smelting",
        no=4,
        era=1,
        name="青铜冶炼",
        cost=45,
        prereqs=("firecraft",),
        unlocks="晋升【Era II 青铜与城邦】核心前置",
        desc="熔炼青铜器与农具，全局建材 +12%",
        bonus_mods={"materials_pct": 0.12},
    ),
    # Era II
    TechSpec(
        id="agriculture",
        no=5,
        era=2,
        name="灌溉农耕",
        cost=55,
        prereqs=("fishing",),
        unlocks="解锁【沃野农田】",
        desc="引水成渠，粮食产量 +15%",
        bonus_mods={"food_pct": 0.15},
    ),
    TechSpec(
        id="masonry",
        no=6,
        era=2,
        name="石作与城建",
        cost=60,
        prereqs=("bronze_smelting",),
        unlocks="解锁【石砌民居】【青铜铸坊】",
        desc="坚固城墙与公共建筑，全局民心 +4",
        bonus_mods={"happiness_flat": 4.0},
    ),
    TechSpec(
        id="commerce",
        no=7,
        era=2,
        name="度量衡与货币",
        cost=60,
        prereqs=("storytelling",),
        unlocks="解锁【大市集】【猫爪茶馆】",
        desc="统一市集交易标准，国库产出 +18%",
        bonus_mods={"wealth_pct": 0.18},
    ),
    TechSpec(
        id="academy",
        no=8,
        era=2,
        name="文字与学园",
        cost=70,
        prereqs=("masonry",),
        unlocks="解锁【古典学园】",
        desc="系统传承知识，科研产出 +18%",
        bonus_mods={"science_pct": 0.18},
    ),
    TechSpec(
        id="mechanics",
        no=9,
        era=2,
        name="水车与齿轮",
        cost=85,
        prereqs=("agriculture", "academy"),
        unlocks="晋升【Era III 齿轮与蒸汽】核心前置",
        desc="机械传动萌芽，全产出 +8%",
        bonus_mods={"materials_pct": 0.08, "science_pct": 0.08},
    ),
    # Era III
    TechSpec(
        id="steam_power",
        no=10,
        era=3,
        name="高压蒸汽机",
        cost=110,
        prereqs=("mechanics",),
        unlocks="解锁【蒸汽工厂】【燃煤电站】",
        desc="工业心脏轰鸣，建材与产值 +20%",
        bonus_mods={"materials_pct": 0.20, "wealth_pct": 0.20},
    ),
    TechSpec(
        id="printing_press",
        no=11,
        era=3,
        name="活字与报业",
        cost=100,
        prereqs=("academy", "commerce"),
        unlocks="解锁【银白大报社】【市民公园】",
        desc="舆论与公共审美觉醒，文化 +20%、民心 +5",
        bonus_mods={"culture_pct": 0.20, "happiness_flat": 5.0},
    ),
    TechSpec(
        id="railways",
        no=12,
        era=3,
        name="钢铁轨网",
        cost=125,
        prereqs=("steam_power",),
        unlocks="解锁【枢纽车站】",
        desc="物资高效流通，粮食与国库 +15%",
        bonus_mods={"food_pct": 0.15, "wealth_pct": 0.15},
    ),
    TechSpec(
        id="astronomy",
        no=13,
        era=3,
        name="精密天文观测",
        cost=130,
        prereqs=("printing_press",),
        unlocks="解锁【皇家天文台】",
        desc="仰望反照率星穹，科研 +22%",
        bonus_mods={"science_pct": 0.22},
    ),
    TechSpec(
        id="electrification",
        no=14,
        era=3,
        name="电气化曙光",
        cost=165,
        prereqs=("steam_power", "astronomy"),
        unlocks="Phase 1 封顶科技（通往未来赛博时代）",
        desc="点亮全城不夜之光，全资源产出 +15%",
        bonus_mods={
            "food_pct": 0.15,
            "materials_pct": 0.15,
            "science_pct": 0.15,
            "culture_pct": 0.15,
            "wealth_pct": 0.15,
        },
    ),
)

TECH_BY_ID: dict[str, TechSpec] = {t.id: t for t in TECHS}
TECH_BY_NO: dict[int, TechSpec] = {t.no: t for t in TECHS}


@dataclass(frozen=True)
class BuildingSpec:
    id: str
    no: int
    era: int
    name: str
    short: str
    category: str  # capital | housing | food | industry | science | culture | commerce | infra
    req_tech: str  # "" means unlocked by default in its era
    cost: dict[str, int]
    yields: dict[str, float]  # per hour base yield
    pop_cap: int = 0
    happiness: int = 0
    allowed_terrains: tuple[str, ...] = ()  # empty means any terrain
    ideology_shift: dict[str, int] = field(default_factory=dict)
    adjacency_hint: str = ""


BUILDINGS: tuple[BuildingSpec, ...] = (
    BuildingSpec(
        id="capital",
        no=0,
        era=1,
        name="文明中心",
        short="都",
        category="capital",
        req_tech="",
        cost={},
        yields={"food": 3.0, "materials": 3.0, "science": 2.0, "culture": 2.0, "wealth": 2.0},
        pop_cap=8,
        happiness=0,
        adjacency_hint="文明核心，随时代自动演进",
    ),
    # Era I
    BuildingSpec(
        id="hut",
        no=1,
        era=1,
        name="营地木棚",
        short="棚",
        category="housing",
        req_tech="",
        cost={"materials": 18, "food": 8},
        yields={"wealth": 1.0},
        pop_cap=4,
        happiness=2,
        ideology_shift={"efficiency_leisure": 2},
        adjacency_hint="挨着工业工厂会降民心；挨着灵泉/图腾/公园+民心",
    ),
    BuildingSpec(
        id="hunting_camp",
        no=2,
        era=1,
        name="狩猎林场",
        short="林",
        category="food",
        req_tech="",
        cost={"materials": 16},
        yields={"food": 4.0, "materials": 2.5},
        adjacency_hint="建于【林地】粮/材 +35%",
    ),
    BuildingSpec(
        id="fishery",
        no=3,
        era=1,
        name="河畔渔场",
        short="渔",
        category="food",
        req_tech="fishing",
        cost={"materials": 20},
        yields={"food": 5.5, "wealth": 1.0},
        adjacency_hint="位于或相邻【河畔】粮食 +40%",
    ),
    BuildingSpec(
        id="quarry",
        no=4,
        era=1,
        name="粗石采场",
        short="采",
        category="industry",
        req_tech="firecraft",
        cost={"materials": 20, "food": 10},
        yields={"materials": 5.5},
        happiness=-2,
        ideology_shift={"efficiency_leisure": -3},
        adjacency_hint="建于【矿脉】建材 +45%",
    ),
    BuildingSpec(
        id="cat_totem",
        no=5,
        era=1,
        name="猫神图腾",
        short="猫",
        category="culture",
        req_tech="storytelling",
        cost={"materials": 22, "culture": 8},
        yields={"culture": 4.5, "science": 1.5},
        happiness=6,
        ideology_shift={"material_romance": 5, "serious_meme": 6},
        adjacency_hint="位于【灵泉/遗迹】文化 +40%，鼓舞相邻民居",
    ),
    # Era II
    BuildingSpec(
        id="farmland",
        no=6,
        era=2,
        name="沃野农田",
        short="农",
        category="food",
        req_tech="agriculture",
        cost={"materials": 34, "wealth": 16},
        yields={"food": 8.5, "wealth": 1.5},
        adjacency_hint="位于【平原】或相邻【河畔】粮食 +35%",
    ),
    BuildingSpec(
        id="stone_homes",
        no=7,
        era=2,
        name="石砌民居",
        short="居",
        category="housing",
        req_tech="masonry",
        cost={"materials": 42, "wealth": 20},
        yields={"wealth": 2.5, "culture": 1.0},
        pop_cap=7,
        happiness=4,
        ideology_shift={"order_freedom": -2},
        adjacency_hint="为相邻【大市集】提供客流，怕挨着重工污染",
    ),
    BuildingSpec(
        id="bronze_foundry",
        no=8,
        era=2,
        name="青铜铸坊",
        short="铸",
        category="industry",
        req_tech="masonry",
        cost={"materials": 44, "wealth": 22},
        yields={"materials": 8.5, "wealth": 2.0},
        happiness=-3,
        ideology_shift={"material_romance": -4, "efficiency_leisure": -4},
        adjacency_hint="位于/相邻【矿脉】建材 +35%；挨着民居民心 -5",
    ),
    BuildingSpec(
        id="grand_bazaar",
        no=9,
        era=2,
        name="大市集",
        short="市",
        category="commerce",
        req_tech="commerce",
        cost={"materials": 38, "wealth": 25},
        yields={"wealth": 8.0, "culture": 2.0},
        happiness=3,
        ideology_shift={"order_freedom": 4},
        adjacency_hint="每相邻 1 座民居/茶馆/首都，国库 +20%",
    ),
    BuildingSpec(
        id="cat_teahouse",
        no=10,
        era=2,
        name="猫爪茶馆",
        short="茶",
        category="culture",
        req_tech="commerce",
        cost={"materials": 32, "wealth": 24},
        yields={"culture": 6.5, "wealth": 2.5},
        happiness=8,
        ideology_shift={"efficiency_leisure": 6, "serious_meme": 4},
        adjacency_hint="为相邻【学园/报社】提供 +30% 灵感加成",
    ),
    BuildingSpec(
        id="academy_hall",
        no=11,
        era=2,
        name="古典学园",
        short="学",
        category="science",
        req_tech="academy",
        cost={"materials": 46, "wealth": 28},
        yields={"science": 8.5, "culture": 2.0},
        ideology_shift={"material_romance": -3},
        adjacency_hint="位于/相邻【遗迹】或相邻【茶馆】科研 +30%",
    ),
    # Era III
    BuildingSpec(
        id="steam_factory",
        no=12,
        era=3,
        name="蒸汽工厂",
        short="厂",
        category="industry",
        req_tech="steam_power",
        cost={"materials": 72, "wealth": 48},
        yields={"materials": 14.0, "wealth": 6.0},
        happiness=-6,
        ideology_shift={"efficiency_leisure": -8, "material_romance": -5},
        adjacency_hint="相邻【电站/车站】产值 +30%；挨着民居民心 -8",
    ),
    BuildingSpec(
        id="coal_plant",
        no=13,
        era=3,
        name="燃煤电站",
        short="电",
        category="infra",
        req_tech="steam_power",
        cost={"materials": 68, "wealth": 45},
        yields={"materials": 6.0, "science": 5.0, "wealth": 7.0},
        happiness=-5,
        ideology_shift={"efficiency_leisure": -6},
        adjacency_hint="建于【矿脉】全产出 +30%，强力赋能相邻工厂",
    ),
    BuildingSpec(
        id="rail_hub",
        no=14,
        era=3,
        name="枢纽车站",
        short="轨",
        category="infra",
        req_tech="railways",
        cost={"materials": 78, "wealth": 58},
        yields={"wealth": 10.0, "materials": 4.0, "food": 4.0},
        pop_cap=4,
        happiness=3,
        ideology_shift={"order_freedom": -3, "efficiency_leisure": -3},
        adjacency_hint="全向枢纽：所有相邻建筑总产出 +15%",
    ),
    BuildingSpec(
        id="silver_press",
        no=15,
        era=3,
        name="银白大报社",
        short="报",
        category="culture",
        req_tech="printing_press",
        cost={"materials": 60, "wealth": 45},
        yields={"culture": 12.0, "science": 4.0, "wealth": 3.0},
        happiness=5,
        ideology_shift={"order_freedom": 5, "serious_meme": 5},
        adjacency_hint="相邻【学园/茶馆/首都】文化 +35%",
    ),
    BuildingSpec(
        id="civic_park",
        no=16,
        era=3,
        name="市民公园",
        short="园",
        category="culture",
        req_tech="printing_press",
        cost={"materials": 52, "wealth": 35, "food": 20},
        yields={"culture": 7.0, "food": 3.0},
        pop_cap=3,
        happiness=12,
        ideology_shift={"efficiency_leisure": 7, "material_romance": 5},
        adjacency_hint="大幅提升民心并中和相邻工厂/电站污染",
    ),
    BuildingSpec(
        id="observatory",
        no=17,
        era=3,
        name="皇家天文台",
        short="星",
        category="science",
        req_tech="astronomy",
        cost={"materials": 80, "wealth": 60, "culture": 25},
        yields={"science": 15.0, "culture": 5.0},
        happiness=4,
        ideology_shift={"material_romance": 4, "serious_meme": -4},
        adjacency_hint="建于【矿脉/遗迹/灵泉】科研 +40%",
    ),
)

BUILDING_BY_ID: dict[str, BuildingSpec] = {b.id: b for b in BUILDINGS}
BUILDING_BY_NO: dict[int, BuildingSpec] = {b.no: b for b in BUILDINGS if b.no > 0}


@dataclass(frozen=True)
class WonderSpec:
    id: str
    era: int
    name: str
    target_steps: int
    step_cost: dict[str, int]
    desc: str
    mods: dict[str, float]


WONDERS: dict[str, WonderSpec] = {
    "eternal_hearth": WonderSpec(
        id="eternal_hearth",
        era=1,
        name="永恒星火祭坛",
        target_steps=6,
        step_cost={"materials": 22, "food": 10},
        desc="长明篝火照亮荒野：永久民心 +8，全资源产出 +10%",
        mods={
            "happiness_flat": 8.0,
            "food_pct": 0.10,
            "materials_pct": 0.10,
            "science_pct": 0.10,
            "culture_pct": 0.10,
            "wealth_pct": 0.10,
        },
    ),
    "starlight_library": WonderSpec(
        id="starlight_library",
        era=2,
        name="群星大图书馆",
        target_steps=8,
        step_cost={"materials": 42, "wealth": 24, "culture": 12},
        desc="万卷藏书映银月：永久科研 +25%、文化 +15%",
        mods={"science_pct": 0.25, "culture_pct": 0.15},
    ),
    "silver_clocktower": WonderSpec(
        id="silver_clocktower",
        era=3,
        name="白银蒸汽巨钟",
        target_steps=10,
        step_cost={"materials": 65, "wealth": 48, "science": 20},
        desc="校准全城节拍的宏伟钟塔：全资源产出 +20%，AP 上限 +1",
        mods={
            "food_pct": 0.20,
            "materials_pct": 0.20,
            "science_pct": 0.20,
            "culture_pct": 0.20,
            "wealth_pct": 0.20,
            "ap_cap_bonus": 1.0,
        },
    ),
}


@dataclass(frozen=True)
class DilemmaSpec:
    code: str
    min_era: int
    title: str
    description: str
    option_a_label: str
    option_a_desc: str
    option_a_effect: dict[str, Any]
    option_b_label: str
    option_b_desc: str
    option_b_effect: dict[str, Any]


DILEMMAS: tuple[DilemmaSpec, ...] = (
    DilemmaSpec(
        code="hearth_ration",
        min_era=1,
        title="篝火晚宴与余粮分配",
        description="寒风初起，营地存了一批鲜肉与浆果。大家争论着是囤起来过冬，还是办一场通宵篝火派对凝聚士气。",
        option_a_label="严控配给",
        option_a_desc="粮食产出 +12%，即时获 +25 粮食（秩序+8，效率+6，民心-3）",
        option_a_effect={
            "mods": {"food_pct": 0.12, "happiness_flat": -3.0},
            "instant": {"food": 25},
            "ideology": {"order_freedom": -8, "efficiency_leisure": -6},
        },
        option_b_label="通宵狂欢",
        option_b_desc="文化产出 +15%，民心 +6，即时获 +18 文化（自由+6，享乐+8）",
        option_b_effect={
            "mods": {"culture_pct": 0.15, "happiness_flat": 6.0},
            "instant": {"culture": 18},
            "ideology": {"order_freedom": 6, "efficiency_leisure": 8},
        },
    ),
    DilemmaSpec(
        code="stray_cat_decree",
        min_era=1,
        title="营地流浪猫收编条例",
        description="一群毛茸茸的白猫闯进粮仓抓老鼠，顺带偷吃小鱼干。执政官们需决定它们的法律地位。",
        option_a_label="奉为护仓神兽",
        option_a_desc="民心 +8，文化 +10%（浪漫+8，抽象+10）",
        option_a_effect={
            "mods": {"happiness_flat": 8.0, "culture_pct": 0.10},
            "instant": {"culture": 15},
            "ideology": {"material_romance": 8, "serious_meme": 10},
        },
        option_b_label="编入捕鼠工队",
        option_b_desc="粮食 +10%，建材 +8%（唯物+6，效率+8）",
        option_b_effect={
            "mods": {"food_pct": 0.10, "materials_pct": 0.08},
            "instant": {"materials": 20},
            "ideology": {"material_romance": -6, "efficiency_leisure": -8},
        },
    ),
    DilemmaSpec(
        code="cave_mural_style",
        min_era=1,
        title="第一幅洞窟壁画题材",
        description="史官月白准备在圣岩上刻下第一部族群史，但大家对画什么争执不下。",
        option_a_label="庄严星图与狩猎",
        option_a_desc="科研 +12%，即时 +20 科研（正经+10，唯物+5）",
        option_a_effect={
            "mods": {"science_pct": 0.12},
            "instant": {"science": 20},
            "ideology": {"serious_meme": -10, "material_romance": -5},
        },
        option_b_label="群友抽象名场面",
        option_b_desc="文化 +15%，民心 +5（抽象+12，浪漫+6）",
        option_b_effect={
            "mods": {"culture_pct": 0.15, "happiness_flat": 5.0},
            "instant": {"culture": 20},
            "ideology": {"serious_meme": 12, "material_romance": 6},
        },
    ),
    DilemmaSpec(
        code="bronze_charter",
        min_era=2,
        title="城邦第一法典基调",
        description="青铜城邦成型，需要镌刻根本大法。是要严格高效的统筹体制，还是百花齐放的自由城邦？",
        option_a_label="铁律统筹法典",
        option_a_desc="建材 +15%、国库 +10%，民心 -4（秩序+12）",
        option_a_effect={
            "mods": {"materials_pct": 0.15, "wealth_pct": 0.10, "happiness_flat": -4.0},
            "instant": {"materials": 35},
            "ideology": {"order_freedom": -12, "efficiency_leisure": -6},
        },
        option_b_label="自由民约宪章",
        option_b_desc="科研 +12%、文化 +12%、民心 +5（自由+12）",
        option_b_effect={
            "mods": {"science_pct": 0.12, "culture_pct": 0.12, "happiness_flat": 5.0},
            "instant": {"culture": 25},
            "ideology": {"order_freedom": 12, "efficiency_leisure": 4},
        },
    ),
    DilemmaSpec(
        code="night_market_tax",
        min_era=2,
        title="深夜夜市与宵禁之争",
        description="大市集的烧烤摊开到了凌晨三点，熬夜党欢呼雀跃，早睡派投诉太吵。",
        option_a_label="放开深夜经济",
        option_a_desc="国库 +18%、民心 +4，粮食 -5%（自由+8，抽象+6）",
        option_a_effect={
            "mods": {"wealth_pct": 0.18, "happiness_flat": 4.0, "food_pct": -0.05},
            "instant": {"wealth": 40},
            "ideology": {"order_freedom": 8, "efficiency_leisure": 8, "serious_meme": 6},
        },
        option_b_label="实行健康宵禁",
        option_b_desc="粮食 +12%、科研 +10%（秩序+8，正经+8）",
        option_b_effect={
            "mods": {"food_pct": 0.12, "science_pct": 0.10},
            "instant": {"science": 30},
            "ideology": {"order_freedom": -8, "serious_meme": -8},
        },
    ),
    DilemmaSpec(
        code="academy_curriculum",
        min_era=2,
        title="古典学园必修课改革",
        description="学园经费有限，究竟是重点资助实用炼金与工程，还是诗歌、音乐与摸鱼哲学？",
        option_a_label="实用工程优先",
        option_a_desc="科研 +16%、建材 +8%（唯物+10，效率+6）",
        option_a_effect={
            "mods": {"science_pct": 0.16, "materials_pct": 0.08},
            "instant": {"science": 35},
            "ideology": {"material_romance": -10, "efficiency_leisure": -6},
        },
        option_b_label="人文艺术复兴",
        option_b_desc="文化 +18%、民心 +6（浪漫+10，享乐+6）",
        option_b_effect={
            "mods": {"culture_pct": 0.18, "happiness_flat": 6.0},
            "instant": {"culture": 35},
            "ideology": {"material_romance": 10, "efficiency_leisure": 6},
        },
    ),
    DilemmaSpec(
        code="steam_996_vs_nap",
        min_era=3,
        title="蒸汽 996 加班令 vs 午休撸猫法",
        description="蒸汽机轰鸣带来了前所未有的产能诱惑，工坊主提议两班倒冲刺奇观，工人们高举猫猫标语抗议。",
        option_a_label="蒸汽冲刺班制",
        option_a_desc="建材 +25%、产值 +18%，民心 -10（效率+14，秩序+8）",
        option_a_effect={
            "mods": {"materials_pct": 0.25, "wealth_pct": 0.18, "happiness_flat": -10.0},
            "instant": {"materials": 60, "wealth": 40},
            "ideology": {"efficiency_leisure": -14, "order_freedom": -8},
        },
        option_b_label="强制午休撸猫法",
        option_b_desc="民心 +12、科研 +12%、文化 +10%（享乐+14，抽象+8）",
        option_b_effect={
            "mods": {"happiness_flat": 12.0, "science_pct": 0.12, "culture_pct": 0.10},
            "instant": {"culture": 40},
            "ideology": {"efficiency_leisure": 14, "serious_meme": 8},
        },
    ),
    DilemmaSpec(
        code="smog_vs_green",
        min_era=3,
        title="工业浓烟治理方案",
        description="烟囱让银白的天空泛起灰雾。财政官提醒环保滤网极其昂贵，市民们已经在报社门口排队投稿吐槽。",
        option_a_label="强推碧空滤网",
        option_a_desc="民心 +10、粮食 +10%，即时耗 45 产值（浪漫+8，正经+6）",
        option_a_effect={
            "mods": {"happiness_flat": 10.0, "food_pct": 0.10},
            "instant": {"wealth": -45, "culture": 35},
            "ideology": {"material_romance": 8, "serious_meme": -6},
        },
        option_b_label="先发展后治理",
        option_b_desc="建材 +18%、产值 +20%，民心 -8（唯物+10，效率+10）",
        option_b_effect={
            "mods": {"materials_pct": 0.18, "wealth_pct": 0.20, "happiness_flat": -8.0},
            "instant": {"wealth": 55},
            "ideology": {"material_romance": -10, "efficiency_leisure": -10},
        },
    ),
    DilemmaSpec(
        code="press_freedom",
        min_era=3,
        title="银白大报社头版审查条例",
        description="报社记者开始在头版连载执政官们的黑历史段子，销量暴涨十倍，但几位元老坐不住了。",
        option_a_label="官方审稿制度",
        option_a_desc="科研 +14%、国库 +10%（秩序+10，正经+10）",
        option_a_effect={
            "mods": {"science_pct": 0.14, "wealth_pct": 0.10},
            "instant": {"science": 40},
            "ideology": {"order_freedom": -10, "serious_meme": -10},
        },
        option_b_label="头版乐子自由",
        option_b_desc="文化 +22%、民心 +6（自由+10，抽象+14）",
        option_b_effect={
            "mods": {"culture_pct": 0.22, "happiness_flat": 6.0},
            "instant": {"culture": 50},
            "ideology": {"order_freedom": 10, "serious_meme": 14},
        },
    ),
)

DILEMMA_BY_CODE: dict[str, DilemmaSpec] = {d.code: d for d in DILEMMAS}


# Exploration encounters keyed by terrain (plus "any" fallback)
EXPLORE_ENCOUNTERS: dict[str, tuple[dict[str, Any], ...]] = {
    "ruins": (
        {
            "title": "失落星象石碑",
            "story": "开拓队拂去藤蔓，发现一块刻满几何星轨的古代石板，上面竟留着一只猫爪印。",
            "rewards": {"science": 24, "culture": 16},
            "ideology": {"material_romance": 3},
        },
        {
            "title": "封存青铜密匣",
            "story": "在塌陷地窖里挖出密封良好的旧纪元工具与器皿，省下了大批冶炼功夫。",
            "rewards": {"materials": 30, "wealth": 20},
            "ideology": {"efficiency_leisure": -2},
        },
    ),
    "spring": (
        {
            "title": "月华初涌之泉",
            "story": "清冽泉水在月光下泛着银白微光，喝了一口连昨晚熬夜的黑眼圈都淡了。",
            "rewards": {"culture": 26, "food": 20},
            "happiness": 5,
            "ideology": {"material_romance": 5},
        },
    ),
    "mountain": (
        {
            "title": "露天富铁矿脉",
            "story": "敲开崖壁露出闪亮矿石，随行工匠激动得当场掏出小锤子打样。",
            "rewards": {"materials": 32, "wealth": 14},
            "ideology": {"efficiency_leisure": -2},
        },
        {
            "title": "高山隐士的笔记",
            "story": "岩洞里住着位怪脾气老学者，用三块肉干换到了他珍藏的观测手稿。",
            "rewards": {"science": 22, "materials": 14},
            "ideology": {"serious_meme": -2},
        },
    ),
    "river": (
        {
            "title": "洄游银鱼群",
            "story": "恰好撞上十年一遇的丰水洄游季，开拓队满载肥鱼而归，全城加餐。",
            "rewards": {"food": 34, "wealth": 12},
            "ideology": {"efficiency_leisure": 3},
        },
        {
            "title": "搁浅异乡商筏",
            "story": "帮一艘搁浅的木筏脱困，对方豪爽地留下了一袋闪亮货币与见闻录。",
            "rewards": {"wealth": 28, "culture": 14},
            "ideology": {"order_freedom": 3},
        },
    ),
    "forest": (
        {
            "title": "千年银桦秘林",
            "story": "林间阳光斑驳，采伐倒木的同时还摘回了满筐香甜野果。",
            "rewards": {"materials": 26, "food": 20},
            "ideology": {"material_romance": 2},
        },
        {
            "title": "林中树洞藏宝",
            "story": "跟着一只神秘三花猫钻进树洞，竟然捡到了前人遗落的精致器具。",
            "rewards": {"wealth": 20, "culture": 16},
            "ideology": {"serious_meme": 4},
        },
    ),
    "plains": (
        {
            "title": "丰饶野麦原野",
            "story": "成片金色野麦随风起伏，开拓队收集了大量优良种子带回营地。",
            "rewards": {"food": 28, "science": 12},
            "ideology": {"efficiency_leisure": -2},
        },
        {
            "title": "游方吟游诗人",
            "story": "在草坡偶遇一位爱讲冷笑话的旅人，大家听完笑得肚子疼，顺便学了新曲调。",
            "rewards": {"culture": 24, "wealth": 12},
            "ideology": {"serious_meme": 4},
        },
    ),
}
