"""Group member statistics, recent quotes, and moment detection from Albedo's state.db.

Reads Albedo's SQLite `events` table in read-only mode, strictly scoped to a single group channel
(`qq:group:<group_id>`). Private messages and other groups are never accessed.
"""

from __future__ import annotations

import logging
import math
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger("gacha-mcp.members")

from .rules import LOCAL_TIMEZONE

STAT_KEYS = ("话痨", "夜行", "情绪", "默契", "资历")

_COMMAND_PREFIXES = ("/", "#", "!", "！")
_MIN_EVENTS_FOR_HABITS = 10
_LINE_CHARS = 80
_MAX_LINES = 30

_NIGHT_FULL_SHARE = 0.3
_SENIORITY_FULL_DAYS = 365

MOMENT_WINDOW_SECONDS = 600
MOMENT_MIN_MESSAGES = 12
MOMENT_MIN_SPEAKERS = 3
_MOMENT_LOOKBACK_SECONDS = 24 * 3600

_DIGITS_RE = re.compile(r"\d{5,}")
_INVISIBLE_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
_DEV_PAREN_RE = re.compile(r"[（(][^()（）]*开发[^()（）]*[）)]")
_BOT_TOKEN_RE = re.compile(r"(?i)(?:^bot[\s_\-·]|[\s(（]bot[\s)）]|^bot$|\bbot\b)")
_BOT_NOTE_RE = re.compile(
    r"^(?:[\w\u4e00-\u9fff·.\-_\s]{0,16}是[^，。；,;.]{0,22}(?:机器人|bot)(?!\s*(?:的)?开发)|群里的(?:绘图)?(?:机器人|bot)(?:账号)?[，,。；\s])",
    re.I,
)


def clean_display_name(raw: str) -> str:
    """Strip invisible BiDi/zero-width control characters from QQ nicknames."""
    return " ".join(_INVISIBLE_RE.sub("", str(raw or "")).split()).strip()


def load_known_bot_ids(config_path: Path | None) -> set[str]:
    """Read `napcat.known_bot_ids` from Albedo's config.yaml without external YAML deps."""
    if config_path is None or not config_path.is_file():
        return set()
    try:
        raw = config_path.read_text(encoding="utf-8")
    except OSError:
        return set()
    ids: set[str] = set()
    in_section = False
    section_indent = 0
    for line in raw.splitlines():
        stripped = line.split("#", 1)[0].rstrip()
        if not stripped.strip():
            continue
        indent = len(stripped) - len(stripped.lstrip(" "))
        content = stripped.strip()
        if content.startswith("known_bot_ids:"):
            in_section = True
            section_indent = indent
            rest = content[len("known_bot_ids:") :].strip()
            if rest.startswith("[") and rest.endswith("]"):
                for m in _DIGITS_RE.findall(rest):
                    ids.add(canonical_user_id(m))
                in_section = False
            continue
        if in_section:
            if indent <= section_indent and not content.startswith("-"):
                in_section = False
                continue
            if content.startswith("-"):
                for m in _DIGITS_RE.findall(content):
                    ids.add(canonical_user_id(m))
    return ids


def is_bot_member(
    user_id: str,
    name: str,
    *,
    known_bot_ids: set[str] | None = None,
    memory_note: str = "",
) -> bool:
    """Identify group BOT accounts accurately without misclassifying human devs like `临雀 （月白开发）`."""
    cid = canonical_user_id(user_id)
    if known_bot_ids and cid in known_bot_ids:
        return True
    cleaned = _DEV_PAREN_RE.sub("", clean_display_name(name)).strip()
    if _BOT_TOKEN_RE.search(cleaned):
        return True
    note_clean = clean_display_name(memory_note)
    if note_clean and _BOT_NOTE_RE.match(note_clean):
        return True
    return False


def canonical_user_id(raw: str) -> str:
    """Normalize a bare QQ ID or legacy qq_ ID to legacy gacha.db's `qq_<uid>` format."""
    s = str(raw or "").strip()
    if not s:
        return ""
    if s.startswith("qq_"):
        return s
    if s.isdigit():
        return f"qq_{s}"
    return s


def bare_qq_uid(raw: str) -> str:
    """Extract numeric QQ UID from `qq_<uid>`, `@<uid>`, or `<uid>`."""
    s = str(raw or "").strip()
    if s.startswith("qq_"):
        s = s[3:]
    if s.startswith("@"):
        s = s[1:]
    return s if s.isdigit() else ""


@dataclass(slots=True)
class Member:
    user_id: str
    name: str
    uid: str = ""
    messages: int = 0
    substantive_lines: int = 0
    engagement: float = 0.0
    first_at: str = ""
    last_at: str = ""
    night_share: float | None = None
    mood_swing: float | None = None
    is_bot: bool = False
    lines: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class Said:
    user_id: str
    name: str
    uid: str
    text: str
    at: datetime | None


@dataclass(frozen=True, slots=True)
class Moment:
    lines: list[Said]
    start: datetime
    end: datetime

    def cast(self) -> list[str]:
        seen: list[str] = []
        for item in self.lines:
            if item.user_id and item.user_id not in seen:
                seen.append(item.user_id)
        return seen


@dataclass(frozen=True, slots=True)
class BondCandidate:
    user_a: str
    name_a: str
    user_b: str
    name_b: str
    score: int
    snippets: list[str]


def _parse_time(value: str | datetime | None) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _ts_to_iso(value: str | datetime | None) -> str:
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return str(value or "")


def _score(value: float) -> int:
    return max(1, min(99, round(value)))


