"""Group chat ecology reader for Albedo Civ Phase 2.

Reads Albedo's `state.db` (read-only) — both `events` and `meme_jargons` — to convert real
group activity, late-night chatter, and emerging slang into strictly positive civilization
buffs, cultural waves, and dynamic storytelling hooks (never penalizing quiet groups).
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger("civ-mcp.eco")
SHANGHAI_TZ = timezone(timedelta(hours=8))


@dataclass
class EcoBuff:
    id: str
    name: str
    desc: str
    mods: dict[str, float] = field(default_factory=dict)
    accent: str = "gold"  # "gold" | "blue" | "purple"


@dataclass
class EcoSnapshot:
    available: bool = False
    msg_count_24h: int = 0
    active_speakers: int = 0
    top_speaker: str = ""
    night_owl_msgs: int = 0
    night_owl_name: str = ""
    top_memes: list[dict[str, Any]] = field(default_factory=list)
    recent_snippets: list[str] = field(default_factory=list)
    buffs: list[EcoBuff] = field(default_factory=list)

    def aggregate_mods(self) -> dict[str, float]:
        out: dict[str, float] = {}
        for b in self.buffs:
            for k, v in b.mods.items():
                out[k] = round(out.get(k, 0.0) + float(v), 4)
        return out

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "msg_count_24h": self.msg_count_24h,
            "active_speakers": self.active_speakers,
            "top_speaker": self.top_speaker,
            "night_owl_msgs": self.night_owl_msgs,
            "night_owl_name": self.night_owl_name,
            "top_memes": self.top_memes[:3],
            "buffs": [
                {"id": b.id, "name": b.name, "desc": b.desc, "accent": b.accent}
                for b in self.buffs
            ],
        }


def _open_ro(db_path: Path) -> sqlite3.Connection | None:
    if not db_path or not db_path.is_file():
        return None
    try:
        uri = f"file:{db_path.as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=3.0)
        conn.row_factory = sqlite3.Row
        return conn
    except Exception:
        return None


def _parse_ts(raw: str | datetime | None) -> datetime | None:
    if isinstance(raw, datetime):
        return (raw if raw.tzinfo else raw.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
    s = (str(raw) if raw is not None else "").strip()
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)
    except Exception:
        return None


def _fetch_ecology_rows_pg(
    state_dsn: str,
    channel_candidates: tuple[str, str],
    cutoff_24h: datetime,
) -> tuple[bool, list[dict[str, Any]], list[dict[str, Any]]] | None:
    try:
        import psycopg
        from psycopg.rows import dict_row

        with psycopg.connect(
            state_dsn,
            row_factory=dict_row,
            connect_timeout=3,
            options="-c statement_timeout=5000 -c default_transaction_read_only=on",
        ) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT actor_id, actor_name, content, ts
                    FROM events
                    WHERE channel IN (%s, %s)
                      AND role = 'user'
                      AND kind = 'message'
                      AND ts >= %s
                    ORDER BY seq DESC
                    LIMIT 300
                    """,
                    (channel_candidates[0], channel_candidates[1], cutoff_24h),
                )
                event_rows = list(cur.fetchall())
                meme_rows: list[dict[str, Any]] = []
                try:
                    cur.execute(
                        """
                        SELECT term, meaning, vibe, seen_count, status, last_seen_at
                        FROM meme_jargons
                        WHERE status IN ('confirmed', 'active', 'candidate')
                        ORDER BY seen_count DESC, updated_at DESC
                        LIMIT 5
                        """
                    )
                    meme_rows = list(cur.fetchall())
                except Exception:
                    meme_rows = []
                return True, event_rows, meme_rows
    except Exception as exc:
        log.warning("civ PG ecology query failed, trying SQLite fallback: %s", exc)
        return None


def _fetch_ecology_rows_sqlite(
    state_db_path: Path | None,
    channel_candidates: tuple[str, str],
    cutoff_iso: str,
) -> tuple[bool, list[dict[str, Any]], list[dict[str, Any]]] | None:
    if not state_db_path:
        return None
    conn = _open_ro(state_db_path)
    if conn is None:
        return None
    try:
        tables = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        available = "events" in tables
        event_rows: list[dict[str, Any]] = []
        meme_rows: list[dict[str, Any]] = []
        if "events" in tables:
            event_rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT actor_id, actor_name, content, ts
                    FROM events
                    WHERE channel IN (?, ?)
                      AND role = 'user'
                      AND kind = 'message'
                      AND ts >= ?
                    ORDER BY seq DESC
                    LIMIT 300
                    """,
                    (channel_candidates[0], channel_candidates[1], cutoff_iso),
                ).fetchall()
            ]
        if "meme_jargons" in tables:
            meme_rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT term, meaning, vibe, seen_count, status, last_seen_at
                    FROM meme_jargons
                    WHERE status IN ('confirmed', 'active', 'candidate')
                    ORDER BY seen_count DESC, updated_at DESC
                    LIMIT 5
                    """
                ).fetchall()
            ]
        return available, event_rows, meme_rows
    except Exception:
        return None
    finally:
        conn.close()


