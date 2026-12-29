"""抽卡规则：稀有度、统一开放大池双阶段概率、保底，以及"今天"按哪天算。

全局默认基础稀有度概率：R 60% / SR 30% / SSR 8% / UR 2%。
统一大池抽卡采用「先按卡组基础权重定卡组 → 再按卡组内稀有度概率（缺档按比例归一）定稀有度」的两阶段结算，
不同卡组可独立配置 `draw_weight`（基础抽中权重）与 `rarity_rates`（组内稀有度分布）。
"""

from __future__ import annotations

import random
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from .charges import LOCAL_TIMEZONE
from .store import KIND_PERSONAL_SP, Card, Deck

R, SR, SSR, UR = "R", "SR", "SSR", "UR"
SP, SSP = "SP", "SSP"
#: 基础四档稀有度（从低到高）。
RARITIES = (R, SR, SSR, UR)
#: 活动专属特殊稀有度（不计入基础 60/30/8/2 四档）。
SPECIAL_RARITIES = (SP, SSP)
RATES: dict[str, float] = {R: 0.60, SR: 0.30, SSR: 0.08, UR: 0.02}
#: 第这么多抽仍没出 SSR 以上时，这一抽必出 SSR 以上（卡池里有的话）。
PITY_AT = 40
#: 她心情好时 SR 以上出率的倍数（保留兼容）。
MOOD_BOOST = 1.2

#: 各类型卡组的默认基础权重（可通过 deck.caps["draw_weight"] 单独调整）
DEFAULT_DECK_WEIGHTS: dict[str, float] = {
    "core": 30.0,
    "bots": 20.0,
    "liaozhai": 15.0,
    "organic": 25.0,
    "curated": 30.0,
    "themed": 25.0,
}


def local_today(now: datetime) -> str:
    """每日抽卡次数按中国时间的自然日重置。"""
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(LOCAL_TIMEZONE).date().isoformat()


def normalize_rarity_rates(raw: dict[str, Any] | None) -> dict[str, float] | None:
    """将自定义稀有度权重/百分比表归一化为 {R, SR, SSR, UR} -> [0, 1] 概率分布；无效返回 None。"""
    if not isinstance(raw, dict) or not raw:
        return None
    cleaned: dict[str, float] = {}
    for r in RARITIES:
        val = raw.get(r)
        if val is None:
            val = raw.get(r.lower())
        try:
            f = float(val) if val is not None else 0.0
        except (TypeError, ValueError):
            f = 0.0
        cleaned[r] = max(0.0, f)
    total = sum(cleaned.values())
    if total <= 0:
        return None
    return {r: cleaned[r] / total for r in RARITIES}


def deck_pool_share(deck: Deck) -> float | None:
    """读取卡组在开放大池中的固定保底占比（`deck.caps["pool_share"]`，例如 0.80 表示 80% 概率抽到本卡组）。"""
    caps = deck.caps or {}
    raw = caps.get("pool_share")
    if raw is None:
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if val <= 0:
        return None
    if 1.0 < val < 100.0:
        val = val / 100.0
    if 0.0 < val < 1.0:
        return val
    return None


def deck_draw_weight(deck: Deck) -> float:
    """读取卡组在开放大池中的基础权重（优先 deck.caps["draw_weight"]）。"""
    caps = deck.caps or {}
    raw = caps.get("draw_weight")
    if raw is not None:
        try:
            w = float(raw)
            if w > 0:
                return w
        except (TypeError, ValueError):
            pass
    slug = (deck.slug or "").strip().lower()
    if slug in DEFAULT_DECK_WEIGHTS:
        return DEFAULT_DECK_WEIGHTS[slug]
    src = (deck.source or "").strip().lower()
    if src in DEFAULT_DECK_WEIGHTS:
        return DEFAULT_DECK_WEIGHTS[src]
    return DEFAULT_DECK_WEIGHTS["themed"]