def compute_stats(member: Member, everyone: list[Member], now: datetime) -> dict[str, int | None]:
    """Convert factual stats into 1-99 card ratings (None renders as ??)."""
    counts = sorted(m.messages for m in everyone) or [member.messages]
    below = sum(1 for c in counts if c < member.messages)
    equal = sum(1 for c in counts if c == member.messages)
    talk = 100 * (below + 0.5 * equal) / len(counts)

    first = _parse_time(member.first_at)
    days = (now - first).days if first else 0
    return {
        "话痨": _score(talk),
        "夜行": (
            None
            if member.night_share is None
            else _score(100 * min(1.0, member.night_share / _NIGHT_FULL_SHARE))
        ),
        "情绪": (
            None
            if member.mood_swing is None
            else _score(100 * min(1.0, member.mood_swing / 0.5))
        ),
        "默契": _score(100 * max(0.0, min(1.0, member.engagement))),
        "资历": _score(100 * min(1.0, max(0, days) / _SENIORITY_FULL_DAYS)),
    }


def _open_state_ro(state_db: Path | None) -> sqlite3.Connection | None:
    if state_db is None or not state_db.is_file():
        return None
    try:
        return sqlite3.connect(f"file:{state_db}?mode=ro", uri=True, timeout=5.0)
    except sqlite3.Error:
        return None


def _query_state(
    state_db: Path | None,
    state_dsn: str,
    sqlite_sql: str,
    sqlite_params: tuple[Any, ...],
    pg_sql: str,
    pg_params: tuple[Any, ...],
) -> list[tuple[Any, ...]] | None:
    dsn = (state_dsn or "").strip()
    if dsn:
        try:
            import psycopg

            with psycopg.connect(
                dsn,
                connect_timeout=3,
                options="-c statement_timeout=5000 -c default_transaction_read_only=on",
            ) as conn:
                with conn.cursor() as cur:
                    cur.execute(pg_sql, pg_params)
                    return list(cur.fetchall())
        except Exception as exc:
            log.warning("gacha PG state query failed, trying SQLite fallback: %s", exc)
    conn = _open_state_ro(state_db)
    if conn is None:
        return None
    try:
        return list(conn.execute(sqlite_sql, sqlite_params).fetchall())
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def _channel_for(group_id: str) -> str:
    gid = str(group_id or "").strip()
    return gid if gid.startswith("qq:group:") else f"qq:group:{gid}"


def _hour_in_range(hour: int, hour_range: tuple[int, int]) -> bool:
    start_h, end_h = int(hour_range[0]) % 24, int(hour_range[1]) % 24
    if start_h <= end_h:
        return start_h <= hour < end_h
    return hour >= start_h or hour < end_h


def _is_substantive_text(text: str) -> bool:
    s = " ".join(str(text or "").split())
    if not s or len(s) < 2:
        return False
    if s.startswith(_COMMAND_PREFIXES):
        return False
    if s.startswith("[") and s.endswith("]"):
        return False
    return True


def gather_members(
    state_db: Path | None,
    group_id: str,
    *,
    min_messages: int,
    state_dsn: str = "",
    active_days: int = 0,
    min_substantive_lines: int = 0,
    bot_policy: str = "all",
    known_bot_ids: set[str] | None = None,
    hour_range: tuple[int, int] | None = None,
    min_hour_share: float = 0.0,
    keywords: list[str] | None = None,
    min_keyword_hits: int = 0,
    now: datetime | None = None,
) -> list[Member]:
    """Return active human/peer members in one group from Albedo's events store (PG or state.db)."""
    if not group_id or group_id.startswith("private"):
        return []
    channel = _channel_for(group_id)
    now_dt = now or datetime.now(timezone.utc)
    if active_days > 0:
        cutoff_dt = (now_dt - timedelta(days=active_days)).astimezone(timezone.utc)
        cutoff_iso = cutoff_dt.isoformat().replace("+00:00", "Z")
        rows = _query_state(
            state_db,
            state_dsn,
            """
            SELECT actor_id, actor_name, role, content, ts
            FROM events
            WHERE channel = ? AND kind IN ('message', 'poke') AND ts >= ?
            ORDER BY seq ASC
            """,
            (channel, cutoff_iso),
            """
            SELECT actor_id, actor_name, role, content, ts
            FROM events
            WHERE channel = %s AND kind IN ('message', 'poke') AND ts >= %s
            ORDER BY seq ASC
            """,
            (channel, cutoff_dt),
        )
    else:
        rows = _query_state(
            state_db,
            state_dsn,
            """
            SELECT actor_id, actor_name, role, content, ts
            FROM events
            WHERE channel = ? AND kind IN ('message', 'poke')
            ORDER BY seq ASC
            """,
            (channel,),
            """
            SELECT actor_id, actor_name, role, content, ts
            FROM events
            WHERE channel = %s AND kind IN ('message', 'poke')
            ORDER BY seq ASC
            """,
            (channel,),
        )
    if rows is None:
        return []

    counts: dict[str, int] = {}
    substantive: dict[str, int] = {}
    names: dict[str, str] = {}
    first_ts: dict[str, str] = {}
    last_ts: dict[str, str] = {}
    night_counts: dict[str, int] = {}
    hour_hits: dict[str, int] = {}
    kw_hits: dict[str, int] = {}
    exclaim_counts: dict[str, int] = {}
    engaged: dict[str, int] = {}
    kw_lower = [k.strip().lower() for k in (keywords or []) if k and k.strip()]

    n_rows = len(rows)
    for idx, (actor_id, actor_name, role, content, ts) in enumerate(rows):
        if role != "user":
            continue
        raw_id = str(actor_id or "").strip()
        if not raw_id or raw_id in {"self", "assistant", "system"}:
            continue
        uid = canonical_user_id(raw_id)
        counts[uid] = counts.get(uid, 0) + 1
        cleaned_name = clean_display_name(actor_name or "")
        if cleaned_name:
            names[uid] = cleaned_name
        iso = _ts_to_iso(ts)
        if uid not in first_ts and iso:
            first_ts[uid] = iso
        if iso:
            last_ts[uid] = iso
        dt = _parse_time(ts)
        if dt is not None:
            local_h = dt.astimezone(LOCAL_TIMEZONE).hour
            if local_h >= 23 or local_h < 5:
                night_counts[uid] = night_counts.get(uid, 0) + 1
            if hour_range is not None and _hour_in_range(local_h, hour_range):
                hour_hits[uid] = hour_hits.get(uid, 0) + 1
        txt = str(content or "")
        if _is_substantive_text(txt):
            substantive[uid] = substantive.get(uid, 0) + 1
            if kw_lower:
                low_txt = txt.lower()
                if any(k in low_txt for k in kw_lower):
                    kw_hits[uid] = kw_hits.get(uid, 0) + 1
        if any(ch in txt for ch in ("!", "！", "?", "？", "哈", "笑", "草", "呜", "喵")):
            exclaim_counts[uid] = exclaim_counts.get(uid, 0) + 1
        for j in range(idx + 1, min(n_rows, idx + 3)):
            if rows[j][2] == "assistant":
                engaged[uid] = engaged.get(uid, 0) + 1
                break

    members: list[Member] = []
    policy = (bot_policy or "all").strip().lower()
    for uid, msg_count in counts.items():
        if msg_count < min_messages:
            continue
        sub_cnt = substantive.get(uid, 0)
        if min_substantive_lines > 0 and sub_cnt < min_substantive_lines:
            continue
        display = names.get(uid) or uid
        bot_flag = is_bot_member(uid, display, known_bot_ids=known_bot_ids)
        if policy == "human_only" and bot_flag:
            continue
        if policy == "bot_only" and not bot_flag:
            continue
        if hour_range is not None and min_hour_share > 0:
            if (hour_hits.get(uid, 0) / max(1, msg_count)) < min_hour_share:
                continue
        if kw_lower and min_keyword_hits > 0:
            if kw_hits.get(uid, 0) < min_keyword_hits:
                continue

        night_share = (
            night_counts.get(uid, 0) / msg_count if msg_count >= _MIN_EVENTS_FOR_HABITS else None
        )
        mood_swing = (
            min(0.5, (exclaim_counts.get(uid, 0) / msg_count) * 0.75)
            if msg_count >= _MIN_EVENTS_FOR_HABITS
            else None
        )
        eng_rate = min(1.0, (engaged.get(uid, 0) / max(1, msg_count)) * 1.6)
        members.append(
            Member(
                user_id=uid,
                name=display,
                uid=bare_qq_uid(uid),
                messages=msg_count,
                substantive_lines=sub_cnt,
                engagement=eng_rate,
                first_at=first_ts.get(uid, ""),
                last_at=last_ts.get(uid, ""),
                night_share=night_share,
                mood_swing=mood_swing,
                is_bot=bot_flag,
            )
        )
    return members


