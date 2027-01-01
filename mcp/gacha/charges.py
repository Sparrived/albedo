"""Three-bucket silent draw charge system for Albedo Gacha V2.

Buckets:
1. Natural regeneration (`regen`): +1 every 6 hours, capped at 3 (starts full at 3 for new/migrated players).
2. Daily first group speech (`daily_chat`): +1 on the player's first non-command group message each local day, capped at 5.
3. Daily first interaction with 月白 (`bot_interact`): +1 on the player's first triggered reply/poke with 月白 each local day, capped at 5.

All three buckets accrue silently (no proactive notifications).
Spend priority on draw: `regen` first (immediately restarts the 6h timer when dropping below cap),
then `daily_chat`, then `bot_interact`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

LOCAL_TIMEZONE = timezone(timedelta(hours=8), name="Asia/Shanghai")

REGEN_MAX = 3
REGEN_INTERVAL = timedelta(hours=6)
DAILY_CHAT_MAX = 5
BOT_INTERACT_MAX = 5
ACTIVITY_LOOKBACK_DAYS = 14
#: Number of Astral Shards (星象碎片) from duplicate 3★ pulls that auto-exchange into 1 independent draw charge.
SHARDS_PER_DRAW = 3


def parse_utc(raw: str | datetime | None) -> datetime | None:
    if not raw:
        return None
    if isinstance(raw, datetime):
        return raw.astimezone(timezone.utc) if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    s = str(raw).strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def local_day_str(dt: datetime) -> str:
    return parse_utc(dt).astimezone(LOCAL_TIMEZONE).date().isoformat()  # type: ignore[union-attr]


def next_local_day_start_utc(day_iso: str) -> datetime | None:
    s = str(day_iso or "").strip()
    if not s:
        return None
    try:
        d = date.fromisoformat(s)
    except ValueError:
        return None
    nxt = datetime.combine(d + timedelta(days=1), time(0, 0), tzinfo=LOCAL_TIMEZONE)
    return nxt.astimezone(timezone.utc)


def compute_activity_since(
    *,
    now: datetime,
    group_enabled_at: str,
    last_claimed_day: str,
) -> datetime:
    """Earliest UTC timestamp to scan for newly eligible local days without ever backfilling pre-launch history."""
    now_utc = parse_utc(now) or datetime.now(timezone.utc)
    floor = now_utc - timedelta(days=ACTIVITY_LOOKBACK_DAYS)
    enabled_dt = parse_utc(group_enabled_at)
    if enabled_dt is not None and enabled_dt > floor:
        floor = enabled_dt
    next_day = next_local_day_start_utc(last_claimed_day)
    if next_day is not None and next_day > floor:
        floor = next_day
    return floor


@dataclass(slots=True)
class ChargeState:
    regen: int = REGEN_MAX
    regen_anchor_at: str = ""
    daily_chat: int = 0
    last_chat_day: str = ""
    bot_interact: int = 0
    last_interact_day: str = ""
    bonus: int = 0
    claimed_bonus_ids: tuple[str, ...] = ()
    astral_shards: int = 0
    initialized: bool = False

    @property
    def total(self) -> int:
        return (
            max(0, self.regen)
            + max(0, self.daily_chat)
            + max(0, self.bot_interact)
            + max(0, self.bonus)
        )

    def next_regen_delta(self, now: datetime) -> timedelta | None:
        if self.regen >= REGEN_MAX:
            return None
        anchor = parse_utc(self.regen_anchor_at)
        now_utc = parse_utc(now) or datetime.now(timezone.utc)
        if anchor is None:
            return REGEN_INTERVAL
        rem = (anchor + REGEN_INTERVAL) - now_utc
        return rem if rem > timedelta(0) else timedelta(0)


def settle_charges(
    state: ChargeState,
    *,
    now: datetime,
    chat_days: list[str] | tuple[str, ...] = (),
    interact_days: list[str] | tuple[str, ...] = (),
    group_bonus_grants: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
) -> ChargeState:
    """Return a settled ChargeState applying elapsed 6h regens, daily chat/interaction days, and group bonus grants."""
    now_utc = parse_utc(now) or datetime.now(timezone.utc)
    today = local_day_str(now_utc)

    bonus = max(0, int(state.bonus))
    astral_shards = max(0, int(state.astral_shards))
    claimed_list = [str(x).strip() for x in (state.claimed_bonus_ids or ()) if str(x).strip()]
    claimed_set = set(claimed_list)

    if not state.initialized:
        regen = REGEN_MAX
        anchor_iso = ""
        daily_chat = 0
        last_chat_day = ""
        bot_interact = 0
        last_interact_day = ""
    else:
        regen = max(0, min(REGEN_MAX, int(state.regen)))
        anchor_dt = parse_utc(state.regen_anchor_at)
        if regen >= REGEN_MAX:
            anchor_iso = ""
        elif anchor_dt is None:
            anchor_iso = now_utc.isoformat()
        else:
            elapsed = now_utc - anchor_dt
            if elapsed >= REGEN_INTERVAL:
                gained = int(elapsed // REGEN_INTERVAL)
                regen = min(REGEN_MAX, regen + gained)
                if regen >= REGEN_MAX:
                    anchor_iso = ""
                else:
                    anchor_iso = (anchor_dt + REGEN_INTERVAL * gained).isoformat()
            else:
                anchor_iso = anchor_dt.isoformat()

        daily_chat = max(0, min(DAILY_CHAT_MAX, int(state.daily_chat)))
        last_chat_day = str(state.last_chat_day or "").strip()
        bot_interact = max(0, min(BOT_INTERACT_MAX, int(state.bot_interact)))
        last_interact_day = str(state.last_interact_day or "").strip()

    new_chat = sorted({d for d in chat_days if d and d <= today and (not last_chat_day or d > last_chat_day)})
    if new_chat:
        daily_chat = min(DAILY_CHAT_MAX, daily_chat + len(new_chat))
        last_chat_day = new_chat[-1]

    new_interact = sorted(
        {d for d in interact_days if d and d <= today and (not last_interact_day or d > last_interact_day)}
    )
    if new_interact:
        bot_interact = min(BOT_INTERACT_MAX, bot_interact + len(new_interact))
        last_interact_day = new_interact[-1]

    for g in group_bonus_grants or ():
        if not isinstance(g, dict):
            continue
        gid = str(g.get("id") or "").strip()
        try:
            amt = int(g.get("amount") or 0)
        except (TypeError, ValueError):
            amt = 0
        if gid and amt > 0 and gid not in claimed_set:
            bonus += amt
            claimed_set.add(gid)
            claimed_list.append(gid)

    return ChargeState(
        regen=regen,
        regen_anchor_at=anchor_iso,
        daily_chat=daily_chat,
        last_chat_day=last_chat_day,
        bot_interact=bot_interact,
        last_interact_day=last_interact_day,
        bonus=bonus,
        claimed_bonus_ids=tuple(claimed_list),
        astral_shards=astral_shards,
        initialized=True,
    )


def add_astral_shards(state: ChargeState, gained: int = 1) -> tuple[ChargeState, int]:
    """Add `gained` Astral Shards and auto-exchange every SHARDS_PER_DRAW (3) into +1 independent bonus draw.

    Returns `(updated_state, draws_exchanged)`.
    """
    amt = max(0, int(gained))
    total = max(0, int(state.astral_shards)) + amt
    exchanged, rem_shards = divmod(total, SHARDS_PER_DRAW)
    return (
        ChargeState(
            regen=state.regen,
            regen_anchor_at=state.regen_anchor_at,
            daily_chat=state.daily_chat,
            last_chat_day=state.last_chat_day,
            bot_interact=state.bot_interact,
            last_interact_day=state.last_interact_day,
            bonus=max(0, int(state.bonus)) + exchanged,
            claimed_bonus_ids=state.claimed_bonus_ids,
            astral_shards=rem_shards,
            initialized=state.initialized,
        ),
        exchanged,
    )


def spend_one_charge(state: ChargeState, *, now: datetime) -> tuple[ChargeState, str]:
    """Consume 1 draw charge in priority order: regen -> daily_chat -> bot_interact -> bonus.

    Spending capped buckets before uncapped independent bonus draws ensures 6h regen and
    daily 5-cap buckets are never blocked while holding event gift draws.
    Raises ValueError if no charges remain.
    """
    now_utc = parse_utc(now) or datetime.now(timezone.utc)
    if state.regen > 0:
        was_full = state.regen >= REGEN_MAX
        new_regen = state.regen - 1
        new_anchor = now_utc.isoformat() if (was_full or not state.regen_anchor_at) else state.regen_anchor_at
        return (
            ChargeState(
                regen=new_regen,
                regen_anchor_at=new_anchor,
                daily_chat=state.daily_chat,
                last_chat_day=state.last_chat_day,
                bot_interact=state.bot_interact,
                last_interact_day=state.last_interact_day,
                bonus=state.bonus,
                claimed_bonus_ids=state.claimed_bonus_ids,
                astral_shards=state.astral_shards,
                initialized=True,
            ),
            "regen",
        )
    if state.daily_chat > 0:
        return (
            ChargeState(
                regen=state.regen,
                regen_anchor_at=state.regen_anchor_at,
                daily_chat=state.daily_chat - 1,
                last_chat_day=state.last_chat_day,
                bot_interact=state.bot_interact,
                last_interact_day=state.last_interact_day,
                bonus=state.bonus,
                claimed_bonus_ids=state.claimed_bonus_ids,
                astral_shards=state.astral_shards,
                initialized=True,
            ),
            "daily_chat",
        )
    if state.bot_interact > 0:
        return (
            ChargeState(
                regen=state.regen,
                regen_anchor_at=state.regen_anchor_at,
                daily_chat=state.daily_chat,
                last_chat_day=state.last_chat_day,
                bot_interact=state.bot_interact - 1,
                last_interact_day=state.last_interact_day,
                bonus=state.bonus,
                claimed_bonus_ids=state.claimed_bonus_ids,
                astral_shards=state.astral_shards,
                initialized=True,
            ),
            "bot_interact",
        )
    if state.bonus > 0:
        return (
            ChargeState(
                regen=state.regen,
                regen_anchor_at=state.regen_anchor_at,
                daily_chat=state.daily_chat,
                last_chat_day=state.last_chat_day,
                bot_interact=state.bot_interact,
                last_interact_day=state.last_interact_day,
                bonus=state.bonus - 1,
                claimed_bonus_ids=state.claimed_bonus_ids,
                astral_shards=state.astral_shards,
                initialized=True,
            ),
            "bonus",
        )
    raise ValueError("no draw charges available")


def format_duration_cn(delta: timedelta | None) -> str:
    if delta is None:
        return "已满"
    secs = max(0, int(delta.total_seconds()))
    if secs < 60:
        return "不到1分钟"
    hours, rem = divmod(secs, 3600)
    minutes = rem // 60
    if hours > 0 and minutes > 0:
        return f"{hours}小时{minutes}分"
    if hours > 0:
        return f"{hours}小时"
    return f"{minutes}分钟"


def format_charges_compact(state: ChargeState, *, now: datetime, persona_name: str = "月白") -> str:
    """Single-line summary suitable for /次数 slash replies (stays in one QQ bubble)."""
    today = local_day_str(now)
    rem = state.next_regen_delta(now)
    regen_hint = "已满" if rem is None else f"{format_duration_cn(rem)}后+1"
    chat_tag = "今日已领" if state.last_chat_day == today else "今日未领"
    int_tag = "今日已领" if state.last_interact_day == today else "今日未领"
    bonus_part = f" · 活动赠抽 {state.bonus}" if state.bonus > 0 else ""
    shard_part = f" · 星象碎片 {state.astral_shards}/{SHARDS_PER_DRAW}" if state.astral_shards > 0 else ""
    return (
        f"当前共 {state.total} 次抽卡可用 ｜ "
        f"自然恢复 {state.regen}/{REGEN_MAX}（{regen_hint}） · "
        f"每日首言 {state.daily_chat}/{DAILY_CHAT_MAX}（{chat_tag}） · "
        f"{persona_name}互动 {state.bot_interact}/{BOT_INTERACT_MAX}（{int_tag}）"
        f"{bonus_part}{shard_part}"
    )