def deck_rarity_rates(deck: Deck) -> tuple[dict[str, float], bool]:
    """返回 `(基础稀有度分布, 是否自定义)`。未自定义时返回全局 60/30/8/2。"""
    caps = deck.caps or {}
    custom = normalize_rarity_rates(caps.get("rarity_rates"))
    if custom is not None:
        return custom, True
    return dict(RATES), False


def rates(*, lucky: bool = False) -> dict[str, float]:
    """基础稀有度出率（默认 60/30/8/2）。"""
    if not lucky:
        return dict(RATES)
    boosted = {rarity: RATES[rarity] * MOOD_BOOST for rarity in (SR, SSR, UR)}
    return {R: max(0.0, 1.0 - sum(boosted.values())), **boosted}


def roll_rarity(
    rng: random.Random,
    *,
    pity: int,
    lucky: bool = False,
    pity_rarities: Sequence[str] = (SSR, UR),
    rarity_table: dict[str, float] | None = None,
) -> str:
    table = dict(rarity_table) if rarity_table else rates(lucky=lucky)
    if pity + 1 >= PITY_AT:
        choices = [r for r in pity_rarities if r in table and table[r] > 0]
        if choices:
            return rng.choices(choices, weights=[table[r] for r in choices])[0]
    total = sum(max(0.0, table.get(r, 0.0)) for r in RARITIES)
    if total <= 0:
        return R
    point = rng.random() * total
    for rarity in reversed(RARITIES):
        w = max(0.0, table.get(rarity, 0.0))
        if point < w:
            return rarity
        point -= w
    return R


@dataclass(slots=True)
class DrawResult:
    card: Card
    rolled: str
    pity_after: int
    deck: Deck | None = None


@dataclass(slots=True)
class DeckPoolEntry:
    deck: Deck
    draw_weight: float
    deck_prob: float
    base_rarity_rates: dict[str, float]
    custom_rarity_rates: bool
    in_deck_rates: dict[str, float]
    joint_rates: dict[str, float]
    card_counts: dict[str, int]
    total_cards: int
    cards_by_rarity: dict[str, list[Card]] = field(default_factory=dict)
    pool_share: float | None = None
    has_personal_sp: bool = False


@dataclass(slots=True)
class PoolOdds:
    entries: list[DeckPoolEntry]
    empty_decks: list[Deck]
    effective_rarity_totals: dict[str, float]
    has_high_rarity: bool
    total_cards: int


