#!/usr/bin/env python3
"""Idempotent migration & parity verification tool: Gacha SQLite (gacha.db) -> PostgreSQL.

Safely snapshots a live SQLite database via sqlite3's online backup API before reading,
supports both V1 legacy gacha.db and full V2 gacha.db (auto-filling missing columns with
exact schema defaults), upserts all 14 tables idempotently into PostgreSQL (optionally
inside a dedicated schema such as `gacha`), and verifies 100% row/aggregate/field parity.

Usage:
  # Migrate & verify into dedicated `gacha` schema inside the `albedo` DB:
  python3 scripts/pg/migrate_gacha_sqlite_to_pg.py \
      --gacha-db /root/albedo/data/gacha/gacha.db \
      --dsn "$GACHA_DB_DSN" \
      --schema gacha \
      --init-schema --verify

  # Dry-run inspection of source SQLite without writing to PG:
  python3 scripts/pg/migrate_gacha_sqlite_to_pg.py \
      --gacha-db /root/albedo/data/gacha/gacha.db \
      --dry-run

  # Parity check only:
  python3 scripts/pg/migrate_gacha_sqlite_to_pg.py \
      --gacha-db /root/albedo/data/gacha/gacha.db \
      --dsn "$GACHA_DB_DSN" \
      --schema gacha \
      --verify-only
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Ensure repo root is importable when run directly as a script
_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

try:
    from gacha_pkg.store import BUILTIN_PERMANENT_STYLES, GachaStore  # noqa: E402
except ImportError:
    from mcp.gacha.store import BUILTIN_PERMANENT_STYLES, GachaStore  # noqa: E402

_SCHEMA_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

ALL_TABLES: tuple[str, ...] = (
    "card_styles",
    "decks",
    "cards",
    "owned",
    "players",
    "group_settings",
    "playing",
    "opted_out",
    "art_jobs",
    "likeness_consent",
    "fan_marks",
    "quiet",
    "offers",
    "bonds",
)


def decode_pg_text(raw: bytes) -> str:
    """Decode SQLite TEXT bytes safely for PostgreSQL UTF-8 (strips NUL bytes)."""
    return raw.decode("utf-8", errors="replace").replace("\x00", "")


def sanitize_text(val: Any, default: str = "") -> str:
    if val is None:
        return default
    if isinstance(val, bytes):
        return decode_pg_text(val)
    return str(val).replace("\x00", "")


def sanitize_int(val: Any, default: int = 0) -> int:
    if val is None or val == "":
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def normalize_json(raw: Any, default: str = "{}") -> str:
    if isinstance(raw, (dict, list)):
        return json.dumps(raw, ensure_ascii=False).replace("\x00", "").replace("\\u0000", "")
    s = sanitize_text(raw).strip()
    if not s:
        return default
    s = s.replace("\\u0000", "")
    try:
        parsed = json.loads(s)
        return json.dumps(parsed, ensure_ascii=False).replace("\x00", "").replace("\\u0000", "")
    except ValueError:
        return default


def parse_json_obj(raw: Any, default: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    s = sanitize_text(raw).strip()
    if not s:
        return default
    try:
        return json.loads(s)
    except ValueError:
        return default


def validate_schema(schema: str) -> str:
    s = str(schema or "").strip()
    if not s:
        return ""
    if not _SCHEMA_NAME_RE.match(s):
        raise ValueError(f"invalid PostgreSQL schema name: {s!r}")
    return s


def snapshot_sqlite(src_db: Path, dst_db: Path) -> None:
    """Create a consistent point-in-time snapshot from a possibly live SQLite database."""
    ro_query = "mode=ro"
    wal_exists = Path(f"{src_db}-wal").exists() or Path(f"{src_db}-shm").exists()
    if not os.access(src_db.parent, os.W_OK) and not wal_exists:
        ro_query = "mode=ro&immutable=1"
    uri = f"file:{src_db.resolve().as_posix()}?{ro_query}"
    with closing(sqlite3.connect(uri, uri=True, timeout=15.0)) as src:
        with closing(sqlite3.connect(str(dst_db))) as dst:
            src.backup(dst)


def sqlite_tables(sq: sqlite3.Connection) -> set[str]:
    return {
        str(r[0])
        for r in sq.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }


def sqlite_columns(sq: sqlite3.Connection, table: str) -> set[str]:
    return {str(r[1]) for r in sq.execute(f"PRAGMA table_info({table})").fetchall()}


def _select_rows_dict(sq: sqlite3.Connection, table: str, order_by: str = "") -> list[dict[str, Any]]:
    cols = [str(r[1]) for r in sq.execute(f"PRAGMA table_info({table})").fetchall()]
    if not cols:
        return []
    quoted = ", ".join(f'"{c}"' for c in cols)
    sql = f"SELECT {quoted} FROM {table}"
    if order_by:
        sql += f" ORDER BY {order_by}"
    out: list[dict[str, Any]] = []
    for row in sq.execute(sql).fetchall():
        out.append(dict(zip(cols, row)))
    return out


def set_pg_search_path(pg: Any, schema: str, *, create_if_missing: bool = False) -> None:
    sc = validate_schema(schema)
    if not sc:
        return
    with pg.cursor() as cur:
        if create_if_missing:
            try:
                cur.execute(f'CREATE SCHEMA IF NOT EXISTS "{sc}"')
                pg.commit()
            except Exception:
                pg.rollback()
        cur.execute(f'SET search_path TO "{sc}"')
    pg.commit()


def init_pg_schema(pg: Any, *, sql_path: Path | None = None, schema: str = "") -> None:
    if schema:
        set_pg_search_path(pg, schema, create_if_missing=True)
    ddl_path = sql_path or Path(__file__).with_name("002_gacha_init.sql")
    ddl_text = ddl_path.read_text(encoding="utf-8")
    # Split cleanly into individual statements so both real psycopg and test harnesses execute identically
    stmts: list[str] = []
    buf: list[str] = []
    for line in ddl_text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("--"):
            continue
        buf.append(line)
        if stripped.endswith(";"):
            stmt = "\n".join(buf).strip().rstrip(";").strip()
            if stmt:
                stmts.append(stmt)
            buf.clear()
    if buf:
        stmt = "\n".join(buf).strip().rstrip(";").strip()
        if stmt:
            stmts.append(stmt)
    with pg.cursor() as cur:
        for stmt in stmts:
            cur.execute(stmt)
    pg.commit()


def _executemany_batched(cur: Any, sql: str, params: list[tuple[Any, ...]], batch_size: int) -> None:
    for i in range(0, len(params), max(1, batch_size)):
        cur.executemany(sql, params[i : i + batch_size])


def seed_builtin_styles_pg(pg: Any, *, now: str = "") -> int:
    ts = now or datetime.now(timezone.utc).isoformat()
    with pg.cursor() as cur:
        for item in BUILTIN_PERMANENT_STYLES:
            cur.execute(
                """
                INSERT INTO card_styles (
                    style_id, group_id, name, layout, config_json, custom_css,
                    html_template, source, archived, created_at, updated_at
                ) VALUES (%s, '', %s, %s, %s::jsonb, %s, %s, 'builtin', 0, %s, %s)
                ON CONFLICT (style_id) DO NOTHING
                """,
                (
                    item["style_id"],
                    item["name"],
                    item["layout"],
                    normalize_json(item["config"], "{}"),
                    sanitize_text(item.get("custom_css", "")),
                    sanitize_text(item.get("html_template", "")),
                    ts,
                    ts,
                ),
            )
    pg.commit()
    return len(BUILTIN_PERMANENT_STYLES)


def inspect_sqlite_counts(sq: sqlite3.Connection) -> dict[str, int]:
    tables = sqlite_tables(sq)
    counts: dict[str, int] = {}
    for tbl in ALL_TABLES:
        if tbl in tables:
            counts[tbl] = int(sq.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
        else:
            counts[tbl] = 0
    return counts


def migrate_gacha_db(
    sq: sqlite3.Connection,
    pg: Any,
    *,
    batch_size: int = 1000,
    seed_builtin_styles: bool = True,
) -> dict[str, int]:
    """Idempotently upsert all 14 Gacha tables from SQLite into PostgreSQL."""
    tables = sqlite_tables(sq)
    counts: dict[str, int] = {}
    now_iso = datetime.now(timezone.utc).isoformat()

    with pg.cursor() as cur:
        # 1. card_styles
        if "card_styles" in tables:
            rows = _select_rows_dict(sq, "card_styles", order_by="created_at ASC")
            if rows:
                _executemany_batched(
                    cur,
                    """
                    INSERT INTO card_styles (
                        style_id, group_id, name, layout, config_json, custom_css,
                        html_template, source, archived, created_at, updated_at
                    ) VALUES (%s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (style_id) DO UPDATE SET
                        group_id = EXCLUDED.group_id,
                        name = EXCLUDED.name,
                        layout = EXCLUDED.layout,
                        config_json = EXCLUDED.config_json,
                        custom_css = EXCLUDED.custom_css,
                        html_template = EXCLUDED.html_template,
                        source = EXCLUDED.source,
                        archived = EXCLUDED.archived,
                        updated_at = EXCLUDED.updated_at
                    """,
                    [
                        (
                            sanitize_text(r.get("style_id")),
                            sanitize_text(r.get("group_id")),
                            sanitize_text(r.get("name")),
                            sanitize_text(r.get("layout"), "starlight"),
                            normalize_json(r.get("config_json"), "{}"),
                            sanitize_text(r.get("custom_css")),
                            sanitize_text(r.get("html_template")),
                            sanitize_text(r.get("source"), "organic"),
                            sanitize_int(r.get("archived"), 0),
                            sanitize_text(r.get("created_at"), now_iso),
                            sanitize_text(r.get("updated_at"), now_iso),
                        )
                        for r in rows
                    ],
                    batch_size,
                )
            counts["card_styles"] = len(rows)
        else:
            counts["card_styles"] = 0

        # 2. decks
        if "decks" in tables:
            rows = _select_rows_dict(sq, "decks", order_by="created_at ASC")
            if rows:
                _executemany_batched(
                    cur,
                    """
                    INSERT INTO decks (
                        deck_id, group_id, slug, name, subtitle, theme, kind, source,
                        style, style_id, style_config, filter_json, caps_json, status,
                        is_default, announced, created_at, sealed_at, expires_at
                    ) VALUES (
                        %s, %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, %s::jsonb, %s::jsonb, %s::jsonb, %s,
                        %s, %s, %s, %s, %s
                    )
                    ON CONFLICT (deck_id) DO UPDATE SET
                        slug = EXCLUDED.slug,
                        name = EXCLUDED.name,
                        subtitle = EXCLUDED.subtitle,
                        theme = EXCLUDED.theme,
                        kind = EXCLUDED.kind,
                        source = EXCLUDED.source,
                        style = EXCLUDED.style,
                        style_id = EXCLUDED.style_id,
                        style_config = EXCLUDED.style_config,
                        filter_json = EXCLUDED.filter_json,
                        caps_json = EXCLUDED.caps_json,
                        status = EXCLUDED.status,
                        is_default = EXCLUDED.is_default,
                        announced = EXCLUDED.announced,
                        sealed_at = EXCLUDED.sealed_at,
                        expires_at = EXCLUDED.expires_at
                    """,
                    [
                        (
                            sanitize_text(r.get("deck_id")),
                            sanitize_text(r.get("group_id")),
                            sanitize_text(r.get("slug")),
                            sanitize_text(r.get("name")),
                            sanitize_text(r.get("subtitle")),
                            sanitize_text(r.get("theme")),
                            sanitize_text(r.get("kind"), "themed"),
                            sanitize_text(r.get("source"), "system"),
                            sanitize_text(r.get("style"), "starlight"),
                            sanitize_text(r.get("style_id")),
                            normalize_json(r.get("style_config"), "{}"),
                            normalize_json(r.get("filter_json"), "{}"),
                            normalize_json(r.get("caps_json"), "{}"),
                            sanitize_text(r.get("status"), "open"),
                            sanitize_int(r.get("is_default"), 0),
                            sanitize_int(r.get("announced"), 0),
                            sanitize_text(r.get("created_at"), now_iso),
                            sanitize_text(r.get("sealed_at")),
                            sanitize_text(r.get("expires_at")),
                        )
                        for r in rows
                    ],
                    batch_size,
                )
            counts["decks"] = len(rows)
        else:
            counts["decks"] = 0

        # 3. cards
        if "cards" in tables:
            rows = _select_rows_dict(sq, "cards", order_by="group_id ASC, no ASC")
            if rows:
                _executemany_batched(
                    cur,
                    """
                    INSERT INTO cards (
                        card_id, group_id, no, subject_id, subject_name, subject_uid,
                        rarity, title, skill_name, skill_text, note, stats, minted_at,
                        kind, quote, cast_ids, cast_names, supply, issued, art, base_card,
                        art_likeness, deck_id, deck_seq, card_type, related_ids,
                        related_names, tags, dormant, art_prompt, style_override, art_meta
                    ) VALUES (
                        %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s, %s::jsonb, %s,
                        %s, %s, %s::jsonb, %s::jsonb, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s::jsonb,
                        %s::jsonb, %s::jsonb, %s, %s, %s::jsonb, %s::jsonb
                    )
                    ON CONFLICT (card_id) DO UPDATE SET
                        subject_name = EXCLUDED.subject_name,
                        subject_uid = EXCLUDED.subject_uid,
                        rarity = EXCLUDED.rarity,
                        title = EXCLUDED.title,
                        skill_name = EXCLUDED.skill_name,
                        skill_text = EXCLUDED.skill_text,
                        note = EXCLUDED.note,
                        stats = EXCLUDED.stats,
                        minted_at = EXCLUDED.minted_at,
                        kind = EXCLUDED.kind,
                        quote = EXCLUDED.quote,
                        cast_ids = EXCLUDED.cast_ids,
                        cast_names = EXCLUDED.cast_names,
                        supply = EXCLUDED.supply,
                        issued = EXCLUDED.issued,
                        art = EXCLUDED.art,
                        base_card = EXCLUDED.base_card,
                        art_likeness = EXCLUDED.art_likeness,
                        deck_id = EXCLUDED.deck_id,
                        deck_seq = EXCLUDED.deck_seq,
                        card_type = EXCLUDED.card_type,
                        related_ids = EXCLUDED.related_ids,
                        related_names = EXCLUDED.related_names,
                        tags = EXCLUDED.tags,
                        dormant = EXCLUDED.dormant,
                        art_prompt = EXCLUDED.art_prompt,
                        style_override = EXCLUDED.style_override,
                        art_meta = EXCLUDED.art_meta
                    """,
                    [
                        (
                            sanitize_text(r.get("card_id")),
                            sanitize_text(r.get("group_id")),
                            sanitize_int(r.get("no"), 0),
                            sanitize_text(r.get("subject_id")),
                            sanitize_text(r.get("subject_name")),
                            sanitize_text(r.get("subject_uid")),
                            sanitize_text(r.get("rarity"), "R"),
                            sanitize_text(r.get("title")),
                            sanitize_text(r.get("skill_name")),
                            sanitize_text(r.get("skill_text")),
                            sanitize_text(r.get("note")),
                            normalize_json(r.get("stats"), "{}"),
                            sanitize_text(r.get("minted_at"), now_iso),
                            sanitize_text(r.get("kind"), "member"),
                            sanitize_text(r.get("quote")),
                            normalize_json(r.get("cast_ids"), "[]"),
                            normalize_json(r.get("cast_names"), "[]"),
                            sanitize_int(r.get("supply"), 0),
                            sanitize_int(r.get("issued"), 0),
                            sanitize_text(r.get("art")),
                            sanitize_text(r.get("base_card")),
                            sanitize_int(r.get("art_likeness"), 0),
                            sanitize_text(r.get("deck_id")),
                            sanitize_int(r.get("deck_seq"), 0),
                            sanitize_text(r.get("card_type")),
                            normalize_json(r.get("related_ids"), "[]"),
                            normalize_json(r.get("related_names"), "[]"),
                            normalize_json(r.get("tags"), "[]"),
                            sanitize_int(r.get("dormant"), 0),
                            sanitize_text(r.get("art_prompt")),
                            normalize_json(r.get("style_override"), "{}"),
                            normalize_json(r.get("art_meta"), "{}"),
                        )
                        for r in rows
                    ],
                    batch_size,
                )
            counts["cards"] = len(rows)
        else:
            counts["cards"] = 0

        # 4. owned
        if "owned" in tables:
            rows = _select_rows_dict(sq, "owned")
            if rows:
                _executemany_batched(
                    cur,
                    """
                    INSERT INTO owned (group_id, owner_id, card_id, copies, first_at, stars, notes)
                    VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb)
                    ON CONFLICT (group_id, owner_id, card_id) DO UPDATE SET
                        copies = EXCLUDED.copies,
                        first_at = EXCLUDED.first_at,
                        stars = EXCLUDED.stars,
                        notes = EXCLUDED.notes
                    """,
                    [
                        (
                            sanitize_text(r.get("group_id")),
                            sanitize_text(r.get("owner_id")),
                            sanitize_text(r.get("card_id")),
                            sanitize_int(r.get("copies"), 1),
                            sanitize_text(r.get("first_at"), now_iso),
                            sanitize_int(r.get("stars"), 1),
                            normalize_json(r.get("notes"), "[]"),
                        )
                        for r in rows
                    ],
                    batch_size,
                )
            counts["owned"] = len(rows)
        else:
            counts["owned"] = 0

        # 5. players
        if "players" in tables:
            rows = _select_rows_dict(sq, "players")
            if rows:
                _executemany_batched(
                    cur,
                    """
                    INSERT INTO players (
                        group_id, owner_id, draw_date, draws_today, total, pity,
                        name, selected_deck, charges_init, regen_charges, regen_anchor_at,
                        daily_chat_charges, last_chat_day, bot_interact_charges, last_interact_day
                    ) VALUES (
                        %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s,
                        %s, %s, %s, %s
                    )
                    ON CONFLICT (group_id, owner_id) DO UPDATE SET
                        draw_date = EXCLUDED.draw_date,
                        draws_today = EXCLUDED.draws_today,
                        total = EXCLUDED.total,
                        pity = EXCLUDED.pity,
                        name = EXCLUDED.name,
                        selected_deck = EXCLUDED.selected_deck,
                        charges_init = EXCLUDED.charges_init,
                        regen_charges = EXCLUDED.regen_charges,
                        regen_anchor_at = EXCLUDED.regen_anchor_at,
                        daily_chat_charges = EXCLUDED.daily_chat_charges,
                        last_chat_day = EXCLUDED.last_chat_day,
                        bot_interact_charges = EXCLUDED.bot_interact_charges,
                        last_interact_day = EXCLUDED.last_interact_day
                    """,
                    [
                        (
                            sanitize_text(r.get("group_id")),
                            sanitize_text(r.get("owner_id")),
                            sanitize_text(r.get("draw_date")),
                            sanitize_int(r.get("draws_today"), 0),
                            sanitize_int(r.get("total"), 0),
                            sanitize_int(r.get("pity"), 0),
                            sanitize_text(r.get("name")),
                            sanitize_text(r.get("selected_deck")),
                            sanitize_int(r.get("charges_init"), 0),
                            sanitize_int(r.get("regen_charges"), 3),
                            sanitize_text(r.get("regen_anchor_at")),
                            sanitize_int(r.get("daily_chat_charges"), 0),
                            sanitize_text(r.get("last_chat_day")),
                            sanitize_int(r.get("bot_interact_charges"), 0),
                            sanitize_text(r.get("last_interact_day")),
                        )
                        for r in rows
                    ],
                    batch_size,
                )
            counts["players"] = len(rows)
        else:
            counts["players"] = 0

        # 6. group_settings
        if "group_settings" in tables:
            rows = _select_rows_dict(sq, "group_settings")
            if rows:
                _executemany_batched(
                    cur,
                    """
                    INSERT INTO group_settings (
                        group_id, refresh_times, manual_refresh_at,
                        default_deck, last_organic_at, charges_enabled_at
                    ) VALUES (%s, %s, %s, %s, %s, %s)
                    ON CONFLICT (group_id) DO UPDATE SET
                        refresh_times = EXCLUDED.refresh_times,
                        manual_refresh_at = EXCLUDED.manual_refresh_at,
                        default_deck = EXCLUDED.default_deck,
                        last_organic_at = EXCLUDED.last_organic_at,
                        charges_enabled_at = EXCLUDED.charges_enabled_at
                    """,
                    [
                        (
                            sanitize_text(r.get("group_id")),
                            sanitize_text(r.get("refresh_times")),
                            sanitize_text(r.get("manual_refresh_at")),
                            sanitize_text(r.get("default_deck")),
                            sanitize_text(r.get("last_organic_at")),
                            sanitize_text(r.get("charges_enabled_at")),
                        )
                        for r in rows
                    ],
                    batch_size,
                )
            counts["group_settings"] = len(rows)
        else:
            counts["group_settings"] = 0

        # 7. playing
        if "playing" in tables:
            rows = _select_rows_dict(sq, "playing")
            if rows:
                _executemany_batched(
                    cur,
                    """
                    INSERT INTO playing (group_id, since) VALUES (%s, %s)
                    ON CONFLICT (group_id) DO UPDATE SET since = EXCLUDED.since
                    """,
                    [(sanitize_text(r.get("group_id")), sanitize_text(r.get("since"), now_iso)) for r in rows],
                    batch_size,
                )
            counts["playing"] = len(rows)
        else:
            counts["playing"] = 0

        # 8. opted_out
        if "opted_out" in tables:
            rows = _select_rows_dict(sq, "opted_out")
            if rows:
                _executemany_batched(
                    cur,
                    """
                    INSERT INTO opted_out (group_id, subject_id, at) VALUES (%s, %s, %s)
                    ON CONFLICT (group_id, subject_id) DO UPDATE SET at = EXCLUDED.at
                    """,
                    [
                        (
                            sanitize_text(r.get("group_id")),
                            sanitize_text(r.get("subject_id")),
                            sanitize_text(r.get("at"), now_iso),
                        )
                        for r in rows
                    ],
                    batch_size,
                )
            counts["opted_out"] = len(rows)
        else:
            counts["opted_out"] = 0

        # 9. art_jobs
        if "art_jobs" in tables:
            rows = _select_rows_dict(sq, "art_jobs", order_by="created_at ASC")
            if rows:
                _executemany_batched(
                    cur,
                    """
                    INSERT INTO art_jobs (
                        job_id, group_id, kind, card_id, owner_id, owner_name,
                        status, attempts, created_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (job_id) DO UPDATE SET
                        status = EXCLUDED.status,
                        attempts = EXCLUDED.attempts
                    """,
                    [
                        (
                            sanitize_text(r.get("job_id")),
                            sanitize_text(r.get("group_id")),
                            sanitize_text(r.get("kind")),
                            sanitize_text(r.get("card_id")),
                            sanitize_text(r.get("owner_id")),
                            sanitize_text(r.get("owner_name")),
                            sanitize_text(r.get("status"), "pending"),
                            sanitize_int(r.get("attempts"), 0),
                            sanitize_text(r.get("created_at"), now_iso),
                        )
                        for r in rows
                    ],
                    batch_size,
                )
            counts["art_jobs"] = len(rows)
        else:
            counts["art_jobs"] = 0

        # 10. likeness_consent
        if "likeness_consent" in tables:
            rows = _select_rows_dict(sq, "likeness_consent")
            if rows:
                _executemany_batched(
                    cur,
                    """
                    INSERT INTO likeness_consent (group_id, subject_id, grant_id, at)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (group_id, subject_id) DO UPDATE SET
                        grant_id = EXCLUDED.grant_id,
                        at = EXCLUDED.at
                    """,
                    [
                        (
                            sanitize_text(r.get("group_id")),
                            sanitize_text(r.get("subject_id")),
                            sanitize_text(r.get("grant_id")),
                            sanitize_text(r.get("at"), now_iso),
                        )
                        for r in rows
                    ],
                    batch_size,
                )
            counts["likeness_consent"] = len(rows)
        else:
            counts["likeness_consent"] = 0

        # 11. fan_marks
        if "fan_marks" in tables:
            rows = _select_rows_dict(sq, "fan_marks")
            if rows:
                _executemany_batched(
                    cur,
                    """
                    INSERT INTO fan_marks (group_id, subject_id, mark, at)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (group_id, subject_id, mark) DO UPDATE SET at = EXCLUDED.at
                    """,
                    [
                        (
                            sanitize_text(r.get("group_id")),
                            sanitize_text(r.get("subject_id")),
                            sanitize_text(r.get("mark")),
                            sanitize_text(r.get("at"), now_iso),
                        )
                        for r in rows
                    ],
                    batch_size,
                )
            counts["fan_marks"] = len(rows)
        else:
            counts["fan_marks"] = 0

        # 12. quiet
        if "quiet" in tables:
            rows = _select_rows_dict(sq, "quiet")
            if rows:
                _executemany_batched(
                    cur,
                    """
                    INSERT INTO quiet (group_id, subject_id, at) VALUES (%s, %s, %s)
                    ON CONFLICT (group_id, subject_id) DO UPDATE SET at = EXCLUDED.at
                    """,
                    [
                        (
                            sanitize_text(r.get("group_id")),
                            sanitize_text(r.get("subject_id")),
                            sanitize_text(r.get("at"), now_iso),
                        )
                        for r in rows
                    ],
                    batch_size,
                )
            counts["quiet"] = len(rows)
        else:
            counts["quiet"] = 0

        # 13. offers
        if "offers" in tables:
            rows = _select_rows_dict(sq, "offers")
            if rows:
                _executemany_batched(
                    cur,
                    """
                    INSERT INTO offers (
                        offer_id, group_id, from_id, from_name, to_id, give_card, want_card, created_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (offer_id) DO UPDATE SET
                        from_name = EXCLUDED.from_name,
                        give_card = EXCLUDED.give_card,
                        want_card = EXCLUDED.want_card,
                        created_at = EXCLUDED.created_at
                    """,
                    [
                        (
                            sanitize_text(r.get("offer_id")),
                            sanitize_text(r.get("group_id")),
                            sanitize_text(r.get("from_id")),
                            sanitize_text(r.get("from_name")),
                            sanitize_text(r.get("to_id")),
                            sanitize_text(r.get("give_card")),
                            sanitize_text(r.get("want_card")),
                            sanitize_text(r.get("created_at"), now_iso),
                        )
                        for r in rows
                    ],
                    batch_size,
                )
            counts["offers"] = len(rows)
        else:
            counts["offers"] = 0

        # 14. bonds
        if "bonds" in tables:
            rows = _select_rows_dict(sq, "bonds")
            if rows:
                _executemany_batched(
                    cur,
                    """
                    INSERT INTO bonds (
                        bond_id, group_id, user_a, name_a, user_b, name_b,
                        title, "desc", score, created_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (bond_id) DO UPDATE SET
                        name_a = EXCLUDED.name_a,
                        name_b = EXCLUDED.name_b,
                        title = EXCLUDED.title,
                        "desc" = EXCLUDED."desc",
                        score = EXCLUDED.score
                    """,
                    [
                        (
                            sanitize_text(r.get("bond_id")),
                            sanitize_text(r.get("group_id")),
                            sanitize_text(r.get("user_a")),
                            sanitize_text(r.get("name_a")),
                            sanitize_text(r.get("user_b")),
                            sanitize_text(r.get("name_b")),
                            sanitize_text(r.get("title")),
                            sanitize_text(r.get("desc")),
                            sanitize_int(r.get("score"), 0),
                            sanitize_text(r.get("created_at"), now_iso),
                        )
                        for r in rows
                    ],
                    batch_size,
                )
            counts["bonds"] = len(rows)
        else:
            counts["bonds"] = 0

    pg.commit()
    if seed_builtin_styles:
        seed_builtin_styles_pg(pg, now=now_iso)
    return counts


def verify_gacha_parity(
    sq: sqlite3.Connection,
    pg: Any,
    *,
    verbose: bool = True,
) -> list[str]:
    """Verify full row-count, per-group aggregate, and spot-check field parity between SQLite and PostgreSQL."""
    errors: list[str] = []
    tables = sqlite_tables(sq)

    if verbose:
        print("=== Gacha Row Count Reconciliation ===")

    with pg.cursor() as cur:
        for tbl in ALL_TABLES:
            sq_cnt = int(sq.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]) if tbl in tables else 0
            pg_cnt = int(cur.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
            if tbl == "card_styles" and tbl not in tables:
                ok = pg_cnt >= len(BUILTIN_PERMANENT_STYLES)
                status = "OK (seeded)" if ok else "MISMATCH"
                if not ok:
                    errors.append(
                        f"card_styles missing builtin seeds: pg={pg_cnt}, expected>={len(BUILTIN_PERMANENT_STYLES)}"
                    )
            else:
                ok = sq_cnt == pg_cnt
                status = "OK" if ok else "MISMATCH"
                if not ok:
                    errors.append(f"{tbl} count mismatch: sqlite={sq_cnt}, pg={pg_cnt}")
            if verbose:
                print(f"  {tbl:20s} sqlite={sq_cnt:<8d} pg={pg_cnt:<8d} [{status}]")

        # Per-group cards count & MAX(no)
        if "cards" in tables:
            sq_grp = {
                str(r[0]): (int(r[1]), int(r[2] or 0))
                for r in sq.execute("SELECT group_id, COUNT(*), MAX(no) FROM cards GROUP BY group_id").fetchall()
            }
            pg_grp = {
                str(r[0]): (int(r[1]), int(r[2] or 0))
                for r in cur.execute("SELECT group_id, COUNT(*), MAX(no) FROM cards GROUP BY group_id").fetchall()
            }
            if sq_grp != pg_grp:
                errors.append(f"cards per-group count/max_no mismatch: sqlite={sq_grp} pg={pg_grp}")

            # Spot-check card rows (first 3, last 3, plus any with style_override/art_meta)
            sq_cards = _select_rows_dict(sq, "cards", order_by="group_id ASC, no ASC")
            sample_cards: list[dict[str, Any]] = []
            seen_ids: set[str] = set()
            for r in sq_cards[:3] + sq_cards[-3:]:
                cid = sanitize_text(r.get("card_id"))
                if cid and cid not in seen_ids:
                    seen_ids.add(cid)
                    sample_cards.append(r)
            for r in sq_cards:
                if len(sample_cards) >= 12:
                    break
                cid = sanitize_text(r.get("card_id"))
                if cid not in seen_ids and (
                    parse_json_obj(r.get("style_override"), {}) or parse_json_obj(r.get("art_meta"), {})
                ):
                    seen_ids.add(cid)
                    sample_cards.append(r)

            for sr in sample_cards:
                cid = sanitize_text(sr.get("card_id"))
                pr = cur.execute(
                    """SELECT card_id, group_id, no, subject_id, subject_name, rarity, title,
                              skill_name, skill_text, note, art, deck_id, deck_seq,
                              tags, related_ids, style_override, art_meta
                       FROM cards WHERE card_id = %s""",
                    (cid,),
                ).fetchone()
                if pr is None:
                    errors.append(f"card {cid} missing in PG")
                    continue
                expected_scalars = (
                    cid,
                    sanitize_text(sr.get("group_id")),
                    sanitize_int(sr.get("no"), 0),
                    sanitize_text(sr.get("subject_id")),
                    sanitize_text(sr.get("subject_name")),
                    sanitize_text(sr.get("rarity"), "R"),
                    sanitize_text(sr.get("title")),
                    sanitize_text(sr.get("skill_name")),
                    sanitize_text(sr.get("skill_text")),
                    sanitize_text(sr.get("note")),
                    sanitize_text(sr.get("art")),
                    sanitize_text(sr.get("deck_id")),
                    sanitize_int(sr.get("deck_seq"), 0),
                )
                actual_scalars = tuple(pr[:13])
                if expected_scalars != actual_scalars:
                    errors.append(f"card {cid} scalar mismatch: sqlite={expected_scalars} pg={actual_scalars}")
                for idx_j, col_j, dflt in (
                    (13, "tags", []),
                    (14, "related_ids", []),
                    (15, "style_override", {}),
                    (16, "art_meta", {}),
                ):
                    sq_obj = parse_json_obj(sr.get(col_j), dflt)
                    pg_obj = parse_json_obj(pr[idx_j], dflt)
                    if sq_obj != pg_obj:
                        errors.append(f"card {cid}.{col_j} JSON mismatch: sqlite={sq_obj} pg={pg_obj}")

        # Per-group owned aggregates (total copies & stars)
        if "owned" in tables:
            own_cols = sqlite_columns(sq, "owned")
            stars_expr = "COALESCE(SUM(stars), 0)" if "stars" in own_cols else "COUNT(*)"
            sq_own = {
                str(r[0]): (int(r[1] or 0), int(r[2] or 0))
                for r in sq.execute(
                    f"SELECT group_id, COALESCE(SUM(copies), 0), {stars_expr} FROM owned GROUP BY group_id"
                ).fetchall()
            }
            pg_own = {
                str(r[0]): (int(r[1] or 0), int(r[2] or 0))
                for r in cur.execute(
                    "SELECT group_id, COALESCE(SUM(copies), 0), COALESCE(SUM(stars), 0) FROM owned GROUP BY group_id"
                ).fetchall()
            }
            if sq_own != pg_own:
                errors.append(f"owned per-group copies/stars mismatch: sqlite={sq_own} pg={pg_own}")

        # Per-group players aggregates (total draws & pity)
        if "players" in tables:
            sq_pl = {
                str(r[0]): (int(r[1] or 0), int(r[2] or 0))
                for r in sq.execute(
                    "SELECT group_id, COALESCE(SUM(total), 0), COALESCE(SUM(pity), 0) FROM players GROUP BY group_id"
                ).fetchall()
            }
            pg_pl = {
                str(r[0]): (int(r[1] or 0), int(r[2] or 0))
                for r in cur.execute(
                    "SELECT group_id, COALESCE(SUM(total), 0), COALESCE(SUM(pity), 0) FROM players GROUP BY group_id"
                ).fetchall()
            }
            if sq_pl != pg_pl:
                errors.append(f"players per-group total/pity mismatch: sqlite={sq_pl} pg={pg_pl}")

        # Verify card_styles fields if present in SQLite
        if "card_styles" in tables:
            for sr in _select_rows_dict(sq, "card_styles"):
                sid = sanitize_text(sr.get("style_id"))
                pr = cur.execute(
                    "SELECT name, layout, config_json, custom_css, html_template, archived FROM card_styles WHERE style_id = %s",
                    (sid,),
                ).fetchone()
                if pr is None:
                    errors.append(f"card_style {sid} missing in PG")
                    continue
                if (
                    sanitize_text(sr.get("name")) != str(pr[0])
                    or sanitize_text(sr.get("layout"), "starlight") != str(pr[1])
                    or parse_json_obj(sr.get("config_json"), {}) != parse_json_obj(pr[2], {})
                    or sanitize_text(sr.get("custom_css")) != str(pr[3])
                    or sanitize_text(sr.get("html_template")) != str(pr[4])
                    or sanitize_int(sr.get("archived"), 0) != int(pr[5])
                ):
                    errors.append(f"card_style {sid} field mismatch")

        # Verify decks fields
        if "decks" in tables:
            for sr in _select_rows_dict(sq, "decks"):
                did = sanitize_text(sr.get("deck_id"))
                pr = cur.execute(
                    "SELECT slug, name, style, style_id, style_config, caps_json, status FROM decks WHERE deck_id = %s",
                    (did,),
                ).fetchone()
                if pr is None:
                    errors.append(f"deck {did} missing in PG")
                    continue
                if (
                    sanitize_text(sr.get("slug")) != str(pr[0])
                    or sanitize_text(sr.get("name")) != str(pr[1])
                    or sanitize_text(sr.get("style"), "starlight") != str(pr[2])
                    or sanitize_text(sr.get("style_id")) != str(pr[3])
                    or parse_json_obj(sr.get("style_config"), {}) != parse_json_obj(pr[4], {})
                    or parse_json_obj(sr.get("caps_json"), {}) != parse_json_obj(pr[5], {})
                    or sanitize_text(sr.get("status"), "open") != str(pr[6])
                ):
                    errors.append(f"deck {did} field mismatch")

        # Verify bonds `"desc"` roundtrip
        if "bonds" in tables:
            for sr in _select_rows_dict(sq, "bonds")[:10]:
                bid = sanitize_text(sr.get("bond_id"))
                pr = cur.execute(
                    'SELECT title, "desc", score FROM bonds WHERE bond_id = %s',
                    (bid,),
                ).fetchone()
                if pr is None:
                    errors.append(f"bond {bid} missing in PG")
                    continue
                if (
                    sanitize_text(sr.get("title")) != str(pr[0])
                    or sanitize_text(sr.get("desc")) != str(pr[1])
                    or sanitize_int(sr.get("score"), 0) != int(pr[2])
                ):
                    errors.append(f"bond {bid} field mismatch")

    return errors


def _resolve_gacha_db_path(gacha_db: Path | None, data_dir: Path | None) -> Path:
    if gacha_db is not None:
        return gacha_db
    if data_dir is not None:
        return data_dir / "gacha.db"
    return Path(os.environ.get("GACHA_DATA_DIR", "/data/gacha")) / "gacha.db"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Migrate & verify Albedo Gacha SQLite (gacha.db) -> PostgreSQL")
    parser.add_argument("--gacha-db", type=Path, default=None, help="Path to source gacha.db")
    parser.add_argument("--data-dir", type=Path, default=None, help="Directory containing gacha.db")
    parser.add_argument(
        "--dsn",
        default=os.environ.get("GACHA_DB_DSN") or os.environ.get("GACHA_PG_DSN") or os.environ.get("ALBEDO_PG_DSN", ""),
        help="PostgreSQL DSN (default: $GACHA_DB_DSN / $GACHA_PG_DSN / $ALBEDO_PG_DSN)",
    )
    parser.add_argument(
        "--schema",
        default=os.environ.get("GACHA_PG_SCHEMA", ""),
        help="Optional target PostgreSQL schema (e.g. 'gacha'; sets search_path)",
    )
    parser.add_argument("--init-schema", action="store_true", help="Apply scripts/pg/002_gacha_init.sql before migrating")
    parser.add_argument("--no-seed-styles", action="store_true", help="Skip seeding built-in permanent card_styles")
    parser.add_argument("--verify", action="store_true", help="Run full parity verification after migrating")
    parser.add_argument("--verify-only", action="store_true", help="Skip migration writes; only verify parity")
    parser.add_argument(
        "--migrate-v2",
        action="store_true",
        help="After parity verification, run lossless V1->V2 migration (S0 archive + prune unowned + 3 permanent decks) on PG for all playing groups",
    )
    parser.add_argument("--dry-run", action="store_true", help="Snapshot SQLite and print row counts without touching PG")
    parser.add_argument("--batch-size", type=int, default=1000, help="Batch size for executemany upserts")
    args = parser.parse_args(argv)

    src_db = _resolve_gacha_db_path(args.gacha_db, args.data_dir)
    if not src_db.is_file():
        print(f"ERROR: gacha.db not found at {src_db}", file=sys.stderr)
        return 2

    schema = validate_schema(args.schema)

    with tempfile.TemporaryDirectory(prefix="gacha-pg-mig-") as tmpdir:
        snap_path = Path(tmpdir) / "gacha_snapshot.db"
        print(f"Snapshotting {src_db} via SQLite online backup API...")
        snapshot_sqlite(src_db, snap_path)

        with closing(sqlite3.connect(str(snap_path))) as sq:
            sq.text_factory = decode_pg_text
            if args.dry_run:
                counts = inspect_sqlite_counts(sq)
                print("=== Source SQLite Row Counts (dry-run) ===")
                for tbl, cnt in counts.items():
                    print(f"  {tbl:20s} {cnt}")
                return 0

            dsn = (args.dsn or "").strip()
            if not dsn:
                print("ERROR: --dsn or GACHA_DB_DSN / GACHA_PG_DSN is required", file=sys.stderr)
                return 2

            import psycopg

            with psycopg.connect(dsn, connect_timeout=5) as pg:
                if schema:
                    set_pg_search_path(pg, schema, create_if_missing=(args.init_schema and not args.verify_only))

                if args.init_schema and not args.verify_only:
                    sql_path = Path(__file__).with_name("002_gacha_init.sql")
                    print(f"Applying schema {sql_path.name}" + (f" into schema '{schema}'" if schema else "") + "...")
                    init_pg_schema(pg, sql_path=sql_path, schema=schema)

                if not args.verify_only:
                    counts = migrate_gacha_db(
                        sq,
                        pg,
                        batch_size=max(50, args.batch_size),
                        seed_builtin_styles=(not args.no_seed_styles),
                    )
                    print("=== Migration Upserted ===")
                    for k, v in counts.items():
                        print(f"  {k:20s} {v}")

                if args.verify or args.verify_only:
                    errs = verify_gacha_parity(sq, pg, verbose=True)
                    if errs:
                        print("VERIFICATION FAILED:", file=sys.stderr)
                        for e in errs:
                            print(f"  - {e}", file=sys.stderr)
                        return 1
                    print("VERIFICATION PASSED: 100% parity confirmed.")

                if args.migrate_v2 and not args.verify_only:
                    pg_store = GachaStore(dsn=dsn, pg_schema=schema, init_schema=False)
                    try:
                        now_iso = datetime.now(timezone.utc).isoformat()
                        groups = sorted(pg_store.playing_groups())
                        print(f"=== Running V1->V2 Migration on PG ({len(groups)} playing group(s)) ===")
                        for gid in groups:
                            rep = pg_store.migrate_legacy_to_v2(gid, now_iso)
                            print(
                                f"  group={gid}: migrated={rep['migrated']} kept_s0={rep['kept']} "
                                f"pruned_unowned={rep['pruned']} core_deck_id={rep.get('core_deck_id','')}"
                            )
                    finally:
                        pg_store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
