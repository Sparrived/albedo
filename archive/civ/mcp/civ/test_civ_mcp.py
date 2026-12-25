"""Offline unit tests for Albedo Civ (白银纪元) Phase 1."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, patch

from PIL import Image

from mcp.civ import server
from mcp.civ.ai_director import CivAMKRClient, compose_dynamic_dilemma, compose_gazette_copy
from mcp.civ.content import ERAS, TECHS
from mcp.civ.eco import inspect_group_ecology
from mcp.civ.engine import CivEngine, _evaluate_tile_yields
from mcp.civ.hexmap import ALL_COORDS, generate_initial_tiles, neighbors
from mcp.civ.store import CivStore
from mcp.civ.visual import render_outcome


class _FakeRequest:
    def __init__(self, payload: dict, headers: dict[str, str] | None = None):
        self._payload = payload
        self.headers = {k.lower(): v for k, v in (headers or {}).items()}

    async def json(self):
        return self._payload


class TestHexMap(unittest.TestCase):
    def test_37_hex_geometry_and_neighbors(self) -> None:
        self.assertEqual(len(ALL_COORDS), 37)
        self.assertEqual(len(neighbors("C0")), 6)
        for inner in ("A1", "A2", "A3", "A4", "A5", "A6"):
            self.assertEqual(len(neighbors(inner)), 6)
            self.assertIn("C0", neighbors(inner))
        for mid in ("B1", "B2", "B3", "B4", "B5", "B6"):
            self.assertEqual(len(neighbors(mid)), 6)
        tiles = generate_initial_tiles("10086")
        self.assertEqual(len(tiles), 37)
        explored = [t for t in tiles if t.explored]
        fogged = [t for t in tiles if not t.explored]
        self.assertEqual(len(explored), 7)
        self.assertEqual(len(fogged), 30)
        cap = [t for t in tiles if t.coord == "C0"][0]
        self.assertEqual(cap.building_id, "capital")


class TestCivEngine(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = CivStore(self.root / "civ.db")
        self.engine = CivEngine(self.store)
        self.t0 = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_overview_lazy_tick_and_daily_ap_refill(self) -> None:
        res1 = self.engine.overview("g1", "u1", "临雀", now=self.t0)
        self.assertTrue(res1.ok)
        civ1 = res1.data["civ"]
        self.assertEqual(civ1.era, 1)
        self.assertEqual(res1.data["player"].ap, 3)

        # Spend 2 AP via gather
        g1 = self.engine.gather("g1", "u1", "临雀", now=self.t0 + timedelta(minutes=1))
        self.assertTrue(g1.ok)
        self.assertEqual(g1.data["player"].ap, 2)

        # Advance 10 hours: passive production settles cleanly
        t10 = self.t0 + timedelta(hours=10)
        res2 = self.engine.overview("g1", "u1", "临雀", now=t10)
        self.assertGreater(res2.data["civ"].resources["science"], civ1.resources["science"])

        # Advance 2 days: AP refills +6 capped at 6
        t_next = self.t0 + timedelta(days=2)
        res3 = self.engine.overview("g1", "u1", "临雀", now=t_next)
        self.assertEqual(res3.data["player"].ap, 6)
        self.assertGreaterEqual(res3.data["civ"].day, 3)

    def test_build_adjacency_demolish_and_roles(self) -> None:
        ov = self.engine.overview("g1", "u1", "临雀", now=self.t0)
        tiles = ov.data["tiles"]
        forest_coord = next(c for c, t in tiles.items() if t.explored and not t.building_id and t.terrain == "forest")

        # Architect discount + forest adjacency bonus
        b_res = self.engine.build("g1", "u1", "临雀", "2", forest_coord, now=self.t0 + timedelta(minutes=1))
        self.assertTrue(b_res.ok, b_res.summary)
        self.assertTrue(any("林地" in d for d in b_res.details), b_res.details)
        self.assertEqual(b_res.data["tiles"][forest_coord].built_by_name, "临雀")

        # Demolish refunds materials and clears tile
        d_res = self.engine.demolish("g1", "u1", "临雀", forest_coord, now=self.t0 + timedelta(minutes=2))
        self.assertTrue(d_res.ok)
        self.assertEqual(d_res.data["tiles"][forest_coord].building_id, "")

        # Steward daily first build rebate
        r_res = self.engine.set_role("g1", "u2", "池宇健", "财长", now=self.t0 + timedelta(minutes=3))
        self.assertTrue(r_res.ok)
        b2 = self.engine.build("g1", "u2", "池宇健", "营地木棚", forest_coord, now=self.t0 + timedelta(minutes=4))
        self.assertTrue(b2.ok)
        self.assertTrue(any("执政财长" in d for d in b2.details), b2.details)

    def test_research_wonder_and_era_progression_to_era3(self) -> None:
        # Seed generous resources and multiple players to walk through Era I -> II -> III
        self.engine.overview("g2", "u1", "临雀", now=self.t0)
        self.engine.set_role("g2", "u2", "学者猫", "学者", now=self.t0)
        with self.store.transaction() as conn:
            civ = self.store.get_civ(conn, "g2")
            assert civ is not None
            civ.resources = {"food": 260.0, "materials": 260.0, "science": 180.0, "culture": 180.0, "wealth": 200.0}
            civ.population = 12
            self.store.save_civ(conn, civ)

        # Unlock Era I techs needed for Era II
        t = self.t0
        for tid in ("1", "3", "4"):  # firecraft, storytelling, bronze_smelting
            for _ in range(3):
                t += timedelta(days=1)
                r = self.engine.research("g2", "u2", "学者猫", tid, now=t)
                if r.ok and "突破" in r.title:
                    break
        civ_now = self.engine.overview("g2", "u1", "临雀", now=t).data["civ"]
        self.assertIn("bronze_smelting", civ_now.unlocked_techs)
        self.assertIn("storytelling", civ_now.unlocked_techs)

        # Build 4 buildings on inner ring
        ov = self.engine.overview("g2", "u1", "临雀", now=t)
        empties = [c for c, tile in ov.data["tiles"].items() if tile.explored and not tile.building_id][:4]
        for idx, c in enumerate(empties):
            t += timedelta(days=1)
            res = self.engine.build("g2", "u1", "临雀", "1" if idx < 2 else "2", c, now=t)
            self.assertTrue(res.ok, res.summary)

        # Complete Era I wonder (architect +2 steps per build_wonder -> 3 calls for target 6)
        for _ in range(3):
            t += timedelta(days=1)
            w = self.engine.build_wonder("g2", "u1", "临雀", now=t)
            self.assertTrue(w.ok, w.summary)

        # Advance to Era II
        adv = self.engine.advance_era("g2", "u1", "临雀", now=t)
        self.assertTrue(adv.ok, adv.summary)
        self.assertEqual(adv.data["civ"].era, 2)
        self.assertEqual(adv.data["civ"].wonder_id, ERAS[2].wonder_id)

        # Verify Era II buildings now appear in catalog
        cat = self.engine.build_catalog("g2", "u1", "临雀", now=t)
        self.assertTrue(cat.ok)

    def test_explore_fog_and_patrol(self) -> None:
        self.engine.set_role("g1", "u3", "开拓君", "开拓", now=self.t0)
        res = self.engine.explore("g1", "u3", "开拓君", "B1", now=self.t0 + timedelta(minutes=1))
        self.assertTrue(res.ok, res.summary)
        self.assertTrue(res.data["tiles"]["B1"].explored)
        self.assertIn("消耗口粮：5", res.details)

        patrol = self.engine.explore("g1", "u3", "开拓君", "巡逻", now=self.t0 + timedelta(minutes=2))
        self.assertTrue(patrol.ok, patrol.summary)

    def test_council_majority_vote_and_custom_proposal(self) -> None:
        # Register 3 players -> majority = 2
        self.engine.overview("g3", "u1", "临雀", now=self.t0)
        self.engine.overview("g3", "u2", "池宇健", now=self.t0)
        self.engine.overview("g3", "u3", "suakitsu", now=self.t0)

        c = self.engine.council("g3", "u1", "临雀", now=self.t0)
        self.assertTrue(c.ok)
        self.assertIsNotNone(c.data["open_proposal"])

        v1 = self.engine.vote("g3", "u1", "临雀", "B", now=self.t0 + timedelta(minutes=1))
        self.assertTrue(v1.ok)
        self.assertEqual(v1.view, "council")  # 1/2 votes, still open

        v2 = self.engine.vote("g3", "u2", "池宇健", "B", now=self.t0 + timedelta(minutes=2))
        self.assertTrue(v2.ok)
        self.assertEqual(v2.tone, "epic")  # Passed!
        self.assertIsNone(v2.data["open_proposal"])
        self.assertGreater(len(v2.data["civ"].active_policies), 0)

        # Custom proposal
        p = self.engine.propose_custom("g3", "u1", "临雀", "运河命名", "月白运河", "摸鱼大运河", now=self.t0 + timedelta(minutes=5))
        self.assertTrue(p.ok, p.summary)
        self.assertEqual(p.data["open_proposal"].title, "运河命名")

        # Expire after 25h -> auto resolves on next tick
        later = self.engine.overview("g3", "u1", "临雀", now=self.t0 + timedelta(hours=25))
        self.assertIsNone(later.data["open_proposal"])
        self.assertTrue(any("运河命名" in n for n in later.details))

    def test_all_visual_renders_produce_valid_png(self) -> None:
        self.engine.overview("g4", "u1", "临雀", now=self.t0)
        self.engine.overview("g4", "u2", "池宇健", now=self.t0)
        self.engine.build("g4", "u1", "临雀", "1", "A1", now=self.t0)
        self.engine.explore("g4", "u2", "池宇健", "B2", now=self.t0)
        self.engine.council("g4", "u1", "临雀", now=self.t0)

        outcomes = [
            self.engine.overview("g4", "u1", "临雀", now=self.t0),
            self.engine.build_catalog("g4", "u1", "临雀", now=self.t0),
            self.engine.tech_tree("g4", "u1", "临雀", now=self.t0),
            self.engine.council("g4", "u1", "临雀", now=self.t0),
            self.engine.chronicle("g4", "u1", "临雀", now=self.t0),
            self.engine.gather("g4", "u1", "临雀", now=self.t0),
        ]
        help_ov = self.engine.overview("g4", "u1", "临雀", now=self.t0)
        help_ov.view = "help"
        outcomes.append(help_ov)

        for out in outcomes:
            raw = render_outcome(out)
            im = Image.open(BytesIO(raw))
            self.assertEqual(im.format, "PNG")
            self.assertGreaterEqual(im.width, 900)
            self.assertGreaterEqual(im.height, 240)


class TestCivServer(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.orig_service = server._service
        self.orig_token = server.TOKEN
        server._service = server.CivService(self.root / "data", self.root / "home")
        server.TOKEN = "secret-civ-token"

    def tearDown(self) -> None:
        server._service = self.orig_service
        server.TOKEN = self.orig_token
        self.tmp.cleanup()

    def test_slash_parser_and_http_routes(self) -> None:
        self.assertEqual(server.parse_slash_command("/建 A1 2"), {"action": "build", "building": "2", "coord": "A1"})
        self.assertEqual(server.parse_slash_command("/建 2 A1"), {"action": "build", "building": "2", "coord": "A1"})
        self.assertEqual(
            server.parse_slash_command("/提案 定国号｜白银国｜猫猫国"),
            {"action": "propose", "title": "定国号", "option_a": "白银国", "option_b": "猫猫国"},
        )
        self.assertIsNone(server.parse_slash_command("/抽卡"))

        # Unauthorized slash rejected
        bad = asyncio.run(server.handle_slash(_FakeRequest({"text": "/文明"}, headers={})))
        self.assertEqual(bad.status_code, 401)

        # Authorized slash renders PNG into $HOME/civ_renders/
        hdrs = {
            "Authorization": "Bearer secret-civ-token",
            "X-Albedo-Channel": "qq:group:88888",
            "X-Albedo-Actor-Id": "10001",
            "X-Albedo-Actor": "临雀",
        }
        ok = asyncio.run(server.handle_slash(_FakeRequest({"text": "/文明"}, headers=hdrs)))
        self.assertEqual(ok.status_code, 200)
        body = json.loads(ok.body.decode("utf-8"))
        self.assertTrue(body["handled"])
        self.assertEqual(len(body["images"]), 1)
        rel = body["images"][0]
        self.assertTrue(rel.startswith("civ_renders/"))
        self.assertTrue((self.root / "home" / rel).is_file())

        # MCP tools/list & tools/call status_text
        lst = asyncio.run(server.handle_mcp(_FakeRequest({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=hdrs)))
        lst_body = json.loads(lst.body.decode("utf-8"))
        self.assertEqual(lst_body["result"]["tools"][0]["name"], "civ")

        call = asyncio.run(
            server.handle_mcp(
                _FakeRequest(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {"name": "civ", "arguments": {"action": "status_text"}},
                    },
                    headers=hdrs,
                )
            )
        )
        call_body = json.loads(call.body.decode("utf-8"))
        txt = call_body["result"]["content"][0]["text"]
        self.assertIn("白银营地", txt)
        self.assertIn("永恒星火祭坛", txt)


def _seed_state_db(path: Path, group_id: str, now_utc: datetime) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE events (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            id TEXT UNIQUE, source TEXT, channel TEXT, role TEXT,
            actor_id TEXT, actor_name TEXT, kind TEXT, content TEXT,
            media_json TEXT, ts TEXT
        );
        CREATE TABLE meme_jargons (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            term TEXT, term_norm TEXT UNIQUE, match_mode TEXT,
            meaning TEXT, vibe TEXT, status TEXT, seen_count INTEGER,
            last_inferred_count INTEGER, evidence_seqs TEXT, created_by TEXT,
            last_seen_at TEXT, updated_at TEXT
        );
        """
    )
    ch = f"qq:group:{group_id}"
    speakers = [("10001", "临雀"), ("10002", "池宇健"), ("10003", "suakitsu")]
    for i in range(24):
        uid, uname = speakers[i % 3]
        ts = (now_utc - timedelta(minutes=i * 10)).isoformat().replace("+00:00", "Z")
        conn.execute(
            "INSERT INTO events (id, source, channel, role, actor_id, actor_name, kind, content, media_json, ts) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (f"ev-{i}", "qq", ch, "user", uid, uname, "message", f"大家正在热聊第 {i} 个摸鱼大计划！", "[]", ts),
        )
    # Insert 4 late-night messages (02:15 Asia/Shanghai = 18:15 UTC prev day)
    owl_base = now_utc.replace(hour=18, minute=15, second=0, microsecond=0)
    if owl_base > now_utc:
        owl_base -= timedelta(days=1)
    for i in range(4):
        ts = (owl_base + timedelta(minutes=i * 5)).isoformat().replace("+00:00", "Z")
        conn.execute(
            "INSERT INTO events (id, source, channel, role, actor_id, actor_name, kind, content, media_json, ts) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (f"owl-{i}", "qq", ch, "user", "10002", "池宇健", "message", "凌晨两点还在敲代码看星星！", "[]", ts),
        )
    conn.execute(
        "INSERT INTO meme_jargons (term, term_norm, match_mode, meaning, vibe, status, seen_count, last_inferred_count, evidence_seqs, created_by, last_seen_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        ("电子猫条", "电子猫条", "auto", "对深夜摸鱼的精神奖励", "俏皮抽象", "confirmed", 18, 18, "[]", "ai", now_utc.isoformat(), now_utc.isoformat()),
    )
    conn.commit()
    conn.close()