def recent_active_user_ids(
    state_db: Path | None,
    group_id: str,
    *,
    days: int,
    now: datetime,
    state_dsn: str = "",
) -> set[str]:
    """Return canonical user IDs who sent at least one message in this group within the past `days` days."""
    channel = _channel_for(group_id)
    cutoff_dt = (now - timedelta(days=max(1, days))).astimezone(timezone.utc)
    cutoff_iso = cutoff_dt.isoformat().replace("+00:00", "Z")
    rows = _query_state(
        state_db,
        state_dsn,
        """
        SELECT DISTINCT actor_id FROM events
        WHERE channel = ? AND role = 'user' AND kind IN ('message', 'poke') AND ts >= ?
        """,
        (channel, cutoff_iso),
        """
        SELECT DISTINCT actor_id FROM events
        WHERE channel = %s AND role = 'user' AND kind IN ('message', 'poke') AND ts >= %s
        """,
        (channel, cutoff_dt),
    )
    if not rows:
        return set()
    return {canonical_user_id(str(r[0])) for r in rows if r and r[0]}


def recent_lines(
    state_db: Path | None,
    group_id: str,
    member: Member,
    *,
    state_dsn: str = "",
    active_days: int = 0,
    hour_range: tuple[int, int] | None = None,
    keywords: list[str] | None = None,
    now: datetime | None = None,
) -> None:
    """Populate member.lines with up to 30 recent non-command public messages (optionally theme-filtered)."""
    channel = _channel_for(group_id)
    bare = bare_qq_uid(member.user_id)
    candidates = sorted({member.user_id} | ({bare} if bare else set()))
    placeholders = ",".join("?" for _ in candidates)
    if active_days > 0:
        cutoff_dt = ((now or datetime.now(timezone.utc)) - timedelta(days=active_days)).astimezone(timezone.utc)
        cutoff_iso = cutoff_dt.isoformat().replace("+00:00", "Z")
        rows = _query_state(
            state_db,
            state_dsn,
            f"""
            SELECT content, ts FROM events
            WHERE channel = ? AND role = 'user' AND actor_id IN ({placeholders}) AND ts >= ?
            ORDER BY seq DESC
            LIMIT 200
            """,
            (channel, *candidates, cutoff_iso),
            """
            SELECT content, ts FROM events
            WHERE channel = %s AND role = 'user' AND actor_id = ANY(%s) AND ts >= %s
            ORDER BY seq DESC
            LIMIT 200
            """,
            (channel, candidates, cutoff_dt),
        )
    else:
        rows = _query_state(
            state_db,
            state_dsn,
            f"""
            SELECT content, ts FROM events
            WHERE channel = ? AND role = 'user' AND actor_id IN ({placeholders})
            ORDER BY seq DESC
            LIMIT 160
            """,
            (channel, *candidates),
            """
            SELECT content, ts FROM events
            WHERE channel = %s AND role = 'user' AND actor_id = ANY(%s)
            ORDER BY seq DESC
            LIMIT 160
            """,
            (channel, candidates),
        )
    if rows is None:
        return

    kw_lower = [k.strip().lower() for k in (keywords or []) if k and k.strip()]
    matched: list[str] = []
    general: list[str] = []
    for content, ts in reversed(rows):
        text = " ".join(str(content or "").split())
        if not _is_substantive_text(text):
            continue
        clipped = text[:_LINE_CHARS]
        is_hit = False
        if hour_range is not None:
            dt = _parse_time(ts)
            if dt is not None and _hour_in_range(dt.astimezone(LOCAL_TIMEZONE).hour, hour_range):
                is_hit = True
        if kw_lower and any(k in text.lower() for k in kw_lower):
            is_hit = True
        if is_hit:
            matched.append(clipped)
        else:
            general.append(clipped)

    if bare and not member.uid:
        member.uid = bare
    if matched:
        combined = matched[-_MAX_LINES:]
        if len(combined) < 10 and general:
            combined = general[-(10 - len(combined)) :] + combined
        member.lines = combined[-_MAX_LINES:]
    else:
        member.lines = general[-_MAX_LINES:]