def compute_pool_odds(
    decks_with_cards: Sequence[tuple[Deck, Sequence[Card]]],
) -> PoolOdds:
    """计算开放大池的精确两阶段概率表：
    1) 第一阶段：仅对当前有可抽卡的开放卡组，优先满足带 `pool_share`（如 0.80 = 80%）的限定主打池占比，
       剩余概率由其他卡组按 `draw_weight` 比例分配得到各卡组抽中概率 `deck_prob`；
    2) 第二阶段：在每个卡组内部，按该卡组的 `rarity_rates`（默认 60/30/8/2），对本卡组实际有卡的基础四档稀有度按比例归一化得到 `in_deck_rates`；
    3) 联合概率 `joint_rates[r] = deck_prob * in_deck_rates[r]`，汇总得到全局综合出率 `effective_rarity_totals`。
    """
    active_raw: list[tuple[Deck, float, float | None, dict[str, list[Card]]]] = []
    empty_decks: list[Deck] = []
    for deck, cards in decks_with_cards:
        if not deck.drawable:
            continue
        avail = [c for c in cards if not c.sold_out and c.kind != KIND_PERSONAL_SP]
        if not avail:
            empty_decks.append(deck)
            continue
        by_rar: dict[str, list[Card]] = {}
        for c in avail:
            r = (c.rarity or R).upper()
            if r not in RATES:
                continue
            by_rar.setdefault(r, []).append(c)
        if not by_rar:
            empty_decks.append(deck)
            continue
        active_raw.append((deck, deck_draw_weight(deck), deck_pool_share(deck), by_rar))

    # Stage 1: Exact pool_share reservation (e.g. 0.80 -> 80%), remaining split by draw_weight
    shared_items = [item for item in active_raw if item[2] is not None]
    weighted_items = [item for item in active_raw if item[2] is None]
    prob_by_deck_id: dict[str, float] = {}
    if shared_items and weighted_items:
        raw_shared_sum = sum(float(item[2] or 0.0) for item in shared_items)
        max_reserved = 0.95
        scale = (max_reserved / raw_shared_sum) if raw_shared_sum > max_reserved else 1.0
        reserved = 0.0
        for d, _w, sh, _by in shared_items:
            p = float(sh or 0.0) * scale
            prob_by_deck_id[d.deck_id] = p
            reserved += p
        rem = max(0.0, 1.0 - reserved)
        w_sum = sum(w for _, w, _, _ in weighted_items)
        for d, w, _sh, _by in weighted_items:
            prob_by_deck_id[d.deck_id] = rem * (w / w_sum) if w_sum > 0 else (rem / len(weighted_items))
    elif shared_items:
        sh_sum = sum(float(item[2] or 0.0) for item in shared_items)
        for d, _w, sh, _by in shared_items:
            prob_by_deck_id[d.deck_id] = (float(sh or 0.0) / sh_sum) if sh_sum > 0 else (1.0 / len(shared_items))
    else:
        w_sum = sum(w for _, w, _, _ in active_raw)
        for d, w, _sh, _by in active_raw:
            prob_by_deck_id[d.deck_id] = (w / w_sum) if w_sum > 0 else (1.0 / max(1, len(active_raw)))

    entries: list[DeckPoolEntry] = []
    eff_totals = {r: 0.0 for r in RARITIES}
    total_cards = 0
    any_high = False

    for deck, weight, share, by_rar in active_raw:
        deck_prob = prob_by_deck_id[deck.deck_id]
        base_rates, is_custom = deck_rarity_rates(deck)
        present = [r for r in RARITIES if by_rar.get(r)]
        present_w = {r: max(0.0, base_rates.get(r, 0.0)) for r in present}
        sum_pw = sum(present_w.values())
        if sum_pw <= 0:
            present_w = {r: RATES.get(r, 0.01) for r in present}
            sum_pw = sum(present_w.values()) or 1.0
        in_deck_rates = {r: (present_w[r] / sum_pw if r in present_w else 0.0) for r in RARITIES}
        joint_rates = {r: deck_prob * in_deck_rates[r] for r in RARITIES}
        card_counts = {r: len(by_rar.get(r, [])) for r in RARITIES}
        cnt = sum(card_counts.values())
        total_cards += cnt
        if card_counts[SSR] > 0 or card_counts[UR] > 0:
            any_high = True
        for r in RARITIES:
            eff_totals[r] += joint_rates[r]
        entries.append(
            DeckPoolEntry(
                deck=deck,
                draw_weight=weight,
                deck_prob=deck_prob,
                base_rarity_rates=base_rates,
                custom_rarity_rates=is_custom,
                in_deck_rates=in_deck_rates,
                joint_rates=joint_rates,
                card_counts=card_counts,
                total_cards=cnt,
                cards_by_rarity=by_rar,
                pool_share=share,
                has_personal_sp=bool((deck.caps or {}).get("personal_sp")),
            )
        )

    return PoolOdds(
        entries=entries,
        empty_decks=empty_decks,
        effective_rarity_totals=eff_totals,
        has_high_rarity=any_high,
        total_cards=total_cards,
    )


