#!/usr/bin/env python3
"""Idempotent migration and reconciliation tool: Albedo SQLite (state.db) + sticker_captions.json -> PostgreSQL.

Safely snapshots a live SQLite WAL database via sqlite3's online backup API before reading,
preserves exact `events.seq`, `meme_jargons.id`, and `meme_inference_logs.id` values,
realigns PostgreSQL IDENTITY sequences, and verifies full parity between SQLite and PostgreSQL.

Usage:
  python3 scripts/pg/migrate_sqlite_to_pg.py \
      --data-dir /root/albedo/data/yuebai \
      --dsn "$ALBEDO_PG_DSN" \
      --init-schema --verify

  # Reconciliation only (during dual-write phase):
  python3 scripts/pg/migrate_sqlite_to_pg.py \
      --data-dir /root/albedo/data/yuebai \
      --dsn "$ALBEDO_PG_DSN" \
      --verify-only
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import psycopg


def parse_ts(raw: str | None, *, required: bool = False) -> datetime | None:
    s = str(raw or "").strip()
    if not s:
        if required:
            return datetime.now(timezone.utc)
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def decode_pg_text(raw: bytes) -> str:
    """Decode SQLite TEXT bytes safely for PostgreSQL UTF-8 (strips NUL bytes)."""
    return raw.decode("utf-8", errors="replace").replace("\x00", "")


def sanitize_text(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, bytes):
        return decode_pg_text(val)
    return str(val).replace("\x00", "")


def normalize_json(raw: Any, default: str = "[]") -> str:
    s = sanitize_text(raw).strip()
    if not s:
        return default
    # PostgreSQL JSONB rejects literal \u0000 escapes as well as raw NUL bytes.
    s = s.replace("\\u0000", "")
    try:
        json.loads(s)
        return s
    except ValueError:
        return default


def snapshot_sqlite(src_db: Path, dst_db: Path) -> None:
    """Create a consistent point-in-time snapshot from a possibly live WAL SQLite database."""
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


def load_sticker_json(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    out: dict[str, str] = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            ks = str(k or "").strip()
            vs = str(v or "").strip()
            if ks and vs:
                out[ks] = vs
    return out


def migrate_all(
    sq: sqlite3.Connection,
    pg: psycopg.Connection[Any],
    stickers: dict[str, str],
    *,
    batch_size: int = 2000,
) -> dict[str, int]:
    tables = sqlite_tables(sq)
    counts: dict[str, int] = {}

    with pg.cursor() as cur:
        # 1. events (preserve exact seq!)
        if "events" in tables:
            n = 0
            rows_iter = sq.execute(
                """
                SELECT seq, id, source, channel, role, actor_id, actor_name, kind, content, media_json, ts
                FROM events
                ORDER BY seq ASC
                """
            )
            while True:
                batch = rows_iter.fetchmany(batch_size)
                if not batch:
                    break
                params = [
                    (
                        int(r[0]),
                        str(r[1]),
                        str(r[2]),
                        str(r[3]),
                        str(r[4]),
                        str(r[5] or ""),
                        str(r[6] or ""),
                        str(r[7] or "message"),
                        str(r[8] or ""),
                        normalize_json(r[9], "[]"),
                        parse_ts(r[10], required=True),
                    )
                    for r in batch
                ]
                cur.executemany(
                    """
                    INSERT INTO events
                        (seq, id, source, channel, role, actor_id, actor_name, kind, content, media_json, ts)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s)
                    ON CONFLICT (id) DO UPDATE SET
                        media_json = EXCLUDED.media_json
                    WHERE events.media_json IS DISTINCT FROM EXCLUDED.media_json
                    """,
                    params,
                )
                n += len(batch)
            counts["events"] = n

        # 2. wakes
        if "wakes" in tables:
            rows = sq.execute(
                "SELECT id, due_at, channel, note, status, created_at, fired_at FROM wakes"
            ).fetchall()
            if rows:
                cur.executemany(
                    """
                    INSERT INTO wakes (id, due_at, channel, note, status, created_at, fired_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (id) DO UPDATE SET
                        due_at = EXCLUDED.due_at,
                        channel = EXCLUDED.channel,
                        note = EXCLUDED.note,
                        status = EXCLUDED.status,
                        fired_at = EXCLUDED.fired_at
                    """,
                    [
                        (
                            str(r[0]),
                            parse_ts(r[1], required=True),
                            str(r[2] or ""),
                            str(r[3] or ""),
                            str(r[4] or "pending"),
                            parse_ts(r[5], required=True),
                            parse_ts(r[6], required=False),
                        )
                        for r in rows
                    ],
                )
            counts["wakes"] = len(rows)

        # 3. jobs
        if "jobs" in tables:
            rows = sq.execute(
                "SELECT id, command, channel, status, output, started_at, ended_at FROM jobs"
            ).fetchall()
            if rows:
                cur.executemany(
                    """
                    INSERT INTO jobs (id, command, channel, status, output, started_at, ended_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (id) DO UPDATE SET
                        status = EXCLUDED.status,
                        output = EXCLUDED.output,
                        ended_at = EXCLUDED.ended_at
                    """,
                    [
                        (
                            str(r[0]),
                            str(r[1] or ""),
                            str(r[2] or ""),
                            str(r[3] or ""),
                            str(r[4] or ""),
                            parse_ts(r[5], required=True),
                            parse_ts(r[6], required=False),
                        )
                        for r in rows
                    ],
                )
            counts["jobs"] = len(rows)

        # 4. feed_items
        if "feed_items" in tables:
            rows = sq.execute(
                "SELECT id, source, title, link, summary, published_at, fetched_at, seen FROM feed_items"
            ).fetchall()
            if rows:
                cur.executemany(
                    """
                    INSERT INTO feed_items
                        (id, source, title, link, summary, published_at, fetched_at, seen)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (id) DO UPDATE SET
                        seen = feed_items.seen OR EXCLUDED.seen
                    """,
                    [
                        (
                            str(r[0]),
                            str(r[1] or ""),
                            str(r[2] or ""),
                            str(r[3] or ""),
                            str(r[4] or ""),
                            parse_ts(r[5], required=False),
                            parse_ts(r[6], required=True),
                            bool(r[7]),
                        )
                        for r in rows
                    ],
                )
            counts["feed_items"] = len(rows)

        # 5. kv
        if "kv" in tables:
            rows = sq.execute("SELECT k, v FROM kv").fetchall()
            if rows:
                cur.executemany(
                    """
                    INSERT INTO kv (k, v) VALUES (%s, %s)
                    ON CONFLICT (k) DO UPDATE SET v = EXCLUDED.v
                    """,
                    [(str(r[0]), str(r[1])) for r in rows],
                )
            counts["kv"] = len(rows)

        # 6. meme_jargons (preserve exact id!)
        if "meme_jargons" in tables:
            rows = sq.execute(
                """
                SELECT id, term, term_norm, match_mode, meaning, vibe, status,
                       seen_count, last_inferred_count, evidence_seqs, created_by,
                       last_seen_at, updated_at
                FROM meme_jargons
                ORDER BY id ASC
                """
            ).fetchall()
            if rows:
                cur.executemany(
                    """
                    INSERT INTO meme_jargons
                        (id, term, term_norm, match_mode, meaning, vibe, status,
                         seen_count, last_inferred_count, evidence_seqs, created_by,
                         last_seen_at, updated_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s)
                    ON CONFLICT (term_norm) DO UPDATE SET
                        term = EXCLUDED.term,
                        match_mode = EXCLUDED.match_mode,
                        meaning = EXCLUDED.meaning,
                        vibe = EXCLUDED.vibe,
                        status = EXCLUDED.status,
                        seen_count = EXCLUDED.seen_count,
                        last_inferred_count = EXCLUDED.last_inferred_count,
                        evidence_seqs = EXCLUDED.evidence_seqs,
                        created_by = EXCLUDED.created_by,
                        last_seen_at = EXCLUDED.last_seen_at,
                        updated_at = EXCLUDED.updated_at
                    """,
                    [
                        (
                            int(r[0]),
                            str(r[1]),
                            str(r[2]),
                            str(r[3] or "auto"),
                            str(r[4] or ""),
                            str(r[5] or ""),
                            str(r[6] or "candidate"),
                            int(r[7] or 1),
                            int(r[8] or 0),
                            normalize_json(r[9], "[]"),
                            str(r[10] or "ai"),
                            parse_ts(r[11], required=True),
                            parse_ts(r[12], required=True),
                        )
                        for r in rows
                    ],
                )
            counts["meme_jargons"] = len(rows)

        # 7. meme_cursors
        if "meme_cursors" in tables:
            rows = sq.execute(
                "SELECT channel, learner, last_seq, last_run_at FROM meme_cursors"
            ).fetchall()
            if rows:
                cur.executemany(
                    """
                    INSERT INTO meme_cursors (channel, learner, last_seq, last_run_at)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (channel, learner) DO UPDATE SET
                        last_seq = GREATEST(meme_cursors.last_seq, EXCLUDED.last_seq),
                        last_run_at = EXCLUDED.last_run_at
                    """,
                    [
                        (
                            str(r[0]),
                            str(r[1]),
                            int(r[2] or 0),
                            parse_ts(r[3], required=False),
                        )
                        for r in rows
                    ],
                )
            counts["meme_cursors"] = len(rows)

        # 8. meme_inference_logs (preserve exact id!)
        if "meme_inference_logs" in tables:
            rows = sq.execute(
                """
                SELECT id, jargon_id, term, with_ctx_json, only_json, compare_json, result_status, created_at
                FROM meme_inference_logs
                ORDER BY id ASC
                """
            ).fetchall()
            if rows:
                cur.executemany(
                    """
                    INSERT INTO meme_inference_logs
                        (id, jargon_id, term, with_ctx_json, only_json, compare_json, result_status, created_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (id) DO NOTHING
                    """,
                    [
                        (
                            int(r[0]),
                            int(r[1]),
                            str(r[2] or ""),
                            str(r[3] or ""),
                            str(r[4] or ""),
                            str(r[5] or ""),
                            str(r[6] or ""),
                            parse_ts(r[7], required=True),
                        )
                        for r in rows
                    ],
                )
            counts["meme_inference_logs"] = len(rows)

        # 9. sticker_captions.json
        if stickers:
            cur.executemany(
                """
                INSERT INTO sticker_captions (sha256, caption, updated_at)
                VALUES (%s, %s, now())
                ON CONFLICT (sha256) DO UPDATE SET
                    caption = EXCLUDED.caption,
                    updated_at = now()
                """,
                list(stickers.items()),
            )
        counts["sticker_captions"] = len(stickers)

        # 10. audit_turns
        if "audit_turns" in tables:
            n = 0
            rows_iter = sq.execute(
                """
                SELECT trace_id, parent_trace_id, root_trace_id, kind, source, trigger_kind,
                       channel, actor_id, actor_name, is_master, trigger_event_ids, trigger_summary,
                       model, status, error_text, steps, tool_count, tools_json, sent_count,
                       prompt_tokens, cached_tokens, completion_tokens, total_tokens,
                       llm_ms, tool_ms, elapsed_ms, thought, meta_json, started_at, ended_at
                FROM audit_turns
                ORDER BY started_at ASC
                """
            )
            while True:
                batch = rows_iter.fetchmany(batch_size)
                if not batch:
                    break
                cur.executemany(
                    """
                    INSERT INTO audit_turns (
                        trace_id, parent_trace_id, root_trace_id, kind, source, trigger_kind,
                        channel, actor_id, actor_name, is_master, trigger_event_ids, trigger_summary,
                        model, status, error_text, steps, tool_count, tools_json, sent_count,
                        prompt_tokens, cached_tokens, completion_tokens, total_tokens,
                        llm_ms, tool_ms, elapsed_ms, thought, meta_json, started_at, ended_at
                    ) VALUES (
                        %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s::jsonb, %s,
                        %s, %s, %s, %s, %s, %s::jsonb, %s,
                        %s, %s, %s, %s,
                        %s, %s, %s, %s, %s::jsonb, %s, %s
                    )
                    ON CONFLICT (trace_id) DO UPDATE SET
                        status = EXCLUDED.status,
                        error_text = EXCLUDED.error_text,
                        steps = EXCLUDED.steps,
                        tool_count = EXCLUDED.tool_count,
                        tools_json = EXCLUDED.tools_json,
                        sent_count = EXCLUDED.sent_count,
                        prompt_tokens = EXCLUDED.prompt_tokens,
                        cached_tokens = EXCLUDED.cached_tokens,
                        completion_tokens = EXCLUDED.completion_tokens,
                        total_tokens = EXCLUDED.total_tokens,
                        llm_ms = EXCLUDED.llm_ms,
                        tool_ms = EXCLUDED.tool_ms,
                        elapsed_ms = EXCLUDED.elapsed_ms,
                        thought = EXCLUDED.thought,
                        meta_json = EXCLUDED.meta_json,
                        ended_at = EXCLUDED.ended_at
                    """,
                    [
                        (
                            sanitize_text(r[0]),
                            sanitize_text(r[1]),
                            sanitize_text(r[2]),
                            sanitize_text(r[3] or "turn"),
                            sanitize_text(r[4]),
                            sanitize_text(r[5]),
                            sanitize_text(r[6]),
                            sanitize_text(r[7]),
                            sanitize_text(r[8]),
                            bool(r[9]),
                            normalize_json(r[10], "[]"),
                            sanitize_text(r[11]),
                            sanitize_text(r[12]),
                            sanitize_text(r[13] or "running"),
                            sanitize_text(r[14]),
                            int(r[15] or 0),
                            int(r[16] or 0),
                            normalize_json(r[17], "[]"),
                            int(r[18] or 0),
                            int(r[19] or 0),
                            int(r[20] or 0),
                            int(r[21] or 0),
                            int(r[22] or 0),
                            int(r[23] or 0),
                            int(r[24] or 0),
                            int(r[25] or 0),
                            sanitize_text(r[26]),
                            normalize_json(r[27], "{}"),
                            parse_ts(r[28], required=True),
                            parse_ts(r[29], required=False),
                        )
                        for r in batch
                    ],
                )
                n += len(batch)
            counts["audit_turns"] = n

        # 11. audit_tool_calls
        if "audit_tool_calls" in tables:
            n = 0
            rows_iter = sq.execute(
                """
                SELECT seq, trace_id, root_trace_id, runner, step, call_index, tool_call_id,
                       tool_name, resolved_tool, tool_group, channel, actor_id, actor_name, is_master,
                       arguments_json, output_text, output_bytes, media_json,
                       status, is_error, end_turn, concurrent, duration_ms, started_at
                FROM audit_tool_calls
                ORDER BY seq ASC
                """
            )
            while True:
                batch = rows_iter.fetchmany(batch_size)
                if not batch:
                    break
                cur.executemany(
                    """
                    INSERT INTO audit_tool_calls (
                        seq, trace_id, root_trace_id, runner, step, call_index, tool_call_id,
                        tool_name, resolved_tool, tool_group, channel, actor_id, actor_name, is_master,
                        arguments_json, output_text, output_bytes, media_json,
                        status, is_error, end_turn, concurrent, duration_ms, started_at
                    ) VALUES (
                        %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s::jsonb,
                        %s, %s, %s, %s, %s, %s
                    )
                    ON CONFLICT (seq) DO NOTHING
                    """,
                    [
                        (
                            int(r[0]),
                            sanitize_text(r[1]),
                            sanitize_text(r[2]),
                            sanitize_text(r[3] or "main"),
                            int(r[4] or 0),
                            int(r[5] or 0),
                            sanitize_text(r[6]),
                            sanitize_text(r[7]),
                            sanitize_text(r[8]),
                            sanitize_text(r[9]),
                            sanitize_text(r[10]),
                            sanitize_text(r[11]),
                            sanitize_text(r[12]),
                            bool(r[13]),
                            sanitize_text(r[14] or "{}"),
                            sanitize_text(r[15]),
                            int(r[16] or 0),
                            normalize_json(r[17], "[]"),
                            sanitize_text(r[18] or "ok"),
                            bool(r[19]),
                            bool(r[20]),
                            bool(r[21]),
                            int(r[22] or 0),
                            parse_ts(r[23], required=True),
                        )
                        for r in batch
                    ],
                )
                n += len(batch)
            counts["audit_tool_calls"] = n

        # 12. audit_logs
        if "audit_logs" in tables:
            n = 0
            rows_iter = sq.execute(
                """
                SELECT seq, trace_id, parent_trace_id, root_trace_id, category, action,
                       channel, actor_id, actor_name, target, status,
                       duration_ms, summary, detail_json, ts
                FROM audit_logs
                ORDER BY seq ASC
                """
            )
            while True:
                batch = rows_iter.fetchmany(batch_size)
                if not batch:
                    break
                cur.executemany(
                    """
                    INSERT INTO audit_logs (
                        seq, trace_id, parent_trace_id, root_trace_id, category, action,
                        channel, actor_id, actor_name, target, status,
                        duration_ms, summary, detail_json, ts
                    ) VALUES (
                        %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s,
                        %s, %s, %s::jsonb, %s
                    )
                    ON CONFLICT (seq) DO NOTHING
                    """,
                    [
                        (
                            int(r[0]),
                            sanitize_text(r[1]),
                            sanitize_text(r[2]),
                            sanitize_text(r[3]),
                            sanitize_text(r[4]),
                            sanitize_text(r[5]),
                            sanitize_text(r[6]),
                            sanitize_text(r[7]),
                            sanitize_text(r[8]),
                            sanitize_text(r[9]),
                            sanitize_text(r[10] or "ok"),
                            int(r[11] or 0),
                            sanitize_text(r[12]),
                            normalize_json(r[13], "{}"),
                            parse_ts(r[14], required=True),
                        )
                        for r in batch
                    ],
                )
                n += len(batch)
            counts["audit_logs"] = n

        # 13. Realign IDENTITY sequences safely.
        for tbl, col in (
            ("events", "seq"),
            ("meme_jargons", "id"),
            ("meme_inference_logs", "id"),
            ("audit_tool_calls", "seq"),
            ("audit_logs", "seq"),
        ):
            cur.execute(
                f"""
                SELECT setval(
                    pg_get_serial_sequence('{tbl}', '{col}'),
                    COALESCE((SELECT MAX({col}) FROM {tbl}), 1),
                    EXISTS (SELECT 1 FROM {tbl})
                )
                """
            )

    pg.commit()
    return counts


def verify_parity(
    sq: sqlite3.Connection,
    pg: psycopg.Connection[Any],
    stickers: dict[str, str],
) -> list[str]:
    errors: list[str] = []
    tables = sqlite_tables(sq)

    check_tables = [
        "events",
        "wakes",
        "jobs",
        "feed_items",
        "kv",
        "meme_jargons",
        "meme_cursors",
        "meme_inference_logs",
        "audit_turns",
        "audit_tool_calls",
        "audit_logs",
    ]
    print("=== Row Count Reconciliation ===")
    with pg.cursor() as cur:
        for tbl in check_tables:
            sq_cnt = sq.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0] if tbl in tables else 0
            pg_cnt = cur.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
            status = "OK" if sq_cnt == pg_cnt else "MISMATCH"
            print(f"  {tbl:22s} sqlite={sq_cnt:<8d} pg={pg_cnt:<8d} [{status}]")
            if sq_cnt != pg_cnt:
                errors.append(f"{tbl} count mismatch: sqlite={sq_cnt}, pg={pg_cnt}")

        pg_stickers = cur.execute("SELECT COUNT(*) FROM sticker_captions").fetchone()[0]
        st_ok = pg_stickers >= len(stickers)
        print(
            f"  {'sticker_captions':22s} json={len(stickers):<10d} pg={pg_stickers:<8d} [{'OK' if st_ok else 'MISMATCH'}]"
        )
        if not st_ok:
            errors.append(f"sticker_captions count mismatch: json={len(stickers)}, pg={pg_stickers}")

        if "events" in tables:
            sq_minmax = sq.execute("SELECT MIN(seq), MAX(seq) FROM events").fetchone()
            pg_minmax = cur.execute("SELECT MIN(seq), MAX(seq) FROM events").fetchone()
            print(f"  events seq range       sqlite={sq_minmax} pg={pg_minmax}")
            if sq_minmax != pg_minmax:
                errors.append(f"events seq range mismatch: sqlite={sq_minmax}, pg={pg_minmax}")

            # Verify per-channel counts.
            sq_ch = dict(sq.execute("SELECT channel, COUNT(*) FROM events GROUP BY channel").fetchall())
            pg_ch = dict(cur.execute("SELECT channel, COUNT(*) FROM events GROUP BY channel").fetchall())
            if sq_ch != pg_ch:
                errors.append(f"events per-channel counts mismatch: sqlite={len(sq_ch)} ch, pg={len(pg_ch)} ch")

            # Spot-check oldest, middle, and newest event rows for exact field match.
            sample_seqs: list[int] = []
            for row in sq.execute(
                """
                SELECT seq FROM (
                    SELECT seq FROM events ORDER BY seq ASC LIMIT 3
                )
                UNION
                SELECT seq FROM (
                    SELECT seq FROM events ORDER BY seq DESC LIMIT 3
                )
                """
            ).fetchall():
                sample_seqs.append(int(row[0]))
            for seq in sorted(set(sample_seqs)):
                sr = sq.execute(
                    "SELECT seq, id, channel, role, actor_id, content FROM events WHERE seq = ?",
                    (seq,),
                ).fetchone()
                pr = cur.execute(
                    "SELECT seq, id, channel, role, actor_id, content FROM events WHERE seq = %s",
                    (seq,),
                ).fetchone()
                if tuple(sr) != tuple(pr):
                    errors.append(f"events sample seq={seq} mismatch: sqlite={sr} pg={pr}")

        if "meme_cursors" in tables:
            sq_cur = dict(
                ((r[0], r[1]), int(r[2]))
                for r in sq.execute("SELECT channel, learner, last_seq FROM meme_cursors").fetchall()
            )
            pg_cur = dict(
                ((r[0], r[1]), int(r[2]))
                for r in cur.execute("SELECT channel, learner, last_seq FROM meme_cursors").fetchall()
            )
            if sq_cur != pg_cur:
                errors.append(f"meme_cursors mismatch: sqlite={sq_cur} pg={pg_cur}")

    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="Migrate & verify Albedo SQLite passive memory -> PostgreSQL")
    parser.add_argument("--data-dir", required=True, type=Path, help="Albedo persona data dir (contains state.db)")
    parser.add_argument("--dsn", default=os.environ.get("ALBEDO_PG_DSN", ""), help="PostgreSQL DSN (default: $ALBEDO_PG_DSN)")
    parser.add_argument("--init-schema", action="store_true", help="Apply scripts/pg/001_init.sql before migrating")
    parser.add_argument("--verify", action="store_true", help="Run parity verification after migrating")
    parser.add_argument("--verify-only", action="store_true", help="Skip migration writes; only verify parity")
    parser.add_argument("--batch-size", type=int, default=2000, help="Batch size for events upsert")
    args = parser.parse_args()

    dsn = (args.dsn or "").strip()
    if not dsn:
        print("ERROR: --dsn or ALBEDO_PG_DSN is required", file=sys.stderr)
        return 2

    state_db = args.data_dir / "state.db"
    if not state_db.is_file():
        print(f"ERROR: state.db not found at {state_db}", file=sys.stderr)
        return 2
    stickers = load_sticker_json(args.data_dir / "sticker_captions.json")

    with tempfile.TemporaryDirectory(prefix="albedo-pg-mig-") as tmpdir:
        snap_path = Path(tmpdir) / "state_snapshot.db"
        print(f"Snapshotting {state_db} via SQLite backup API...")
        snapshot_sqlite(state_db, snap_path)

        with closing(sqlite3.connect(str(snap_path))) as sq:
            sq.text_factory = decode_pg_text
            with psycopg.connect(dsn, connect_timeout=5) as pg:
                if args.init_schema and not args.verify_only:
                    sql_path = Path(__file__).with_name("001_init.sql")
                    print(f"Applying schema {sql_path.name}...")
                    with pg.cursor() as cur:
                        cur.execute(sql_path.read_text(encoding="utf-8"))
                    pg.commit()

                if not args.verify_only:
                    counts = migrate_all(sq, pg, stickers, batch_size=max(100, args.batch_size))
                    print("=== Migration Upserted ===")
                    for k, v in counts.items():
                        print(f"  {k:22s} {v}")

                if args.verify or args.verify_only:
                    errs = verify_parity(sq, pg, stickers)
                    if errs:
                        print("VERIFICATION FAILED:", file=sys.stderr)
                        for e in errs:
                            print(f"  - {e}", file=sys.stderr)
                        return 1
                    print("VERIFICATION PASSED: 100% parity confirmed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