def find_moment(
    state_db: Path | None,
    group_id: str,
    now: datetime,
    *,
    opted_out: set[str] | None = None,
    state_dsn: str = "",
) -> Moment | None:
    """Find the liveliest 10-minute chat burst in the past 24 hours."""
    channel = _channel_for(group_id)
    cutoff = (now - timedelta(seconds=_MOMENT_LOOKBACK_SECONDS)).astimezone(timezone.utc)
    cutoff_iso = cutoff.isoformat().replace("+00:00", "Z")
    rows = _query_state(
        state_db,
        state_dsn,
        """
        SELECT actor_id, actor_name, content, ts
        FROM events
        WHERE channel = ? AND role = 'user' AND kind = 'message' AND ts >= ?
        ORDER BY seq ASC
        """,
        (channel, cutoff_iso),
        """
        SELECT actor_id, actor_name, content, ts
        FROM events
        WHERE channel = %s AND role = 'user' AND kind = 'message' AND ts >= %s
        ORDER BY seq ASC
        """,
        (channel, cutoff),
    )
    if rows is None:
        return None

    excluded = opted_out or set()
    recent: list[Said] = []
    for actor_id, actor_name, content, ts in rows:
        raw_id = str(actor_id or "").strip()
        if not raw_id or raw_id in {"self", "assistant", "system"}:
            continue
        uid = canonical_user_id(raw_id)
        if uid in excluded:
            continue
        dt = _parse_time(ts)
        if dt is None or (now - dt).total_seconds() > _MOMENT_LOOKBACK_SECONDS:
            continue
        text = " ".join(str(content or "").split())
        if not text or text.startswith(_COMMAND_PREFIXES):
            continue
        if text.startswith("[") and text.endswith("]"):
            continue
        recent.append(
            Said(
                user_id=uid,
                name=str(actor_name or raw_id).strip(),
                uid=bare_qq_uid(raw_id),
                text=text[:_LINE_CHARS],
                at=dt,
            )
        )

    if len(recent) < MOMENT_MIN_MESSAGES:
        return None

    best_score = 0.0
    best_slice: list[Said] = []
    right = 0
    for left, start_item in enumerate(recent):
        assert start_item.at is not None
        while right < len(recent):
            end_item = recent[right]
            assert end_item.at is not None
            if (end_item.at - start_item.at).total_seconds() <= MOMENT_WINDOW_SECONDS:
                right += 1
            else:
                break
        window = recent[left:right]
        if len(window) < MOMENT_MIN_MESSAGES:
            continue
        speakers = {item.user_id for item in window}
        if len(speakers) < MOMENT_MIN_SPEAKERS:
            continue
        score = len(window) * math.log2(len(speakers) + 1)
        if score > best_score:
            best_score = score
            best_slice = window

    if not best_slice:
        return None
    assert best_slice[0].at is not None and best_slice[-1].at is not None
    return Moment(lines=best_slice[:40], start=best_slice[0].at, end=best_slice[-1].at)


def find_bonds(
    state_db: Path | None,
    group_id: str,
    now: datetime,
    *,
    eligible_ids: set[str] | None = None,
    opted_out: set[str] | None = None,
    limit: int = 6,
    state_dsn: str = "",
) -> list[BondCandidate]:
    """Detect top recurring back-and-forth partner pairs in one group over the past 30 days."""
    channel = _channel_for(group_id)
    cutoff_dt = (now - timedelta(days=30)).astimezone(timezone.utc)
    cutoff = cutoff_dt.isoformat().replace("+00:00", "Z")
    rows = _query_state(
        state_db,
        state_dsn,
        """
        SELECT actor_id, actor_name, content, ts
        FROM events
        WHERE channel = ? AND role = 'user' AND kind = 'message' AND ts >= ?
        ORDER BY seq ASC
        """,
        (channel, cutoff),
        """
        SELECT actor_id, actor_name, content, ts
        FROM events
        WHERE channel = %s AND role = 'user' AND kind = 'message' AND ts >= %s
        ORDER BY seq ASC
        """,
        (channel, cutoff_dt),
    )
    if rows is None:
        return []

    excluded = opted_out or set()
    names: dict[str, str] = {}
    directed: dict[tuple[str, str], int] = {}
    pair_snippets: dict[tuple[str, str], list[str]] = {}

    prev_uid = ""
    prev_text = ""
    prev_dt: datetime | None = None

    for actor_id, actor_name, content, ts in rows:
        raw_id = str(actor_id or "").strip()
        if not raw_id or raw_id in {"self", "assistant", "system"}:
            continue
        uid = canonical_user_id(raw_id)
        if uid in excluded:
            continue
        if eligible_ids is not None and uid not in eligible_ids:
            continue
        dt = _parse_time(ts)
        if dt is None:
            continue
        name = str(actor_name or raw_id).strip()
        if name:
            names[uid] = name
        text = " ".join(str(content or "").split())
        if not text or text.startswith(_COMMAND_PREFIXES) or (text.startswith("[") and text.endswith("]")):
            prev_uid, prev_text, prev_dt = uid, "", dt
            continue
        if prev_uid and prev_uid != uid and prev_dt is not None and 0 <= (dt - prev_dt).total_seconds() <= 180:
            directed[(prev_uid, uid)] = directed.get((prev_uid, uid), 0) + 1
            key = (prev_uid, uid) if prev_uid < uid else (uid, prev_uid)
            buf = pair_snippets.setdefault(key, [])
            if prev_text and len(buf) < 10:
                buf.append(f"{names.get(prev_uid, prev_uid)}: {prev_text[:45]} -> {name}: {text[:45]}")
        prev_uid, prev_text, prev_dt = uid, text, dt

    scored: list[BondCandidate] = []
    seen_pairs: set[tuple[str, str]] = set()
    for a, b in directed:
        pair = (a, b) if a < b else (b, a)
        if pair in seen_pairs:
            continue
        seen_pairs.add(pair)
        ab = directed.get((pair[0], pair[1]), 0)
        ba = directed.get((pair[1], pair[0]), 0)
        if ab < 2 or ba < 2 or (ab + ba) < 6:
            continue
        score = min(ab, ba) * 3 + (ab + ba)
        scored.append(
            BondCandidate(
                user_a=pair[0],
                name_a=names.get(pair[0], pair[0]),
                user_b=pair[1],
                name_b=names.get(pair[1], pair[1]),
                score=score,
                snippets=pair_snippets.get(pair, [])[-6:],
            )
        )
    scored.sort(key=lambda item: item.score, reverse=True)
    return scored[:limit]


