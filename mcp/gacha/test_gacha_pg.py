"""Comprehensive tests for:
1. Database-driven card styles (`card_styles`), custom HTML templates, per-card `style_override`, and `art_meta`.
2. Strict PostgreSQL backend compatibility in `GachaStore` (DDL, JSONB deserialization, `"desc"` quoting,
   table-qualified UPSERTs, nested `transaction()` / SAVEPOINT rollbacks, schema validation).
3. Idempotent SQLite -> PostgreSQL migration (`scripts/pg/migrate_gacha_sqlite_to_pg.py`) & parity verification
   for both V1 legacy and full V2 `gacha.db` databases.
4. Optional live PostgreSQL integration test when `GACHA_TEST_PG_DSN` is set.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import sqlite3
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image

from mcp.gacha import curator, renderer, server
from mcp.gacha.renderer import themes as renderer_themes
from mcp.gacha.store import (
    BUILTIN_PERMANENT_STYLES,
    DECK_STATUS_OPEN,
    GachaStore,
    NoCharges,
    SoldOut,
    _DualRow,
    _pg_dual_row_factory,
    _sqlite_to_pg_sql,
)
from scripts.pg import migrate_gacha_sqlite_to_pg as mig

_JSONB_COLUMNS = frozenset(
    {
        "config_json",
        "style_config",
        "filter_json",
        "caps_json",
        "stats",
        "cast_ids",
        "cast_names",
        "related_ids",
        "related_names",
        "tags",
        "style_override",
        "art_meta",
        "notes",
        "cs_config_json",
    }
)

_UNQUOTED_DESC_DDL_RE = re.compile(r"(?i)(?:,|SET|[(])\s*desc\s*(?:TEXT|=|,|\))")
_UNQUALIFIED_UPSERT_COL_RE = re.compile(
    r"(?i)ON\s+CONFLICT\s*\([^)]+\)\s*DO\s+UPDATE\s+SET\b.*?(?:=\s*(?:draws_today|total|copies)\s*\+|\bELSE\s+(?:name|charges_enabled_at)\b)",
    re.S,
)


def _has_unquoted_qmark(sql: str) -> bool:
    in_q = False
    i = 0
    while i < len(sql):
        ch = sql[i]
        if ch == "'":
            if in_q and i + 1 < len(sql) and sql[i + 1] == "'":
                i += 2
                continue
            in_q = not in_q
        elif ch == "?" and not in_q:
            return True
        i += 1
    return False


class _FakeColDesc:
    def __init__(self, name: str) -> None:
        self.name = name

    def __getitem__(self, idx: int) -> str:
        if idx == 0:
            return self.name
        raise IndexError(idx)


class _StrictPGFakeCursor:
    """Wraps a sqlite3 cursor while emulating psycopg3 JSONB decoding + row_factory."""

    def __init__(self, raw_cur: sqlite3.Cursor, row_factory: Any = None) -> None:
        self._cur = raw_cur
        self._row_factory = row_factory
        self.rowcount = raw_cur.rowcount
        self.description = (
            tuple(_FakeColDesc(col[0]) for col in raw_cur.description)
            if raw_cur.description is not None
            else None
        )

    def _decode_row(self, raw_vals: tuple[Any, ...]) -> Any:
        if self.description is None:
            return raw_vals
        decoded: list[Any] = []
        for col, val in zip(self.description, raw_vals):
            if col.name in _JSONB_COLUMNS and isinstance(val, str):
                decoded.append(json.loads(val))
            else:
                decoded.append(val)
        vals = tuple(decoded)
        if self._row_factory is not None:
            return self._row_factory(self)(vals)
        return vals

    def fetchone(self) -> Any:
        row = self._cur.fetchone()
        return self._decode_row(tuple(row)) if row is not None else None

    def fetchall(self) -> list[Any]:
        return [self._decode_row(tuple(r)) for r in self._cur.fetchall()]

    def __enter__(self) -> "_StrictPGFakeCursor":
        return self

    def __exit__(self, *args: Any) -> None:
        return None


class _StrictPGFakeConnection:
    """In-memory PostgreSQL strict dialect validator & psycopg3 behavioral emulator.

    Enforces real PostgreSQL constraints before delegating execution to an isolated
    in-memory SQLite engine:
    - Rejects `?` placeholders, `INSERT OR ...`, `PRAGMA`, `AUTOINCREMENT`, unquoted `desc`,
      unqualified ON CONFLICT column refs, and raw NUL bytes in strings/JSONB.
    - Translates PG-only DDL (`JSONB`, `::jsonb`, `ADD COLUMN IF NOT EXISTS`,
      `information_schema.columns`, `SET search_path`, `CREATE SCHEMA`) accurately.
    - Returns native Python `dict`/`list` for all JSONB columns on SELECT.
    - Supports nested `conn.transaction()` via real SQL `SAVEPOINT` / `ROLLBACK TO SAVEPOINT`.
    """

    def __init__(self, *, row_factory: Any = None) -> None:
        self._sq = sqlite3.connect(":memory:", isolation_level=None)
        self._row_factory = row_factory
        self.closed = False
        self.active_schema = "public"
        self.created_schemas: set[str] = {"public"}
        self._tx_level = 0
        self.executed_sql: list[str] = []

    def _assert_pg_strict(self, sql: str, params: Any) -> None:
        stripped = sql.strip()
        if _has_unquoted_qmark(stripped):
            raise AssertionError(f"PostgreSQL query still contains '?' placeholder: {stripped}")
        upper = stripped.upper()
        for forbidden in ("INSERT OR IGNORE", "INSERT OR REPLACE", "PRAGMA ", "AUTOINCREMENT"):
            if forbidden in upper:
                raise AssertionError(f"SQLite-only construct {forbidden!r} sent to PG: {stripped}")
        if _UNQUOTED_DESC_DDL_RE.search(stripped):
            raise AssertionError(f"Unquoted reserved keyword 'desc' sent to PG: {stripped}")
        if _UNQUALIFIED_UPSERT_COL_RE.search(stripped):
            raise AssertionError(f"Ambiguous unqualified column in ON CONFLICT DO UPDATE: {stripped}")
        if params:
            for p in params:
                if isinstance(p, str) and "\x00" in p:
                    raise AssertionError(f"Raw NUL byte rejected by PostgreSQL TEXT/JSONB: {p!r}")

    def _translate_pg_to_sqlite(self, sql: str) -> str:
        s = sql.strip()
        # Validate JSONB cast & strip ::jsonb for SQLite storage
        s = re.sub(r"::jsonb\b", "", s, flags=re.I)
        s = re.sub(r"\bJSONB\b", "TEXT", s, flags=re.I)
        s = re.sub(r"\bADD\s+COLUMN\s+IF\s+NOT\s+EXISTS\b", "ADD COLUMN", s, flags=re.I)
        # Convert psycopg %s -> ? and %% -> %
        out: list[str] = []
        i = 0
        n = len(s)
        while i < n:
            if s[i] == "%" and i + 1 < n:
                nxt = s[i + 1]
                if nxt == "s":
                    out.append("?")
                    i += 2
                    continue
                if nxt == "%":
                    out.append("%")
                    i += 2
                    continue
            out.append(s[i])
            i += 1
        return "".join(out)

    def _exec_one(self, sql: str, params: Any = None, *, row_factory: Any = None) -> _StrictPGFakeCursor:
        self._assert_pg_strict(sql, params)
        self.executed_sql.append(sql.strip())
        s = sql.strip()
        m_cs = re.match(r'^CREATE\s+SCHEMA\s+IF\s+NOT\s+EXISTS\s+"?([A-Za-z_][A-Za-z0-9_]*)"?$', s, re.I)
        if m_cs:
            self.created_schemas.add(m_cs.group(1))
            cur = self._sq.execute("SELECT 1")
            return _StrictPGFakeCursor(cur, row_factory=row_factory)
        m_sp = re.match(r'^SET\s+search_path\s+TO\s+"?([A-Za-z_][A-Za-z0-9_]*)"?$', s, re.I)
        if m_sp:
            self.active_schema = m_sp.group(1)
            cur = self._sq.execute("SELECT 1")
            return _StrictPGFakeCursor(cur, row_factory=row_factory)
        if "information_schema.columns" in s.lower():
            tbl = str(params[0]) if params else ""
            cols = [r[1] for r in self._sq.execute(f"PRAGMA table_info({tbl})").fetchall()]
            if cols:
                union = " UNION ALL ".join("SELECT ? AS column_name" for _ in cols)
                cur = self._sq.execute(union, tuple(cols))
            else:
                cur = self._sq.execute("SELECT '' AS column_name WHERE 1=0")
            return _StrictPGFakeCursor(cur, row_factory=row_factory)

        # Validate JSONB parameter syntax whenever SQL explicitly casts ::jsonb
        if params and "::jsonb" in s.lower():
            # Identify positional %s indexes followed by ::jsonb
            tokens = re.findall(r"%s(?:::\w+)?", s)
            for idx, tok in enumerate(tokens):
                if tok.lower().endswith("::jsonb") and idx < len(params):
                    val = params[idx]
                    if not isinstance(val, str) or "\\u0000" in val:
                        raise AssertionError(f"Invalid JSONB payload: {val!r}")
                    json.loads(val)

        sq_sql = self._translate_pg_to_sqlite(s)
        cur = self._sq.execute(sq_sql, tuple(params)) if params is not None else self._sq.execute(sq_sql)
        return _StrictPGFakeCursor(cur, row_factory=row_factory)

    def execute(self, sql: str, params: Any = None) -> _StrictPGFakeCursor:
        return self._exec_one(sql, params, row_factory=self._row_factory)

    def cursor(self) -> "_StrictPGCursorProxy":
        return _StrictPGCursorProxy(self)

    @contextlib.contextmanager
    def transaction(self) -> Any:
        sp_name = f"sp_{self._tx_level}"
        if self._tx_level == 0:
            self._sq.execute("BEGIN")
        else:
            self._sq.execute(f"SAVEPOINT {sp_name}")
        self._tx_level += 1
        try:
            yield self
        except BaseException:
            self._tx_level -= 1
            if self._tx_level == 0:
                self._sq.execute("ROLLBACK")
            else:
                self._sq.execute(f"ROLLBACK TO SAVEPOINT {sp_name}")
                self._sq.execute(f"RELEASE SAVEPOINT {sp_name}")
            raise
        else:
            self._tx_level -= 1
            if self._tx_level == 0:
                self._sq.execute("COMMIT")
            else:
                self._sq.execute(f"RELEASE SAVEPOINT {sp_name}")

    def commit(self) -> None:
        if self._sq.in_transaction:
            self._sq.execute("COMMIT")

    def rollback(self) -> None:
        if self._sq.in_transaction:
            self._sq.execute("ROLLBACK")

    def close(self) -> None:
        self.closed = True
        self._sq.close()


class _StrictPGCursorProxy:
    def __init__(self, conn: _StrictPGFakeConnection) -> None:
        self._conn = conn
        self._last: _StrictPGFakeCursor | None = None

    def execute(self, sql: str, params: Any = None) -> _StrictPGFakeCursor:
        self._last = self._conn._exec_one(sql, params, row_factory=None)
        return self._last

    def executemany(self, sql: str, seq_params: list[tuple[Any, ...]]) -> None:
        for p in seq_params:
            self._conn._exec_one(sql, p, row_factory=None)

    def fetchone(self) -> Any:
        return self._last.fetchone() if self._last else None

    def fetchall(self) -> list[Any]:
        return self._last.fetchall() if self._last else []

    def __enter__(self) -> "_StrictPGCursorProxy":
        return self

    def __exit__(self, *args: Any) -> None:
        return None


def _make_pg_store(*, pg_schema: str = "gacha") -> tuple[GachaStore, _StrictPGFakeConnection]:
    holder: dict[str, _StrictPGFakeConnection] = {}

    def _connect(dsn: str, *, row_factory: Any = None) -> _StrictPGFakeConnection:
        conn = _StrictPGFakeConnection(row_factory=row_factory)
        holder["conn"] = conn
        return conn

    st = GachaStore(
        dsn="postgresql://albedo_gacha:secret@127.0.0.1:5432/albedo",
        pg_schema=pg_schema,
        pg_connect=_connect,
    )
    return st, holder["conn"]


class TestGachaPGAndDBStyles(unittest.TestCase):
    def test_sql_converter_and_dual_row_behavior(self) -> None:
        self.assertEqual(
            _sqlite_to_pg_sql("SELECT * FROM cards WHERE title LIKE '%?%' AND group_id = ? AND art != ''"),
            "SELECT * FROM cards WHERE title LIKE '%%?%%' AND group_id = %s AND art != ''",
        )
        row = _DualRow(("card_id", "no", "desc"), ("c1", 7, "伙伴"))
        self.assertEqual(row[0], "c1")
        self.assertEqual(row[1], 7)
        self.assertEqual(row["card_id"], "c1")
        self.assertEqual(row["desc"], "伙伴")
        self.assertEqual(row.keys(), ("card_id", "no", "desc"))
        self.assertEqual(dict(row), {"card_id": "c1", "no": 7, "desc": "伙伴"})

        # Invalid schema name must be rejected to prevent SQL injection
        with self.assertRaises(ValueError):
            _make_pg_store(pg_schema="gacha; DROP TABLE cards")

    def test_002_gacha_init_sql_is_strict_postgres_ddl(self) -> None:
        ddl_path = Path(__file__).resolve().parents[2] / "scripts" / "pg" / "002_gacha_init.sql"
        self.assertTrue(ddl_path.is_file())
        raw = ddl_path.read_text(encoding="utf-8")
        self.assertNotIn("INSERT OR", raw.upper())
        self.assertNotIn("PRAGMA", raw.upper())
        self.assertNotIn("AUTOINCREMENT", raw.upper())
        self.assertIn('"desc"', raw)
        self.assertIn("JSONB", raw)

        fake_pg = _StrictPGFakeConnection()
        mig.init_pg_schema(fake_pg, sql_path=ddl_path, schema="gacha")
        self.assertEqual(fake_pg.active_schema, "gacha")
        self.assertIn("gacha", fake_pg.created_schemas)
        for tbl in mig.ALL_TABLES:
            cnt = fake_pg.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
            self.assertEqual(cnt, 0)
        fake_pg.close()

    def test_db_card_styles_hot_edit_custom_template_card_override_and_art_meta(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home_dir = root / "home"
            home_dir.mkdir(parents=True, exist_ok=True)
            buf = BytesIO()
            Image.new("RGB", (96, 96), (90, 140, 220)).save(buf, format="PNG")
            fake_png = buf.getvalue()

            class _ArtStubAMKR:
                configured = True

                def find_portrait(self, name: str):
                    return None

                async def chat(self, sys_p: str, usr_p: str, timeout: float = 90.0) -> str:
                    return json.dumps(
                        {
                            "title": "深海观测员",
                            "quote": "样式全进库了真爽！",
                            "tags": ["入库", "热更新"],
                            "skill_name": "热修卡面",
                            "skill_text": "修改数据库样式无需重启立刻生效。",
                            "note": "好看喵！",
                            "scene": "深蓝星海与金色罗盘的精致插画",
                        },
                        ensure_ascii=False,
                    )

                async def generate_image(self, prompt: str, reference_paths=None) -> bytes:
                    return fake_png

            svc = server.GachaService(
                data_dir=root / "gacha",
                home_dir=home_dir,
                state_db=root / "state.db",
                portraits_dir=root / "portraits",
                amkr=_ArtStubAMKR(),
            )
            now = datetime(2026, 12, 26, 14, 0, tzinfo=timezone.utc)

            # 1) Fresh DB seeds ONLY the 3 permanent styles
            init_styles = svc.store.list_card_styles("1057020972")
            self.assertEqual(len(init_styles), 3)
            self.assertEqual({s.style_id for s in init_styles}, {"core_starlight", "bots_cyber", "liaozhai_relic"})
            self.assertEqual(set(renderer.STYLE_CATALOG.keys()), {"starlight", "cyber_terminal", "museum_relic"})

            # 2) Creating a themed deck persists its bespoke style into `card_styles` and queues deck_art
            dk, msg = asyncio.run(
                curator.create_and_warm_deck(
                    svc,
                    "1057020972",
                    now=now,
                    name="星海观测集",
                    theme="深夜观星与代码漫游",
                    slug="stargaze",
                    source="organic",
                    specs=[
                        {
                            "card_type": "relic",
                            "rarity": "SSR",
                            "related_ids": ["qq_2388389247"],
                            "related_names": ["临雀"],
                            "needs_art": True,
                        }
                    ],
                )
            )
            self.assertIsNotNone(dk, msg)
            assert dk is not None
            self.assertEqual(dk.style_id, "1057020972:stargaze")
            saved_cs = svc.store.card_style("1057020972:stargaze")
            self.assertIsNotNone(saved_cs)

            # 3) Paint deck_art and verify structured `art_meta` persisted in DB
            asyncio.run(svc.art_beat())
            cards = svc.store.cards("1057020972", deck_id=dk.deck_id)
            self.assertEqual(len(cards), 1)
            card = cards[0]
            self.assertTrue(card.art.startswith("deck_"))
            self.assertEqual(card.art_meta.get("kind"), curator.KIND_DECK_ART)
            self.assertEqual(card.art_meta.get("deck_style_id"), "1057020972:stargaze")
            self.assertTrue(card.art_meta.get("is_relic"))
            self.assertTrue(card.art_meta.get("prompt_final"))

            # 4) Hot-edit style via MCP `style_save` with custom HTML template + XSS payload sanitization
            res_save = asyncio.run(
                svc.handle_action(
                    {
                        "action": "style_save",
                        "deck": "stargaze",
                        "style_name": "午夜观测胶片",
                        "style_spec": {"bg_primary": "#102030", "accent": "#f59e0b", "frame_material": "frost_silver"},
                        "custom_css": ".custom-banner { letter-spacing: 3px; }",
                        "html_template": (
                            "<div class='custom-banner' onclick='alert(1)'>"
                            "<h1>{{display_name}}</h1>{{hero_html}}<p>{{skill_name}}</p>"
                            "<script>alert('xss')</script></div>"
                        ),
                    },
                    channel="qq:group:1057020972",
                    actor_id="2388389247",
                    actor_name="临雀",
                    is_master=True,
                )
            )
            self.assertIn("卡面样式已保存入库", res_save["content"][0]["text"])
            reloaded_dk = svc.store.deck("1057020972", dk.deck_id)
            assert reloaded_dk is not None
            self.assertEqual(reloaded_dk.style, "custom")
            self.assertEqual(reloaded_dk.style_config.get("style_name"), "午夜观测胶片")

            # 5) Hot-edit single card via MCP `card_update` -> `cards.style_override`
            res_upd = asyncio.run(
                svc.handle_action(
                    {
                        "action": "card_update",
                        "deck": "stargaze",
                        "card": "1",
                        "style_override": {
                            "object_position": "center 22%",
                            "accent": "#22d3ee",
                            "badge": "特制观测",
                        },
                    },
                    channel="qq:group:1057020972",
                    actor_id="2388389247",
                    actor_name="临雀",
                    is_master=True,
                )
            )
            self.assertIn("单卡样式微调已入库", res_upd["content"][0]["text"])
            card_after = svc.store.card("1057020972", card.card_id)
            assert card_after is not None
            self.assertEqual(card_after.style_override.get("object_position"), "center 22%")
            self.assertEqual(card_after.style_override.get("accent"), "#22d3ee")

            # Render HTML reflects BOTH DB custom template (sanitized!) AND per-card style_override
            html_doc = renderer_themes.build_card_html(card_after, deck=reloaded_dk, persona_name="月白")
            self.assertIn("custom-banner", html_doc)
            self.assertIn("object-position: center 22%", html_doc)
            self.assertIn("#22d3ee", html_doc)
            self.assertNotIn("<script", html_doc.lower())
            self.assertNotIn("onclick=", html_doc.lower())

            # style_list MCP action lists builtin + newly persisted style
            res_list = asyncio.run(
                svc.handle_action(
                    {"action": "style_list"},
                    channel="qq:group:1057020972",
                    actor_id="2388389247",
                    actor_name="临雀",
                    is_master=True,
                )
            )
            txt_list = res_list["content"][0]["text"]
            self.assertIn("core_starlight", txt_list)
            self.assertIn("1057020972:stargaze", txt_list)
            self.assertIn("含HTML模板", txt_list)

    def test_postgres_backend_full_store_and_service_lifecycle(self) -> None:
        pg_store, fake_conn = _make_pg_store(pg_schema="gacha")
        try:
            self.assertEqual(pg_store.backend, "postgres")
            self.assertEqual(pg_store.pg_schema, "gacha")
            self.assertEqual(fake_conn.active_schema, "gacha")

            now = datetime(2026, 12, 26, 15, 0, tzinfo=timezone.utc)
            now_iso = now.isoformat()
            gid = "1057020972"

            # 1) Builtin styles & permanent decks (verifies JSONB roundtrip + LEFT JOIN hydration)
            styles = pg_store.list_card_styles(gid)
            self.assertEqual(len(styles), 3)
            core, bots, liaozhai = pg_store.ensure_permanent_decks(gid, now_iso)
            self.assertEqual(core.style_id, "core_starlight")
            self.assertEqual(bots.style_id, "bots_cyber")
            self.assertEqual(liaozhai.style_id, "liaozhai_relic")
            self.assertEqual(core.caps.get("draw_weight"), 30)

            # Hot-edit builtin style in PG and confirm live hydration on deck read
            pg_store.upsert_card_style(
                style_id="core_starlight",
                group_id="",
                name="月夜星轨·PG热修",
                layout="starlight",
                config={**core.style_config, "accent": "#f97316"},
                custom_css=".card-shell { filter: contrast(1.02); }",
                source="builtin",
                now=now_iso,
            )
            core_reloaded = pg_store.deck(gid, core.deck_id)
            assert core_reloaded is not None
            self.assertEqual(core_reloaded.style_config.get("style_name"), "月夜星轨·PG热修")
            self.assertEqual(core_reloaded.style_config.get("accent"), "#f97316")

            # 2) Cards, card_of, style_override, art_meta (with NUL byte stripping!)
            c1 = pg_store.add_card(
                group_id=gid,
                subject_id="qq_2388389247",
                subject_name="临雀",
                subject_uid="2388389247",
                rarity="R",
                title="凌晨排坑王",
                skill_name="重构之力",
                skill_text="把 SQLite 无缝升到 PG。",
                note="加油喵！\x00",
                stats={"专注": 99},
                now=now_iso,
                deck_id=core.deck_id,
                tags=["排坑", "PG"],
            )
            c_ur = pg_store.add_card(
                group_id=gid,
                subject_id="",
                subject_name="名场面",
                subject_uid="",
                rarity="UR",
                title="全员迁库成功",
                skill_name="零停机切换",
                skill_text="一次性通过全部校验。",
                note="太稳了！",
                stats={},
                now=now_iso,
                kind="moment",
                quote="切库一把过！",
                cast_ids=["qq_2388389247", "qq_737337230"],
                cast_names=["临雀", "池宇健"],
                supply=1,
                deck_id=liaozhai.deck_id,
            )
            self.assertEqual(pg_store.card_of(gid, "qq_2388389247").card_id, c1.card_id)
            pg_store.set_card_style_override(c1.card_id, {"object_position": "50% 20%", "accent": "#38bdf8"})
            pg_store.set_art(c1.card_id, "deck_abc.png", likeness=True, art_meta={"art_style": "星轨", "prompt_final": "ok\x00"})
            c1_ref = pg_store.card(gid, c1.card_id)
            assert c1_ref is not None
            self.assertEqual(c1_ref.style_override["object_position"], "50% 20%")
            self.assertEqual(c1_ref.art_meta["art_style"], "星轨")
            self.assertEqual(c1_ref.art_meta["prompt_final"], "ok")

            # 3) Charges, draws, SoldOut rollback, star_up, give, swap (success + _Abort rollback)
            pg_store.mark_playing(gid, now_iso)
            self.assertIn(gid, pg_store.playing_groups())
            pg_store.ensure_charges_enabled_at(gid, now_iso)

            copies, bucket, rem = pg_store.record_draw(
                group_id=gid, owner_id="qq_2388389247", card=c_ur, pity_after=0, now=now_iso, name="临雀"
            )
            self.assertEqual(copies, 1)
            self.assertEqual(bucket, "regen")
            self.assertEqual(rem.regen, 2)

            # Second draw on supply=1 UR must raise SoldOut WITHOUT consuming charge!
            with self.assertRaises(SoldOut):
                pg_store.record_draw(
                    group_id=gid, owner_id="qq_2388389247", card=c_ur, pity_after=0, now=now_iso, name="临雀"
                )
            self.assertEqual(pg_store.player(gid, "qq_2388389247").charges.regen, 2)

            # Draw c1 twice -> star_up to 2 stars
            pg_store.record_draw(group_id=gid, owner_id="qq_2388389247", card=c1, pity_after=1, now=now_iso, name="临雀")
            pg_store.record_draw(group_id=gid, owner_id="qq_2388389247", card=c1, pity_after=2, now=now_iso, name="临雀")
            # Now 0 charges left -> NoCharges
            with self.assertRaises(NoCharges):
                pg_store.record_draw(group_id=gid, owner_id="qq_2388389247", card=c1, pity_after=3, now=now_iso, name="临雀")

            stars = pg_store.star_up(group_id=gid, owner_id="qq_2388389247", card_id=c1.card_id, note="二星悄悄话")
            self.assertEqual(stars, 2)
            owned_c1 = pg_store.owned(gid, "qq_2388389247", c1.card_id)
            assert owned_c1 is not None
            self.assertEqual(owned_c1.copies, 1)
            self.assertEqual(owned_c1.notes, ["二星悄悄话"])

            # Swap rollback on _Abort (receiver doesn't have want_card -> sender keeps their card!)
            pg_store.remember_name(gid, "qq_737337230", "池宇健")
            bad_offer = pg_store.offer(
                group_id=gid,
                from_id="qq_2388389247",
                from_name="临雀",
                to_id="qq_737337230",
                give_card=c1.card_id,
                want_card="nonexistent_card",
                now=now_iso,
            )
            self.assertIsNotNone(pg_store.pending_offer(gid, "qq_737337230", now=now, ttl=timedelta(minutes=10)))
            self.assertFalse(pg_store.swap(bad_offer, now_iso))
            # Sender STILL has c1 after rollback!
            self.assertIsNotNone(pg_store.owned(gid, "qq_2388389247", c1.card_id))

            # Valid swap succeeds atomically
            pg_store.grant(group_id=gid, owner_id="qq_737337230", card_id=c_ur.card_id, now=now_iso)
            good_offer = pg_store.offer(
                group_id=gid,
                from_id="qq_2388389247",
                from_name="临雀",
                to_id="qq_737337230",
                give_card=c1.card_id,
                want_card=c_ur.card_id,
                now=now_iso,
            )
            self.assertTrue(pg_store.swap(good_offer, now_iso))
            self.assertIsNotNone(pg_store.owned(gid, "qq_737337230", c1.card_id))

            # 4) Bonds ("desc" reserved keyword!), fan_marks, quiet, likeness, art_jobs, opt_out/in
            bond = pg_store.upsert_bond(
                group_id=gid,
                user_a="qq_2388389247",
                name_a="临雀",
                user_b="qq_737337230",
                name_b="池宇健",
                title="排坑搭档",
                desc="半夜一起修 PG",
                score=42,
                now=now_iso,
            )
            self.assertEqual(bond.desc, "半夜一起修 PG")
            bond_u = pg_store.upsert_bond(
                group_id=gid,
                user_a="qq_737337230",
                name_a="池宇健",
                user_b="qq_2388389247",
                name_b="临雀",
                title="排坑搭档",
                desc="半夜一起修 PG",
                score=88,
                now=now_iso,
            )
            self.assertEqual(bond_u.score, 88)
            self.assertEqual(len(pg_store.bonds(gid)), 1)

            self.assertTrue(pg_store.claim_mark(gid, "qq_2388389247", "first_fan", now_iso))
            self.assertFalse(pg_store.claim_mark(gid, "qq_2388389247", "first_fan", now_iso))
            self.assertTrue(pg_store.set_quiet(gid, "qq_2388389247", True, now_iso))
            self.assertFalse(pg_store.set_quiet(gid, "qq_2388389247", True, now_iso))
            self.assertTrue(pg_store.is_quiet(gid, "qq_2388389247"))
            pg_store.set_likeness_consent(gid, "qq_2388389247", "grant-1", now_iso)
            self.assertEqual(pg_store.likeness_consent(gid, "qq_2388389247"), "grant-1")
            pg_store.set_likeness_consent(gid, "qq_2388389247", "grant-2", now_iso)
            self.assertEqual(pg_store.likeness_consent(gid, "qq_2388389247"), "grant-2")
            self.assertTrue(pg_store.clear_likeness_consent(gid, "qq_2388389247"))

            jid = pg_store.add_art_job(group_id=gid, kind="deck_art", card_id=c1.card_id, now=now_iso)
            self.assertEqual(pg_store.pending_deck_art_count(gid, core.deck_id), 1)
            nxt = pg_store.next_art_job()
            assert nxt is not None
            self.assertEqual(nxt["job_id"], jid)
            self.assertEqual(pg_store.art_job_tried(jid), 1)
            pg_store.finish_art_job(jid, "done")
            self.assertEqual(pg_store.pending_deck_art_count(gid, core.deck_id), 0)

            # End-to-end GachaService wired with PG store
            with tempfile.TemporaryDirectory() as tmp:
                svc = server.GachaService(
                    data_dir=Path(tmp) / "gacha",
                    home_dir=Path(tmp) / "home",
                    state_db=Path(tmp) / "state.db",
                    store=pg_store,
                )
                res_styles = asyncio.run(
                    svc.handle_action(
                        {"action": "style_list"},
                        channel=f"qq:group:{gid}",
                        actor_id="2388389247",
                        actor_name="临雀",
                        is_master=True,
                    )
                )
                self.assertIn("月夜星轨·PG热修", res_styles["content"][0]["text"])
        finally:
            pg_store.close()
            self.assertTrue(fake_conn.closed)

    def test_migrate_legacy_v1_sqlite_to_pg_and_verify_parity(self) -> None:
        """Migrating an old V1 SQLite DB (missing V2 tables & columns) succeeds with 100% parity."""
        with tempfile.TemporaryDirectory() as tmp:
            v1_db = Path(tmp) / "v1_gacha.db"
            with sqlite3.connect(v1_db) as c:
                c.executescript(
                    """
                    CREATE TABLE cards (
                        card_id TEXT PRIMARY KEY, group_id TEXT NOT NULL, no INTEGER NOT NULL,
                        subject_id TEXT NOT NULL, subject_name TEXT NOT NULL, subject_uid TEXT NOT NULL DEFAULT '',
                        rarity TEXT NOT NULL, title TEXT NOT NULL, skill_name TEXT NOT NULL,
                        skill_text TEXT NOT NULL, note TEXT NOT NULL, stats TEXT NOT NULL DEFAULT '{}',
                        minted_at TEXT NOT NULL, UNIQUE (group_id, no)
                    );
                    CREATE TABLE owned (
                        group_id TEXT NOT NULL, owner_id TEXT NOT NULL, card_id TEXT NOT NULL,
                        copies INTEGER NOT NULL DEFAULT 1, first_at TEXT NOT NULL,
                        PRIMARY KEY (group_id, owner_id, card_id)
                    );
                    CREATE TABLE players (
                        group_id TEXT NOT NULL, owner_id TEXT NOT NULL, draw_date TEXT NOT NULL DEFAULT '',
                        draws_today INTEGER NOT NULL DEFAULT 0, total INTEGER NOT NULL DEFAULT 0,
                        pity INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (group_id, owner_id)
                    );
                    CREATE TABLE playing (group_id TEXT PRIMARY KEY, since TEXT NOT NULL);
                    """
                )
                c.execute(
                    "INSERT INTO cards VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    ("c_v1", "1057020972", 1, "qq_1001", "老群友", "1001", "R", "创世元老", "早安", "每天早起", "元老喵", '{"话痨": 80}', "2026-01-01T00:00:00+00:00"),
                )
                c.execute(
                    "INSERT INTO owned VALUES (?,?,?,?,?)",
                    ("1057020972", "qq_2002", "c_v1", 2, "2026-01-02T00:00:00+00:00"),
                )
                c.execute(
                    "INSERT INTO players VALUES (?,?,?,?,?,?)",
                    ("1057020972", "qq_2002", "2026-01-02", 2, 15, 7),
                )
                c.execute("INSERT INTO playing VALUES (?,?)", ("1057020972", "2026-01-01T00:00:00+00:00"))
                c.commit()

            snap = Path(tmp) / "snap.db"
            mig.snapshot_sqlite(v1_db, snap)
            fake_pg = _StrictPGFakeConnection(row_factory=_pg_dual_row_factory)
            try:
                mig.init_pg_schema(fake_pg, schema="gacha")
                with sqlite3.connect(snap) as sq:
                    sq.text_factory = mig.decode_pg_text
                    counts = mig.migrate_gacha_db(sq, fake_pg)
                    self.assertEqual(counts["cards"], 1)
                    self.assertEqual(counts["owned"], 1)
                    self.assertEqual(counts["players"], 1)
                    self.assertEqual(counts["playing"], 1)
                    # Parity check passes (including seeded builtin card_styles!)
                    errs = mig.verify_gacha_parity(sq, fake_pg, verbose=False)
                    self.assertEqual(errs, [])

                # Verify GachaStore can directly open the migrated PG DB and run V1->V2 migration on PG!
                pg_store = GachaStore(
                    dsn="postgresql://albedo_gacha:pw@127.0.0.1:5432/albedo",
                    pg_schema="gacha",
                    init_schema=False,
                    pg_connect=lambda dsn, row_factory=None: fake_pg,
                )
                mig_res = pg_store.migrate_legacy_to_v2("1057020972", "2026-12-26T15:00:00+00:00")
                self.assertTrue(mig_res["migrated"])
                self.assertEqual(mig_res["kept"], 1)
                self.assertEqual(mig_res["pruned"], 0)
                self.assertIsNotNone(pg_store.deck_by_slug("1057020972", "s0"))
                self.assertIsNotNone(pg_store.deck_by_slug("1057020972", "core"))
            finally:
                fake_pg.close()

    def test_migrate_full_v2_sqlite_to_pg_idempotency_and_mismatch_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src_path = Path(tmp) / "gacha.db"
            sq_store = GachaStore(src_path)
            now = datetime(2026, 12, 26, 15, 30, tzinfo=timezone.utc)
            now_iso = now.isoformat()
            gid = "1057020972"

            # Populate ALL 14 tables in SQLite
            core, bots, liaozhai = sq_store.ensure_permanent_decks(gid, now_iso)
            custom_style = sq_store.upsert_card_style(
                style_id=f"{gid}:cyber-night",
                group_id=gid,
                name="霓虹夜话",
                layout="custom",
                config={"bg_primary": "#0b1220", "accent": "#38bdf8", "bespoke": True},
                custom_css=".x { color: #fff; }",
                html_template="<div>{{display_name}}</div>",
                source="organic",
                now=now_iso,
            )
            dk = sq_store.create_deck(
                group_id=gid,
                slug="cyber-night",
                name="深夜代码夜话",
                style="custom",
                style_id=custom_style.style_id,
                style_config=custom_style.config,
                caps={"draw_weight": 25, "rarity_rates": {"R": 50, "SR": 35, "SSR": 12, "UR": 3}},
                status=DECK_STATUS_OPEN,
                now=now_iso,
            )
            c1 = sq_store.add_card(
                group_id=gid,
                subject_id="qq_2388389247",
                subject_name="临雀",
                subject_uid="2388389247",
                rarity="SSR",
                title="迁库大师",
                skill_name="无缝迁移",
                skill_text="全表校验零误差。",
                note="真稳喵！",
                stats={"技术": 100},
                now=now_iso,
                deck_id=dk.deck_id,
                tags=["PG", "高可用"],
                style_override={"object_position": "center 18%", "accent": "#f59e0b"},
                art_meta={"art_style": "霓虹赛博", "portrait_names": ["临雀"]},
            )
            sq_store.set_art(c1.card_id, "deck_c1.png", likeness=True, art_meta={"art_style": "霓虹赛博", "portrait_names": ["临雀"]})
            sq_store.mark_playing(gid, now_iso)
            sq_store.ensure_charges_enabled_at(gid, now_iso)
            sq_store.record_draw(group_id=gid, owner_id="qq_2388389247", card=c1, pity_after=0, now=now_iso, name="临雀")
            sq_store.record_draw(group_id=gid, owner_id="qq_2388389247", card=c1, pity_after=0, now=now_iso, name="临雀")
            sq_store.star_up(group_id=gid, owner_id="qq_2388389247", card_id=c1.card_id, note="二星迁库纪念")
            sq_store.opt_out(gid, "qq_999999", now_iso)
            sq_store.add_art_job(group_id=gid, kind="deck_art", card_id=c1.card_id, now=now_iso)
            sq_store.set_likeness_consent(gid, "qq_2388389247", "g-777", now_iso)
            sq_store.claim_mark(gid, "qq_2388389247", "first_fan", now_iso)
            sq_store.set_quiet(gid, "qq_737337230", True, now_iso)
            sq_store.offer(
                group_id=gid,
                from_id="qq_2388389247",
                from_name="临雀",
                to_id="qq_737337230",
                give_card=c1.card_id,
                want_card=c1.card_id,
                now=now_iso,
            )
            sq_store.upsert_bond(
                group_id=gid,
                user_a="qq_2388389247",
                name_a="临雀",
                user_b="qq_737337230",
                name_b="池宇健",
                title="数据库双子",
                desc="一起守候生产库",
                score=99,
                now=now_iso,
            )

            # Inject a raw NUL byte in SQLite to verify sanitizer cleans it for PostgreSQL!
            with sqlite3.connect(src_path) as raw_sq:
                raw_sq.execute("UPDATE cards SET note = ? WHERE card_id = ?", ("真稳\x00喵！", c1.card_id))
                raw_sq.commit()

            # Dry-run CLI works cleanly without DSN
            self.assertEqual(mig.main(["--gacha-db", str(src_path), "--dry-run"]), 0)

            snap = Path(tmp) / "snap_v2.db"
            mig.snapshot_sqlite(src_path, snap)
            fake_pg = _StrictPGFakeConnection()
            try:
                mig.init_pg_schema(fake_pg, schema="gacha")
                with sqlite3.connect(snap) as sq:
                    sq.text_factory = mig.decode_pg_text
                    # Run migration TWICE to verify strict idempotency
                    c_first = mig.migrate_gacha_db(sq, fake_pg)
                    c_second = mig.migrate_gacha_db(sq, fake_pg)
                    self.assertEqual(c_first, c_second)
                    self.assertEqual(c_first["card_styles"], 4)
                    self.assertEqual(c_first["decks"], 4)
                    self.assertEqual(c_first["cards"], 1)
                    self.assertEqual(c_first["bonds"], 1)
                    for tbl in mig.ALL_TABLES:
                        self.assertGreaterEqual(c_first[tbl], 1, f"expected >=1 row in {tbl}")

                    # Parity check returns zero errors
                    self.assertEqual(mig.verify_gacha_parity(sq, fake_pg, verbose=False), [])

                    # Inject mismatch in PG and confirm parity verifier catches it!
                    fake_pg.execute("UPDATE owned SET copies = copies + 5 WHERE card_id = %s", (c1.card_id,))
                    errs = mig.verify_gacha_parity(sq, fake_pg, verbose=False)
                    self.assertTrue(any("owned per-group copies/stars mismatch" in e for e in errs), errs)
            finally:
                fake_pg.close()

    @unittest.skipUnless(os.environ.get("GACHA_TEST_PG_DSN", "").strip(), "GACHA_TEST_PG_DSN not set")
    def test_live_postgres_integration_optional(self) -> None:
        """Runs against a real PostgreSQL instance when GACHA_TEST_PG_DSN is provided (uses isolated temp schema)."""
        import psycopg

        dsn = os.environ["GACHA_TEST_PG_DSN"].strip()
        test_schema = f"gacha_test_{uuid.uuid4().hex[:10]}"
        with tempfile.TemporaryDirectory() as tmp:
            src_path = Path(tmp) / "live_src.db"
            sq_store = GachaStore(src_path)
            now_iso = datetime.now(timezone.utc).isoformat()
            core, _, _ = sq_store.ensure_permanent_decks("1057020972", now_iso)
            sq_store.add_card(
                group_id="1057020972",
                subject_id="qq_1",
                subject_name="实测群友",
                subject_uid="1",
                rarity="R",
                title="真机PG验证",
                skill_name="直连测试",
                skill_text="直连真实 PostgreSQL 通过。",
                note="喵",
                stats={},
                now=now_iso,
                deck_id=core.deck_id,
            )
            sq_store.upsert_bond(
                group_id="1057020972",
                user_a="qq_1",
                name_a="A",
                user_b="qq_2",
                name_b="B",
                title="PG拍档",
                desc="真机验证",
                score=10,
                now=now_iso,
            )
            try:
                rc = mig.main(
                    [
                        "--gacha-db",
                        str(src_path),
                        "--dsn",
                        dsn,
                        "--schema",
                        test_schema,
                        "--init-schema",
                        "--verify",
                    ]
                )
                self.assertEqual(rc, 0)
                live_store = GachaStore(dsn=dsn, pg_schema=test_schema)
                try:
                    self.assertEqual(len(live_store.cards("1057020972")), 1)
                    self.assertEqual(live_store.bonds("1057020972")[0].desc, "真机验证")
                finally:
                    live_store.close()
            finally:
                with psycopg.connect(dsn, autocommit=True) as cleanup_conn:
                    cleanup_conn.execute(f'DROP SCHEMA IF EXISTS "{test_schema}" CASCADE')

    def test_unpainted_art_cards_gated_and_r_cards_never_paste_raw_portrait(self) -> None:
        now_iso = datetime(2026, 12, 26, 16, 0, tzinfo=timezone.utc).isoformat()
        gid = "1057020972"

        # 1) Verify unpainted deck_art gating on BOTH SQLite and strict PG stores
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sq_store = GachaStore(root / "sq.db")
            pg_store, _ = _make_pg_store(pg_schema="gacha")
            try:
                for st in (sq_store, pg_store):
                    core, bots, _ = st.ensure_permanent_decks(gid, now_iso)
                    r_card = st.add_card(
                        group_id=gid, subject_id="qq_2388389247", subject_name="临雀", subject_uid="2388389247",
                        rarity="R", title="日常卡", skill_name="冒泡", skill_text="常驻R卡。", note="喵",
                        stats={}, now=now_iso, deck_id=core.deck_id,
                    )
                    sr_bot = st.add_card(
                        group_id=gid, subject_id="qq_3580583831", subject_name="Yuki", subject_uid="3580583831",
                        rarity="SR", title="限流豁免", skill_name="开闸", skill_text="SR插画卡。", note="喵",
                        stats={}, now=now_iso, deck_id=bots.deck_id, art_prompt="赛博插画",
                    )
                    jid_sr = st.add_art_job(group_id=gid, kind="deck_art", card_id=sr_bot.card_id, now=now_iso)
                    # An awakening job on base r_card must NOT hide r_card itself!
                    st.add_art_job(
                        group_id=gid, kind="awakened", card_id=r_card.card_id,
                        owner_id="qq_2388389247", owner_name="临雀", now=now_iso,
                    )

                    # While SR deck_art is pending: sr_bot is excluded from drawable_cards & visible_cards; r_card stays visible/drawable
                    draw_ids = {c.card_id for c in st.drawable_cards(gid)}
                    vis_ids = {c.card_id for c in st.visible_cards(gid, "qq_9999")}
                    self.assertIn(r_card.card_id, draw_ids)
                    self.assertNotIn(sr_bot.card_id, draw_ids)
                    self.assertNotIn(sr_bot.card_id, vis_ids)

                    # Even if art_job fails without art, sr_bot stays gated out
                    st.finish_art_job(jid_sr, "failed")
                    self.assertNotIn(sr_bot.card_id, {c.card_id for c in st.drawable_cards(gid)})

                    # Once art is painted and saved, sr_bot immediately enters drawable & visible pools
                    st.set_art(sr_bot.card_id, "deck_yuki_sr.png", likeness=True)
                    st.finish_art_job(jid_sr, "done")
                    self.assertIn(sr_bot.card_id, {c.card_id for c in st.drawable_cards(gid)})
                    self.assertIn(sr_bot.card_id, {c.card_id for c in st.visible_cards(gid, "qq_9999")})
            finally:
                pg_store.close()

            # 2) Even when a registered character portrait exists, R cards NEVER paste raw portrait bytes onto the card face
            portraits_dir = root / "portraits"
            portraits_dir.mkdir(parents=True, exist_ok=True)
            p_buf = BytesIO()
            Image.new("RGB", (128, 128), (240, 20, 20)).save(p_buf, format="PNG")
            (portraits_dir / "临雀.png").write_bytes(p_buf.getvalue())

            av_dir = root / "gacha" / "avatars"
            av_dir.mkdir(parents=True, exist_ok=True)
            a_buf = BytesIO()
            Image.new("RGB", (128, 128), (20, 120, 240)).save(a_buf, format="JPEG", quality=95)
            (av_dir / "2388389247.jpg").write_bytes(a_buf.getvalue())

            svc = server.GachaService(
                data_dir=root / "gacha",
                home_dir=root / "home",
                state_db=root / "state.db",
                portraits_dir=portraits_dir,
            )
            core, _, _ = svc.store.ensure_permanent_decks(gid, now_iso)
            r_card = svc.store.add_card(
                group_id=gid, subject_id="qq_2388389247", subject_name="临雀", subject_uid="2388389247",
                rarity="R", title="养猫日常", skill_name="吸猫", skill_text="常驻R卡只用头像徽章。", note="喵",
                stats={}, now=now_iso, deck_id=core.deck_id,
            )
            captured: dict[str, Any] = {}
            orig_render = server.render_card_v2

            async def _spy_render(*args: Any, **kwargs: Any) -> bytes:
                captured.update(kwargs)
                return await orig_render(*args, **kwargs)

            server.render_card_v2 = _spy_render  # type: ignore[assignment]
            try:
                asyncio.run(svc._render_card_to_home(r_card, None))
            finally:
                server.render_card_v2 = orig_render  # type: ignore[assignment]

            self.assertIsNone(captured.get("portrait"), "R card must NEVER receive raw portrait bytes")
            self.assertIsNotNone(captured.get("avatar"), "R card should fall back cleanly to QQ avatar medallion")

    def test_art_vision_qc_auto_redraw_and_manual_art_redraw(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            buf1 = BytesIO()
            Image.new("RGB", (64, 64), (200, 60, 60)).save(buf1, format="PNG")
            bad_png = buf1.getvalue()
            buf2 = BytesIO()
            Image.new("RGB", (64, 64), (60, 180, 120)).save(buf2, format="PNG")
            good_png = buf2.getvalue()

            class _QCStubAMKR:
                configured = True

                def __init__(self, reviews: list[dict[str, Any]]) -> None:
                    self.prompts: list[str] = []
                    self.reviews = list(reviews)
                    self.idx = 0

                def find_portrait(self, name: str):
                    return None

                async def generate_image(self, prompt: str, reference_paths=None) -> bytes:
                    self.prompts.append(prompt)
                    i = self.idx
                    self.idx += 1
                    return bad_png if i == 0 else good_png

                async def review_image(self, image_bytes: bytes, **kwargs: Any) -> dict[str, Any]:
                    return self.reviews[min(self.idx - 1, len(self.reviews) - 1)]

            now_iso = datetime(2026, 12, 26, 16, 10, tzinfo=timezone.utc).isoformat()
            gid = "1057020972"

            # Case 1: Attempt 1 rejected (2-headed cat) -> attempt 2 redraws with fix_hint and passes
            amkr_ok = _QCStubAMKR(
                [
                    {"ok": False, "score": 2, "issues": ["猫咪长了两个头", "右上角悬空断臂"], "fix_hint": "只画一只单头橘猫，不要悬空手臂"},
                    {"ok": True, "score": 9, "issues": [], "fix_hint": ""},
                ]
            )
            svc = server.GachaService(
                data_dir=root / "gacha",
                home_dir=root / "home",
                state_db=root / "state.db",
                portraits_dir=root / "portraits",
                amkr=amkr_ok,
            )
            _, _, lz = svc.store.ensure_permanent_decks(gid, now_iso)
            card = svc.store.add_card(
                group_id=gid, subject_id="qq_1419825488", subject_name="无妄生欢", subject_uid="1419825488",
                rarity="SSR", title="猫咪免打扰模式", skill_name="逆向抚摸", skill_text="撸猫。", note="喵",
                stats={}, now=now_iso, kind="moment", deck_id=lz.deck_id, art_prompt="女孩给橘猫逆向撸毛",
            )
            jid = svc.store.add_art_job(group_id=gid, kind="deck_art", card_id=card.card_id, now=now_iso)
            ok = asyncio.run(curator.paint_deck_art(svc, {"group_id": gid, "card_id": card.card_id, "kind": "deck_art"}))
            self.assertTrue(ok)
            self.assertEqual(len(amkr_ok.prompts), 2)
            self.assertIn("只画一只单头橘猫", amkr_ok.prompts[1])
            refreshed = svc.store.card(gid, card.card_id)
            assert refreshed is not None
            self.assertEqual((root / "gacha" / "art" / refreshed.art).read_bytes(), good_png)
            self.assertEqual(refreshed.art_meta["qc"]["attempts"], 2)
            self.assertEqual(refreshed.art_meta["qc"]["score"], 9)
            self.assertTrue(refreshed.art_meta["qc"]["passed"])
            old_art_file = root / "gacha" / "art" / refreshed.art
            svc.store.finish_art_job(jid, "done")

            # Case 2: Manual `art_redraw` replaces old art file cleanly with custom fix_hint
            svc.amkr = _QCStubAMKR([{"ok": True, "score": 10, "issues": [], "fix_hint": ""}])
            res_redraw = asyncio.run(
                svc.handle_action(
                    {"action": "art_redraw", "card": "1", "fix_hint": "让猫咪表情更委屈可爱"},
                    channel=f"qq:group:{gid}",
                    actor_id="2388389247",
                    actor_name="临雀",
                    is_master=True,
                )
            )
            self.assertIn("插画重绘完成", res_redraw["content"][0]["text"])
            self.assertIn("质检评分=10/10", res_redraw["content"][0]["text"])
            self.assertIn("让猫咪表情更委屈可爱", svc.amkr.prompts[0])
            self.assertFalse(old_art_file.exists(), "old replaced art file should be cleaned up")

            # Case 3: Catastrophic defects across ALL attempts abort instead of locking in broken art
            svc.amkr = _QCStubAMKR(
                [
                    {"ok": False, "score": 2, "issues": ["双头畸变"], "fix_hint": "重画"},
                    {"ok": False, "score": 3, "issues": ["断手"], "fix_hint": "重画"},
                    {"ok": False, "score": 2, "issues": ["依然畸变"], "fix_hint": "重画"},
                ]
            )
            bad_card = svc.store.add_card(
                group_id=gid, subject_id="qq_1419825488", subject_name="无妄生欢", subject_uid="1419825488",
                rarity="SR", title="废片拦截测试", skill_name="测试", skill_text="测试。", note="喵",
                stats={}, now=now_iso, kind="relic", deck_id=lz.deck_id, art_prompt="测试场景",
            )
            ok_bad = asyncio.run(curator.paint_deck_art(svc, {"group_id": gid, "card_id": bad_card.card_id, "kind": "deck_art"}))
            self.assertFalse(ok_bad)
            self.assertEqual((svc.store.card(gid, bad_card.card_id)).art, "")

    def test_layout_driven_art_canvas_sizing_prompt_and_qc(self) -> None:
        from io import BytesIO
        from PIL import Image
        from unittest.mock import patch
        from mcp.gacha.renderer import resolve_art_canvas
        from mcp.gacha import amkr as amkr_mod, writer

        # 1) Every card layout resolves to its actual illustration display box aspect & native size
        self.assertEqual(resolve_art_canvas(layout="starlight")["size"], "1536x1024")
        self.assertEqual(resolve_art_canvas(layout="cyber_terminal")["size"], "1536x1024")
        self.assertEqual(resolve_art_canvas(layout="museum_relic")["size"], "1536x1024")
        self.assertEqual(resolve_art_canvas(layout="polaroid_zine")["size"], "1536x1024")
        self.assertEqual(resolve_art_canvas(layout="festive_seal")["size"], "1024x1024")
        self.assertEqual(resolve_art_canvas(layout="magazine_full")["size"], "1024x1536")
        self.assertEqual(resolve_art_canvas(layout="legacy_classic", card_kind="moment")["aspect"], "landscape_16_9")
        self.assertEqual(resolve_art_canvas(layout="legacy_classic", card_kind="awakened")["aspect"], "landscape_3_2")
        self.assertEqual(
            resolve_art_canvas(layout="custom", style_config={"art_aspect": "square"})["size"],
            "1024x1024",
        )
        custom_sz = resolve_art_canvas(layout="custom", style_config={"art_size": "1200x1600"})
        self.assertEqual(custom_sz["size"], "1200x1600")
        self.assertEqual(custom_sz["aspect"], "portrait_2_3")

        # 2) Prompt strips conflicting "竖幅" from legacy art_style when target slot is landscape/square
        land_canvas = resolve_art_canvas(layout="cyber_terminal")
        prompt_l = writer.build_image_prompt_v2(
            "测试横幅场景",
            art_style="精致赛博机能日系插画，竖幅收藏卡主图",
            persona_name="月白",
            has_self_ref=False,
            art_canvas=land_canvas,
        )
        self.assertIn("横幅 3:2", prompt_l)
        self.assertNotIn("竖幅收藏卡主图", prompt_l)

        sq_canvas = resolve_art_canvas(layout="festive_seal")
        prompt_sq = writer.build_image_prompt_v2(
            "测试方框场景",
            art_style="新国风厚涂，竖幅收藏卡主图",
            persona_name="月白",
            has_self_ref=False,
            art_canvas=sq_canvas,
        )
        self.assertIn("1:1 方形", prompt_sq)
        self.assertNotIn("竖幅收藏卡主图", prompt_sq)

        # 3) AMKRClient.review_image enforces layout-matched aspect ratio (rejects portrait in landscape slot)
        def _png_of(w: int, h: int) -> bytes:
            b = BytesIO()
            Image.new("RGB", (w, h), (40, 80, 120)).save(b, format="PNG")
            return b.getvalue()

        client = amkr_mod.AMKRClient(base_url="http://127.0.0.1:1", api_key="k", vision_task="image_caption")
        ok_resp = (200, json.dumps({"choices": [{"message": {"content": '{"ok": true, "score": 9, "issues": [], "fix_hint": ""}'}}]}).encode("utf-8"))
        with patch.object(amkr_mod, "_http_post_sync", return_value=ok_resp):
            bad_orient = asyncio.run(
                client.review_image(_png_of(1024, 1536), expected_scene="横幅", card_title="测试", art_canvas=land_canvas)
            )
            self.assertIsNotNone(bad_orient)
            assert bad_orient is not None
            self.assertFalse(bad_orient["ok"])
            self.assertLessEqual(bad_orient["score"], 5)
            self.assertTrue(any("不匹配" in s for s in bad_orient["issues"]))

            good_orient = asyncio.run(
                client.review_image(_png_of(1536, 1024), expected_scene="横幅", card_title="测试", art_canvas=land_canvas)
            )
            self.assertIsNotNone(good_orient)
            assert good_orient is not None
            self.assertTrue(good_orient["ok"])
            self.assertEqual(good_orient["score"], 9)

        # 4) End-to-end paint_deck_art forwards matched `size` to generate_image and saves art_aspect/art_size in art_meta
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            svc = server.GachaService(
                data_dir=root / "gacha",
                home_dir=root / "home",
                state_db=root / "state.db",
                persona_name="月白",
            )
            gid = "1057020972"
            now_iso = datetime.now(timezone.utc).isoformat()
            _, bots, _ = svc.store.ensure_permanent_decks(gid, now_iso)
            card = svc.store.add_card(
                group_id=gid,
                subject_id="qq_3580583831",
                subject_name="BOT yuki",
                subject_uid="3580583831",
                rarity="SR",
                title="横幅测试卡",
                skill_name="横幅技能",
                skill_text="效果描述。",
                note="批注。",
                stats={},
                now=now_iso,
                kind="member",
                deck_id=bots.deck_id,
                art_prompt="横幅控制台场景",
            )

            seen_sizes: list[str] = []
            seen_canvases: list[dict[str, Any]] = []
            land_png = _png_of(1536, 1024)

            class _CanvasStubAMKR:
                configured = True

                def find_portrait(self, name: str) -> Path | None:
                    return None

                async def generate_image(self, prompt: str, *, reference_paths=None, size: str = "") -> bytes:
                    seen_sizes.append(size)
                    return land_png

                async def review_image(self, image_bytes: bytes, *, art_canvas=None, **kwargs: Any) -> dict[str, Any]:
                    if art_canvas:
                        seen_canvases.append(art_canvas)
                    return {"ok": True, "score": 9, "issues": [], "fix_hint": ""}

            svc.amkr = _CanvasStubAMKR()
            ok = asyncio.run(curator.paint_deck_art(svc, {"group_id": gid, "card_id": card.card_id, "kind": "deck_art"}))
            self.assertTrue(ok)
            self.assertEqual(seen_sizes, ["1536x1024"])
            self.assertEqual(seen_canvases[0]["aspect"], "landscape_3_2")
            refreshed = svc.store.card(gid, card.card_id)
            assert refreshed is not None
            self.assertEqual(refreshed.art_meta.get("art_aspect"), "landscape_3_2")
            self.assertEqual(refreshed.art_meta.get("art_size"), "1536x1024")


if __name__ == "__main__":
    unittest.main()