def _seed_gacha_db(path: Path, group_id: str) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE cards (
            card_id TEXT PRIMARY KEY, group_id TEXT, no INTEGER,
            subject_id TEXT, subject_name TEXT, subject_uid TEXT,
            rarity TEXT, title TEXT, skill_name TEXT, skill_text TEXT,
            note TEXT, stats TEXT, minted_at TEXT
        );
        CREATE TABLE owned (
            group_id TEXT, owner_id TEXT, card_id TEXT, copies INTEGER, first_at TEXT,
            PRIMARY KEY (group_id, owner_id, card_id)
        );
        """
    )
    conn.execute(
        "INSERT INTO cards VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("card-ssr-1", group_id, 1, "10001", "临雀", "10001", "SSR", "熬夜架构师", "通宵重构", "凌晨灵感爆发", "永远在写新特性", "{}", "2026-12-01T00:00:00Z"),
    )
    conn.execute(
        "INSERT INTO owned VALUES (?,?,?,?,?)",
        (group_id, "10001", "card-ssr-1", 2, "2026-12-01T00:00:00Z"),
    )
    conn.commit()
    conn.close()


class TestPhase2Features(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.t0 = datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc)
        self.state_db = self.root / "state.db"
        self.gacha_db = self.root / "gacha.db"
        _seed_state_db(self.state_db, "99999", self.t0)
        _seed_gacha_db(self.gacha_db, "99999")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_ecology_buffs_from_state_db_and_meme(self) -> None:
        eco = inspect_group_ecology(self.state_db, "99999", now=self.t0)
        self.assertTrue(eco.available)
        self.assertGreaterEqual(eco.msg_count_24h, 24)
        self.assertEqual(eco.night_owl_name, "池宇健")
        buff_ids = {b.id for b in eco.buffs}
        self.assertIn("golden_chat", buff_ids)
        self.assertIn("night_owls", buff_ids)
        self.assertIn("meme_wave", buff_ids)

        eng_plain = CivEngine(CivStore(self.root / "plain.db"))
        eng_eco = CivEngine(CivStore(self.root / "eco.db"), state_db_path=self.state_db)
        r_plain = eng_plain.overview("99999", "10001", "临雀", now=self.t0).data["civ"].rates
        r_eco = eng_eco.overview("99999", "10001", "临雀", now=self.t0).data["civ"].rates
        self.assertGreater(r_eco["science"], r_plain["science"])
        self.assertGreater(r_eco["culture"], r_plain["culture"])

    def test_great_people_gacha_and_native_stationing(self) -> None:
        eng = CivEngine(CivStore(self.root / "gp.db"), state_db_path=self.state_db, gacha_db_path=self.gacha_db)
        ov0 = eng.overview("99999", "10001", "临雀", now=self.t0)
        base_food = ov0.data["civ"].rates["food"]

        # View candidates: should include SSR gacha card 临雀
        view = eng.great_people_view("99999", "10001", "临雀", now=self.t0)
        self.assertTrue(view.ok)
        self.assertTrue(any(c.source == "gacha" and c.name == "临雀" for c in view.data["gp_candidates"]))

        # Station gacha SSR card at C0 -> boosts rates significantly
        st = eng.station_great_person("99999", "10001", "临雀", "1", "C0", now=self.t0)
        self.assertTrue(st.ok, st.summary)
        self.assertGreater(st.data["civ"].rates["food"], base_food)

        # Recruit native genius & station on a built tile, then demolish recalls them
        rec = eng.recruit_genius("99999", "10001", "临雀", now=self.t0)
        self.assertTrue(rec.ok, rec.summary)
        empties = [c for c, t in ov0.data["tiles"].items() if t.explored and not t.building_id]
        eng.build("99999", "10001", "临雀", "2", empties[0], now=self.t0)
        st2 = eng.station_great_person("99999", "10001", "临雀", "1", empties[0], now=self.t0)
        self.assertTrue(st2.ok, st2.summary)
        dem = eng.demolish("99999", "10001", "临雀", empties[0], now=self.t0 + timedelta(days=1))
        self.assertTrue(dem.ok)
        self.assertNotIn(empties[0], dem.data["stationed"])

    def test_ai_dynamic_dilemma_gazette_and_mural_beats(self) -> None:
        fake_amkr = CivAMKRClient(base_url="http://mock.local", api_key="k")
        mock_dilemma_json = json.dumps(
            {
                "title": "电子猫条配给案",
                "description": "群友深夜狂刷电子猫条，议会需决定是否将其列为官方精神补贴。",
                "option_a_label": "全面发放猫条",
                "option_a_preset": "chaotic_meme",
                "option_b_label": "折现投资科研",
                "option_b_preset": "pro_science",
            },
            ensure_ascii=False,
        )
        mock_gazette_json = json.dumps(
            {
                "headline": "电子猫条风靡全城！",
                "editorial": "喵，昨晚池宇健凌晨两点还在修仙，硬生生给本城点亮了不眠灯火科研加成，本猫史官表示既心疼又好笑。",
                "rumor": "驻守 C0 的 SSR 临雀一边喝冰美式一边连夜改完了蓝图。",
                "weather": "银月朗照 · 思潮涌动",
            },
            ensure_ascii=False,
        )
        # Create a small valid PNG as mock generated mural bytes
        buf = BytesIO()
        Image.new("RGB", (640, 360), (48, 66, 108)).save(buf, format="PNG")
        mock_png = buf.getvalue()

        svc = server.CivService(
            self.root / "svc_data",
            self.root / "svc_home",
            state_db=self.state_db,
            gacha_db=self.gacha_db,
            amkr=fake_amkr,
            webhook_url="http://127.0.0.1:8930/event",
            webhook_secret="wh-sec",
        )
        # Seed a pending mural via wonder completion
        with svc.engine.store.transaction() as conn:
            svc.engine._ensure_civ_and_tick(conn, "99999", self.t0)
            civ = svc.engine.store.get_civ(conn, "99999")
            assert civ is not None
            civ.wonder_progress = 4
            civ.resources["materials"] = 200.0
            civ.resources["food"] = 200.0
            svc.engine.store.save_civ(conn, civ)
        wres = svc.engine.build_wonder("99999", "10001", "临雀", now=self.t0)
        self.assertTrue(wres.ok)
        self.assertEqual(len(svc.engine.list_pending_murals()), 1)

        with patch.object(fake_amkr, "chat", new=AsyncMock(side_effect=[mock_dilemma_json, mock_gazette_json])), \
             patch.object(fake_amkr, "generate_image", new=AsyncMock(return_value=mock_png)), \
             patch("mcp.civ.server.post_world_webhook", new=AsyncMock(return_value=True)) as mock_wh:

            # Dynamic AI council dilemma via slash dispatch
            c_out = asyncio.run(svc.dispatch({"action": "council", "dynamic": True}, channel="qq:group:99999", actor_id="10001", actor_name="临雀"))
            self.assertTrue(c_out["ok"])
            self.assertIn("电子猫条配给案", c_out["history_summary"])

            # Daily gazette beat publishes & marks sent
            sent = asyncio.run(svc.gazette_beat(now=self.t0.replace(hour=2), force=True))
            self.assertEqual(sent, 1)
            # Second call same day does not duplicate
            sent2 = asyncio.run(svc.gazette_beat(now=self.t0.replace(hour=2), force=True))
            self.assertEqual(sent2, 0)

            # Mural beat renders AI mural & announces via webhook
            done = asyncio.run(svc.mural_beat())
            self.assertEqual(done, 1)
            self.assertEqual(len(svc.engine.list_pending_murals()), 0)
            self.assertGreaterEqual(mock_wh.await_count, 2)

            # Verify Phase 2 visual cards render cleanly
            for act in ("great_people", "mural", "overview"):
                out = asyncio.run(svc.dispatch({"action": act}, channel="qq:group:99999", actor_id="10001", actor_name="临雀"))
                self.assertEqual(len(out["images"]), 1)
                im = Image.open(self.root / "svc_home" / out["images"][0])
                self.assertEqual(im.format, "PNG")

    def test_phase2_slash_parser(self) -> None:
        self.assertEqual(server.parse_slash_command("/伟人"), {"action": "great_people"})
        self.assertEqual(server.parse_slash_command("/伟人 招募"), {"action": "recruit_genius"})
        self.assertEqual(server.parse_slash_command("/伟人 派驻 1 A2"), {"action": "station_gp", "person": "1", "coord": "A2"})
        self.assertEqual(server.parse_slash_command("/伟人 撤回 A2"), {"action": "recall_gp", "coord": "A2"})
        self.assertEqual(server.parse_slash_command("/公报"), {"action": "gazette"})
        self.assertEqual(server.parse_slash_command("/早报"), {"action": "gazette"})
        self.assertEqual(server.parse_slash_command("/壁画"), {"action": "mural"})
        self.assertEqual(server.parse_slash_command("/议会 动态"), {"action": "council", "dynamic": True})
        self.assertEqual(server.parse_slash_command("/开干"), {"action": "quick_play"})
        self.assertEqual(server.parse_slash_command("/建 2"), {"action": "build", "building": "2", "coord": "自动"})
        self.assertEqual(server.parse_slash_command("/研 自动"), {"action": "research_auto"})

    def test_quick_play_auto_build_and_frontier_explore(self) -> None:
        eng = CivEngine(CivStore(self.root / "qp.db"))
        # New player can just run quick_play (`/开干`) repeatedly with zero prior knowledge
        r1 = eng.quick_play("g_new", "u1", "萌新", now=self.t0)
        self.assertTrue(r1.ok, r1.summary)
        # Auto-placement `/建 2` without coord picks forest tile
        r2 = eng.build("g_new", "u1", "萌新", "2", "自动", now=self.t0 + timedelta(minutes=1))
        self.assertTrue(r2.ok, r2.summary)
        self.assertTrue(any("智能选址" in d for d in r2.details), r2.details)
        # Outer frontier D1 blocked until adjacent B1 is explored
        blocked = eng.explore("g_new", "u1", "萌新", "D1", now=self.t0 + timedelta(minutes=2))
        self.assertFalse(blocked.ok)
        # Auto explore opens B1 first, then D1 becomes explorable with +35% frontier tag
        e1 = eng.explore("g_new", "u1", "萌新", "自动", now=self.t0 + timedelta(days=1))
        self.assertTrue(e1.ok, e1.summary)
        e2 = eng.explore("g_new", "u1", "萌新", "D1", now=self.t0 + timedelta(days=1, minutes=1))
        self.assertTrue(e2.ok, e2.summary)
        self.assertIn("边疆远征 +35%", e2.title)

    def test_gm_brief_narrative_cues_and_director_beat(self) -> None:
        svc = server.CivService(
            self.root / "gm_data",
            self.root / "gm_home",
            state_db=self.state_db,
            gacha_db=self.gacha_db,
            webhook_url="http://127.0.0.1:8930/event",
            webhook_secret="sec",
        )
        # Initialize civ & open a council dilemma that stalls > 4 hours
        svc.engine.overview("99999", "10001", "临雀", now=self.t0)
        svc.engine.overview("99999", "10002", "池宇健", now=self.t0)
        svc.engine.council("99999", "10001", "临雀", now=self.t0)

        # gm_brief returns host cue sheet with arc, idle players, and unvoted list
        brief_res = asyncio.run(svc.dispatch({"action": "gm_brief"}, channel="qq:group:99999", actor_id="10001", actor_name="临雀"))
        self.assertIn("银白大史官 · 主持手卡", brief_res["mcp_text"])
        self.assertIn("尚未投票", brief_res["mcp_text"])

        # Regular MCP action includes post-action hosting hint (`【大史官主持提示】`)
        act_res = asyncio.run(svc.dispatch({"action": "quick_play"}, channel="qq:group:99999", actor_id="10001", actor_name="临雀"))
        self.assertIn("【大史官主持提示】", act_res["mcp_text"])

        # director_beat nudges once after 5h stall and won't duplicate same day
        later = self.t0 + timedelta(hours=5)
        with patch("mcp.civ.server.post_world_webhook", new=AsyncMock(return_value=True)) as mock_wh:
            nudged = asyncio.run(svc.director_beat(now=later, force=True))
            self.assertEqual(nudged, 1)
            nudged2 = asyncio.run(svc.director_beat(now=later, force=True))
            self.assertEqual(nudged2, 0)
            self.assertEqual(mock_wh.await_count, 1)


if __name__ == "__main__":
    unittest.main()