def familiarity(member: Member) -> float:
    return min(1.0, math.log1p(max(0, member.messages)) / math.log1p(200))


def resolve_person(
    store: Any,
    state_db: Path | None,
    group_id: str,
    query: str,
    *,
    state_dsn: str = "",
) -> tuple[str, str] | None:
    """Resolve a target group member by @QQ, QQ ID, nickname, or card name -> (user_id, display_name)."""
    raw = str(query or "").strip()
    if not raw:
        return None
    cleaned = raw.lstrip("@").strip()
    lower = cleaned.lower()

    # Build candidate map (user_id -> display_name) from gacha cards, players, and events store
    people: dict[str, str] = {}
    try:
        for card in store.cards(group_id):
            if card.subject_id:
                people[card.subject_id] = card.subject_name or card.subject_id
        with store._connect() as conn:
            for row in conn.execute(
                "SELECT owner_id, name FROM players WHERE group_id = ? AND name != ''",
                (group_id,),
            ):
                people[str(row["owner_id"])] = str(row["name"])
    except Exception:
        pass

    channel = _channel_for(group_id)
    rows = _query_state(
        state_db,
        state_dsn,
        """
        SELECT actor_id, actor_name FROM events
        WHERE channel = ? AND role = 'user' AND actor_id != ''
        GROUP BY actor_id
        ORDER BY MAX(seq) DESC
        """,
        (channel,),
        """
        SELECT DISTINCT ON (actor_id) actor_id, actor_name
        FROM events
        WHERE channel = %s AND role = 'user' AND actor_id != ''
        ORDER BY actor_id, seq DESC
        """,
        (channel,),
    )
    if rows is not None:
        for actor_id, actor_name in rows:
            cid = canonical_user_id(str(actor_id))
            if cid and actor_name:
                people[cid] = str(actor_name).strip()

    # 1. Exact QQ number or qq_ ID match
    digit_match = _DIGITS_RE.search(cleaned)
    if digit_match:
        qq = digit_match.group(0)
        cid = canonical_user_id(qq)
        if cid in people:
            return cid, people[cid]
        return cid, qq

    # 2. Exact name match
    for uid, name in people.items():
        if name.lower() == lower:
            return uid, name

    # 3. Substring name match
    for uid, name in people.items():
        if lower in name.lower():
            return uid, name

    return None