def roll_card_in_entry(entry: DeckPoolEntry, rng: random.Random) -> tuple[Card, str]:
    """在已选定的开放卡组内按 `in_deck_rates` 掷出稀有度并等概率抽一张基础卡。"""
    avail_r = [r for r in RARITIES if entry.cards_by_rarity.get(r)]
    r_weights = [max(0.0, entry.in_deck_rates.get(r, 0.0)) for r in avail_r]
    rolled = rng.choices(avail_r, weights=r_weights, k=1)[0]
    card = rng.choice(entry.cards_by_rarity[rolled])
    return card, rolled


def draw_from_pool(
    decks_with_cards: Sequence[tuple[Deck, Sequence[Card]]],
    rng: random.Random,
    *,
    pity: int,
) -> DrawResult | None:
    """从全部开放卡组组成的统一大池抽一张卡：
    - 常规抽：先按 `deck_prob` 掷出卡组，再按该卡组归一后的 `in_deck_rates` 掷出稀有度，最后等概率取该档卡片；
    - 40 抽保底：若开放大池存在 SSR/UR，仅在含有 SSR/UR 的卡组间按高稀有联合权重抽取，必出 SSR 或 UR。
    """
    odds = compute_pool_odds(decks_with_cards)
    if not odds.entries:
        return None

    if pity + 1 >= PITY_AT and odds.has_high_rarity:
        high_entries = [
            e for e in odds.entries if e.cards_by_rarity.get(SSR) or e.cards_by_rarity.get(UR)
        ]
        if high_entries:
            h_weights = [
                max(1e-9, e.joint_rates.get(SSR, 0.0) + e.joint_rates.get(UR, 0.0))
                for e in high_entries
            ]
            chosen = rng.choices(high_entries, weights=h_weights, k=1)[0]
            avail_hi = [r for r in (SSR, UR) if chosen.cards_by_rarity.get(r)]
            hi_w = [max(1e-9, chosen.in_deck_rates.get(r, 0.0) or RATES[r]) for r in avail_hi]
            rolled = rng.choices(avail_hi, weights=hi_w, k=1)[0]
            card = rng.choice(chosen.cards_by_rarity[rolled])
            return DrawResult(card=card, rolled=rolled, pity_after=0, deck=chosen.deck)

    chosen = rng.choices(odds.entries, weights=[e.deck_prob for e in odds.entries], k=1)[0]
    card, rolled = roll_card_in_entry(chosen, rng)
    high = card.rarity in (SSR, UR)
    return DrawResult(card=card, rolled=rolled, pity_after=0 if high else pity + 1, deck=chosen.deck)


def draw(
    cards: Sequence[Card], rng: random.Random, *, pity: int, lucky: bool = False
) -> DrawResult | None:
    """单列表兼容抽卡（未迁移旧池或单池测试使用；默认 60/30/8/2 出率）。"""
    cards = [card for card in cards if not card.sold_out]
    if not cards:
        return None
    by_rarity: dict[str, list[Card]] = {}
    for card in cards:
        by_rarity.setdefault(card.rarity, []).append(card)
    available_high = tuple(r for r in (SSR, UR) if by_rarity.get(r))
    rolled = roll_rarity(
        rng,
        pity=pity,
        lucky=lucky,
        pity_rarities=available_high or (SSR, UR),
    )
    order = RARITIES[: RARITIES.index(rolled) + 1][::-1]
    pool = next((by_rarity[r] for r in order if by_rarity.get(r)), None)
    if pool is None:
        pool = next(by_rarity[r] for r in RARITIES if by_rarity.get(r))
    card = rng.choice(pool)
    high = RARITIES.index(card.rarity) >= RARITIES.index(SSR)
    return DrawResult(card=card, rolled=rolled, pity_after=0 if high else pity + 1)


def has_high_rarity(cards: Sequence[Card]) -> bool:
    """卡池里还有抽得到的 SSR 以上吗（发完的限量卡不算）。"""
    return any(
        RARITIES.index(card.rarity) >= RARITIES.index(SSR) and not card.sold_out for card in cards
    )
