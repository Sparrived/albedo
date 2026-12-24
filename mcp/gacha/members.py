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
    engagement: float = 0.0
    first_at: str = ""
    night_share: float | None = None
    mood_swing: float | None = None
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


def gather_members(
    state_db: Path | None,
    group_id: str,
    *,
    min_messages: int,
    state_dsn: str = "",
) -> list[Member]:
    """Return active human/peer members in one group from Albedo's events store (PG or state.db)."""
    if not group_id or group_id.startswith("private"):
        return []
    channel = _channel_for(group_id)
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

    # Track per-actor stats + simple engagement (did assistant reply within next 2 events)
    counts: dict[str, int] = {}
    names: dict[str, str] = {}
    first_ts: dict[str, str] = {}
    night_counts: dict[str, int] = {}
    exclaim_counts: dict[str, int] = {}
    engaged: dict[str, int] = {}

    n_rows = len(rows)
    for idx, (actor_id, actor_name, role, content, ts) in enumerate(rows):
        if role != "user":
            continue
        raw_id = str(actor_id or "").strip()
        if not raw_id or raw_id in {"self", "assistant", "system"}:
            continue
        uid = canonical_user_id(raw_id)
        counts[uid] = counts.get(uid, 0) + 1
        if actor_name:
            names[uid] = str(actor_name).strip()
        if uid not in first_ts and ts:
            first_ts[uid] = _ts_to_iso(ts)
        dt = _parse_time(ts)
        if dt is not None and dt.astimezone(LOCAL_TIMEZONE).hour < 5:
            night_counts[uid] = night_counts.get(uid, 0) + 1
        txt = str(content or "")
        if any(ch in txt for ch in ("!", "！", "?", "？", "哈", "笑", "草", "呜", "喵")):
            exclaim_counts[uid] = exclaim_counts.get(uid, 0) + 1
        # Check if assistant replied within next 2 messages in this group
        for j in range(idx + 1, min(n_rows, idx + 3)):
            if rows[j][2] == "assistant":
                engaged[uid] = engaged.get(uid, 0) + 1
                break

    members: list[Member] = []
    for uid, msg_count in counts.items():
        if msg_count < min_messages:
            continue
        night_share = (
            night_counts.get(uid, 0) / msg_count if msg_count >= _MIN_EVENTS_FOR_HABITS else None
        )
        # Expressiveness proxy (0..0.5 range) when cognition valence isn't present in Albedo
        mood_swing = (
            min(0.5, (exclaim_counts.get(uid, 0) / msg_count) * 0.75)
            if msg_count >= _MIN_EVENTS_FOR_HABITS
            else None
        )
        eng_rate = min(1.0, (engaged.get(uid, 0) / max(1, msg_count)) * 1.6)
        members.append(
            Member(
                user_id=uid,
                name=names.get(uid) or uid,
                uid=bare_qq_uid(uid),
                messages=msg_count,
                engagement=eng_rate,
                first_at=first_ts.get(uid, ""),
                night_share=night_share,
                mood_swing=mood_swing,
            )
        )
    return members


def recent_lines(
    state_db: Path | None,
    group_id: str,
    member: Member,
    *,
    state_dsn: str = "",
) -> None:
    """Populate member.lines with up to 30 recent non-command public messages in this group."""
    channel = _channel_for(group_id)
    bare = bare_qq_uid(member.user_id)
    candidates = sorted({member.user_id} | ({bare} if bare else set()))
    placeholders = ",".join("?" for _ in candidates)
    rows = _query_state(
        state_db,
        state_dsn,
        f"""
        SELECT content FROM events
        WHERE channel = ? AND role = 'user' AND actor_id IN ({placeholders})
        ORDER BY seq DESC
        LIMIT 120
        """,
        (channel, *candidates),
        """
        SELECT content FROM events
        WHERE channel = %s AND role = 'user' AND actor_id = ANY(%s)
        ORDER BY seq DESC
        LIMIT 120
        """,
        (channel, candidates),
    )
    if rows is None:
        return

    picked: list[str] = []
    for (content,) in reversed(rows):
        text = " ".join(str(content or "").split())
        if not text or text.startswith(_COMMAND_PREFIXES):
            continue
        if text.startswith("[") and text.endswith("]"):
            continue
        picked.append(text[:_LINE_CHARS])
    if bare and not member.uid:
        member.uid = bare
    member.lines = picked[-_MAX_LINES:]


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
                "SELECT user_id, name FROM players WHERE group_id = ? AND name != ''",
                (group_id,),
            ):
                people[str(row["user_id"])] = str(row["name"])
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