def gather_topic_digest(
    state_db: Path | None,
    group_id: str,
    now: datetime,
    *,
    days: int = 21,
    opted_out: set[str] | None = None,
    portraits_dir: Path | None = None,
    config_path: Path | None = None,
    state_dsn: str = "",
) -> dict[str, Any]:
    """Gather recent group chatter, active jargons, top bursts, duos, and fresh portraits for deck curation."""
    known_bots = load_known_bot_ids(config_path)
    excluded = opted_out or set()
    active_members = [
        m
        for m in gather_members(
            state_db,
            group_id,
            min_messages=8,
            min_substantive_lines=4,
            active_days=days,
            known_bot_ids=known_bots,
            now=now,
            state_dsn=state_dsn,
        )
        if m.user_id not in excluded
    ]
    active_members.sort(key=lambda m: (m.substantive_lines, m.messages), reverse=True)
    top_members: list[dict[str, Any]] = []
    for m in active_members[:18]:
        recent_lines(state_db, group_id, m, active_days=days, now=now, state_dsn=state_dsn)
        top_members.append(
            {
                "user_id": m.user_id,
                "uid": m.uid,
                "name": m.name,
                "is_bot": m.is_bot,
                "messages": m.messages,
                "substantive_lines": m.substantive_lines,
                "night_share": round(m.night_share, 2) if m.night_share is not None else None,
                "samples": m.lines[-5:],
            }
        )

    # Active meme jargons from PG (gracefully skipped on SQLite)
    jargons: list[dict[str, Any]] = []
    jrows = _query_state(
        None,
        state_dsn,
        "SELECT 1 WHERE 0",
        (),
        """
        SELECT term, meaning, vibe, seen_count
        FROM meme_jargons
        WHERE status IN ('active', 'settled') AND COALESCE(meaning, '') != ''
        ORDER BY updated_at DESC, seen_count DESC
        LIMIT 20
        """,
        (),
    )
    if jrows:
        for term, meaning, vibe, seen_count in jrows:
            jargons.append(
                {
                    "term": str(term or ""),
                    "meaning": str(meaning or "")[:90],
                    "vibe": str(vibe or "")[:40],
                    "seen": int(seen_count or 0),
                }
            )

    # Top back-and-forth duo pairs
    duos = find_bonds(
        state_db,
        group_id,
        now,
        opted_out=excluded,
        limit=6,
        state_dsn=state_dsn,
    )
    duo_list = [
        {
            "user_a": d.user_a,
            "name_a": d.name_a,
            "user_b": d.user_b,
            "name_b": d.name_b,
            "score": d.score,
            "snippets": d.snippets[-3:],
        }
        for d in duos
    ]

    # Top lively chat bursts across the lookback window (deduped by >= 4h spacing)
    channel = _channel_for(group_id)
    cutoff_dt = (now - timedelta(days=days)).astimezone(timezone.utc)
    cutoff_iso = cutoff_dt.isoformat().replace("+00:00", "Z")
    brows = _query_state(
        state_db,
        state_dsn,
        """
        SELECT actor_id, actor_name, content, ts
        FROM events
        WHERE channel = ? AND role = 'user' AND kind = 'message' AND ts >= ?
        ORDER BY seq ASC
        """,
        (channel, cutoff_iso),
        """
        SELECT actor_id, actor_name, content, ts
        FROM events
        WHERE channel = %s AND role = 'user' AND kind = 'message' AND ts >= %s
        ORDER BY seq ASC
        """,
        (channel, cutoff_dt),
    )
    bursts: list[dict[str, Any]] = []
    if brows:
        said_list: list[Said] = []
        for aid, aname, content, ts in brows:
            raw_id = str(aid or "").strip()
            if not raw_id or raw_id in {"self", "assistant", "system"}:
                continue
            cid = canonical_user_id(raw_id)
            if cid in excluded:
                continue
            dt = _parse_time(ts)
            if dt is None:
                continue
            txt = " ".join(str(content or "").split())
            if not _is_substantive_text(txt):
                continue
            said_list.append(Said(cid, clean_display_name(aname or raw_id), bare_qq_uid(raw_id), txt[:_LINE_CHARS], dt))
        scored_windows: list[tuple[float, list[Said]]] = []
        right = 0
        for left, start_item in enumerate(said_list):
            assert start_item.at is not None
            while right < len(said_list):
                end_item = said_list[right]
                assert end_item.at is not None
                if (end_item.at - start_item.at).total_seconds() <= MOMENT_WINDOW_SECONDS:
                    right += 1
                else:
                    break
            win = said_list[left:right]
            if len(win) < MOMENT_MIN_MESSAGES:
                continue
            sp = {item.user_id for item in win}
            if len(sp) < MOMENT_MIN_SPEAKERS:
                continue
            scored_windows.append((len(win) * math.log2(len(sp) + 1), win))
        scored_windows.sort(key=lambda pair: pair[0], reverse=True)
        picked_times: list[datetime] = []
        for sc, win in scored_windows:
            t0 = win[0].at
            assert t0 is not None
            if any(abs((t0 - prev).total_seconds()) < 4 * 3600 for prev in picked_times):
                continue
            picked_times.append(t0)
            cast_map: dict[str, str] = {}
            for item in win:
                if item.user_id and item.user_id not in cast_map:
                    cast_map[item.user_id] = item.name
            bursts.append(
                {
                    "at": t0.astimezone(LOCAL_TIMEZONE).strftime("%m-%d %H:%M"),
                    "score": round(sc, 1),
                    "cast_ids": list(cast_map.keys()),
                    "cast_names": list(cast_map.values()),
                    "lines": [f"{it.name}: {it.text}" for it in win[:12]],
                }
            )
            if len(bursts) >= 4:
                break

    # Recently added portrait folders
    recent_portraits: list[str] = []
    if portraits_dir and portraits_dir.is_dir():
        cutoff_epoch = cutoff_dt.timestamp()
        for p in sorted(portraits_dir.iterdir()):
            if p.is_dir():
                try:
                    if p.stat().st_mtime >= cutoff_epoch:
                        recent_portraits.append(p.name)
                except OSError:
                    pass

    return {
        "group_id": group_id,
        "days": days,
        "active_count": len(active_members),
        "members": top_members,
        "jargons": jargons,
        "duos": duo_list,
        "bursts": bursts,
        "recent_portraits": recent_portraits[:12],
    }


def format_topic_digest(digest: dict[str, Any]) -> str:
    """Render a compact, readable summary of recent group material for 月白 or the AI curator."""
    lines = [f"【近 {digest.get('days', 21)} 天本群活跃素材摘要】活跃群友 {digest.get('active_count', 0)} 人"]
    mems = digest.get("members") or []
    if mems:
        lines.append("\n## 活跃群友与代表发言")
        for m in mems[:14]:
            tag = "[BOT]" if m.get("is_bot") else "[真人]"
            night = f" 夜行{int(m['night_share']*100)}%" if m.get("night_share") is not None else ""
            samples = " / ".join(s[:38] for s in (m.get("samples") or [])[-3:])
            lines.append(f"- {m['name']}({m['user_id']}) {tag} {m['messages']}条{night}：{samples}")
    jargons = digest.get("jargons") or []
    if jargons:
        lines.append("\n## 群黑话与近期热梗")
        for j in jargons[:12]:
            lines.append(f"- 「{j['term']}」({j['seen']}次)：{j['meaning']}")
    duos = digest.get("duos") or []
    if duos:
        lines.append("\n## 高频互动搭档")
        for d in duos[:5]:
            snip = " | ".join((d.get("snippets") or [])[-2:])
            lines.append(f"- {d['name_a']}({d['user_a']}) × {d['name_b']}({d['user_b']}) 热度{d['score']}：{snip}")
    bursts = digest.get("bursts") or []
    if bursts:
        lines.append("\n## 热闹爆发片段")
        for idx, b in enumerate(bursts[:3], 1):
            cast = "、".join(b.get("cast_names") or [])
            sample = " / ".join((b.get("lines") or [])[:6])
            lines.append(f"- 片段{idx} [{b['at']}] 参与：{cast} -> {sample}")
    rp = digest.get("recent_portraits") or []
    if rp:
        lines.append("\n## 近期新增立绘：" + "、".join(rp))
    return "\n".join(lines)


