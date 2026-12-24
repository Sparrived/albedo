#!/usr/bin/env python3
"""Backfill historical SiriusPulse JSONL chat archives into Albedo's PostgreSQL `events` table.

Design guarantees:
  1. Preserves all existing positive `seq` rows untouched (including `mig:` rows 1..1821
     referenced by `meme_jargons.evidence_seqs` and all live Albedo events).
  2. Deduplicates both intra-archive `platform_message_id` duplicates and rows already
     present in PG `mig:` entries.
  3. Assigns strictly chronological negative `seq` values (`-N .. -1`) so:
       - `ORDER BY seq DESC` returns newest live events first, flowing seamlessly into
         `mig:` (`1..1821`) and then SiriusPulse archive (`-1 .. -N`) in exact time order.
       - Incremental cursors (`ChannelEventsAfterSeq`, `meme_cursors` where `seq > last_seq >= 0`)
         completely ignore negative `seq` historical rows and never re-run meme learning on them.
       - `events` IDENTITY sequence stays untouched at `MAX(seq)` for live writes.
  4. Uses PostgreSQL COPY into a TEMP staging table + `ON CONFLICT (id) DO NOTHING` for
     fast (~3-5s for 250k+ rows), atomic, idempotent loading.

Usage:
  python3 scripts/pg/import_sirius_archive.py \
      --archive-dir /root/SiriusPulse/data/personas/sirius/archive \
      --dsn "$ALBEDO_PG_DSN" \
      --dry-run

  python3 scripts/pg/import_sirius_archive.py \
      --archive-dir /root/SiriusPulse/data/personas/sirius/archive \
      --dsn "$ALBEDO_PG_DSN" \
      --verify
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import psycopg


def sanitize_text(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, bytes):
        s = val.decode("utf-8", errors="replace")
    else:
        s = str(val)
    return s.replace("\x00", "")


def parse_ts(raw: Any) -> datetime | None:
    s = sanitize_text(raw).strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def channel_for_stem(stem: str) -> str:
    if stem.startswith("private_"):
        return f"qq:private:{stem.removeprefix('private_')}"
    return f"qq:group:{stem}"


def load_archive_records(
    archive_dir: Path,
    mig_counter: Counter[tuple[str, datetime, str]],
    *,
    persona_name: str = "月白",
) -> tuple[list[tuple[datetime, str, int, str, str, str, str, str]], dict[str, Any]]:
    """Parse, sanitize, and deduplicate all SiriusPulse JSONL files."""
    records: list[tuple[datetime, str, int, str, str, str, str, str]] = []
    seen_pmid: set[tuple[str, str, str, str]] = set()
    stats: dict[str, Any] = {
        "files": 0,
        "raw_lines": 0,
        "invalid_json": 0,
        "skipped_role": 0,
        "empty_content": 0,
        "bad_timestamp": 0,
        "dup_pmid": 0,
        "skipped_existing_mig": 0,
        "by_channel": Counter(),
    }

    for jf in sorted(archive_dir.glob("*.jsonl")):
        stats["files"] += 1
        stem = jf.stem
        channel = channel_for_stem(stem)
        with jf.open("rb") as f:
            for line_no, raw in enumerate(f, 1):
                stats["raw_lines"] += 1
                try:
                    m = json.loads(raw)
                    if not isinstance(m, dict):
                        raise ValueError("not a JSON object")
                except Exception:
                    stats["invalid_json"] += 1
                    continue

                raw_role = sanitize_text(m.get("role")).strip()
                if raw_role not in ("human", "user", "assistant"):
                    stats["skipped_role"] += 1
                    continue

                content = sanitize_text(m.get("content")).strip()
                if not content:
                    stats["empty_content"] += 1
                    continue

                try:
                    dt = parse_ts(m.get("timestamp"))
                except Exception:
                    stats["bad_timestamp"] += 1
                    continue
                if dt is None:
                    stats["bad_timestamp"] += 1
                    continue

                if raw_role == "assistant":
                    role = "assistant"
                    actor_id = "self"
                    actor_name = persona_name
                else:
                    role = "user"
                    raw_uid = sanitize_text(m.get("channel_user_id") or m.get("user_id")).strip()
                    actor_id = raw_uid.removeprefix("qq_")
                    actor_name = sanitize_text(m.get("speaker_name")).strip() or actor_id or "unknown"

                pmid = sanitize_text(m.get("platform_message_id")).strip()
                if pmid:
                    pk = (channel, actor_id, pmid, content)
                    if pk in seen_pmid:
                        stats["dup_pmid"] += 1
                        continue
                    seen_pmid.add(pk)

                mk = (channel, dt, content)
                if mig_counter[mk] > 0:
                    mig_counter[mk] -= 1
                    stats["skipped_existing_mig"] += 1
                    continue

                records.append((dt, stem, line_no, channel, role, actor_id, actor_name, content))
                stats["by_channel"][channel] += 1

    # Strict chronological ordering so negative seq (-N .. -1) increases with time.
    records.sort(key=lambda r: (r[0], r[1], r[2]))
    stats["unmatched_mig"] = sum(mig_counter.values())
    stats["importable"] = len(records)
    return records, stats


def main() -> int:
    parser = argparse.ArgumentParser(description="Import SiriusPulse JSONL archives into Albedo PostgreSQL")
    parser.add_argument("--archive-dir", required=True, type=Path, help="SiriusPulse archive directory (*.jsonl)")
    parser.add_argument("--dsn", default=os.environ.get("ALBEDO_PG_DSN", ""), help="PostgreSQL DSN (default: $ALBEDO_PG_DSN)")
    parser.add_argument("--persona-name", default="月白", help="Assistant actor_name for imported assistant messages")
    parser.add_argument("--dry-run", action="store_true", help="Analyze and report counts without modifying PostgreSQL")
    parser.add_argument("--verify", action="store_true", help="Run post-import verification checks")
    args = parser.parse_args()

    dsn = (args.dsn or "").strip()
    if not dsn:
        print("ERROR: --dsn or ALBEDO_PG_DSN is required", file=sys.stderr)
        return 2
    if not args.archive_dir.is_dir():
        print(f"ERROR: archive dir not found: {args.archive_dir}", file=sys.stderr)
        return 2

    with psycopg.connect(dsn, connect_timeout=5) as pg:
        with pg.cursor() as cur:
            mig_rows = cur.execute(
                "SELECT channel, ts, content FROM events WHERE id LIKE 'mig:%'"
            ).fetchall()
            existing_sirius = cur.execute(
                "SELECT COUNT(*) FROM events WHERE id LIKE 'sirius:%'"
            ).fetchone()[0]
            pos_before = cur.execute(
                "SELECT COUNT(*), MIN(seq), MAX(seq) FROM events WHERE seq > 0"
            ).fetchone()

        mig_counter = Counter(
            (str(ch), ts.astimezone(timezone.utc), str(content)) for ch, ts, content in mig_rows
        )
        print(f"Loaded {len(mig_rows)} existing mig: rows from PG (existing sirius: rows={existing_sirius}).")
        print(f"Scanning {args.archive_dir} ...")

        records, stats = load_archive_records(
            args.archive_dir,
            mig_counter,
            persona_name=args.persona_name,
        )

        print("=== SiriusPulse Archive Analysis ===")
        print(f"  files:                {stats['files']}")
        print(f"  raw lines:            {stats['raw_lines']}")
        print(f"  invalid json:         {stats['invalid_json']}")
        print(f"  skipped role:         {stats['skipped_role']}")
        print(f"  empty content:        {stats['empty_content']}")
        print(f"  bad timestamp:        {stats['bad_timestamp']}")
        print(f"  dup platform_msg_id:  {stats['dup_pmid']}")
        print(f"  skipped existing mig: {stats['skipped_existing_mig']} (unmatched mig={stats['unmatched_mig']})")
        print(f"  to import (neg seq):  {stats['importable']}")
        if records:
            print(f"  time range:           {records[0][0].isoformat()} .. {records[-1][0].isoformat()}")
            print(f"  assigned seq range:   {-len(records)} .. -1")
        for ch, cnt in stats["by_channel"].most_common():
            print(f"    {ch:28s} +{cnt}")

        if args.dry_run:
            print("DRY RUN complete (no changes written).")
            return 0

        if not records:
            print("Nothing to import.")
            return 0

        with pg.cursor() as cur:
            cur.execute(
                """
                CREATE TEMP TABLE _sirius_stage (
                    seq        BIGINT NOT NULL,
                    id         TEXT NOT NULL,
                    source     TEXT NOT NULL,
                    channel    TEXT NOT NULL,
                    role       TEXT NOT NULL,
                    actor_id   TEXT NOT NULL,
                    actor_name TEXT NOT NULL,
                    kind       TEXT NOT NULL,
                    content    TEXT NOT NULL,
                    media_json JSONB NOT NULL,
                    ts         TIMESTAMPTZ NOT NULL
                ) ON COMMIT DROP
                """
            )
            total = len(records)
            with cur.copy(
                "COPY _sirius_stage (seq, id, source, channel, role, actor_id, actor_name, kind, content, media_json, ts) FROM STDIN"
            ) as copy:
                for idx, (dt, stem, line_no, channel, role, actor_id, actor_name, content) in enumerate(records):
                    seq = -total + idx  # -total .. -1 in strictly ascending chronological order
                    eid = f"sirius:{stem}:L{line_no}"
                    copy.write_row(
                        (seq, eid, "qq", channel, role, actor_id, actor_name, "message", content, "[]", dt)
                    )

            cur.execute(
                """
                INSERT INTO events (seq, id, source, channel, role, actor_id, actor_name, kind, content, media_json, ts)
                SELECT seq, id, source, channel, role, actor_id, actor_name, kind, content, media_json, ts
                FROM _sirius_stage
                ON CONFLICT DO NOTHING
                """
            )
            inserted = cur.rowcount

            # Ensure the IDENTITY sequence remains safely aligned with positive MAX(seq).
            cur.execute(
                """
                SELECT setval(
                    pg_get_serial_sequence('events', 'seq'),
                    GREATEST(COALESCE((SELECT MAX(seq) FROM events WHERE seq > 0), 1), 1),
                    EXISTS (SELECT 1 FROM events WHERE seq > 0)
                )
                """
            )
            seq_after = cur.fetchone()[0]

        pg.commit()
        print(f"Committed! Inserted {inserted} rows (skipped {total - inserted} already present). events_seq_seq={seq_after}")

        if args.verify:
            with pg.cursor() as cur:
                sirius_cnt, s_min, s_max = cur.execute(
                    "SELECT COUNT(*), MIN(seq), MAX(seq) FROM events WHERE id LIKE 'sirius:%'"
                ).fetchone()
                pos_after = cur.execute(
                    "SELECT COUNT(*), MIN(seq), MAX(seq) FROM events WHERE seq > 0"
                ).fetchone()
                total_cnt = cur.execute("SELECT COUNT(*) FROM events").fetchone()[0]
                db_size = cur.execute("SELECT pg_size_pretty(pg_database_size(current_database()))").fetchone()[0]
                print("=== Post-Import Verification ===")
                print(f"  sirius rows:   {sirius_cnt} (seq {s_min} .. {s_max})")
                print(f"  positive rows: {pos_after[0]} (seq {pos_after[1]} .. {pos_after[2]}; before={pos_before[0]})")
                print(f"  total events:  {total_cnt}")
                print(f"  db size:       {db_size}")
                if sirius_cnt != total:
                    print(f"ERROR: expected {total} sirius rows, got {sirius_cnt}", file=sys.stderr)
                    return 1
                if s_max is not None and s_max >= 0:
                    print(f"ERROR: sirius max seq must be < 0, got {s_max}", file=sys.stderr)
                    return 1
                if pos_after[0] < pos_before[0]:
                    print("ERROR: positive events count decreased!", file=sys.stderr)
                    return 1
            print("VERIFICATION PASSED: SiriusPulse archive cleanly integrated!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