def inspect_group_ecology(
    state_db_path: Path | None,
    group_id: str,
    *,
    state_dsn: str = "",
    now: datetime | None = None,
) -> EcoSnapshot:
    """Safely inspect the last 24h of group chat activity & meme_jargons from PG or state.db."""
    snap = EcoSnapshot()
    ts_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cutoff_24h = ts_now - timedelta(hours=24)
    cutoff_iso = cutoff_24h.isoformat().replace("+00:00", "Z")
    channel_candidates = (f"qq:group:{group_id}", group_id)

    fetched = None
    if (state_dsn or "").strip():
        fetched = _fetch_ecology_rows_pg(state_dsn.strip(), channel_candidates, cutoff_24h)
    if fetched is None:
        fetched = _fetch_ecology_rows_sqlite(state_db_path, channel_candidates, cutoff_iso)
    if fetched is None:
        return snap

    available, rows, mrows = fetched
    snap.available = available

    speaker_counts: dict[str, int] = {}
    night_counts: dict[str, int] = {}
    snippets: list[str] = []

    for r in rows:
        content = str(r.get("content") or "").strip()
        if not content or content.startswith("/"):
            continue
        name = str(r.get("actor_name") or r.get("actor_id") or "群友").strip()
        snap.msg_count_24h += 1
        speaker_counts[name] = speaker_counts.get(name, 0) + 1

        dt = _parse_ts(r.get("ts"))
        if dt is not None:
            local_h = dt.astimezone(SHANGHAI_TZ).hour
            if 0 <= local_h < 5:
                snap.night_owl_msgs += 1
                night_counts[name] = night_counts.get(name, 0) + 1

        if len(snippets) < 12 and 6 <= len(content) <= 80:
            snippets.append(f"{name}：{content}")

    snap.active_speakers = len(speaker_counts)
    if speaker_counts:
        snap.top_speaker = max(speaker_counts.items(), key=lambda kv: kv[1])[0]
    if night_counts:
        snap.night_owl_name = max(night_counts.items(), key=lambda kv: kv[1])[0]
    snap.recent_snippets = list(reversed(snippets))

    for m in mrows:
        term = str(m.get("term") or "").strip()
        if not term:
            continue
        snap.top_memes.append(
            {
                "term": term,
                "meaning": str(m.get("meaning") or "").strip(),
                "vibe": str(m.get("vibe") or "").strip(),
                "seen_count": int(m.get("seen_count") or 1),
            }
        )

    # Translate real chat ecology into strictly positive buffs
    if snap.msg_count_24h >= 20 and snap.active_speakers >= 2:
        snap.buffs.append(
            EcoBuff(
                id="golden_chat",
                name="黄金盛世",
                desc=f"24h 群聊热火朝天（{snap.msg_count_24h}条/{snap.active_speakers}人）：全产出 +15%，文化再 +10%",
                mods={
                    "food_pct": 0.15,
                    "materials_pct": 0.15,
                    "science_pct": 0.15,
                    "culture_pct": 0.25,
                    "wealth_pct": 0.15,
                },
                accent="gold",
            )
        )
    elif snap.msg_count_24h >= 8:
        snap.buffs.append(
            EcoBuff(
                id="warm_hearth",
                name="市井熙攘",
                desc=f"群里暖意融融（24h {snap.msg_count_24h}条）：文化与国库产出 +10%",
                mods={"culture_pct": 0.10, "wealth_pct": 0.10},
                accent="gold",
            )
        )

    if snap.night_owl_msgs >= 3:
        who = f"（星象冠军：{snap.night_owl_name}）" if snap.night_owl_name else ""
        snap.buffs.append(
            EcoBuff(
                id="night_owls",
                name="不眠灯火",
                desc=f"深夜依然有人仰望星穹{who}：科研产出 +18%",
                mods={"science_pct": 0.18},
                accent="blue",
            )
        )

    if snap.top_memes:
        top = snap.top_memes[0]
        term = top["term"]
        snap.buffs.append(
            EcoBuff(
                id="meme_wave",
                name=f"「{term}」思潮",
                desc=f"群内热梗化作文化浪潮：文化 +15%，民心 +4",
                mods={"culture_pct": 0.15, "happiness_flat": 4.0},
                accent="purple",
            )
        )

    return snap