def user_speech_days(
    state_db: Path | None,
    group_id: str,
    user_id: str,
    *,
    since: datetime,
    until: datetime,
    state_dsn: str = "",
) -> list[str]:
    """Return sorted local (Asia/Shanghai) YYYY-MM-DD dates when `user_id` sent a non-slash group message in [since, until]."""
    ch = _channel_for(group_id)
    bare = bare_qq_uid(user_id)
    canon = canonical_user_id(user_id)
    id_a = bare or canon
    id_b = canon or bare
    if not id_a:
        return []
    since_utc = since.astimezone(timezone.utc) if since.tzinfo else since.replace(tzinfo=timezone.utc)
    until_utc = until.astimezone(timezone.utc) if until.tzinfo else until.replace(tzinfo=timezone.utc)
    rows = _query_state(
        state_db,
        state_dsn,
        """SELECT ts, content, media_json FROM events
        WHERE channel = ? AND role = 'user' AND kind = 'message'
          AND actor_id IN (?, ?)
        ORDER BY seq DESC LIMIT 600""",
        (ch, id_a, id_b),
        """SELECT ts, content, media_json::text FROM events
        WHERE channel = %s AND role = 'user' AND kind = 'message'
          AND actor_id IN (%s, %s)
          AND ts >= %s AND ts <= %s
        ORDER BY seq DESC LIMIT 600""",
        (ch, id_a, id_b, since_utc, until_utc),
    )
    if not rows:
        return []
    days: set[str] = set()
    for ts, content, media_json in rows:
        dt = _parse_time(ts)
        if dt is None or dt < since_utc or dt > until_utc:
            continue
        txt = clean_display_name(str(content or ""))
        if txt.startswith("/"):
            continue
        has_media = str(media_json or "").strip() not in ("", "[]", "null", "None")
        if not txt and not has_media:
            continue
        days.add(dt.astimezone(LOCAL_TIMEZONE).date().isoformat())
    return sorted(days)


def user_bot_interaction_days(
    state_db: Path | None,
    group_id: str,
    user_id: str,
    *,
    since: datetime,
    until: datetime,
    include_running: bool = False,
    state_dsn: str = "",
) -> list[str]:
    """Return sorted local YYYY-MM-DD dates when `user_id` triggered a real interaction with 月白 in [since, until].

    Reads `audit_turns` (kind='turn', source='qq', status='ok' with sent_count > 0; plus currently running
    message/poke turns within 3 minutes when `include_running=True`, e.g. during an active MCP tool call).
    """
    ch = _channel_for(group_id)
    bare = bare_qq_uid(user_id)
    canon = canonical_user_id(user_id)
    id_a = bare or canon
    id_b = canon or bare
    if not id_a:
        return []
    since_utc = since.astimezone(timezone.utc) if since.tzinfo else since.replace(tzinfo=timezone.utc)
    until_utc = until.astimezone(timezone.utc) if until.tzinfo else until.replace(tzinfo=timezone.utc)
    rows = _query_state(
        state_db,
        state_dsn,
        """SELECT started_at, status, sent_count, trigger_kind FROM audit_turns
        WHERE channel = ? AND kind = 'turn' AND source = 'qq'
          AND actor_id IN (?, ?)
        ORDER BY started_at DESC LIMIT 400""",
        (ch, id_a, id_b),
        """SELECT started_at, status, sent_count, trigger_kind FROM audit_turns
        WHERE channel = %s AND kind = 'turn' AND source = 'qq'
          AND actor_id IN (%s, %s)
          AND started_at >= %s AND started_at <= %s
        ORDER BY started_at DESC LIMIT 400""",
        (ch, id_a, id_b, since_utc, until_utc),
    )
    if not rows:
        return []
    days: set[str] = set()
    for started_at, status, sent_count, trigger_kind in rows:
        dt = _parse_time(started_at)
        if dt is None or dt < since_utc or dt > until_utc:
            continue
        st = str(status or "").strip().lower()
        sc = int(sent_count or 0)
        tk = str(trigger_kind or "").strip().lower()
        ok_reply = st == "ok" and sc > 0
        active_now = (
            include_running
            and st == "running"
            and tk in ("message", "poke")
            and (until_utc - dt) <= timedelta(minutes=3)
        )
        if ok_reply or active_now:
            days.add(dt.astimezone(LOCAL_TIMEZONE).date().isoformat())
    return sorted(days)


_PEOPLE_BULLET_RE = re.compile(r"^\s*[-*]\s+\*\*(.+?)\*\*\s*[（(]\s*QQ[:：\s]*(\d{5,})\s*[)）]\s*[:：]\s*(.+)$")
_PEOPLE_HEADER_QQ_RE = re.compile(r"QQ[:：\s]*(\d{5,})", re.I)


def load_people_notes(people_dir: Path | None) -> dict[str, str]:
    """Parse 月白's `memory/people/*.md` files into `{canonical_user_id: impression_summary}`."""
    if people_dir is None or not people_dir.is_dir():
        return {}
    notes: dict[str, str] = {}
    for md in sorted(people_dir.glob("*.md")):
        try:
            text = md.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        lines = text.splitlines()
        matched_bullets = 0
        for ln in lines:
            m = _PEOPLE_BULLET_RE.match(ln)
            if m:
                uid = canonical_user_id(m.group(2))
                body = clean_display_name(m.group(3))
                if uid and body:
                    notes[uid] = body[:280]
                    matched_bullets += 1
        if matched_bullets > 0:
            continue
        # Dedicated single-person profile (e.g. linque.md with `# 临雀（QQ: 2388389247）`)
        head_qq = ""
        for ln in lines[:6]:
            hm = _PEOPLE_HEADER_QQ_RE.search(ln)
            if hm:
                head_qq = canonical_user_id(hm.group(1))
                break
        if head_qq:
            bullets: list[str] = []
            for ln in lines[1:]:
                s = ln.strip()
                if s.startswith("## "):
                    break
                if s.startswith(("- ", "* ")):
                    bullets.append(clean_display_name(s[2:]))
                if sum(len(b) for b in bullets) >= 260:
                    break
            if bullets:
                notes[head_qq] = "；".join(bullets)[:280]
    return notes


def user_interaction_counts(
    state_db: Path | None,
    group_id: str,
    *,
    state_dsn: str = "",
) -> dict[str, int]:
    """Count completed real 月白 interactions (`audit_turns`) per group member."""
    ch = _channel_for(group_id)
    rows = _query_state(
        state_db,
        state_dsn,
        """SELECT actor_id, COUNT(*) FROM audit_turns
        WHERE channel = ? AND kind = 'turn' AND source = 'qq' AND status = 'ok' AND sent_count > 0
        GROUP BY actor_id""",
        (ch,),
        """SELECT actor_id, COUNT(*) FROM audit_turns
        WHERE channel = %s AND kind = 'turn' AND source = 'qq' AND status = 'ok' AND sent_count > 0
        GROUP BY actor_id""",
        (ch,),
    )
    if not rows:
        return {}
    out: dict[str, int] = {}
    for aid, cnt in rows:
        cid = canonical_user_id(str(aid or ""))
        if cid and bare_qq_uid(cid):
            out[cid] = out.get(cid, 0) + int(cnt or 0)
    return out


def gather_small_event_bursts(
    state_db: Path | None,
    group_id: str,
    now: datetime,
    *,
    days: int = 5,
    opted_out: set[str] | None = None,
    min_messages: int = 8,
    min_speakers: int = 2,
    window_seconds: int = 900,
    limit: int = 5,
    state_dsn: str = "",
) -> list[dict[str, Any]]:
    """Detect lively self-contained small group incidents for the permanent `聊斋志异` deck.

    Strictly scoped to `qq:group:<group_id>`, excluding opted-out users and slash commands.
    """
    ch = _channel_for(group_id)
    cutoff_dt = (now - timedelta(days=days)).astimezone(timezone.utc)
    cutoff_iso = cutoff_dt.isoformat().replace("+00:00", "Z")
    rows = _query_state(
        state_db,
        state_dsn,
        """
        SELECT actor_id, actor_name, content, ts
        FROM events
        WHERE channel = ? AND role = 'user' AND kind = 'message' AND ts >= ?
        ORDER BY seq ASC
        """,
        (ch, cutoff_iso),
        """
        SELECT actor_id, actor_name, content, ts
        FROM events
        WHERE channel = %s AND role = 'user' AND kind = 'message' AND ts >= %s
        ORDER BY seq ASC
        """,
        (ch, cutoff_dt),
    )
    if not rows:
        return []

    excluded = opted_out or set()
    items: list[Said] = []
    for actor_id, actor_name, content, ts in rows:
        raw_id = str(actor_id or "").strip()
        if not raw_id or raw_id in {"self", "assistant", "system"}:
            continue
        cid = canonical_user_id(raw_id)
        if cid in excluded:
            continue
        dt = _parse_time(ts)
        if dt is None:
            continue
        text = " ".join(str(content or "").split())
        if not text or text.startswith(_COMMAND_PREFIXES):
            continue
        name = clean_display_name(actor_name or raw_id) or raw_id
        items.append(Said(user_id=cid, name=name, uid=bare_qq_uid(cid), text=text[:90], at=dt))

    if len(items) < min_messages:
        return []

    candidates: list[tuple[float, int, int, list[Said]]] = []
    right = 0
    for left, start_item in enumerate(items):
        assert start_item.at is not None
        while right < len(items):
            end_item = items[right]
            assert end_item.at is not None
            if (end_item.at - start_item.at).total_seconds() <= window_seconds:
                right += 1
            else:
                break
        window = items[left:right]
        if len(window) < min_messages:
            continue
        speakers = {x.user_id for x in window}
        if len(speakers) < min_speakers:
            continue
        score = len(window) * math.log2(len(speakers) + 1)
        candidates.append((score, left, right, window))

    candidates.sort(key=lambda tup: tup[0], reverse=True)
    picked: list[dict[str, Any]] = []
    used_ranges: list[tuple[int, int]] = []
    for score, left, right, window in candidates:
        if any(not (right <= u_l or left >= u_r) for u_l, u_r in used_ranges):
            continue
        used_ranges.append((left, right))
        assert window[0].at is not None and window[-1].at is not None
        sp_map: dict[str, str] = {}
        for s in window:
            sp_map[s.user_id] = s.name
        picked.append({
            "burst_id": window[0].at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
            "start": window[0].at.astimezone(LOCAL_TIMEZONE).strftime("%m-%d %H:%M"),
            "end": window[-1].at.astimezone(LOCAL_TIMEZONE).strftime("%H:%M"),
            "score": round(score, 1),
            "speakers": list(sp_map.items()),
            "lines": [f"[{s.user_id}] {s.name}: {s.text}" for s in window[:26]],
        })
        if len(picked) >= limit:
            break
    return picked
